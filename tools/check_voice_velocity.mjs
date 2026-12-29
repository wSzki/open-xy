// probevelocity renders its raw strike, before the mixer's separate gain.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {PreviewEngine} from '../sdk/browser/engine.mjs';

const module = new WebAssembly.Module(readFileSync(process.argv[2]));
const velocity = process.argv[3] !== 'plain';
const slot = Number(process.argv[4] || 0);
const api = new WebAssembly.Instance(module).exports;
assert.equal(api.opxy_preview_abi(), 1);
assert.equal(api.opxy_auto_portamento_slot?.() ?? 0, slot);
const level = raw => (velocity ? raw : 100) << 16;
const controls = Array(api.opxy_parameter_count()).fill(0);
if (slot) controls[slot - 1] = 0x10000000;
const engine = new PreviewEngine(module, 44100, controls);
const voice = engine.voices[0];
function check(raw) {
  engine.render(new Float32Array(engine.blockFrames));
  assert.ok(voice.output.every(sample => sample === level(raw)), `strike ${raw}: got ${voice.output[0]}`);
}
assert.ok(engine.noteOn(60, 0.25));
check(32);
assert.ok(engine.noteOn(72, 1));
check(32);
if (slot) {
  assert.equal(engine.voices.filter(v => v.active).length, 1, 'held AUTO retunes the same gate');
  assert.ok(voice.pitch[63] > voice.pitch[0], 'the held pitch slides');
} else {
  assert.equal(engine.voices[1].output[0], level(127), 'independent polyphonic strike');
}
engine.noteOff(72);
check(32);
if (slot) assert.ok(voice.pitch[63] < voice.pitch[0], 'return to the first held pitch');
engine.noteOff(60);
assert.ok(engine.noteOn(60, 1));
check(127);
engine.panic();
assert.ok(engine.noteOn(60, 0.001));
check(1);
engine.panic();
assert.ok(engine.noteOn(60));
check(127);
engine.panic();

// A legacy ABI-1 workbench never calls opxy_note. A prime is consumed by
// exactly one start and does not outlive its voice.
const state = api.opxy_voice_state(0);
const scratch = Number(api.__heap_base.value);
function start(raw) {
  api.opxy_start(state);
  api.opxy_render(state, scratch, scratch + 256, scratch + 512);
  assert.equal(new Int32Array(api.memory.buffer, scratch, 1)[0], level(raw));
}
api.opxy_initialize(state);
start(127);
api.opxy_note(state, 40);
start(40);
start(127);
api.opxy_note(state, 12);
api.opxy_destroy(state);
api.opxy_initialize(state);
start(127);
api.opxy_destroy(state);
