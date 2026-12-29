// MTP over WebUSB for an OP–XY in "mtp file transfer (mac)" mode. Sends files
// in one verified transaction. Never delete folders. Keep the originals and
// the list of possible changes outside the USB session until the new files
// or the restored originals have been verified.

const VENDOR = 0x2367, PRODUCT = 0x0021, VENDOR_CLASS = 0xff, ROOT = 0xffffffff;
const COMMAND = 1, DATA = 2, RESPONSE = 3;
const OK = 0x2001, SESSION_ALREADY_OPEN = 0x201e;
const OPEN_SESSION = 0x1002, CLOSE_SESSION = 0x1003, STORAGE_IDS = 0x1004, OBJECT_HANDLES = 0x1007,
  OBJECT_INFO = 0x1008, GET_OBJECT = 0x1009, DELETE_OBJECT = 0x100b, SEND_OBJECT_INFO = 0x100c, SEND_OBJECT = 0x100d;
const UNDEFINED_FORMAT = 0x3000, FOLDER_FORMAT = 0x3001;
// A multiple of every bulk packet size, so only the final transfer can be short.
const CHUNK = 1 << 20;
// WebUSB transfers never time out on their own; a silent device fails instead.
const TIMEOUT = 20000;
const refusals = {
  0x200c: 'Your OP–XY is full. Free some space, then try again.',
  0x200d: 'Your OP–XY’s storage is read-only.',
  0x200f: 'Your OP–XY refused access to that file.',
};

// The browser can't name the app holding the device; these are the ones that do.
export const BUSY = 'Another app is using your OP–XY. Quit Field Kit, OpenMTP or Android File Transfer, then try again.';
const STOPPED = 'Your OP–XY stopped responding. Reconnect it, then try again.';
const DISCONNECTED = 'Your OP–XY disconnected. Reconnect it, then try again.';
const timed = (promise, ms = TIMEOUT) => {
  let timer;
  return Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(STOPPED)), ms); })])
    .finally(() => clearTimeout(timer));
};
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
export const supported = () => globalThis.isSecureContext && !!globalThis.navigator?.usb;

function concat(...parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0; for (const p of parts) { out.set(p, at); at += p.length; }
  return out;
}
const words = values => {
  const out = new Uint8Array(values.length * 4), view = new DataView(out.buffer);
  values.forEach((value, i) => view.setUint32(i * 4, value, true)); return out;
};
const view = bytes => new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
export function container(type, code, transaction, payload = new Uint8Array(0)) {
  const header = new Uint8Array(12), v = view(header);
  v.setUint32(0, 12 + payload.length, true); v.setUint16(4, type, true);
  v.setUint16(6, code, true); v.setUint32(8, transaction, true);
  return concat(header, payload);
}
// PTP strings: a UTF-16 code-unit count including the terminator, then UTF-16LE.
export function ptpString(value) {
  const units = value ? value + '\0' : '';
  if (units.length > 255) throw new Error('That file name is too long for your OP–XY.');
  const out = new Uint8Array(1 + units.length * 2), v = view(out);
  out[0] = units.length;
  for (let i = 0; i < units.length; i++) v.setUint16(1 + i * 2, units.charCodeAt(i), true);
  return out;
}
export function readString(bytes, at) {
  const v = view(bytes); let text = '';
  for (let i = 0; i < bytes[at]; i++) text += String.fromCharCode(v.getUint16(at + 1 + i * 2, true));
  return text.replace(/\0$/, '');
}
// ObjectInfo dataset; the filename follows the fixed fields. A folder is a
// generic association (type 1) with no data.
export function objectInfo(storage, name, size, parent = ROOT, folder = false) {
  const fixed = new Uint8Array(52), v = view(fixed);
  v.setUint32(0, storage, true); v.setUint16(4, folder ? FOLDER_FORMAT : UNDEFINED_FORMAT, true);
  v.setUint32(8, size, true); v.setUint32(38, parent, true);
  if (folder) v.setUint16(42, 1, true);
  return concat(fixed, ptpString(name), ptpString(''), ptpString(''), ptpString(''));
}
const readParams = bytes => Array.from({length: Math.floor(bytes.length / 4)}, (_, i) => view(bytes).getUint32(i * 4, true));
function readWords(bytes) {
  if (!bytes || bytes.length < 4) throw new Error('Unexpected reply from your OP–XY.');
  const v = view(bytes), count = v.getUint32(0, true);
  if (bytes.length < 4 + count * 4) throw new Error('Unexpected reply from your OP–XY.');
  return Array.from({length: count}, (_, i) => v.getUint32(4 + i * 4, true));
}
// A relative path of plain names, such as content/display/macroosc.svg.
function segments(path) {
  const names = String(path).split('/');
  for (const name of names) {
    if (!name || /[\\\x00-\x1f<>:"|?*]|[. ]$/.test(name)) throw new Error(`${path} isn’t a file path your OP–XY accepts.`);
    ptpString(name);
  }
  return names;
}

// One pending transaction per origin. add() reserves it across tabs. Wait for
// strict commit, not request success, and read it back in a new transaction.
const NO_BACKUP = 'Cannot save a persistent USB recovery backup in this browser. No files were sent.';
async function recoveryRecord(action, value) {
  if (!globalThis.indexedDB) throw new Error(NO_BACKUP);
  const db = await new Promise((resolve, reject) => {
    const request = indexedDB.open('open-xy-usb-recovery', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('transfers');
    request.onerror = () => reject(new Error(NO_BACKUP, {cause: request.error}));
    request.onsuccess = () => resolve(request.result);
  });
  try {
    return await new Promise((resolve, reject) => {
      const read = action === 'read';
      const tx = db.transaction('transfers', read ? 'readonly' : 'readwrite', {durability: 'strict'});
      const store = tx.objectStore('transfers');
      tx.onabort = () => reject(new Error('Cannot update the USB recovery backup.', {cause: tx.error}));
      if (action === 'reserve' && tx.durability !== 'strict') throw new Error(NO_BACKUP);
      const request = action === 'reserve' ? store.add(value, 'pending') : store.get('pending');
      if (action === 'finish') request.onsuccess = () => {
        if (request.result?.manifest.id !== value) tx.abort();
        else store.delete('pending');
      };
      tx.oncomplete = () => resolve(read ? request.result : undefined);
    });
  } finally { db.close(); }
}
const browserRecovery = {
  // A second tab must not mistake a live copy for an interrupted one and
  // release its recovery record while the first tab is still writing.
  exclusive(work) {
    if (!navigator.locks) throw new Error(NO_BACKUP);
    return navigator.locks.request('open-xy-usb-recovery', {ifAvailable: true}, lock => {
      if (!lock) throw new Error('Another tab is copying or checking your OP–XY.');
      return work();
    });
  },
  read: () => recoveryRecord('read'),
  async reserve(record) {
    // Strict commit protects against a crash, not later storage eviction.
    let persistent;
    try { persistent = await navigator.storage?.persist?.(); }
    catch (cause) { throw new Error(NO_BACKUP, {cause}); }
    if (persistent !== true) throw new Error(NO_BACKUP);
    await recoveryRecord('reserve', record);
  },
  finish: id => recoveryRecord('finish', id),
};
const digest = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)),
  b => b.toString(16).padStart(2, '0')).join('');
// A replaced file's original is held in memory and in browser storage until
// the copy is verified. Refuse a file too large for that before any change.
const BACKUP_LIMIT = 16 * 1024 ** 2;
const validHandle = handle => Number.isInteger(handle) && handle > 0 && handle < ROOT;
const order = path => path === 'os.ldr' ? 2 : path.startsWith('content/') ? 0 : 1;

function selection(files) {
  const seen = new Map(), tasks = [];
  for (const [path, bytes] of Object.entries(files)) {
    if (!(bytes instanceof Uint8Array) || bytes.length > 0xffffffff - 12 || (path === 'os.ldr' && !bytes.length))
      throw new Error(`Invalid file data for ${path}.`);
    const names = segments(path);
    let prefix = '';
    for (const [i, name] of names.entries()) {
      prefix = prefix ? prefix + '/' + name : name;
      const key = prefix.toLowerCase(), folder = i < names.length - 1;
      const previous = seen.get(key);
      if (key === 'os.ldr' && folder) throw new Error('Cannot use the file named os.ldr where a folder is needed.');
      if ((previous && (previous.prefix !== prefix || previous.folder !== folder)) ||
          (key === 'os.ldr' && prefix !== key) || (i === 0 && key.endsWith('.tfw')))
        throw new Error(`Conflicting device path: ${prefix}.`);
      seen.set(key, {prefix, folder});
    }
    tasks.push({path, bytes});
  }
  if (!tasks.length) throw new Error('No files to send.');
  return tasks.sort((a, b) => order(a.path) - order(b.path) || a.path.localeCompare(b.path));
}

function interrupted(record, reason = 'A previous transfer is unfinished.') {
  const error = new Error(`${reason} USB recovery required. Do not flash or retry.`);
  error.recovery = record;
  return error;
}

export class Device {
  #device; #number; #in; #out; #packet; #transaction = 0; #current; #storage; #broken = false; #listings;
  #recovery; #installing = false;
  static async request(usb = navigator.usb, recovery) {
    return new Device(await usb.requestDevice({filters: [{vendorId: VENDOR, productId: PRODUCT, classCode: VENDOR_CLASS}]}), recovery);
  }
  constructor(device, recovery = browserRecovery) { this.#device = device; this.#recovery = recovery; }
  static async pending(recovery = browserRecovery) {
    return recovery.exclusive(() => Device.#readBackup(recovery));
  }
  static async #readBackup(recovery) {
    const record = await recovery.read();
    if (!record) return;
    const {manifest, backups} = record;
    if (manifest?.format !== 'open-xy-usb/1' || typeof manifest.id !== 'string' || !manifest.id ||
        !Array.isArray(manifest.files) || !manifest.files.length || !Array.isArray(backups) || manifest.files.length !== backups.length)
      throw new Error('Invalid USB recovery manifest. Do not flash.');
    for (const [i, {before}] of manifest.files.entries()) {
      const bytes = backups[i];
      if (before === null ? bytes !== null : !(bytes instanceof Uint8Array) || await digest(bytes) !== before)
        throw new Error('USB recovery backup verification failed. Do not flash.');
    }
    return record;
  }
  #identity() {
    const {vendorId, productId, serialNumber} = this.#device;
    return {vendorId, productId, serialNumber, storage: this.#storage};
  }
  async open() {
    if (this.#installing || this.#current !== undefined) throw new Error('The previous USB transaction has not settled.');
    const device = this.#device;
    try { await timed(device.open(), 5000); }
    catch (error) { throw new Error(error.name === 'NotFoundError' ? DISCONNECTED : error.message === STOPPED ? STOPPED : BUSY); }
    if (!device.configuration) await timed(device.selectConfiguration(1), 5000);
    const found = device.configuration.interfaces.find(i => {
      const a = i.alternate;
      return a.interfaceClass === VENDOR_CLASS && ['in', 'out'].every(d => a.endpoints.some(e => e.type === 'bulk' && e.direction === d));
    });
    if (!found) {
      await device.close().catch(() => {});
      throw new Error('Your OP–XY isn’t in Mac file transfer mode. On the factory menu, press track 2.');
    }
    try { await timed(device.claimInterface(found.interfaceNumber), 5000); }
    catch { await device.close().catch(() => {}); throw new Error(BUSY); }
    this.#number = found.interfaceNumber;
    const endpoint = d => found.alternate.endpoints.find(e => e.type === 'bulk' && e.direction === d);
    this.#in = endpoint('in').endpointNumber; this.#out = endpoint('out').endpointNumber;
    this.#packet = endpoint('out').packetSize;
    // Halts are cleared only when an endpoint actually stalls: clearing a healthy
    // endpoint resets the host's data toggle, and a device that keeps its own
    // then drops the next packet, so a second session would never get going.
    this.#transaction = 0; this.#broken = false; this.#current = undefined;
    const opened = await this.#run(OPEN_SESSION, [1]);
    if (opened.code !== SESSION_ALREADY_OPEN) this.#expect(opened, 'open file transfer');
    const [storage] = readWords(this.#expect(await this.#run(STORAGE_IDS), 'find its storage').payload);
    if (storage === undefined) throw new Error('Your OP–XY has no storage available.');
    this.#storage = storage;
    this.#listings = new Map();
  }
  // FAT ignores case. Never authorize one path and replace a different spelling.
  async #children(parent) {
    if (this.#listings.has(parent)) return this.#listings.get(parent);
    const {payload} = this.#expect(await this.#run(OBJECT_HANDLES, [this.#storage, 0, parent]), 'list its files');
    const files = new Map();
    for (const handle of readWords(payload)) {
      if (!validHandle(handle)) throw new Error('Invalid file handle from your OP–XY.');
      const info = this.#expect(await this.#run(OBJECT_INFO, [handle]), 'list its files').payload;
      if (!info || info.length < 53 || 53 + info[52] * 2 > info.length) throw new Error('Unexpected file information from your OP–XY.');
      const name = readString(info, 52), key = name.toLowerCase();
      if (files.has(key)) throw new Error(`Your OP–XY has more than one file named ${name}.`);
      files.set(key, {name, handle, size: view(info).getUint32(8, true), folder: view(info).getUint16(4, true) === FOLDER_FORMAT});
    }
    this.#listings.set(parent, files);
    return files;
  }
  // With no creation callback, even a missing ancestor is a read-only lookup.
  async #lookup(path, create, checkpoint) {
    const names = segments(path), name = names.pop();
    let parent = ROOT, prefix = '';
    for (const part of names) {
      prefix = prefix ? prefix + '/' + part : part;
      const siblings = await this.#children(parent), key = part.toLowerCase();
      let folder = siblings.get(key);
      if (!folder) {
        if (!create) return {name};
        checkpoint?.();
        await this.#accept(parent, part, 0, true);
        this.#listings.delete(parent);
        folder = (await this.#children(parent)).get(key);
        if (!folder?.folder) throw new Error(`Cannot verify the folder ${prefix}.`);
        create('folder', prefix);
      }
      if (!folder.folder) throw new Error(`Your OP–XY has a file named ${prefix} where a folder is needed.`);
      if (folder.name !== part) throw new Error(`Conflicting device path: ${prefix}.`);
      parent = folder.handle;
    }
    const file = (await this.#children(parent)).get(name.toLowerCase());
    if (file?.folder) throw new Error(`Your OP–XY already has a folder named ${path}.`);
    if (file && file.name !== name) throw new Error(`Conflicting device path: ${path}.`);
    return {parent, name, file};
  }
  async read(path, options) {
    const {file} = await this.#lookup(path);
    if (!file) throw new Error(`Your OP–XY does not have ${path}. Copy the OS manually instead.`);
    return this.#readFile(path, file, options);
  }
  async #readFile(path, file, {maxBytes = 16 * 1024 ** 2, onProgress = () => {}} = {}) {
    if (!Number.isSafeInteger(maxBytes) || maxBytes < 1 || file.size > maxBytes) throw new Error('That file is too large to read.');
    const {payload} = this.#expect(await this.#run(GET_OBJECT, [file.handle], null, () => {},
      {maxBytes, onProgress}), 'read ' + path);
    if (!payload || payload.length !== file.size) throw new Error(`Incomplete transfer: ${path}.`);
    onProgress(1);
    return payload;
  }
  async #accept(parent, name, size, folder) {
    const {params} = this.#expect(await this.#run(SEND_OBJECT_INFO, [this.#storage, parent],
      objectInfo(this.#storage, name, size, parent, folder)), 'accept ' + name);
    // The response carries StorageID, ParentObjectHandle and the new handle;
    // only the handle is load-bearing, and ROOT would delete every object.
    if (!validHandle(params[2])) throw new Error(`Unexpected file handle for ${name}.`);
    return params[2];
  }
  async #remove({parent, file}) {
    // ROOT in a DeleteObject request means *all* objects.
    if (file.folder || !validHandle(file.handle)) throw new Error('Unsafe deletion refused.');
    this.#expect(await this.#run(DELETE_OBJECT, [file.handle, 0]), 'remove ' + file.name);
    this.#listings.delete(parent);
    if ((await this.#children(parent)).has(file.name.toLowerCase())) throw new Error(`Could not remove ${file.name}.`);
  }
  async #write(task, {parent, name}, bytes, expected, onProgress, checkpoint) {
    // A delete or the device's acceptance can take time. Do not start a
    // stale SendObject. Restoration never inherits the cancelled checks.
    checkpoint?.();
    task.created = await this.#accept(parent, name, bytes.length, false);
    checkpoint?.();
    this.#expect(await this.#run(SEND_OBJECT, [], bytes, onProgress), 'save ' + task.path);
    this.#listings.delete(parent);
    const {file} = await this.#lookup(task.path);
    if (file?.handle !== task.created || file.size !== bytes.length ||
        await digest(await this.#readFile(task.path, file, {maxBytes: Math.max(1, bytes.length)})) !== expected)
      throw new Error('Readback mismatch: ' + task.path + '. Do not flash this copy.');
  }
  async #restore(task) {
    this.#listings.clear();
    const location = await this.#lookup(task.path), {file} = location;
    if (location.parent === undefined && task.original) throw new Error(`Missing parent folder for ${task.path}.`);
    if (file) {
      const hash = await digest(await this.#readFile(task.path, file));
      if (hash === task.before) return;
      // Handles may be reused. Remove only the object this attempt created, or
      // bytes that are exactly what it wrote; never an unrelated file.
      if (file.handle !== task.created && hash !== task.sha256) throw new Error(`Unrecognized file at ${task.path}.`);
      await this.#remove(location);
    }
    if (task.original) await this.#write(task, location, task.original, task.before);
  }
  // A single-file transfer has the same backup and verification contract.
  send(path, bytes, {replace, ...options} = {}) {
    return this.install({[path]: bytes}, {...options, replace: () => replace?.(path)});
  }
  async install(files, options = {}) {
    if (this.#installing) throw new Error('A USB copy is already running.');
    this.#installing = true;
    try { return await this.#recovery.exclusive(() => this.#install(selection(files), options)); }
    finally { this.#installing = false; }
  }
  async #install(tasks, {replace, onStep = () => {}, onProgress, signal, checkBuild}) {
    const checkpoint = () => {
      signal?.throwIfAborted();
      checkBuild?.();
    };
    const previous = await Device.#readBackup(this.#recovery);
    if (previous) throw interrupted(previous);
    this.#listings.clear();
    for (const name of (await this.#children(ROOT)).keys())
      if (name.endsWith('.tfw')) throw new Error('A firmware update is waiting. Finish or remove it before copying.');

    // Resolve every destination, including dependencies and the OS, before
    // requesting consent or creating even one folder.
    const replacements = [], files = [], backups = [];
    for (const task of tasks) {
      checkpoint();
      const {path, bytes} = task, {file} = await this.#lookup(path);
      task.handle = file?.handle;
      task.sha256 = await digest(bytes);
      if (file && file.size > BACKUP_LIMIT)
        throw new Error(`Cannot back up ${path}: it is larger than 16 MiB. Nothing was changed.`);
      const original = file ? await this.#readFile(path, file) : null;
      task.before = file ? await digest(original) : null;
      if (task.before === task.sha256) continue;
      task.original = original;
      if (file) replacements.push(path);
      files.push({path, size: bytes.length, sha256: task.sha256, before: task.before});
      backups.push(task.original);
    }
    checkpoint();
    if (replacements.length) {
      if (await replace?.(replacements) !== true) return false;
      checkpoint();
    }
    const manifest = {format: 'open-xy-usb/1', id: crypto.randomUUID(), time: new Date().toISOString(),
      device: this.#identity(), files};
    const record = {manifest, backups}, changed = [];
    if (files.length) {
      await this.#recovery.reserve(record);
      // Do not clear an unverified journal, even if no writes have started.
      const saved = await Device.#readBackup(this.#recovery);
      if (JSON.stringify(saved?.manifest) !== JSON.stringify(manifest)) throw new Error('USB backup verification failed.');
    }
    try {
      this.#listings.clear();
      for (const task of tasks) {
        checkpoint();
        const {path, bytes, before, sha256} = task;
        onStep('start', path);
        if (before && before !== sha256) onStep('replace', path);
        const location = await this.#lookup(path, onStep, checkpoint), {file} = location;
        if (file?.handle !== task.handle || (file && await digest(await this.#readFile(path, file)) !== before))
          throw new Error(`${path} changed on the device after preflight.`);
        if (before !== sha256) {
          checkpoint();
          changed.push(task);
          if (file) await this.#remove(location);
          await this.#write(task, location, bytes, sha256, onProgress, checkpoint);
          checkpoint();
        } else onStep('unchanged', path);
        onStep('verified', path);
      }
      checkpoint();
    } catch (error) {
      const failed = [];
      for (const task of changed.reverse()) {
        if (this.#broken || !this.#device.opened) { failed.push(task.path); continue; }
        try { await this.#restore(task); }
        catch (restoreError) { failed.push(`${task.path} (${restoreError.message})`); }
      }
      if (failed.length) throw interrupted(record, `${error.message} Could not restore: ${failed.join(', ')}.`);
      await this.#finish(record);
      if (changed.length) throw new Error(`${error.message} Original files restored. New empty folders may remain.`, {cause: error});
      throw error;
    }
    await this.#finish(record);
    return true;
  }
  async #finish(record) {
    if (record.manifest.files.length) {
      try { await this.#recovery.finish(record.manifest.id); }
      catch (error) { throw interrupted(record, error.message); }
    }
  }
  // After a lost connection, only the user restores files. Verify the entire
  // pre-transfer state on the same device before unblocking a new install.
  async verifyRecovery(id) {
    return this.#recovery.exclusive(() => this.#verifyRecovery(id));
  }
  async #verifyRecovery(id) {
    const record = await Device.#readBackup(this.#recovery);
    const saved = record?.manifest.device, current = this.#identity();
    // Storage IDs and stock bytes can be identical on different units.
    if (typeof saved?.serialNumber !== 'string' || !saved.serialNumber.trim() ||
        typeof current.serialNumber !== 'string' || !current.serialNumber.trim())
      throw new Error('Cannot identify the original OP–XY without its USB serial number. Keep the backups. Do not flash.');
    if (record.manifest.id !== id || saved.serialNumber !== current.serialNumber || saved.storage !== current.storage ||
        saved.vendorId !== current.vendorId || saved.productId !== current.productId)
      throw new Error('Connect the original OP–XY for this recovery.');
    this.#listings.clear();
    for (const {path, before} of record.manifest.files) {
      const {file} = await this.#lookup(path);
      const hash = file ? await digest(await this.#readFile(path, file)) : null;
      if (hash !== before) throw new Error(`Not yet restored: ${path}. Do not flash.`);
    }
    await this.#recovery.finish(id);
  }
  // Safe to call at any time. A pending transfer is cancelled with the MTP class
  // Cancel Request so the device isn't left waiting for the rest of a file;
  // after any failure the session is abandoned rather than closed normally.
  async close() {
    const device = this.#device;
    if (!device.opened) return;
    try {
      if (this.#current === undefined && !this.#broken && this.#storage !== undefined)
        await timed(this.#run(CLOSE_SESSION), 2000).catch(() => { this.#broken = true; });
      if (this.#current !== undefined) {
        this.#broken = true;
        if (!await this.#cancel(this.#current)) return false;
        this.#current = undefined;
      }
      return true;
    } finally {
      this.#storage = undefined;
      if (this.#number !== undefined) await device.releaseInterface(this.#number).catch(() => {});
      await device.close().catch(() => {});
    }
  }
  // Cancel Request (0x64) for a pending transaction, then Get Device Status
  // (0x67) until the device reports OK, as the still-image class requires
  // before the next command. Endpoints the device stalled for the cancel are
  // cleared by the next session's first transfer.
  async #cancel(id) {
    const setup = request => ({requestType: 'class', recipient: 'interface', request, value: 0, index: this.#number});
    const request = new Uint8Array(6);
    view(request).setUint16(0, 0x4001, true); view(request).setUint32(2, id, true);
    const cancel = await timed(this.#device.controlTransferOut(setup(0x64), request), 2000).catch(() => null);
    for (let attempt = 0; attempt < 20; attempt++) {
      const status = await timed(this.#device.controlTransferIn(setup(0x67), 64), 2000).catch(() => null);
      if (status?.status !== 'ok' || !status.data || status.data.byteLength < 4) return false;
      if (status.data.getUint16(2, true) === OK) return cancel?.status === 'ok';
      await pause(100);
    }
    return false;
  }
  #expect(result, action) {
    if (result.code !== OK) {
      throw new Error(refusals[result.code] ?? `Your OP–XY couldn’t ${action} (MTP error 0x${result.code.toString(16)}).`);
    }
    return result;
  }
  async #run(code, params = [], data = null, onProgress = () => {}, receiveOptions = {}) {
    if (this.#broken || !this.#device.opened) throw new Error(DISCONNECTED);
    if (this.#current !== undefined) throw new Error('Another USB operation is still pending.');
    const id = this.#current = this.#transaction++;
    try {
      await this.#send(container(COMMAND, code, id, words(params)));
      if (data) await this.#send(container(DATA, code, id, data), onProgress);
      let reply = await this.#receive(receiveOptions), payload = null;
      if (reply.type === DATA) {
        if (reply.id !== id || reply.code !== code) throw new Error('Unexpected data from your OP–XY.');
        payload = reply.payload; reply = await this.#receive();
      }
      if (reply.type !== RESPONSE || reply.id !== id) throw new Error('Unexpected reply from your OP–XY.');
      this.#current = undefined;
      return {code: reply.code, payload, params: readParams(reply.payload)};
    } catch (error) {
      this.#broken = true;
      throw error.name === 'NotFoundError' ? new Error(DISCONNECTED) : error;
    }
  }
  // One bulk transfer. A stalled endpoint is cleared and the transfer retried
  // once; that's the only place halts are cleared (see open()).
  async #transfer(direction, start) {
    for (let attempt = 0; ; attempt++) {
      if (this.#broken) throw new Error('The USB transfer was cancelled.');
      const result = await timed(start());
      if (result.status === 'ok') return result;
      if (result.status !== 'stall' || attempt) throw new Error(STOPPED);
      await timed(this.#device.clearHalt(direction, direction === 'out' ? this.#out : this.#in), 2000);
    }
  }
  async #send(bytes, onProgress = () => {}) {
    for (let at = 0; at < bytes.length; at += CHUNK) {
      const chunk = bytes.subarray(at, at + CHUNK);
      const result = await this.#transfer('out', () => this.#device.transferOut(this.#out, chunk));
      if (result.bytesWritten !== chunk.length) throw new Error('Incomplete USB write.');
      onProgress(Math.min(1, (at + CHUNK) / bytes.length));
    }
    // A transfer ending exactly on a packet boundary needs a zero-length packet.
    if (bytes.length % this.#packet === 0) await this.#transfer('out', () => this.#device.transferOut(this.#out, new Uint8Array(0)));
  }
  async #read() {
    const result = await this.#transfer('in', () => this.#device.transferIn(this.#in, CHUNK));
    return new Uint8Array(result.data.buffer, result.data.byteOffset, result.data.byteLength);
  }
  async #receive({maxBytes = 16 * 1024 ** 2, onProgress = () => {}} = {}) {
    let first;
    do first = await this.#read(); while (!first.length);  // skip a trailing zero-length packet
    if (first.length < 12) throw new Error('Unexpected reply from your OP–XY.');
    const v = view(first), length = v.getUint32(0, true), parts = [first];
    if (length < 12 || length > maxBytes + 12 || first.length > length) throw new Error('Unexpected transfer size from your OP–XY.');
    const progress = have => { if (v.getUint16(4, true) === DATA) onProgress(length === 12 ? 1 : (have - 12) / (length - 12)); };
    progress(first.length);
    for (let have = first.length; have < length;) {
      const more = await this.#read();
      if (!more.length) throw new Error('Unexpected reply from your OP–XY.');
      parts.push(more); have += more.length;
      if (have > length) throw new Error('Unexpected transfer size from your OP–XY.');
      progress(have);
    }
    const whole = parts.length === 1 ? first : concat(...parts);
    return {type: v.getUint16(4, true), code: v.getUint16(6, true), id: v.getUint32(8, true), payload: whole.subarray(12)};
  }
}
