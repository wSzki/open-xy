"""Package identity and private-fixture verification; never write a device or original package.

The CLI's real independent compile is exercised by build/verify. These tests
cache that known-good compiler output and isolate the package comparison logic,
so each corruption need not launch the compiler again.
"""
import ast
import copy
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
from types import SimpleNamespace
import unittest

from tooling.adapters import aux_preset_files, catalog_entry
from unittest.mock import patch

from machine_fixtures import FOLDER, fixture_entries
from off_path_code import toolchain
from tooling import native, projects
from tooling.adapters import preset_files
from tooling.firmware import hook_symbol
from tooling.formats import elf32, elf_sections, sha
from tooling.machines import layout_document, read_collection, read_layout, sample_path
from tooling.pipeline import document, read, save_json


# The build capabilities whose units a machine's own objects reach in a build that selects them: idle only.
# Every effect's init records itself in the send hook's table (send_bus.hpp), and the adapters write that only
# in a build that selected idle, the only builds that link it. Any other selected capability stays outside every
# machine's uses, so a machine object that reached its units fails test_service_hooks.
MACHINE_CAPABILITIES = frozenset({'idle'})


def machine_capability_uses(extensions):
    """The capabilities the build's settings extensions select that count as each machine's use."""
    return {c for e in extensions for c in e.capabilities} & MACHINE_CAPABILITIES


def object_symbols(data):
    """(defined global names, undefined names) of a relocatable ELF32 object."""
    headers = [h for _at, h in elf_sections(data)]
    defined, undefined = set(), set()
    for h in headers:
        if h[1] != 2:  # SHT_SYMTAB
            continue
        strings = headers[h[6]]
        for at in range(h[4], h[4] + h[5], 16):
            index, _value, _size, info, _other, section = struct.unpack_from('<IIIBBH', data, at)
            end = data.index(b'\0', strings[4] + index)
            name = data[strings[4] + index:end].decode('ascii')
            if name and section == 0:
                undefined.add(name)
            elif name and info >> 4 in (1, 2):  # global or weak
                defined.add(name)
    return defined, undefined


class PackageIdentity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='package identity ')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'instruments'
        for name in ('probesynth', 'probesources'):
            folder = shutil.copytree(FOLDER / name, self.source / name)
            machine = document(folder / 'machine.json')
            del machine['identity']
            save_json(folder / 'machine.json', dict(machine, sdk='1.5'))
        shutil.copytree(FOLDER.parent / 'extension_probe', self.source / 'probe')
        entries = read_collection(None, [self.source / n for n in ('probesynth', 'probesources')],
                                  [self.source / 'probe'])
        self.machines = native.configuration(entries)[1]
        self.ids = [m.id for m in self.machines]
        selection = dict(requested=self.ids, linked=self.ids, extensions=['probe'])
        self.report = dict(selection, status='experimental-unqualified', sources=native.provenance(self.machines),
                           profiling=False, module_sha256=sha(b'module'), elf_sha256=sha(b'elf'),
                           generated={'sdk/startup.cpp': sha(b'int chosen = 1;')},
                           object_sha256={'sdk/startup.o': sha(b'object')})
        self.pkg = self.root / 'package'
        (self.pkg / 'analysis').mkdir(parents=True)
        save_json(self.pkg / 'analysis/compile-report.json', self.report)
        save_json(self.pkg / 'layout.json', layout_document(native.numbers_after(None, self.machines)))
        prepared = {'os.ldr': b'fixture', 'content/op1_factory.json': b'{}'}
        self.expected = {'candidate/' + name: data for name, data in prepared.items()}
        self.expected.update({'analysis/module.bin': b'module', 'analysis/module.elf': b'elf',
                              'analysis/compile-report.json': read(self.pkg / 'analysis/compile-report.json')})
        self.manifest = native.deployment_manifest(entries, None, '1.0.0', self.report, prepared, self.pkg / 'analysis')
        self.files = self.manifest['files']
        save_json(self.pkg / 'manifest.json', self.manifest)

    def test_remap_requires_identical_sources_including_extensions(self):
        moved = self.source.rename(self.root / 'different root')
        with self.assertRaises((ValueError, OSError)):
            native.package_inputs(self.pkg, self.manifest, [])
        mapping = [(self.source, moved)]
        _, machines, _ = native.package_inputs(self.pkg, self.manifest, mapping)
        self.assertEqual([m.root for m in machines], [moved / name for name in self.ids])
        self.assertEqual(machines.extensions[0].root, moved / 'probe')
        for name in ('probesynth/engine.cpp', 'probe/extension.cpp'):
            with self.subTest(name=name):
                path = moved / name
                before = path.read_bytes()
                path.write_bytes(before + b'\n')
                with self.assertRaisesRegex(ValueError, 'source content differs'):
                    native.package_inputs(self.pkg, self.manifest, mapping)
                path.write_bytes(before)
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            native.package_inputs(self.pkg, self.manifest, mapping + [(self.source.parent, moved)])
        with self.assertRaisesRegex(ValueError, 'does not match'):
            native.package_inputs(self.pkg, self.manifest, [(moved, self.source)])

    def test_missing_layout_rehashed_number_swap_and_unbound_old_receipt(self):
        path = self.pkg / 'layout.json'
        value = document(path)
        path.unlink()
        with self.assertRaisesRegex(ValueError, 'layout.json'):
            native.package_inputs(self.pkg, self.manifest, [])
        a, b = self.ids
        numbers = value['machines']
        numbers[a], numbers[b] = numbers[b], numbers[a]
        save_json(path, value)
        # Valid numbers in a valid layout, just not the numbers this module linked.
        self.assertEqual(read_layout(path, build=True), numbers)
        self.files['layout.json'] = sha(read(path))
        save_json(self.pkg / 'manifest.json', self.manifest)
        with self.assertRaisesRegex(ValueError, 'differs from assigned numbers'):
            native.package_inputs(self.pkg, self.manifest, [])
        del self.files['layout.json']
        with self.assertRaisesRegex(ValueError, 'lacks a bound layout'):
            native.package_inputs(self.pkg, self.manifest, [])

    def test_project_ids_survive_drop_add_and_reorder(self):
        here = {m.id: m.identity for m in self.machines}
        project = b'saved project'
        saved = projects.saved_numbers(projects.parse(projects.companion(project, here)), project)
        prior = read_layout(self.pkg / 'layout.json', build=True)
        dropped, kept = self.ids
        entries = fixture_entries('probevelocity') + read_collection(None, [self.source / kept])
        current = native.configuration(entries, prior)[1]
        after = native.numbers_after(prior, current)
        self.assertEqual(after[dropped], here[dropped])
        self.assertEqual(after[kept], here[kept])
        self.assertNotEqual(after[dropped]['engine'], after['probevelocity']['engine'])
        mapped = projects.translation(saved, {m.id: m.identity for m in current})
        self.assertIsNone(mapped['engine', here[dropped]['engine']])
        self.assertEqual(mapped['engine', here[kept]['engine']], here[kept]['engine'])
        restored = native.configuration(entries + read_collection(None, [self.source / dropped]), after)[1]
        self.assertEqual(native.numbers_after(after, restored), after)
        self.assertEqual(projects.translation(saved, {m.id: m.identity for m in restored}),
                         projects.translation(saved, here))

    def test_rehashed_generated_unit_or_object_is_not_a_rebuild(self):
        for name, data in self.expected.items():
            path = self.pkg / name
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        (self.pkg / 'analysis/sdk').mkdir()
        (self.pkg / 'analysis/sdk/startup.cpp').write_bytes(b'int chosen = 1;')
        (self.pkg / 'analysis/sdk/startup.o').write_bytes(b'object')
        native.check_package_files(self.pkg, self.files, self.expected, self.report)
        for name in ('analysis/sdk/startup.cpp', 'analysis/sdk/startup.o'):
            path = self.pkg / name
            before = path.read_bytes()
            path.write_bytes(before + b'\0')
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                native.check_package_files(self.pkg, {**self.files, name: sha(read(path))}, self.expected, self.report)
            path.write_bytes(before)
        (self.pkg / 'candidate/extra.ldr').write_bytes(b'unrequested')
        with self.assertRaisesRegex(ValueError, 'Unexpected deployment'):
            native.check_package_files(self.pkg, self.files, self.expected, self.report)

    def test_incomplete_or_reordered_selection_is_not_a_package(self):
        for subset in (self.ids[:1], self.ids[::-1]):
            with self.subTest(linked=subset), self.assertRaisesRegex(ValueError, 'Incomplete native deployment'):
                native.require_complete(self.machines, dict(self.report, linked=subset))

    def build_fit(self, fault=None):
        # A tiny compiler fixture: the reference image does not depend on the
        # omitted voice. The real linker boundary is in test_linked_machines.
        output = self.root / ('fit-' + (fault or 'control').replace('/', '-'))
        stock = self.root / 'stock'
        stock.write_bytes(b'fixture stock')
        configure = native.configuration

        def configuration(entries, layout=None):
            profile, machines, definitions = configure(entries, layout)
            return dict(profile, stock_sha256=sha(read(stock))), machines, definitions

        def compile_fixture(directory, _tools, _compiler, _profile, machines, _definitions, _version,
                            profiling, sweep, *, browser_fit):
            changed = fault if directory == output / 'analysis' else None
            ids = [m.id for m in machines]
            objects = {name + '/voice.o': sha(name.encode()) for name in ids}
            report = dict(self.report, status='browser-fit-only', requested=ids, linked=ids[:1], omitted=ids[1:],
                          overflow='2080772/2080768 bytes', profiling=profiling, services=[], object_sha256=objects)
            for name in ids:
                obj = directory / name / 'voice.o'
                obj.parent.mkdir()
                obj.write_bytes(name.encode())
            (directory / 'sdk').mkdir()
            (directory / 'sdk/startup.cpp').write_bytes(b'int chosen = 1;')
            (directory / 'module.elf').write_bytes(b'elf')
            (directory / 'module.bin').write_bytes(b'module')
            if changed == 'report':
                report['memory'] = {'sdk': {'bss': 99}}
            elif changed and changed != 'image':
                (directory / changed).write_bytes(b'different bytes')
            save_json(directory / 'compile-report.json', report)
            return b'module', report, b'different patch' if changed == 'image' else b'patch'

        tools = self.root / 'tools'
        with patch.object(native, 'configuration', configuration), \
                patch.object(native, 'tool_paths', return_value={}), patch.object(native, 'compiler_paths', return_value={}), \
                patch.object(native, 'compile_collection', compile_fixture), \
                patch.object(native, 'assemble', lambda stock, module, patch_set, *_: stock + module + patch_set):
            return native.build(output, tools / 'bin', tools, stock, native.STOCK_CONTENT,
                                self.manifest['collection'], browser_fit=True)

    def test_fit_requires_a_matching_full_rebuild_even_for_omitted_objects(self):
        for fault in ('report', self.ids[1] + '/voice.o', 'sdk/startup.cpp', 'module.elf', 'module.bin', 'image'):
            with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, 'Rebuilt'):
                self.build_fit(fault)

    def test_fit_export_rejects_rehashed_inputs_after_the_rebuild(self):
        from tooling import browser_kit
        output, verified = self.build_fit()
        self.assertEqual(native.browser_reference(output), verified)
        self.assertEqual(verified['omitted'], self.ids[1:])
        self.assertFalse(any((output / name).exists() for name in ('candidate', 'manifest.json', 'verification.json')))
        obj = self.ids[1] + '/voice.o'
        (output / 'analysis' / obj).write_bytes(b'new voice')
        path = output / 'analysis/compile-report.json'
        report = document(path)
        report['object_sha256'][obj] = sha(b'new voice')
        save_json(path, report)
        with self.assertRaisesRegex(ValueError, 'verified fit'):
            browser_kit.export(output, self.root, {}, stock_catalog=b'', personal=True, verified_fit=verified)
        save_json(output / 'browser-fit.json', dict(verified, compile_report_sha256=sha(read(path))))
        with self.assertRaisesRegex(ValueError, 'verified fit'):
            browser_kit.export(output, self.root, {}, stock_catalog=b'', personal=True, verified_fit=verified)


@unittest.skipUnless(toolchain(), 'Set OPXY_TEST_COMPILER to the pinned Blackfin toolchain')
class CompileIdentity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = native.tool_paths(toolchain() / 'bin')
        cls.gcc = native.compiler_paths(toolchain())

    def test_actual_includes_local_hooks_and_generated_bindings_across_roots(self):
        with tempfile.TemporaryDirectory(prefix='source roots ') as temp:
            root = Path(temp)
            records = []
            for n in ('original', 'other place'):
                build = root / n
                build.mkdir()
                source = shutil.copytree(FOLDER.parent / 'extension_probe', root / (n + ' extension'))
                entries = fixture_entries('probevelocity') + read_collection(None, (), [source])
                machines = native.configuration(entries)[1]
                sources = native.provenance(machines)
                inputs = native.CompileInputs(build, machines, toolchain(), sources)
                generate = native.sdk_unit_source(machines, (), (), (), native.startup_label.release_version())
                for step in ('extension:probe', 'auto_portamento_hooks', 'auto_portamento'):
                    obj = build / (step.replace(':', '_') + '.o')
                    native.build_sdk_unit(self.gcc, self.tools, generate(build, step), obj, inputs=inputs)
                self.assertIn('extension:probe/extension.cpp', inputs.units['extension_probe.o'])
                hooks = inputs.units['auto_portamento_hooks.o']
                self.assertIn(native.TEMPLATES + 'auto_portamento_hooks.s', hooks)
                self.assertIn(native.TEMPLATES + 'hook.inc', hooks)
                self.assertIn(native.TEMPLATES + 'auto_portamento.cpp', inputs.units['auto_portamento.o'])
                self.assertIn('sdk/include/opxy/voice_note.hpp', sources)
                self.assertIn(native.TEMPLATES + 'voice.cpp.in', sources)
                self.assertIn(native.TEMPLATES + 'track_stage_voice.cpp.in', sources)
                records.append((sources, inputs.units, inputs.generated, sha(read(build / 'extension_probe.o'))))
            self.assertEqual(*records)

    def test_inline_assembly_survives_sdk_and_machine_relocation_but_not_changed_data(self):
        # Exercise the actual Blackfin inline-assembly markers in both an SDK
        # header and a machine include. A path used as data must still count.
        with tempfile.TemporaryDirectory(prefix='inline assembly ') as temp:
            root = Path(temp)
            original = fixture_entries('probesynth')
            plain, with_data = [], []
            for name in ('original', 'other place'):
                here = root / name
                sdk, build = here / 'SDK', here / 'analysis'
                headers = sdk / 'sdk/include/opxy'
                headers.mkdir(parents=True)
                for header in ('q31.hpp', 'types.hpp'):
                    shutil.copyfile(native.ROOT / 'sdk/include/opxy' / header, headers / header)
                machine = shutil.copytree(FOLDER / 'probesynth', here / 'machine')
                (machine / 'vendor').mkdir(exist_ok=True)
                (machine / 'vendor/marker.hpp').write_text(
                    'inline void marker() { __asm__ volatile ("nop;"); }\n'
                    '#ifdef KEEP_FILE\nconst char* location = __FILE__;\n#endif\n', encoding='utf-8')
                entries = native.remap_sources(original, [(FOLDER / 'probesynth', machine)])
                machines = native.configuration(entries)[1]
                sources = native.provenance(machines)
                build.mkdir()
                unit = build / 'probe.cpp'
                unit.write_text('#include <opxy/q31.hpp>\n#include "vendor/marker.hpp"\n'
                                'int scale(int a, int b) { marker(); return opxy::q31::multiply(a, b); }\n',
                                encoding='utf-8')
                with patch.object(native, 'ROOT', sdk):
                    for target, defines in ((plain, ()), (with_data, ('-DKEEP_FILE',))):
                        inputs = native.CompileInputs(build, machines, toolchain(), sources)
                        obj = native.compile_cxx(self.gcc['cxx'], self.tools['as'], unit, build / 'probe.o',
                                                 native.includes(machines[0]), defines, inputs=inputs)
                        assembly = read(obj.with_suffix('.s'))
                        self.assertEqual(inputs.generated['probe.s'], sha(assembly))
                        target.append((inputs.units, inputs.generated, sha(read(obj))))
            self.assertEqual(*plain)
            self.assertNotEqual(with_data[0][1], with_data[1][1])
            self.assertNotEqual(with_data[0][2], with_data[1][2])

    def test_untracked_external_include_rejected_by_both_compilers(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            build = root / 'generated'
            build.mkdir()
            inputs = native.CompileInputs(build, [], toolchain(), native.provenance([]))
            other = root / 'unlisted file.h'
            other.write_text(' ', encoding='utf-8')
            cpp = build / 'generated.cpp'
            cpp.write_text('#include "../unlisted file.h"\nint chosen = 1;\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Unrecorded compile input.*unlisted file.h'):
                native.compile_cxx(self.gcc['cxx'], self.tools['as'], cpp, build / 'bad.o', inputs=inputs)
            assembly = build / 'generated.s'
            assembly.write_text(f'.include "{other.as_posix()}"\n.text\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Unrecorded compile input.*unlisted file.h'):
                native.assemble_unit(self.tools['as'], assembly, build / 'unknown.o', inputs)

    def test_four_linked_voice_records_report_the_selected_capabilities(self):
        from test_voice_velocity import CASES, machine
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            machines = [machine(root, *case) for case in CASES]
            build = root / 'build'
            build.mkdir()
            inputs = native.CompileInputs(build, machines, toolchain(), native.provenance(machines))
            objects = []
            externals = set()
            defined = set()
            for m in machines:
                folder = build / m.id
                folder.mkdir()
                for generate in (native.generate_voice, native.records.generate):
                    source = generate(folder, m)
                    obj = source.with_suffix('.o')
                    native.compile_cxx(self.gcc['cxx'], self.tools['as'], source, obj, native.includes(m), inputs=inputs)
                    provided, needed = object_symbols(read(obj))
                    defined.update(provided)
                    externals.update(needed)
                    objects.append(obj)
            # Only inspect constants in this data fixture. The remaining platform
            # entry points are addresses, not calls we execute.
            native.execute([self.tools['ld'], '-T', native.ROOT / native.LINKER, '-o', build / 'voices.elf',
                            *('--defsym=' + name + '=0x8d2d0380' for name in sorted(externals - defined)), *objects])
            sections, symbols = elf32(read(build / 'voices.elf'))
            services = native.active_services(native.config(), native.service_users(machines))
            found = native.voice_capabilities(machines, symbols, sections['.rodata'], services)
            self.assertEqual(found, {name: dict(velocity=velocity, autoPortamento=slot) for name, velocity, slot in CASES})
            with self.assertRaisesRegex(ValueError, 'AUTO service'):
                native.voice_capabilities(machines, symbols, sections['.rodata'], set())
            for name, end_offset, error in (('probeplain_voice_velocity', 0, 'velocity marker'),
                                             ('probeboth_record', -4, 'AUTO slot differs')):
                section = sections['.rodata']
                data = bytearray(section['data'])
                offset = symbols[name]['value'] - section['address']
                data[offset + (symbols[name]['size'] + end_offset if end_offset else 0)] = 2
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, error):
                    native.voice_capabilities(machines, symbols, dict(section, data=data), services)
            del symbols[machines[0].prefix + '_voice_velocity']
            with self.assertRaisesRegex(ValueError, 'Invalid voice evidence'):
                native.voice_capabilities(machines, symbols, sections['.rodata'], services)


@unittest.skipUnless(os.environ.get('OPXY_TEST_NATIVE_PACKAGE') and os.environ.get('OPXY_TEST_STOCK_OS') and
                     os.environ.get('OPXY_TEST_STOCK_CONTENT'), 'Private package and stock inputs not supplied')
class PackageVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.package = Path(os.environ['OPXY_TEST_NATIVE_PACKAGE']).resolve()
        cls.stock = read(Path(os.environ['OPXY_TEST_STOCK_OS']))
        cls.catalog = read(Path(os.environ['OPXY_TEST_STOCK_CONTENT']) / 'op1_factory.json')
        cls.module = read(cls.package / 'analysis/module.bin')
        cls.report = document(cls.package / 'analysis/compile-report.json')
        cls.elf = read(cls.package / 'analysis/module.elf')
        cls.patch_profile, cls.machines, _definitions = native.configuration(
            native.package_collection(cls.package), native.package_layout(cls.package))
        native.require_complete(cls.machines, cls.report)
        cls.linked = cls.machines
        cls.patch_profile['patches'] = cls.report['patches']

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='opxy-tamper-')
        self.addCleanup(self.temporary.cleanup)
        self.copy = Path(self.temporary.name) / 'package'
        shutil.copytree(self.package, self.copy)

    def fresh_compile(self, directory, *_args):
        (directory / 'module.elf').write_bytes(self.elf)
        return self.module, copy.deepcopy(self.report), copy.deepcopy(self.patch_profile)

    def verify(self):
        with patch.object(native, 'compile_collection', self.fresh_compile):
            options = [Path('unused-mocked-toolchain')] * 2
            return native.verification(self.stock, self.catalog, self.copy, *options)

    def change_hash(self, name):
        manifest = document(self.copy / 'manifest.json')
        manifest['files'][name] = sha(read(self.copy / name))
        save_json(self.copy / 'manifest.json', manifest)

    def test_original_fixture_verifies(self):
        result = self.verify()
        self.assertTrue(result['fresh_source_rebuild_matches'])
        self.assertFalse(result['hardware_tested'])
        self.assertEqual(result['linked'], [m.id for m in self.machines])
        self.assertEqual(result['layout_sha256'], sha(read(self.copy / 'layout.json')))
        sections, symbols = elf32(self.elf)
        self.assertEqual(result['voice_capabilities'],
                         native.voice_capabilities(self.machines, symbols, sections['.rodata'], self.report['services']))

    def test_profiling_mode_is_part_of_verified_provenance(self):
        path = self.copy / 'manifest.json'
        manifest = document(path)
        original = manifest['profiling']
        for value in (not original, None, 0, 1, 'off'):
            with self.subTest(profiling=value):
                manifest['profiling'] = value
                save_json(path, manifest)
                with self.assertRaises(ValueError):
                    self.verify()

    def test_profiling_hooks_match_mode_and_stay_in_platform_unit(self):
        symbols, _undefined = object_symbols(read(self.package / 'analysis/sdk/profiling.o'))
        services, owner_of = native.object_services(self.machines), self.owners()
        for edit in self.report['patches']:
            if edit.get('profiling') is False:
                if 'service' in edit:
                    # A service's own bypass without profiling (block_trims: sdk_track_mix) lives in that
                    # service's units and is applied only when the service is; a package without that
                    # service does not link the symbol at all.
                    active = edit['service'] in self.report['services']
                    if active:
                        self.assertEqual(services.get(owner_of[edit['symbol']]), edit['service'], edit['symbol'])
                    else:
                        self.assertNotIn(edit['symbol'], owner_of, edit['symbol'])
                else:
                    self.assertIn(edit['symbol'], symbols)
                    active = True
                self.assertEqual(edit['after'] == edit['before'], self.report['profiling'] or not active, edit['symbol'])

    def owners(self):
        """Symbol -> the package object defining it."""
        owner_of = {}
        for name in self.report['objects']:
            defined, _undefined = object_symbols(read(self.package / 'analysis' / name))
            owner_of.update(dict.fromkeys(defined, name))
        return owner_of

    def test_service_hooks_live_in_their_units_and_only_their_users_reach_them(self):
        services = native.object_services(self.machines)
        # A build capability a settings extension selects counts as each machine's use only if it is one of
        # MACHINE_CAPABILITIES (idle); no other service is added to a machine's uses.
        chosen = machine_capability_uses(native.extensions_of(self.machines))
        uses = {m.id: set(native.service_users([m])) | chosen for m in self.machines}
        owner_of, needs = {}, {}
        for name, owner in self.report['objects'].items():
            defined, undefined = object_symbols(read(self.package / 'analysis' / name))
            owner_of.update(dict.fromkeys(defined, name))
            needs[name] = (owner, undefined)
        for patch in self.report['patches']:
            # Service hooks call into their service's units; service text edits call nothing. A
            # site several services share enters the handler of the first of them the build has.
            if patch.get('service') and patch['kind'] == 'hook' and patch['after'] != patch['before']:
                symbol = hook_symbol(patch, set(self.report['services']))
                expected = next((s for s in patch.get('symbols', {}) if s in self.report['services']), patch['service'])
                self.assertEqual(services.get(owner_of[symbol]), expected, symbol)
        # Only a service's own units and machines of the kinds or features it serves may use its symbols.
        users = self.patch_profile['services']
        # The entry points the SDK resolves to a fallback when their service is not linked
        # (native.service_fallbacks): the build-wide shared SDK units may name them.
        fallbacks = {(service, symbol) for service, table in native.service_fallbacks(set(users)).items()
                     for symbol in table}
        for name, (owner, undefined) in needs.items():
            for symbol in undefined:
                service = services.get(owner_of.get(symbol))
                if service and name not in services:
                    if owner is None and (service, symbol) in fallbacks:
                        continue
                    # The startup, generated per selection, starts a service it links.
                    user = (set(native.service_users(self.machines)) if name == 'sdk/startup.o' else
                            uses.get(owner, set()))
                    self.assertTrue(user & set(users[service]), (name, symbol))

    def test_only_curated_engines_are_linked_and_added_to_stock_content(self):
        _, symbols = elf32(self.elf)
        for m in self.linked:
            suffix = '_player' if m.kind == 'player' else '_fx_factory' if m.kind == 'effect' else '_factory'
            self.assertIn(m.prefix + suffix, symbols)
        factories = {name for name in symbols if name.endswith('_factory')}
        self.assertEqual(factories, {m.prefix + ('_fx_factory' if m.kind == 'effect' else '_factory')
                                     for m in self.linked if m.kind != 'player'})
        original = json.loads(self.catalog)
        current = json.loads((self.package / 'candidate/content/op1_factory.json').read_bytes())
        # Machines that take over aux tracks are chosen there, not in these lists.
        for key, kinds in (('engine_types', ('synth', 'drum', 'sample')), ('fx_types', ('effect',)), ('seq_types', ('player',))):
            names = [m.native_name for m in self.linked if m.kind in kinds and catalog_entry(m)]
            cut = len(original[key])
            self.assertEqual(current[key][:cut], original[key])
            self.assertEqual([e['type'] for e in current[key][cut:]], names)
        displays = [m.native_name for m in self.linked if m.display != 'stock']
        displays += [Path(e.master_filter['artwork']).stem for e in native.extensions_of(self.linked) if e.master_filter]
        presets = {path for m in self.linked for path in preset_files(m)}
        files = {p.relative_to(self.package / 'candidate').as_posix()
                 for p in (self.package / 'candidate').rglob('*') if p.is_file()}
        presets |= {path for m in self.linked for path in aux_preset_files(m)}
        # A sample engine's own samples (SDK 1.10), as its collection folder declares them; nothing else.
        samples = {sample_path(m.id, name) for m in self.linked for name in (m.samples or {})}
        self.assertEqual(files, {'os.ldr', 'content/op1_factory.json'} | {f'content/display/{n}.svg' for n in displays} |
                         presets | samples)

    def test_changed_os_elf_module_and_asset_fail_even_with_new_hash(self):
        names = ['candidate/os.ldr', 'analysis/module.elf', 'analysis/module.bin', 'candidate/content/op1_factory.json',
                 'layout.json', 'analysis/' + next(iter(self.report['generated'])),
                 'analysis/' + next(iter(self.report['object_sha256'])),
                 *(f'candidate/content/display/{m.native_name}.svg' for m in self.linked if m.display != 'stock')]
        names += ['candidate/content/display/' + Path(e.master_filter['artwork']).name
                  for e in native.extensions_of(self.linked) if e.master_filter]
        names += [f'candidate/{path}' for m in self.linked for path in preset_files(m)]
        for name in names:
            with self.subTest(name=name):
                path = self.copy / name
                original = path.read_bytes()
                changed = bytearray(original); changed[len(changed) // 2] ^= 1
                path.write_bytes(changed); self.change_hash(name)
                with self.assertRaises(ValueError): self.verify()
                path.write_bytes(original); self.change_hash(name)

    def test_false_hardware_and_native_provenance_fail(self):
        cases = (('verification.json', 'hardware_tested'),
                 ('analysis/compile-report.json', 'hardware_tested'))
        for name, key in cases:
            with self.subTest(name=name):
                path = self.copy / name; original = path.read_bytes()
                value = json.loads(original); value[key] = True; save_json(path, value)
                if name.startswith('analysis/'):
                    self.change_hash(name)
                with self.assertRaises(ValueError): self.verify()
                path.write_bytes(original)
                if name.startswith('analysis/'):
                    self.change_hash(name)

    def test_additional_deployment_file_and_manifest_escape_fail(self):
        (self.copy / 'candidate/bootloader.ldr').write_bytes(b'not deployment evidence')
        with self.assertRaises(ValueError): self.verify()
        (self.copy / 'candidate/bootloader.ldr').unlink()
        manifest = document(self.copy / 'manifest.json')
        manifest['files']['../outside'] = '0' * 64
        save_json(self.copy / 'manifest.json', manifest)
        with self.assertRaises(ValueError): self.verify()



class CapabilityUses(unittest.TestCase):
    """The service-reach rule's capability uses (no package needed)."""

    def test_only_idle_counts_as_a_machines_use(self):
        every = SimpleNamespace(capabilities=('boot_log_fix', 'idle', 'block_trims', 'output_slack', 'load_governor',
                                              'pitch_constants', 'fast_helpers'))
        self.assertEqual(machine_capability_uses([every]), {'idle'})
        # A capability outside the list is refused as a machine's use, selected or not.
        for capability in ('boot_log_fix', 'block_trims', 'output_slack', 'load_governor', 'pitch_constants', 'fast_helpers',
                           'anything'):
            with self.subTest(capability=capability):
                self.assertEqual(machine_capability_uses([SimpleNamespace(capabilities=(capability,))]), set())
        self.assertEqual(machine_capability_uses([]), set())
        self.assertEqual(MACHINE_CAPABILITIES, {'idle'})

    def test_the_rule_takes_its_capability_uses_from_the_helper(self):
        """The call site, not only the helper: the service-reach rule adds exactly
        machine_capability_uses(...) to each machine's uses and reads no extension's capabilities itself, so a
        wider filter written back into the rule (every selected capability) fails here, without a package."""
        tree = ast.parse(Path(__file__).read_text(encoding='utf-8'))
        rule, = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and
                 node.name == 'test_service_hooks_live_in_their_units_and_only_their_users_reach_them']
        calls = [node for node in ast.walk(rule) if isinstance(node, ast.Call) and
                 isinstance(node.func, ast.Name) and node.func.id == 'machine_capability_uses']
        self.assertEqual(len(calls), 1, 'the rule asks machine_capability_uses once')
        assigned = [node for node in ast.walk(rule) if isinstance(node, ast.Assign) and node.value is calls[0]]
        self.assertEqual([t.id for node in assigned for t in node.targets], ['chosen'])
        self.assertFalse([node for node in ast.walk(rule) if isinstance(node, ast.Attribute) and
                          node.attr == 'capabilities'], 'the rule reads capabilities only through the helper')
        uses = [node for node in ast.walk(rule) if isinstance(node, ast.Assign) and
                [t.id for t in node.targets if isinstance(t, ast.Name)] == ['uses']]
        self.assertEqual(len(uses), 1)
        self.assertIn('chosen', {n.id for n in ast.walk(uses[0].value) if isinstance(n, ast.Name)})

if __name__ == '__main__':
    unittest.main()
