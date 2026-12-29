"""Synth strikes via stock's +0x10 start, the generated adapters and ABI-1 preview."""
import copy
import dataclasses
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from tooling import native
from tooling.adapters import generate_voice
from tooling.firmware import absolute_target, active_services
from tooling.formats import ldr, mapped_offset, sha
from tooling.pipeline import ROOT, config
from tooling.preview import compile_preview
from tooling.stock_tables import decode
from machine_fixtures import fixture
from test_sample_services import HOST_CXX

PLATFORM = ROOT / 'sdk/platform/opxy-1.2.1'
WASM_CXX = os.environ.get('OPXY_TEST_PREVIEW_CXX', 'clang++')
HIDDEN = dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else {}
# id, optional note callback, AUTO slot (one-based)
CASES = (('probeplain', False, 0), ('probevelocity', True, 0), ('probeauto', False, 4), ('probeboth', True, 4))

PLAIN = '''#include "core.h"
namespace probevelocity {
inline void initialize(Voice& voice, Shared&, opxy::u32) { voice.velocity = 100; }
inline void start(Voice&, Shared&, opxy::u32) {}
inline void destroy(Voice&, Shared&, opxy::u32) {}
inline void render(Voice& voice, Shared&, opxy::u32, opxy::Output output, opxy::Parameters, opxy::Pitch) {
    for (unsigned i = 0; i < opxy::block_frames; ++i) output[i] = voice.velocity << 16;
}
}
'''


def machine(folder, name, velocity, slot):
    m = fixture('probevelocity')
    root = folder / name
    root.mkdir()
    definition = copy.deepcopy(m.definition)
    definition['id'] = name
    if slot:
        definition['resources']['autoPortamento'] = slot
    for source in ('engine.cpp', 'core.h', 'display.cpp', 'display.h'):
        text = PLAIN if source == 'engine.cpp' and not velocity else (m.root / source).read_text(encoding='utf-8')
        (root / source).write_text(text.replace(m.id, name), encoding='utf-8')
    # A callback in an older machine (e.g. Wurli targeting 1.8) still opts in.
    return dataclasses.replace(m, id=name, definition=definition, root=root, sdk=(1, 33) if slot else (1, 8))


# Call the actual vtable, with stock's numeric argument types. Observe the
# engine output, not adapter internals or the preview mixer's gain.
METHODS = '''
using namespace opxy;
extern "C" u32 sdk_voice_ticks() __asm__("sdk_voice_ticks");
u32 sdk_voice_ticks() { return 0; }
static void* method(void* h, unsigned entry) {
    return const_cast<void*>((*static_cast<const void* const* const*>(h))[entry]);
}
static void strike(void* h, u32 pitch, u32 velocity) {
    reinterpret_cast<int(*)(void*, u32, u32)>(method(h, 4))(h, pitch, velocity);
}
static void finish(void* h) { reinterpret_cast<int(*)(void*)>(method(h, 0))(h); }
static i32 level(void* h) {
    i32 output[64], parameters[58] = {};
    reinterpret_cast<int(*)(void*, i32*, const i32*)>(method(h, 2))(h, output, parameters);
    for (auto sample : output) if (sample != output[0]) return -1;  // fade
    return output[0] >> 16;
}
'''
KIT = '#include <opxy/audio.hpp>\n' + METHODS + '''
static bool check(void* h, u8 marker, bool velocity) {
    if (marker != velocity || level(h)) return false;
    strike(h, 60, 100);
    if (level(h) != 100) return false;
    strike(h, 60, 40);
    if (level(h) != (velocity ? 40 : 100)) return false;
    finish(h);
    return level(h) == 0;
}
'''
# Require a fresh note before each start, including in-place restarts. Store
# the strike in the rendered word only when start consumes it.
COUNTED = '''#include "core.h"
namespace probevelocity {
unsigned notes, starts, destroys;
inline void initialize(Voice& voice, Shared&, opxy::u32) { voice.velocity = 0; }
inline void note(Voice& voice, Shared&, opxy::u32 velocity) { ++notes; voice.velocity = velocity; }
inline void start(Voice& voice, Shared&, opxy::u32) {
    ++starts;
    voice.velocity = (voice.velocity & 127u) << 16;
}
inline void destroy(Voice&, Shared&, opxy::u32) { ++destroys; }
inline void render(Voice& voice, Shared&, opxy::u32, opxy::Output output, opxy::Parameters, opxy::Pitch) {
    for (unsigned i = 0; i < opxy::block_frames; ++i) output[i] = voice.velocity;
}
}
'''
WAITING = '#include "voice.cpp"\n' + METHODS + '''
int main() {
    using namespace probevelocity;
    void* h[256];
    for (unsigned i = 0; i < 256; ++i) h[i] = probevelocity_factory(i);
    for (unsigned i = 0; i < kVoices; ++i) strike(h[i], 60 + i, 10 + i);
    auto waiter = h[kVoices];
    volatile u8 record[13] = {100, 7, 23, 61};
    strike(waiter, 60, record[0]);
    record[0] = 40;
    strike(waiter, 60, record[0]);
    record[0] = 99;  // stock has already reused its record
    if (notes != kVoices || starts != kVoices || level(waiter)) return 1;
    if (level(h[0]) != -1 || level(waiter) != 40 || destroys != 1) return 2;
    auto cancelled = h[kVoices + 1];
    strike(cancelled, 61, 77);
    finish(cancelled);
    if (level(cancelled) || level(h[1]) != 11) return 3;
    strike(h[2], 62, 1);
    if (level(h[2]) != 1) return 4;
    strike(h[2], 62, 127);
    if (level(h[2]) != 127) return 5;
    h[2] = probevelocity_factory(2);
    strike(h[2], 62, 2);
    if (level(h[2]) != 2 || starts != 13 || notes != starts) return 6;
    for (auto handle : h) finish(handle);
    if (destroys != kVoices + 2 || starts != 13 || notes != starts) return 7;
    // Use fresh indices with equal render ages, so slot 0 loses the tie.
    // Every slot has a waiter: displace one and let it retry after a release.
    void** fresh = h + 32;
    for (unsigned i = 0; i < 2 * kVoices; ++i) strike(fresh[i], 60, 30 + i);
    strike(fresh[2 * kVoices], 60, 123);
    if (level(fresh[kVoices])) return 8;
    finish(fresh[kVoices + 1]);
    finish(fresh[1]);
    if (level(fresh[kVoices]) != 30 + i32(kVoices)) return 9;
    if (level(fresh[0]) != -1 || level(fresh[2 * kVoices]) != 123) return 10;
    return 0;
}
'''


class VoiceVelocity(unittest.TestCase):
    def run_checked(self, *args):
        result = subprocess.run(args, capture_output=True, text=True, timeout=30, **HIDDEN)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def host(self, folder, driver, *units):
        source = folder / 'test.cpp'
        source.write_text(driver, encoding='utf-8')
        binary = folder / ('test.exe' if os.name == 'nt' else 'test')
        self.run_checked(HOST_CXX, '-std=c++11', '-O2', '-Wall', '-Werror', '-Wno-unused-function',
                         '-I' + str(ROOT / 'sdk/include'), '-I' + str(PLATFORM), source, *units, '-o', binary)
        self.run_checked(binary)

    @unittest.skipUnless(HOST_CXX, 'Host C++ compiler required')
    def test_four_adapters_in_one_kit(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            machines = [machine(folder, *case) for case in CASES]
            units = [generate_voice(m.root, m) for m in machines]
            kit, checks = KIT, ''
            for i, (name, velocity, slot) in enumerate(CASES):
                kit += f'extern "C" void* {name}_factory(u32) __asm__("{name}_factory");\n'
                kit += f'extern "C" const u8 {name}_voice_velocity __asm__("{name}_voice_velocity");\n'
                checks += f'    if (!check({name}_factory(0), {name}_voice_velocity, {int(velocity)})) return {i+1};\n'
            self.host(folder, kit + 'int main() {\n' + checks + '}\n', *units)
            profile = config()
            self.assertNotIn('autoPortamento', active_services(profile, native.service_users(machines[:2])))
            self.assertIn('autoPortamento', active_services(profile, native.service_users(machines)))

    @unittest.skipUnless(HOST_CXX, 'Host C++ compiler required')
    def test_a_waiting_note_starts_with_its_latest_velocity(self):
        with tempfile.TemporaryDirectory() as directory:
            m = machine(Path(directory), *CASES[1])
            (m.root / 'engine.cpp').write_text(COUNTED, encoding='utf-8')
            generate_voice(m.root, m)
            self.host(m.root, WAITING)

    @unittest.skipUnless(HOST_CXX, 'Host C++ compiler required')
    def test_wait_expiry_counts_from_the_latest_strike(self):
        with tempfile.TemporaryDirectory() as directory:
            m = machine(Path(directory), *CASES[3])
            generate_voice(m.root, m)
            self.host(m.root, '#include "voice.cpp"\n' + METHODS + '''
int main() {
    void* h[kVoices + 2];
    for (unsigned i = 0; i < kVoices + 2; ++i) {
        h[i] = probeboth_factory(i);
        strike(h[i], 60 + i, 10 + i);
    }
    // Two waiters, neither rendering yet. Renew the first just before
    // sweep expires the original requests; the second must stay silent.
    for (int i = 0; i < 3; ++i) level(h[2]);
    strike(h[kVoices], 60, 40);
    level(h[2]);
    if (level(h[kVoices]) != 40) return 1;
    if (level(h[kVoices + 1])) return 2;
    return 0;
}
''')

    @unittest.skipUnless(HOST_CXX, 'Host C++ compiler required')
    def test_a_by_value_note_hook_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            m = machine(Path(directory), *CASES[1])
            unit = generate_voice(m.root, m)
            for param in ('Voice&', 'Shared&'):
                with self.subTest(param=param):
                    code = COUNTED.replace('note(Voice& voice, Shared&,',
                                           'note(Voice& voice, Shared&,'.replace(param, param[:-1]))
                    (m.root / 'engine.cpp').write_text(code, encoding='utf-8')
                    result = subprocess.run([HOST_CXX, '-std=c++11', '-fsyntax-only', '-I' + str(ROOT / 'sdk/include'),
                                             '-I' + str(PLATFORM), unit], capture_output=True, text=True, timeout=30, **HIDDEN)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('note must be void note(Voice&, Shared&, opxy::u32)', result.stderr)

    @unittest.skipUnless(os.environ.get('OPXY_TEST_STOCK_OS'), 'Private stock input not supplied')
    def test_synth_start_and_note_record_layout_match_stock(self):
        data = Path(os.environ['OPXY_TEST_STOCK_OS']).read_bytes()
        self.assertEqual(sha(data), config()['stock_sha256'])
        records = ldr(data)
        expected = {
            # Store a pending strike, promote its 13 bytes to current+0x54.
            0x8d51adce: '2fe61a00aee66400',
            0x8d51adde: 'aae6700028e61b00',
            0x8d51ae00: '253223e1540021e1640038301d504d50666f6a6000de0204c4300000',
            # The drum constructor consumes the same current velocity byte.
            0x8d51af3c: 'a1e45000a2e4540050ad41306000',
            # Synth +0x10: current pitch/velocity as zero-extended R1/R2.
            0x8d51b182: ('21e52500f6b0a1e45000a2e4540048914130'
                         '05da19000d66000006da6e3c5ff3000000ad'
                         '04da00c0000000006000'),
        }
        for address, text in expected.items():
            with self.subTest(address=hex(address)):
                before = bytes.fromhex(text)
                offset = mapped_offset(records, address, len(before))
                self.assertEqual(data[offset:offset + len(before)], before)
        offset = mapped_offset(records, 0x8d51ae14, 8)
        self.assertEqual(absolute_target(data[offset:offset + 8]), 0x040230c4)
        # Interleaved BF+ immediates are high-half/low-half, not LE32.
        for address, value in ((0x8d51b194, 0x0019660d), (0x8d51b19c, 0x3c6ef35f), (0x8d51b1a6, 0xc0000000)):
            with self.subTest(immediate=hex(address)):
                offset = mapped_offset(records, address, 8)
                self.assertEqual(decode('imm32', data[offset:offset + 8])[1], value)

    @unittest.skipUnless(shutil.which(WASM_CXX) and shutil.which('node'), 'Preview compiler and Node required')
    def test_preview_note_velocity_end_to_end(self):
        with tempfile.TemporaryDirectory() as directory:
            for case in CASES:
                name, velocity, slot = case
                with self.subTest(machine=name):
                    m = machine(Path(directory), *case)
                    out = m.root / 'preview'
                    out.mkdir()
                    compile_preview(WASM_CXX, m.definition, out, m.root)
                    self.run_checked('node', ROOT / 'tools/check_voice_velocity.mjs', out / 'engine.wasm',
                                     'velocity' if velocity else 'plain', str(slot))


if __name__ == '__main__':
    unittest.main()
