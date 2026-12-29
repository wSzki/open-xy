import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';

// Resolve the same raw imports as Vite; exercise Audition with a delayed
// AudioWorklet port without depending on a browser or its audio device.
const source = new URL('../builder/audition.mjs', import.meta.url);
const bundled = readFileSync(source, 'utf8').replace(/^import (\w+) from '([^']+)\?raw';$/gm,
  (_, binding, path) => `const ${binding} = ${JSON.stringify(readFileSync(new URL(path, source), 'utf8'))};`);
const {Audition} = await import('data:text/javascript;base64,' + Buffer.from(bundled).toString('base64'));
const module = new WebAssembly.Module(Uint8Array.of(0, 97, 115, 109, 1, 0, 0, 0));

function audio(t, legato = true) {
  const messages = [];
  const ready = Promise.withResolvers();
  class Context {
    state = 'suspended';
    sampleRate = 44100;
    destination = {};
    audioWorklet = {addModule: () => ready.promise};
    async resume() { this.state = 'running'; }
    async close() { this.state = 'closed'; }
    createGain() { return {gain:{value:0}, connect() {}}; }
  }
  class Worklet {
    constructor() {
      this.port = {postMessage: message => messages.push(message), close() {}};
      queueMicrotask(() => this.port.onmessage({data:{ready:true}}));
    }
    connect(gain) { return gain; }
    disconnect() {}
  }
  for (const [name, value] of Object.entries({AudioContext:Context, AudioWorkletNode:Worklet, location:{protocol:'file:'}})) {
    const prior = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, {value, configurable:true});
    t.after(() => prior ? Object.defineProperty(globalThis, name, prior) : delete globalThis[name]);
  }
  const voice = new Audition(module, Array(8).fill(0), () => {}, {legato});
  return {voice, start:ready.resolve, events:() => messages.map(({type, note}) => note === undefined ? [type] : [type, note])};
}

test('AUTO delivers real key transitions in order before and after the worklet starts', async t => {
  const {voice, start, events} = audio(t);
  const first = voice.play(60), second = voice.play(67);
  voice.release(60);
  start();
  await Promise.all([first, second]);
  assert.deepEqual(events(), [['on',60], ['on',67], ['off',60]]);

  await voice.play(72);
  voice.release(72);
  voice.release(67);
  assert.deepEqual(events(), [['on',60], ['on',67], ['off',60], ['on',72], ['off',72], ['off',67]]);
  voice.destroy();
});

test('stop and restart discard earlier pending gestures and keep panic a deliberate action', async t => {
  const {voice, start, events} = audio(t);
  const stale = voice.play(60);
  voice.release(60);
  voice.stop();
  voice.release(60); // A later pointerup from a stopped gesture cannot be queued.
  const fresh = voice.play(67);
  start();
  await Promise.all([stale, fresh]);
  assert.deepEqual(events(), [['on',67]]);
  voice.stop();
  voice.release(67);
  await voice.play(72);
  assert.deepEqual(events(), [['on',67], ['panic'], ['on',72]]);
  voice.destroy();
});

test('destroy during startup never dispatches a queued note', async t => {
  const {voice, start, events} = audio(t);
  const first = voice.play(60);
  voice.destroy();
  start();
  await first;
  assert.deepEqual(events(), []);
});

test('legacy audition keeps its reset, parameters, and release-on-start semantics', async t => {
  const {voice, start, events} = audio(t, false);
  const first = voice.play(60);
  voice.release(60);
  start();
  await first;
  assert.deepEqual(events(), [['panic'], ['parameters'], ['on',60], ['off',60]]);

  voice.setModel(4);
  await voice.play(67);
  const after = events().slice(4);
  assert.deepEqual(after, [['model'], ['panic'], ['parameters'], ['model'], ['on',67]]);
  voice.destroy();
});
