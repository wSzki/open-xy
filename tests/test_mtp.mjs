import test from 'node:test';
import assert from 'node:assert/strict';
import {BUSY, Device, ptpString, readString} from '../builder/mtp.mjs';

import {fakeDevice} from './fixtures/mtp.mjs';

// Model two visits to the same browser origin. No physical transport, disk or
// retained references to the sender's buffers.
function journal() {
  let pending, busy = false;
  return {
    async exclusive(work) {
      if (busy) throw new Error('A copy is in progress.');
      busy = true;
      try { return await work(); }
      finally { busy = false; }
    },
    async read() { return structuredClone(pending); },
    async reserve(record) {
      assert.equal(pending, undefined);
      pending = structuredClone(record);
    },
    async finish(id) {
      assert.equal(pending.manifest.id, id);
      pending = undefined;
    },
  };
}

test('reads the original OS in chunks without using any write operations', async () => {
  const path = 'upgrade/firmware/blackfin/bin/os.ldr';
  const bytes = Uint8Array.from({length: 3 * 1024 * 1024 - 12}, (_, i) => i * 13);
  const {device, state} = fakeDevice({files: {[path]: bytes, 'os.ldr': Uint8Array.of(99)}, split: true});
  const mtp = new Device(device), progress = [];
  await mtp.open();
  assert.deepEqual(await mtp.read(path, {maxBytes: bytes.length, onProgress: n => progress.push(n)}), bytes);
  await mtp.close();
  assert.equal(progress.at(-1), 1);
  assert.ok(progress.length > 2 && progress.every((n, i) => n >= 0 && n <= 1 && (!i || n >= progress[i - 1])));
  assert.ok(state.ops.every(code => ['1002', '1003', '1004', '1007', '1008', '1009'].includes(code)));
  assert.deepEqual(state.read('os.ldr'), Uint8Array.of(99));
  assert.equal(state.opened, false);
});

test('reading rejects missing paths, folders and oversized files without creating anything', async () => {
  const {device, state} = fakeDevice({files: {'folder/file': new Uint8Array(20)}});
  const mtp = new Device(device); await mtp.open();
  for (const [path, options] of [['missing/os.ldr', {}], ['folder', {}], ['folder/file/child', {}],
    ['../os.ldr', {}], ['folder/file', {maxBytes: 10}]]) await assert.rejects(mtp.read(path, options));
  assert.deepEqual(state.paths(), ['folder/', 'folder/file']);
  assert.ok(!state.ops.includes('1009') && !state.ops.includes('100c') && !state.ops.includes('100b'));
  await mtp.close();
});

test('rejects mismatched transactions, operation codes and malformed file sizes', async () => {
  for (const corrupt of [
    bytes => new DataView(bytes.buffer).setUint32(8, 999, true),
    bytes => new DataView(bytes.buffer).setUint16(6, 0x1008, true),
    bytes => new DataView(bytes.buffer).setUint32(0, 0xffffffff, true),
    bytes => new DataView(bytes.buffer).setUint32(0, 11, true),
  ]) {
    const {device} = fakeDevice({files: {'os.ldr': new Uint8Array(32)}, corrupt});
    const mtp = new Device(device); await mtp.open();
    await assert.rejects(mtp.read('os.ldr', {maxBytes: 32}), /Unexpected/);
    await mtp.close();
  }
});

test('cancels a stalled read and releases the device without altering files', async () => {
  const {device, state} = fakeDevice({files: {'os.ldr': new Uint8Array(32)}, hang: 0x1009});
  const mtp = new Device(device); await mtp.open();
  const reading = mtp.read('os.ldr');
  const rejected = assert.rejects(reading, /cancelled/);
  while (!state.abort) await new Promise(resolve => setTimeout(resolve, 0));
  await mtp.close(); await rejected;
  assert.equal(state.control.request, 0x64);
  assert.deepEqual(state.deleted, []); assert.equal(state.opened, false);
});

test('a bulk timeout still cancels the exact transaction and settles status before releasing USB', async t => {
  const {device, state} = fakeDevice({files: {'os.ldr': Uint8Array.of(42)}, hang: 0x1009});
  const mtp = new Device(device); await mtp.open();
  const later = setTimeout;
  t.mock.method(globalThis, 'setTimeout', (callback, ms) => later(callback, ms === 20000 ? 1 : ms));
  const release = device.releaseInterface;
  device.releaseInterface = async number => {
    state.pollsAtRelease = state.statusPolls;
    await release(number);
  };
  await assert.rejects(mtp.read('os.ldr'), /stopped responding/);
  await mtp.close();
  assert.equal(state.control?.request, 0x64);
  assert.deepEqual(state.control.data, [1, 64, state.ops.indexOf('1009'), 0, 0, 0]);
  assert.equal(state.pollsAtRelease, 2);
  assert.ok(!state.ops.includes('1003'));
  assert.deepEqual(state.read('os.ldr'), Uint8Array.of(42));
});

const stock = {'os.ldr': Uint8Array.of(1), 'content/op1_factory.json': Uint8Array.of(1), 'content/display/stock.svg': Uint8Array.of(7),
  'content/presets/stock/default.json': Uint8Array.of(7), 'content/samples': null, 'user': null};

test('PTP strings round trip and match the wire layout', () => {
  assert.deepEqual([...ptpString('')], [0]);
  assert.deepEqual([...ptpString('os.ldr')], [7, 111,0,115,0,46,0,108,0,100,0,114,0,0,0]);
  assert.equal(readString(ptpString('Ünïcode name.json'), 0), 'Ünïcode name.json');
  assert.throws(() => ptpString('x'.repeat(255)), /too long/);
});

test('sends a file to the top level with the parent the OP–XY accepts', async () => {
  const {device, state} = fakeDevice({split: true}), mtp = new Device(device, journal());
  const bytes = Uint8Array.from({length: 3 * 1024 * 1024 + 5}, (_, i) => i * 7);
  const progress = [];
  await mtp.open();
  assert.equal(await mtp.send('os.ldr', bytes, {onProgress: p => progress.push(p)}), true);
  assert.deepEqual(await mtp.read('os.ldr'), bytes);
  await mtp.close();
  assert.deepEqual(state.read('os.ldr'), bytes);
  assert.deepEqual(state.ops.filter(op => ['100b', '100c', '100d', '1009'].includes(op)), ['100c', '100d', '1009', '1009']);
  assert.equal(progress.at(-1), 1);
  assert.equal(state.opened, false); assert.equal(state.claimed, null);
});

test('sends a whole build into existing folders, replacing files and keeping other content', async () => {
  const {device, state} = fakeDevice({files: stock}), recovery = journal(), mtp = new Device(device, recovery);
  const build = {'os.ldr': Uint8Array.of(2), 'layout.json': Uint8Array.of(2), 'content/op1_factory.json': Uint8Array.of(2),
    'content/display/macroosc.svg': Uint8Array.of(2), 'content/presets/macroosc/default.json': Uint8Array.of(2),
    'content/presets/fm2op/soft move.json': Uint8Array.of(2)};
  const asked = [], steps = [];
  await mtp.open();
  assert.equal(await mtp.install(build, {
    replace: async paths => { asked.push(...paths); return true; },
    onStep: (kind, path) => steps.push(`${kind} ${path}`),
  }), true);
  await mtp.close();
  assert.deepEqual(steps.filter(s => /^(replace|folder) /.test(s)), ['replace content/op1_factory.json',
    'folder content/presets/fm2op', 'folder content/presets/macroosc', 'replace os.ldr']);
  assert.deepEqual(steps.filter(s => s.startsWith('verified ')), ['verified content/display/macroosc.svg',
    'verified content/op1_factory.json', 'verified content/presets/fm2op/soft move.json',
    'verified content/presets/macroosc/default.json', 'verified layout.json', 'verified os.ldr']);
  assert.equal(await recovery.read(), undefined);
  for (const [path, bytes] of Object.entries(build)) assert.deepEqual(state.read(path), bytes, path);
  assert.deepEqual(asked, ['content/op1_factory.json', 'os.ldr']);
  assert.deepEqual(state.paths(), ['content/', 'content/display/', 'content/display/macroosc.svg', 'content/display/stock.svg',
    'content/op1_factory.json', 'content/presets/', 'content/presets/fm2op/', 'content/presets/fm2op/soft move.json',
    'content/presets/macroosc/', 'content/presets/macroosc/default.json', 'content/presets/stock/',
    'content/presets/stock/default.json', 'content/samples/', 'layout.json', 'os.ldr', 'user/']);
  assert.deepEqual(state.read('content/display/stock.svg'), Uint8Array.of(7));
});

test('ends a packet-aligned transfer with a zero-length packet', async () => {
  // 12-byte data header + 500 bytes = exactly one 512-byte packet.
  const {device, state} = fakeDevice(), mtp = new Device(device, journal());
  await mtp.open(); await mtp.send('aligned.bin', new Uint8Array(500)); await mtp.close();
  assert.equal(state.zeroLength, 1);
  assert.equal(state.read('aligned.bin').length, 500);
});

test('asks before replacing a file and never replaces a folder', async () => {
  const {device, state} = fakeDevice({files: stock}), mtp = new Device(device, journal());
  await mtp.open();
  assert.equal(await mtp.send('content/op1_factory.json', Uint8Array.of(2)), false);
  assert.deepEqual([state.deleted, state.read('content/op1_factory.json')], [[], Uint8Array.of(1)]);
  await assert.rejects(mtp.send('content/samples', Uint8Array.of(3), {replace: async () => true}), /already has a folder named content\/samples/);
  await assert.rejects(mtp.send('os.ldr/inner.txt', Uint8Array.of(3)), /file named os\.ldr where a folder is needed/);
  assert.equal(state.read('content/samples'), null);
  await mtp.close();
});

test('explains a device held by another app and releases it', async () => {
  const {device, state} = fakeDevice({busy: true});
  await assert.rejects(new Device(device).open(), error => error.message === BUSY);
  assert.equal(state.opened, false);
});

test('reports device refusals in plain language', async () => {
  const {device} = fakeDevice({refuse: {code: 0x100c, response: 0x200c}}), mtp = new Device(device, journal());
  await mtp.open();
  await assert.rejects(mtp.send('big.bin', Uint8Array.of(1)), /full/);
  await mtp.close();
  const other = fakeDevice({refuse: {code: 0x100d, response: 0x2002}}), second = new Device(other.device, journal());
  await second.open();
  await assert.rejects(second.send('content/x.bin', Uint8Array.of(1)), /couldn’t save content\/x\.bin \(MTP error 0x2002\)/);
  await second.close();
});

test('rejects paths that would leave the device or name nothing', async () => {
  const {device} = fakeDevice(), mtp = new Device(device, journal());
  await mtp.open();
  for (const path of ['', '/os.ldr', 'content//x', '../os.ldr', 'content/../os.ldr', 'content/./x', 'a\\b', 'a\0b', 'content/']) {
    await assert.rejects(mtp.send(path, Uint8Array.of(1)), /isn’t a file path/, JSON.stringify(path));
  }
  await mtp.close();
});

test('stopping mid-file cancels the transfer instead of leaving the device waiting', async () => {
  const {device, state} = fakeDevice({hang: 0x100d}), mtp = new Device(device, journal());
  await mtp.open();
  const sending = mtp.send('os.ldr', new Uint8Array(2048));
  while (!state.ops.includes('100d')) await new Promise(resolve => setImmediate(resolve));
  await mtp.close();
  await assert.rejects(sending);
  // Class Cancel Request (0x64) naming the SendObject transaction, then status settlement.
  assert.deepEqual([state.control.requestType, state.control.recipient, state.control.request, state.control.index], ['class', 'interface', 0x64, 0]);
  const transaction = state.ops.length - 1;
  assert.deepEqual(state.control.data, [0x01, 0x40, transaction, 0, 0, 0]);
  assert.equal(state.statusPolls, 2, 'waits for the device to finish cancelling');
  assert.equal(state.halts, undefined, 'healthy endpoints are left alone');
  assert.ok(!state.ops.includes('1003'), 'no CloseSession while a transfer is pending');
  assert.equal(state.opened, false);
});

test('a second session after a clean close still gets going', async () => {
  // The OS read closes, then installation opens again on the same device.
  const {device, state} = fakeDevice({files: {'os.ldr': Uint8Array.of(1)}, strictToggle: true});
  const first = new Device(device);
  await first.open(); assert.deepEqual(await first.read('os.ldr'), Uint8Array.of(1)); await first.close();
  const second = new Device(device, journal());
  await second.open(); assert.equal(await second.send('layout.json', Uint8Array.of(2)), true); await second.close();
  assert.equal(state.dropped, undefined, 'no packet lost to a reset data toggle');
  assert.equal(state.halts, undefined);
});

test('a stalled endpoint is cleared and the transfer retried once', async () => {
  const {device, state} = fakeDevice({stallOnce: 'out'}), mtp = new Device(device, journal());
  await mtp.open(); assert.equal(await mtp.send('os.ldr', Uint8Array.of(3)), true); await mtp.close();
  assert.deepEqual(state.halts, ['out 10']);
  assert.deepEqual(state.read('os.ldr'), Uint8Array.of(3));
});

const next = Uint8Array.of(9), allow = {replace: async () => true};
const writes = state => state.ops.filter(op => ['100b', '100c', '100d'].includes(op));

test('preflights the entire selection, including folder conflicts, FAT aliases and a pending firmware update', async () => {
  for (const [extra, files] of [
    [{'os.ldr': null}, {'os.ldr': next}],
    [{'OS.LDR': next}, {'os.ldr': next}],
    [{'update.TFW': next}, {'os.ldr': next}],
    [{}, {'content/b': next, 'content/B/test': next}],
    [{}, {'z': next, 'z/test': next}],
    [{}, {'OS.LDR': next, 'os.ldr': next}],
    [{}, {'bad/../os.ldr': next}],
    [{}, {'os.ldr': 'not bytes'}],
  ]) {
    const {device, state} = fakeDevice({files: extra}), mtp = new Device(device, journal());
    await mtp.open();
    await assert.rejects(mtp.install({'content/new/file': next, ...files}, allow));
    assert.deepEqual(writes(state), []);
    await mtp.close();
  }
});

test('the browser requires a persistent storage grant even when only a dependency needs replacement', async t => {
  // Use the browser recovery adapter. A strict, readable database alone does
  // not protect the backup against eviction after a disconnect.
  let pending;
  const db = {
    close() {},
    transaction(_name, _mode, {durability}) {
      const request = {};
      const tx = {durability, objectStore: () => ({
        get() { request.result = structuredClone(pending); return request; },
        add(record) { assert.equal(pending, undefined); pending = structuredClone(record); return request; },
        delete() { pending = undefined; },
      })};
      queueMicrotask(() => { request.onsuccess?.(); tx.oncomplete(); });
      return tx;
    },
  };
  const globals = {
    navigator: {locks: {request: (_name, _options, work) => work({})}},
    indexedDB: {open() {
      const request = {result: db};
      queueMicrotask(() => request.onsuccess());
      return request;
    }},
  };
  for (const [name, value] of Object.entries(globals)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, {value, configurable: true});
    t.after(() => previous ? Object.defineProperty(globalThis, name, previous) : delete globalThis[name]);
  }
  const path = 'content/op1_factory.json', original = Uint8Array.of(1);
  const {device, state} = fakeDevice({files: {[path]: original}}), mtp = new Device(device);
  await mtp.open();
  const install = () => mtp.install({'content/new/file': next, [path]: next, 'os.ldr': next}, allow);
  for (const storage of [{persist: async () => false}, undefined, {}, {persist() { throw new Error('Denied'); }}]) {
    navigator.storage = storage;
    await assert.rejects(install(), /persistent/i);
    assert.deepEqual(writes(state), []);
    assert.deepEqual(state.read(path), original);
    assert.equal(pending, undefined);
  }
  navigator.storage = {persist: async () => true};
  assert.equal(await install(), true);
  assert.deepEqual(state.read(path), next);
  assert.deepEqual(state.read('os.ldr'), next);
  assert.equal(pending, undefined);
  await mtp.close();
});

test('refused consent, refused backup and corrupt backup prevent every device mutation', async () => {
  for (const fault of ['consent', 'permission', 'readback']) {
    const recovery = journal(), {device, state} = fakeDevice({files: stock});
    const mtp = new Device(device, recovery); await mtp.open();
    if (fault === 'permission') recovery.reserve = async () => { throw new Error('permission refused'); };
    if (fault === 'readback') {
      const read = recovery.read;
      recovery.read = async () => {
        const copy = await read();
        if (copy) copy.backups.at(-1)[0] ^= 1;
        return copy;
      };
    }
    const attempt = mtp.install({'content/new/file': next, 'os.ldr': next}, {
      replace: async paths => { assert.deepEqual(paths, ['os.ldr']); return fault !== 'consent'; },
    });
    if (fault === 'consent') assert.equal(await attempt, false);
    else await assert.rejects(attempt, /permission|backup/i);
    assert.deepEqual(writes(state), []);
    assert.deepEqual(state.read('os.ldr'), Uint8Array.of(1));
    if (fault === 'readback') assert.ok(await recovery.read(), 'do not discard an unverified journal');
    await mtp.close();
  }
});

test('rechecks the original bytes after consent and skips an identical existing file', async () => {
  const original = Uint8Array.of(1);
  const {device, state} = fakeDevice({files: {'os.ldr': original}}), mtp = new Device(device, journal());
  await mtp.open();
  assert.equal(await mtp.send('os.ldr', Uint8Array.of(1)), true);
  await assert.rejects(mtp.send('os.ldr', next, {replace: async () => { original[0] = 2; return true; }}), /changed/);
  assert.deepEqual(writes(state), []);
  assert.deepEqual(state.read('os.ldr'), Uint8Array.of(2));
  await mtp.close();
});

test('denied create or failed data restores the original and reverses earlier changes in reverse order', async () => {
  for (const code of [0x100c, 0x100d]) {
    const refused = {code: 0, response: 0x200f}, recovery = journal();
    const {device, state} = fakeDevice({files: stock, refuse: refused}), mtp = new Device(device, recovery);
    const receive = device.transferIn;
    device.transferIn = async endpoint => {
      const result = await receive(endpoint);
      if (result.data.getUint16(6, true) === 0x200f) refused.code = 0;
      return result;
    };
    await mtp.open();
    await assert.rejects(mtp.install({'os.ldr': next, 'layout.json': next, 'content/op1_factory.json': next}, {
      ...allow, onStep: (kind, path) => { if (kind === 'replace' && path === 'os.ldr') refused.code = code; },
    }), /refused access/);
    await mtp.close();
    assert.deepEqual(state.deleted, ['op1_factory.json', 'os.ldr', 'layout.json', 'op1_factory.json']);
    assert.deepEqual(state.read('os.ldr'), Uint8Array.of(1));
    assert.deepEqual(state.read('content/op1_factory.json'), Uint8Array.of(1));
    assert.equal(state.read('layout.json'), undefined);
    assert.equal(await recovery.read(), undefined);
  }
});

test('readback corruption stops before the root OS and restores both the bad and earlier verified file', async () => {
  let corrupt = false;
  const {device, state} = fakeDevice({files: stock, corrupt: bytes => {
    if (corrupt && bytes[12] === 8) { bytes[12] ^= 1; corrupt = false; }
  }});
  const recovery = journal(), mtp = new Device(device, recovery);
  await mtp.open();
  await assert.rejects(mtp.install({'os.ldr': next, 'content/op1_factory.json': next, 'layout.json': Uint8Array.of(8)}, {
    ...allow, onStep: (kind, path) => { if (kind === 'verified' && path.startsWith('content/')) corrupt = true; },
  }), /Readback mismatch/);
  assert.deepEqual(state.deleted, ['op1_factory.json', 'layout.json', 'op1_factory.json']);
  assert.deepEqual(state.read('content/op1_factory.json'), Uint8Array.of(1));
  assert.equal(state.read('layout.json'), undefined);
  assert.equal(await recovery.read(), undefined);
  await mtp.close();
});

test('failed rollback preserves independent original bytes, blocks reuse and requires read-only recovery verification', async () => {
  const recovery = journal();
  const {device, state} = fakeDevice({files: stock, refuse: {code: 0x100c, response: 0x200f}});
  device.serialNumber = 'original-unit';
  const mtp = new Device(device, recovery); await mtp.open();
  await assert.rejects(mtp.send('os.ldr', next, allow), /recovery/i);
  await mtp.close();
  assert.equal(state.read('os.ldr'), undefined);
  const {manifest, backups} = await Device.pending(recovery);
  assert.equal(manifest.files[0].path, 'os.ldr');
  assert.deepEqual(backups[0], Uint8Array.of(1));
  backups[0][0] = 99;
  const other = fakeDevice({files: stock});
  other.device.serialNumber = 'different-unit';
  const wrong = new Device(other.device, recovery); await wrong.open();
  await assert.rejects(wrong.verifyRecovery(manifest.id), /original OP/);
  assert.deepEqual(writes(other.state), []);
  await wrong.close();
  for (const byte of [99, 1]) {
    const fresh = fakeDevice({files: {'os.ldr': Uint8Array.of(byte)}});
    fresh.device.serialNumber = 'original-unit';
    const again = new Device(fresh.device, recovery); await again.open();
    await assert.rejects(again.send('os.ldr', next, allow), /recovery/i);
    if (byte === 99) await assert.rejects(again.verifyRecovery(manifest.id), /os.ldr/);
    else await again.verifyRecovery(manifest.id);
    assert.deepEqual(writes(fresh.state), []);
    await again.close();
  }
  assert.equal(await recovery.read(), undefined);
});

test('matching storage and original bytes cannot clear a journal without a USB serial number', async () => {
  for (const serial of [undefined, null, '', '  ']) {
    const recovery = journal();
    const first = fakeDevice({files: stock, refuse: {code: 0x100c, response: 0x200f}});
    first.device.serialNumber = serial;
    const sender = new Device(first.device, recovery);
    await sender.open();
    await assert.rejects(sender.send('os.ldr', next, allow), /recovery/i);
    await sender.close();
    const pending = await Device.pending(recovery);
    const other = fakeDevice({files: stock});
    other.device.serialNumber = serial;
    const check = new Device(other.device, recovery);
    await check.open();
    await assert.rejects(check.verifyRecovery(pending.manifest.id), /serial/i);
    assert.deepEqual(await Device.pending(recovery), pending);
    await assert.rejects(check.send('os.ldr', next, allow), /recovery/i);
    assert.deepEqual(writes(other.state), []);
    await check.close();
  }
});

test('a timed-out replacement retains the original, cancels SendObject and blocks a second session', async t => {
  const recovery = journal(), {device, state} = fakeDevice({files: stock, hang: 0x100d});
  const mtp = new Device(device, recovery); await mtp.open();
  const later = setTimeout;
  t.mock.method(globalThis, 'setTimeout', (callback, ms) => later(callback, ms === 20000 ? 1 : ms));
  await assert.rejects(mtp.send('os.ldr', next, allow), /recovery/i);
  await mtp.close();
  assert.deepEqual(state.control.data, [1, 64, state.ops.indexOf('100d'), 0, 0, 0]);
  assert.equal(state.statusPolls, 2);
  assert.deepEqual((await Device.pending(recovery)).backups[0], Uint8Array.of(1));
  const fresh = fakeDevice(), retry = new Device(fresh.device, recovery);
  await retry.open();
  await assert.rejects(retry.send('os.ldr', next, allow), /recovery/i);
  assert.deepEqual(writes(fresh.state), []);
  await retry.close();
});

test('an active transaction cannot be cleared as an interrupted copy by another tab', async () => {
  const first = fakeDevice({files: stock}), second = fakeDevice({files: stock}), recovery = journal();
  const transfer = new Device(first.device, recovery), check = new Device(second.device, recovery);
  await transfer.open(); await check.open();
  const started = Promise.withResolvers(), proceed = Promise.withResolvers(), reserve = recovery.reserve;
  recovery.reserve = async record => {
    await reserve(record); started.resolve(record.manifest.id);
    await proceed.promise;
  };
  const copying = transfer.send('os.ldr', next, allow), id = await started.promise;
  try {
    await assert.rejects(check.verifyRecovery(id), /in progress/);
    assert.deepEqual(writes(first.state), []);
  } finally { proceed.resolve(); }
  assert.equal(await copying, true);
  assert.deepEqual(first.state.read('os.ldr'), next);
  assert.deepEqual(writes(second.state), []);
  await transfer.close(); await check.close();
});

test('refuses to replace a file too large to back up, before consent or any change', async () => {
  const {device, state} = fakeDevice({files: {'os.ldr': new Uint8Array(16 * 1024 ** 2 + 1)}});
  const mtp = new Device(device, journal());
  let asked = false;
  await mtp.open();
  await assert.rejects(mtp.send('os.ldr', next, {replace: async () => { asked = true; return true; }}), /larger than 16 MiB/);
  assert.equal(asked, false);
  assert.deepEqual(writes(state), []);
  await mtp.close();
});

test('rolls back an object the device stored corrupt, restoring the original bytes', async () => {
  const marker = Uint8Array.of(0x33, 0x33), {device, state} = fakeDevice({files: {'os.ldr': Uint8Array.of(1)}});
  const transfer = device.transferOut;
  device.transferOut = async (endpoint, bytes) => {
    const copy = Uint8Array.from(bytes);
    if (copy.length > 12 && new DataView(copy.buffer).getUint16(4, true) === 2 &&
        new DataView(copy.buffer).getUint16(6, true) === 0x100d && copy[12] === 0x33)
      copy.fill(0x44, 12);
    return transfer(endpoint, copy);
  };
  const recovery = journal(), mtp = new Device(device, recovery);
  await mtp.open();
  await assert.rejects(mtp.send('os.ldr', marker, allow), /Readback mismatch/);
  assert.deepEqual(state.read('os.ldr'), Uint8Array.of(1));
  assert.equal(await recovery.read(), undefined);
  await mtp.close();
});

test('rejects a reserved all-objects handle before asking the device to delete anything', async () => {
  const {device, state} = fakeDevice({files: stock}), receive = device.transferIn;
  device.transferIn = async endpoint => {
    const result = await receive(endpoint);
    if (result.data.getUint16(6, true) === 0x1007) result.data.setUint32(16, 0xffffffff, true);
    return result;
  };
  const mtp = new Device(device, journal());
  await mtp.open(); await assert.rejects(mtp.send('os.ldr', next, allow), /Invalid file handle/);
  assert.deepEqual(writes(state), []); await mtp.close();
});
