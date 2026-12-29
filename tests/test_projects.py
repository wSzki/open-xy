"""Project companions: what each saved machine number meant, by machine ID."""
import base64
import json
import os
import re
import struct
from pathlib import Path
import subprocess
import tempfile
import unittest

from tooling.machines import LAYOUT_FORMAT
from tooling import native
from tooling.adapters import generate_project_companion_table
from tooling.pipeline import ROOT, config
from machine_fixtures import NAMES, fixture
from tooling.projects import (FALLBACK, LIMIT, MACHINE_LIMIT, MACHINES, aux_kept, binding, canonical, companion,
                              companion_path, kept_data, main, parse, saved_numbers, translation)

PROJECT = bytes(range(256)) * 4
SAVED = {'karplus': {'engine': 36, 'page': 84}, 'pingpong': {'effect': 40, 'page': 21},
         'timestretch': {'engine': 35, 'page': 7}}


def edited(document, **changes):
    return json.dumps(dict(document, **changes)).encode()


class Companions(unittest.TestCase):
    def test_round_trip_gives_the_saving_layout(self):
        document = parse(companion(PROJECT, SAVED))
        self.assertEqual(saved_numbers(document, PROJECT), SAVED)
        self.assertEqual(document['sections'][MACHINES]['profile'], config()['id'])

    def test_writers_emit_one_canonical_form(self):
        raw = companion(PROJECT, SAVED)
        self.assertEqual(raw, companion(PROJECT, dict(reversed(SAVED.items()))))
        self.assertEqual(raw, canonical(json.loads(raw)))
        self.assertTrue(raw.endswith(b'}\n') and b'\r' not in raw)
        self.assertGreater(raw.count(b'\n'), 20, 'one value per line')

    def test_project_saved_since_is_read_as_saved(self):
        # Stock, or firmware without companions, rewrote the project after the companion.
        document = parse(companion(PROJECT, SAVED))
        self.assertIsNone(saved_numbers(document, PROJECT + b'\0'))
        self.assertIsNone(saved_numbers(document, bytes(reversed(PROJECT))))

    def test_other_firmware_or_unknown_section_versions_are_ignored(self):
        document = parse(companion(PROJECT, SAVED, profile='opxy-9.9.9'))
        self.assertIsNone(saved_numbers(document, PROJECT))
        document = json.loads(companion(PROJECT, SAVED))
        document['sections'][MACHINES] = {'version': 2, 'anything': True}
        self.assertIsNone(saved_numbers(parse(json.dumps(document).encode()), PROJECT))

    def test_unknown_keys_and_sections_are_ignored_and_kept_while_they_apply(self):
        document = json.loads(companion(PROJECT, SAVED))
        document['written'] = 'later field'
        document['sections']['someone.tuning'] = {'version': 3, 'scale': [0, 2, 4]}
        previous = parse(json.dumps(document).encode())
        self.assertEqual(saved_numbers(previous, PROJECT), SAVED)
        kept = parse(companion(PROJECT, {'karplus': {'engine': 37, 'page': 85}}, previous))
        self.assertEqual(kept['sections']['someone.tuning'], {'version': 3, 'scale': [0, 2, 4]})
        dropped = parse(companion(PROJECT + b'!', SAVED, previous))
        self.assertEqual(set(dropped['sections']), {MACHINES})

    def test_invalid_companions_are_refused_whole(self):
        document = json.loads(companion(PROJECT, SAVED))
        for raw in (b'not json', b'[]', edited(document, format='other'), edited(document, version=2),
                    edited(document, version=0), edited(document, project={'bytes': 1, 'crc32': 'XYZ'}),
                    edited(document, sections={'nodot': {'version': 1}}),
                    edited(document, sections={'a.b': {'version': '1'}}),
                    edited(document, sections={MACHINES: {'version': 1, 'profile': 'x', 'machines': {'k': {'engine': 1}}}}),
                    b' ' * (LIMIT + 1)):
            with self.subTest(raw=raw[:40]), self.assertRaises(ValueError):
                parse(raw)

    def test_translation_follows_machine_ids(self):
        here = {'karplus': {'engine': 41, 'page': 90}, 'pingpong': {'effect': 40, 'page': 21}}
        self.assertEqual(translation(SAVED, here), {
            ('engine', 36): 41, ('page', 84): 90,   # renumbered in this layout
            ('effect', 40): 40,                     # same number
            ('engine', 35): None, ('page', 7): None,  # not installed here
        })

    def test_command_writes_and_checks_beside_each_project(self):
        with tempfile.TemporaryDirectory() as directory:
            project, layout = Path(directory) / 'song.xy', Path(directory) / 'layout.json'
            project.write_bytes(PROJECT)
            layout.write_text(json.dumps({'format': LAYOUT_FORMAT, 'profile': config()['id'], 'machines': SAVED}))
            self.assertEqual(main(['write', '--layout', str(layout), str(project)]), 0)
            self.assertEqual(companion_path(project), Path(directory) / 'song.oxy')
            self.assertEqual(saved_numbers(parse(companion_path(project).read_bytes()), PROJECT), SAVED)
            self.assertEqual(main(['check', str(project)]), 0)



def host_writer(folder, fixture='project_companion.cpp', flags=()):
    """The real firmware writer and reader built for the host, its stock file calls on host stdio."""
    from test_sample_services import HOST_CXX
    platform = ROOT / 'sdk/platform/opxy-1.2.1'
    stock = (platform / 'stock.hpp').read_text(encoding='utf-8')
    stock = stock.replace('typedef __UINTPTR_TYPE__ Address;', 'typedef __UINTPTR_TYPE__ Address;\nAddress host_stock_address(Address);')
    for pointer in ('T*', 'const volatile u32*'):
        stock = stock.replace('reinterpret_cast<' + pointer + '>(address)',
                              'reinterpret_cast<' + pointer + '>(host_stock_address(address))')
    (folder / 'stock.hpp').write_text(stock, encoding='utf-8')
    for name in ('project_companion.cpp', 'track_control_project.cpp', 'project_files.hpp'):
        (folder / name).write_bytes((platform / name).read_bytes())
    binary = folder / (Path(fixture).stem + ('.exe' if os.name == 'nt' else ''))
    result = subprocess.run([HOST_CXX, '-std=c++11', '-O2', '-Wall', '-Werror', '-I' + str(folder),
                             '-I' + str(ROOT / 'sdk/include'), '-I' + str(platform),
                             '-I' + str(ROOT / 'tests/fixtures'), *flags,
                             str(ROOT / 'tests/fixtures' / fixture), '-o', str(binary)],
                            capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return binary


class FirmwareWriter(unittest.TestCase):
    def setUp(self):
        from test_sample_services import HOST_CXX
        if not HOST_CXX:
            self.skipTest('No working host C++ compiler (set OPXY_TEST_HOST_CXX)')

    def test_writes_the_companion_the_reference_writes_after_a_save(self):
        with tempfile.TemporaryDirectory(prefix='companion-') as directory:
            folder = Path(directory)
            writer, project = host_writer(folder), folder / 'song.xy'
            self.assertEqual(subprocess.run([str(writer), str(project), '1'], timeout=30).returncode, 0)
            # The fixture's table: what its numbers mean, a kit machine left out omitted, and
            # what its track control machine keeps.
            self.assertEqual((folder / 'song.oxy').read_bytes(),
                             companion(project.read_bytes(), SAVED, kept={'morph': b'stat\xff'}))

    def test_track_control_keeps_its_bytes_with_the_project(self):
        with tempfile.TemporaryDirectory(prefix='companion-') as directory:
            folder = Path(directory)
            writer, project = host_writer(folder), folder / 'song.xy'
            run = lambda *args: subprocess.run([str(writer), str(project), *args], capture_output=True, text=True,
                                               timeout=30)
            # Without a companion, a load gives the machine nothing.
            project.write_bytes(b'xy')
            self.assertEqual(run('1', 'read').stdout, '/0\n')
            self.assertEqual(run('1').returncode, 0)
            raw = (folder / 'song.oxy').read_bytes()
            self.assertEqual(raw, companion(project.read_bytes(), SAVED, kept={'morph': b'stat\xff'}))
            self.assertEqual(kept_data(parse(raw), project.read_bytes()), {'morph': b'stat\xff'})
            self.assertEqual(run('1', 'read').stdout, '73746174ff/5\n')
            # A new project, clean or random, gives the machine nothing; nor does a new
            # project stock refuses while one is loading, which leaves the machine alone.
            self.assertEqual(run('1', 'clear').stdout, '/0\n')
            self.assertEqual(run('1', 'random').stdout, '/0\n')
            self.assertEqual(run('1', 'busy').stdout, 'none\n')
            # Any writer's spacing reads the same; a failed load gives nothing either way.
            (folder / 'song.oxy').write_bytes(json.dumps(json.loads(raw)).encode())
            self.assertEqual(run('1', 'read').stdout, '73746174ff/5\n')
            self.assertEqual(run('0', 'read').stdout, 'none\n')
            # A project saved since, or a section version this firmware does not know, gives nothing.
            project.write_bytes(project.read_bytes() + b'!')
            self.assertEqual(run('1', 'read').stdout, '/0\n')
            document = json.loads(raw)
            document['sections']['open-xy.control']['version'] = 2
            project.write_bytes(project.read_bytes()[:-1])
            (folder / 'song.oxy').write_bytes(json.dumps(document).encode())
            self.assertEqual(run('1', 'read').stdout, '/0\n')

    def test_aux_entries_the_firmware_skips_are_skipped(self):
        data = b'xy'
        good = base64.b64encode(struct.pack('<8i', 1, 2, 3, 4, 5, 6, 7, -8)).decode()
        document = json.loads(companion(data, SAVED, kept={'morph': b'k'}))
        document['sections']['open-xy.control']['aux'] = {
            '11': {'0': good, '1': 'AAAA', '2': '!', '16': good, 'x': good, '3': 5},
            'x': {'0': good}, '12': {'machine': 'morph', 'controls': good}, '13': 'bad'}
        raw = json.dumps(document).encode()
        self.assertEqual(aux_kept(parse(raw), data), {11: {0: [1, 2, 3, 4, 5, 6, 7, -8]}})
        # A machine's malformed entry is no data, as the firmware reads it; the rest stands.
        document['sections']['open-xy.control']['machines'] = {'morph': 'a!==', 'plain': 5, 'other': 'aw=='}
        raw = json.dumps(document).encode()
        self.assertEqual(kept_data(parse(raw), data), {'other': b'k'})
        self.assertEqual(saved_numbers(parse(raw), data), SAVED)

    def test_the_role_controls_of_aux_patterns_a_machine_holds_are_kept_with_the_project(self):
        with tempfile.TemporaryDirectory(prefix='companion-') as directory:
            folder = Path(directory)
            writer, project = host_writer(folder), folder / 'song.xy'
            held = dict(os.environ, HOLD='1')
            run = lambda *args, env=None: subprocess.run([str(writer), str(project), *args], capture_output=True,
                                                         text=True, timeout=30, env=env)
            self.assertEqual(run('1', env=held).returncode, 0)
            raw = (folder / 'song.oxy').read_bytes()
            kept = {11: {0: [1, 2, 3, -4, 0x7fffffff, 6, 7, 8], 10: [9, 0, 0, 0, 0, 0, 0, -1]}}
            # The reference writer's bytes: aux patterns sort as strings, before what machines keep.
            self.assertEqual(raw, companion(project.read_bytes(), SAVED, kept={'morph': b'stat\xff'}, aux=kept))
            self.assertEqual(aux_kept(parse(raw), project.read_bytes()), kept)
            # Loading gives back each pattern's role controls, after what the machine
            # kept; with no pattern held, nothing is restored.
            self.assertEqual(run('1', 'read').stdout, 'aux 11 0 1 2 3 -4 2147483647 6 7 8\n'
                                                      'aux 11 10 9 0 0 0 0 0 0 -1\n73746174ff/5\n')
            self.assertEqual(run('1').returncode, 0)
            self.assertEqual(run('1', 'read').stdout, '73746174ff/5\n')
            self.assertEqual(aux_kept(parse((folder / 'song.oxy').read_bytes()), project.read_bytes()), {})
            # A build without the aux service keeps no aux track, and loading restores none.
            noaux = dict(os.environ, HOLD='1', NOAUX='1')
            self.assertEqual(run('1', env=noaux).returncode, 0)
            self.assertEqual(aux_kept(parse((folder / 'song.oxy').read_bytes()), project.read_bytes()), {})

    def test_a_companion_larger_than_the_write_buffer_is_written_whole(self):
        # 220 machines numbered past the stock imm7 bound: the writer streams through its
        # 8 KiB buffer, and a reader takes every machine.
        layout = {f'm{i:03d}': {'engine': 34 + i, 'page': 100} for i in range(220)}
        table = ''.join(f'    {{"{name}", number({n["engine"]}), number({n["page"]}), false}},\n'
                        for name, n in layout.items())
        source = (ROOT / 'tests/fixtures/project_companion.cpp').read_text(encoding='utf-8')
        start = source.index('static const opxy::platform::CompanionMachine sdk_companion_machines_rows[] = {\n')
        end = source.index('    {nullptr, nullptr, nullptr, false}', start)
        with tempfile.TemporaryDirectory(prefix='companion-') as directory:
            folder = Path(directory)
            many = folder / 'project_companion_many.cpp'
            many.write_text(source[:start] + 'static const opxy::platform::CompanionMachine sdk_companion_machines_rows[] = {\n' +
                            table + source[end:], encoding='utf-8')
            writer, project = host_writer(folder, many), folder / 'song.xy'
            self.assertEqual(subprocess.run([str(writer), str(project), '1'], timeout=30).returncode, 0)
            written = (folder / 'song.oxy').read_bytes()
            self.assertGreater(len(written), 8 * 1024)  # several writer buffers
            # With what the fixture's track control machine keeps, written between them.
            self.assertEqual(written, companion(project.read_bytes(), layout, kept={'morph': b'stat\xff'}))

    def test_a_failed_save_or_other_name_writes_nothing(self):
        with tempfile.TemporaryDirectory(prefix='companion-') as directory:
            folder = Path(directory)
            writer = host_writer(folder)
            self.assertEqual(subprocess.run([str(writer), str(folder / 'song.xy'), '0'], timeout=30).returncode, 0)
            self.assertEqual(subprocess.run([str(writer), str(folder / 'song.bin'), '1'], timeout=30).returncode, 0)
            self.assertEqual(sorted(p.name for p in folder.glob('song*')), ['song.bin'])

    def test_every_save_reaches_the_writer_through_one_reviewed_call(self):
        hooks = [p for p in config()['patches'] if p.get('symbol') == 'sdk_project_save']
        self.assertEqual([(p['address'], p['before'], p['call']) for p in hooks], [('0x8d585eda', '00e3cd98', True)])

    def test_track_control_loads_through_the_companions_load_hook(self):
        # Track control has no hook of its own there: startup routes the companion's
        # load hook (sdk_project_load) to it in builds with the control service.
        self.assertFalse([p for p in config()['patches'] if p.get('symbol') == 'sdk_project_read'])
        self.assertIn('track_control_project', native.SDK_UNITS)
        self.assertEqual(native.UNIT_SERVICES['track_control_project'], 'control')

    def test_a_new_project_reaches_the_reader_through_two_reviewed_calls(self):
        # A new project reads no file: CALL 0x8d588114 (clear) in 8d572f6c and CALL
        # 0x8d588988 (clear at random) in 8d572ff4, their only callers but the boot
        # fallback, which starts with every machine empty anyway.
        hooks = [(p['address'], p['before'], p['symbol'], p['call'], p.get('service')) for p in config()['patches']
                 if p.get('symbol') in ('sdk_project_clear', 'sdk_project_clear_random')]
        self.assertEqual(hooks, [('0x8d572f70', '00e3d2a8', 'sdk_project_clear', True, 'control'),
                                 ('0x8d572ff8', '00e3c8ac', 'sdk_project_clear_random', True, 'control')])

    def test_mtp_shows_companions_beside_projects(self):
        import re
        edits = [p for p in config()['patches'] if p['kind'] == 'text' and 'service' not in p]
        self.assertEqual(len(edits), 3)
        for edit in edits:
            before = bytes.fromhex(edit['before']).rstrip(b'\0').decode()
            after = bytes.fromhex(edit['after']).rstrip(b'\0').decode()
            for name in ('/projects/workspace', '/projects/a b/song', '/projects/x/y 2/song'):
                for suffix, stock, ours in (('.xy', True, True), ('.oxy', False, True), ('.txt', False, False)):
                    if re.fullmatch(before, name + '.xy'):
                        self.assertEqual(bool(re.fullmatch(before, name + suffix)), stock)
                        self.assertEqual(bool(re.fullmatch(after, name + suffix)), ours, (after, name + suffix))

    def test_table_lists_each_machine_by_id_with_its_number_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            machines = [fixture(name) for name in NAMES]
            source = generate_project_companion_table(directory, machines).read_text()
        ids = re.findall(r'\{"([a-z0-9]+)", ', source)
        self.assertEqual(ids, sorted(m.id for m in machines))
        self.assertIn('{"probefx", probefx_fx_id, probefx_fx_page_id, true},', source)


class FirmwareCompanion(unittest.TestCase):
    """Run the save and load hooks with the real control reader, in a fresh process per operation."""

    @classmethod
    def setUpClass(cls):
        from test_sample_services import HOST_CXX
        if not HOST_CXX:
            raise unittest.SkipTest('No working host C++ compiler (set OPXY_TEST_HOST_CXX)')
        folder = tempfile.TemporaryDirectory(prefix='companion-hooks-')
        cls.addClassCleanup(folder.cleanup)
        cls.writer = host_writer(Path(folder.name))

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='companion-data-')
        self.addCleanup(folder.cleanup)
        self.song = Path(folder.name) / 'song.xy'
        self.file = self.song.with_suffix('.oxy')
        self.song.write_bytes(PROJECT)
        self.document = json.loads(companion(PROJECT, {'karplus': {'engine': 45, 'page': 83}}, kept={'morph': b'k'}))
        self.document['sections']['open-xy.locks'] = {'version': 1, 'pool': 'TQ=='}
        self.document['sections']['someone.tuning'] = {'version': 3, 'scale': [0, 2, 4], 'name': 'café'}
        self.file.write_bytes(canonical(self.document))

    def invoke(self, *args, result=1, **env):
        run = subprocess.run([str(self.writer), str(self.song), str(result), *args], env=dict(os.environ, **env),
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run

    def test_foreign_sections_follow_the_project_across_changed_and_unchanged_saves(self):
        self.invoke(result=0)
        self.assertEqual(self.song.read_bytes(), PROJECT)
        self.assertEqual(self.file.read_bytes(), canonical(self.document))
        self.invoke()
        data = self.song.read_bytes()
        self.assertNotEqual(data, PROJECT)
        expected = json.loads(companion(data, SAVED, kept={'morph': b'stat\xff'}))
        expected['sections']['someone.tuning'] = self.document['sections']['someone.tuning']
        self.assertEqual(self.file.read_bytes(), canonical(expected))
        self.invoke()
        self.assertEqual(self.file.read_bytes(), canonical(expected))
        # A stale companion happens to match the *next* save but not the old .xy.
        self.song.write_bytes(bytes(reversed(data)))
        self.invoke()
        self.assertEqual(self.file.read_bytes(), companion(data, SAVED, kept={'morph': b'stat\xff'}))

    def test_one_acceptance_for_machines_locks_and_control(self):
        raw = self.file.read_bytes()
        accepted = 'engine 36 locks M\n6b/1\n'
        rejected = 'engine 45 locks -\n/0\n'
        for data, expected in (
                (raw, accepted),
                (raw.ljust(LIMIT), accepted),
                (raw.ljust(LIMIT + 1), rejected),
                (raw + b'{}', rejected),
                (raw[:-3], rejected),
                (raw.replace(b'"version": 3', b'"version": false'), rejected),
                (raw.replace(b'"page": 83', b'"page": false'), rejected),
                (raw[:-2] + b', "version": 2}', rejected),
                (raw[:-2] + b', "sections": {}}', rejected),
                (raw.replace(b'"morph": "aw=="', br'"morph": null, "m\u006frph": "\u0061w=="'), accepted),
                (raw.replace(b'"morph": "aw=="', b'"morph": "aw==", "morph": 7'), 'engine 36 locks M\n/0\n'),
                (raw.replace(b'"open-xy.control": {', b'"open-xy.control": {"version": 2}, "open-xy.control": {'), accepted),
                (raw.replace(b'"open-xy.locks": {', b'"open-xy.locks": {"pool":"QQ==","version":1}, "open-xy.locks": {'), accepted),
        ):
            with self.subTest(tail=data[-48:]):
                self.file.write_bytes(data)
                self.assertEqual(self.invoke('inspect').stdout, expected)
        self.file.write_bytes(raw)
        self.assertEqual(self.invoke('inspect', OPXY_TEST_PROJECT_FAILURE='second-read').stdout, accepted)
        for failure in ('old-read', 'old-close', 'project-read', 'project-close', 'allocate'):
            with self.subTest(failure=failure):
                self.assertEqual(self.invoke('inspect', OPXY_TEST_PROJECT_FAILURE=failure).stdout, rejected)

    def test_control_subobjects_replace_rather_than_accumulate(self):
        aux = '{"0":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="}'
        machines = '"machines":{"morph":"aw=="}'
        for fields, result in (
                (machines + ',"machines":{}', '/0\n'),
                (machines + ',"machines":null', '/0\n'),
                (machines + ',"aux":{"11":' + aux + '}', 'aux 11 0 0 0 0 0 0 0 0 0\n6b/1\n'),
                (machines + ',"aux":{"11":' + aux + '},"aux":{}', '6b/1\n'),
                (machines + ',"aux":{"11":' + aux + ',"11":{}}', '6b/1\n'),
                ('"aux":{"11":' + aux + '},"machines":{}', 'aux 11 0 0 0 0 0 0 0 0 0\n/0\n')):
            with self.subTest(fields=fields):
                section = '{"version":1,' + fields + '}'
                self.file.write_bytes(raw_companion([], [('open-xy.control', section)]))
                self.assertEqual(self.invoke('read').stdout, result)

    def test_foreign_depth_counts_the_section_and_late_keys_replace_earlier_values(self):
        raw = self.file.read_bytes()
        for depth in (8, 9):
            payload = b'[' * (depth - 1) + b'0' + b']' * (depth - 1)
            extra = b'"someone.tuning": null, "someone.tuning": {"deep":' + payload + b','
            self.file.write_bytes(raw.replace(b'"someone.tuning": {', extra))
            expected = 'engine 36 locks M\n6b/1\n' if depth == 8 else 'engine 45 locks -\n/0\n'
            self.assertEqual(self.invoke('inspect').stdout, expected)

    def test_unknown_sdk_fields_have_the_same_depth_limit_on_load_and_save(self):
        for depth in (8, 9):
            payload = '[' * depth + '0' + ']' * depth
            for name, field in (('open-xy.control', '"future":%s'),
                                ('open-xy.control', '"aux":{"11":{"future":%s}}'),
                                ('open-xy.locks', '"future":%s'),
                                ('open-xy.master-filter', '"parameters":{"future":%s}')):
                with self.subTest(depth=depth, section=name, field=field):
                    self.song.write_bytes(PROJECT)
                    sections = self.document['sections'].copy()
                    sections['open-xy.master-filter'] = {'version': 2}
                    prefix = ('"' + name + '": {').encode()
                    raw = edited(self.document, sections=sections).replace(prefix, prefix + (field % payload + ',').encode())
                    self.file.write_bytes(raw)
                    expected = 'engine 36 locks M\n6b/1\n' if depth == 8 else 'engine 45 locks -\n/0\n'
                    self.assertEqual(self.invoke('inspect').stdout, expected)
                    self.assertEqual(self.invoke().stderr, '')
                    saved = parse(self.file.read_bytes())['sections']
                    self.assertEqual(saved.get('someone.tuning'), sections['someone.tuning'] if depth == 8 else None)

    def test_duplicate_repair_shares_one_pool_with_controls_and_foreign_values(self):
        raw = self.file.read_bytes().replace(b'"someone.tuning": {',
                                             br'"someone.tuning":null,"someone.tun\u0069ng":{')
        raw = raw.replace(b'"sections": {', b'"sections": {"open-xy.future":[],"open-xy.future":{"version":3},')
        self.file.write_bytes(raw.ljust(LIMIT))
        mode = {'OPXY_TEST_PROJECT_FAILURE': 'single-pool'}
        self.assertEqual(self.invoke('inspect', **mode).stdout, 'engine 36 locks M\n6b/1\n')
        self.assertEqual(self.invoke(**mode).stderr, '')
        saved = parse(self.file.read_bytes())['sections']
        self.assertEqual(saved['someone.tuning'], self.document['sections']['someone.tuning'])
        self.assertNotIn('open-xy.future', saved)

    def test_multichunk_merge_preserves_distinct_foreign_keys_and_values(self):
        sections = self.document['sections']
        for name in ('a.one', 'a.two', 'z.one', 'z.two'):
            sections[name] = {'version': 1, 'data': name * 250}
        self.file.write_bytes(canonical(self.document))
        self.invoke()
        expected = json.loads(companion(self.song.read_bytes(), SAVED, kept={'morph': b'stat\xff'}))
        expected['sections'].update((k, v) for k, v in sections.items() if not k.startswith('open-xy.'))
        self.assertEqual(self.file.read_bytes(), canonical(expected))

    def test_optional_sections_do_not_veto_each_other(self):
        for name, result in [('open-xy.machines', 'engine 45 locks M\n6b/1\n'),
                             ('open-xy.locks', 'engine 36 locks -\n6b/1\n'),
                             ('open-xy.control', 'engine 36 locks M\n/0\n')]:
            for value in (None, {'version': 2}):
                with self.subTest(section=name, value=value):
                    sections = self.document['sections'].copy()
                    if value is None:
                        del sections[name]
                    else:
                        sections[name] = value
                    self.file.write_bytes(edited(self.document, sections=sections))
                    self.assertEqual(self.invoke('inspect').stdout, result)

    def test_writer_keeps_only_last_foreign_values_and_drops_invalid_input(self):
        extra = [('z.last', '{"version": 2, "text": "first"}'), ('a.first', '{"version": 4}'),
                 ('z.l\\u0061st', '{"version": 3, "text": "last"}'),
                 ('open-xy.future', '{"version": 1}')]
        self.file.write_bytes(raw_companion([], extra))
        self.invoke()
        sections = parse(self.file.read_bytes())['sections']
        self.assertEqual(list(sections), ['a.first', 'open-xy.control', MACHINES, 'z.last'])
        self.assertEqual(sections['z.last'], {'version': 3, 'text': 'last'})
        self.assertEqual(sections['a.first'], {'version': 4})
        self.file.write_bytes(self.file.read_bytes() + b'{}')
        self.invoke()
        self.assertEqual(self.file.read_bytes(), companion(self.song.read_bytes(), SAVED, kept={'morph': b'stat\xff'}))

    def test_failed_companion_update_keeps_the_prior_file_and_reports_partial_save(self):
        prior = self.file.read_bytes()
        for failure in ('old-open', 'old-read', 'old-close', 'allocate', 'project-read', 'project-close',
                        'stage-open', 'stage-write', 'stage-close', 'stage-mismatch', 'stage-corrupt',
                        'backup-open', 'backup-write', 'backup-close', 'backup-mismatch',
                        'publish-open', 'publish-write', 'publish-close', 'publish-corrupt'):
            with self.subTest(failure=failure):
                self.song.write_bytes(PROJECT)
                run = self.invoke(OPXY_TEST_PROJECT_FAILURE=failure)
                self.assertNotEqual(self.song.read_bytes(), PROJECT)
                self.assertEqual(self.file.read_bytes(), prior)
                self.assertIn('Project saved; companion save failed', run.stderr)
                # Only a closed, verified stage is a recovery copy. The old file
                # is no longer bound to the project, even after a good restore.
                if failure.startswith(('backup-', 'publish-')):
                    stage = self.song.with_suffix('.oxy.new')
                    saved = parse(stage.read_bytes())
                    self.assertEqual(saved_numbers(saved, self.song.read_bytes()), SAVED)
                    self.assertEqual(saved['sections']['someone.tuning'], self.document['sections']['someone.tuning'])
                    stage.unlink()
                self.assertEqual(list(self.file.parent.glob('*.oxy.*')), [])

    def test_restored_publish_reloads_and_preserves_foreign_bytes_on_the_next_changed_save(self):
        foreign = br'{"version" : 3,"name":"caf\u00e9","scale":[0,2.00,4e0]}'
        original = raw_companion([], [('someone.tuning', foreign.decode())])
        self.file.write_bytes(original)
        self.assertIn('Project saved; companion save failed', self.invoke(OPXY_TEST_PROJECT_FAILURE='publish-write').stderr)
        changed = self.song.read_bytes()
        self.assertNotEqual(changed, PROJECT)
        self.assertEqual(self.file.read_bytes(), original)
        stage = self.song.with_suffix('.oxy.new')
        staged = stage.read_bytes()
        self.assertIn(foreign, staged)
        self.assertEqual(saved_numbers(parse(staged), changed), SAVED)
        recovered = self.invoke('read', OPXY_TEST_PROJECT_FAILURE='single-pool').stdout
        self.assertEqual(self.invoke(result=0).stderr, '')
        self.assertEqual(stage.read_bytes(), staged)
        self.assertEqual(self.file.read_bytes(), original)
        self.assertEqual(self.song.read_bytes(), changed)
        self.assertEqual(self.invoke(OPXY_TEST_CHANGED_PROJECT='1', OPXY_TEST_PROJECT_FAILURE='single-pool').stderr, '')
        self.assertNotEqual(self.song.read_bytes(), changed)
        published = self.file.read_bytes()
        self.assertIn(foreign, published)
        self.assertEqual(saved_numbers(parse(published), self.song.read_bytes()), SAVED)
        self.assertEqual(recovered, '73746174ff/5\n')
        self.assertEqual(self.invoke('read').stdout, recovered)
        self.assertFalse(stage.exists())
        self.assertFalse(self.song.with_suffix('.oxy.bak').exists())

    def test_fresh_repeated_changed_saves_leave_only_the_current_companion(self):
        for suffix in ('.oxy', '.oxy.new', '.oxy.old', '.oxy.bak'):
            path = self.song.with_suffix(suffix)
            if path.exists():
                path.unlink()
        prior = self.song.read_bytes()
        for env in ({'OPXY_TEST_CHANGED_PROJECT': '1'}, {}, {'OPXY_TEST_CHANGED_PROJECT': '1'}):
            with self.subTest(env=env):
                run = self.invoke(**env)
                self.assertEqual(run.stderr, '')
                saved = self.song.read_bytes()
                self.assertNotEqual(saved, prior)
                prior = saved
                self.assertEqual(self.file.read_bytes(), companion(saved, SAVED, kept={'morph': b'stat\xff'}))
                self.assertEqual(sorted(p.name for p in self.song.parent.glob('song.oxy*')), ['song.oxy'])

    def test_identical_primary_and_stage_are_archived_before_the_next_changed_save(self):
        stage, archive = self.song.with_suffix('.oxy.new'), self.song.with_suffix('.oxy.old')
        backup = self.song.with_suffix('.oxy.bak')
        current = canonical(self.document)
        stale = edited(self.document, project=binding(bytes(reversed(PROJECT))))
        for name, twin in (('current', current), ('stale', stale)):
            for already in (False, True):
                with self.subTest(binding=name, archived=already):
                    self.song.write_bytes(PROJECT)
                    self.file.write_bytes(twin)
                    stage.write_bytes(twin)
                    if already:
                        archive.write_bytes(twin)
                    elif archive.exists():
                        archive.unlink()
                    if backup.exists():
                        backup.unlink()
                    run = self.invoke(OPXY_TEST_CHANGED_PROJECT='1')
                    self.assertEqual(run.stderr, '')
                    changed = self.song.read_bytes()
                    self.assertNotEqual(changed, PROJECT)
                    self.assertNotEqual(binding(changed), binding(PROJECT))
                    self.assertEqual(archive.read_bytes(), twin)
                    self.assertEqual(saved_numbers(parse(self.file.read_bytes()), changed), SAVED)
                    self.assertNotEqual(json.loads(self.file.read_bytes())['project'], json.loads(twin)['project'])
                    self.assertFalse(stage.exists())
                    self.assertFalse(backup.exists())
                    expected = json.loads(companion(changed, SAVED, kept={'morph': b'stat\xff'}))
                    if name == 'current':
                        expected['sections']['someone.tuning'] = self.document['sections']['someone.tuning']
                    self.assertEqual(self.file.read_bytes(), canonical(expected))

    def test_archive_write_failure_keeps_the_twins_and_retries_on_the_next_save(self):
        stage, archive = self.song.with_suffix('.oxy.new'), self.song.with_suffix('.oxy.old')
        backup = self.song.with_suffix('.oxy.bak')
        current = canonical(self.document)
        stale = edited(self.document, project=binding(bytes(reversed(PROJECT))))
        for name, twin in (('current', current), ('stale', stale)):
            with self.subTest(binding=name):
                self.song.write_bytes(PROJECT)
                self.file.write_bytes(twin)
                stage.write_bytes(twin)
                for path in (archive, backup):
                    if path.exists():
                        path.unlink()
                failed = self.invoke(OPXY_TEST_CHANGED_PROJECT='1', OPXY_TEST_PROJECT_FAILURE='archive-write')
                self.assertIn('Project saved; companion save failed', failed.stderr)
                failed_save = self.song.read_bytes()
                self.assertNotEqual(failed_save, PROJECT)
                self.assertEqual(self.file.read_bytes(), twin)
                self.assertEqual(stage.read_bytes(), twin)
                self.assertFalse(archive.exists())
                self.assertFalse(backup.exists())
                run = self.invoke()
                self.assertEqual(run.stderr, '')
                retried = self.song.read_bytes()
                self.assertNotEqual(retried, failed_save)
                self.assertEqual(archive.read_bytes(), twin)
                self.assertFalse(stage.exists())
                self.assertFalse(backup.exists())
                # The first stock save advanced .xy, so neither twin still binds it.
                self.assertEqual(self.file.read_bytes(), companion(retried, SAVED, kept={'morph': b'stat\xff'}))

    def test_identical_twin_repair_is_blocked_by_a_distinct_stage_archive_or_backup(self):
        stage, archive = self.song.with_suffix('.oxy.new'), self.song.with_suffix('.oxy.old')
        backup = self.song.with_suffix('.oxy.bak')
        twin = canonical(self.document)
        stale = edited(self.document, project=binding(bytes(reversed(PROJECT))))
        other = json.loads(twin)
        other['sections']['someone.tuning'] = {'version': 1, 'scale': [0, 3, 7]}
        distinct = canonical(other)
        for name, staged, archived, backed in (
                ('distinct stage', distinct, None, None),
                ('conflicting archive', twin, distinct, None),
                ('backup', twin, None, stale)):
            with self.subTest(blocker=name):
                self.song.write_bytes(PROJECT)
                self.file.write_bytes(twin)
                stage.write_bytes(staged)
                for path, data in ((archive, archived), (backup, backed)):
                    if data is None:
                        if path.exists():
                            path.unlink()
                    else:
                        path.write_bytes(data)
                run = self.invoke(OPXY_TEST_CHANGED_PROJECT='1')
                self.assertIn('Project saved; companion save failed', run.stderr)
                self.assertNotEqual(self.song.read_bytes(), PROJECT)
                self.assertEqual(self.file.read_bytes(), twin)
                self.assertEqual(stage.read_bytes(), staged)
                for path, data in ((archive, archived), (backup, backed)):
                    if data is None:
                        self.assertFalse(path.exists())
                    else:
                        self.assertEqual(path.read_bytes(), data)

    def test_failed_recovery_keeps_the_stage_and_retries_only_while_it_matches(self):
        prior = self.file.read_bytes()
        stage = self.song.with_suffix('.oxy.new')
        for changed in (False, True):
            with self.subTest(changed=changed):
                self.song.write_bytes(PROJECT)
                self.file.write_bytes(prior)
                self.invoke(OPXY_TEST_PROJECT_FAILURE='publish-corrupt')
                new = stage.read_bytes()
                self.assertEqual(parse(new)['sections']['someone.tuning'], self.document['sections']['someone.tuning'])
                change = {'OPXY_TEST_CHANGED_PROJECT': '1'} if changed else {}
                again = self.invoke(OPXY_TEST_PROJECT_FAILURE='publish-write', **change)
                self.assertIn('Project saved; companion save failed', again.stderr)
                self.assertEqual(self.file.read_bytes(), prior)
                self.assertEqual(stage.read_bytes(), new)
                if changed:
                    self.assertEqual(self.invoke('read').stdout, '/0\n')
                    self.assertIn('Project saved; companion save failed', self.invoke(**change).stderr)
                    self.assertEqual(self.file.read_bytes(), prior)
                    self.assertEqual(stage.read_bytes(), new)
                    stage.unlink()
                else:
                    self.assertEqual(self.invoke('read').stdout, '73746174ff/5\n')
                    self.assertEqual(self.invoke().stderr, '')
                    self.assertEqual(self.file.read_bytes(), new)
                    self.assertFalse(stage.exists())

    def test_recovery_requires_a_whole_match_and_yields_to_a_matching_primary(self):
        stage = self.song.with_suffix('.oxy.new')
        match = self.file.read_bytes()
        stale = edited(self.document, project=binding(bytes(reversed(PROJECT))))
        stale_stage = edited(self.document, project=binding(PROJECT + b'!'))
        self.file.write_bytes(stale)
        for candidate in (stale_stage, match + b'{}', match.ljust(LIMIT + 1)):
            with self.subTest(size=len(candidate)):
                stage.write_bytes(candidate)
                self.assertEqual(self.invoke('inspect').stdout, 'engine 45 locks -\n/0\n')
                self.assertIn('Project saved; companion save failed', self.invoke().stderr)
                self.assertEqual(stage.read_bytes(), candidate)
                self.assertEqual(self.file.read_bytes(), stale)
                self.song.write_bytes(PROJECT)
        stage.write_bytes(match)
        backup = self.song.with_suffix('.oxy.bak')
        backup.write_bytes(stale)
        self.assertEqual(self.invoke('inspect').stdout, 'engine 45 locks -\n/0\n')
        self.assertIn('Project saved; companion save failed', self.invoke().stderr)
        self.assertEqual(backup.read_bytes(), stale)
        self.assertEqual(stage.read_bytes(), match)
        self.assertEqual(self.file.read_bytes(), stale)
        backup.unlink()
        self.song.write_bytes(PROJECT)
        self.assertEqual(self.invoke('inspect').stdout, 'engine 36 locks M\n6b/1\n')
        primary = companion(PROJECT, SAVED, kept={'morph': b'p'})
        self.file.write_bytes(primary)
        self.assertEqual(self.invoke('inspect').stdout, 'engine 45 locks -\n70/1\n')
        self.assertIn('Project saved; companion save failed', self.invoke().stderr)
        self.assertEqual(self.file.read_bytes(), primary)
        self.assertEqual(stage.read_bytes(), match)

    def test_stage_matching_only_the_next_project_is_not_published(self):
        prior = self.file.read_bytes()
        self.invoke(OPXY_TEST_PROJECT_FAILURE='publish-write')
        data = self.song.read_bytes()
        stage = self.song.with_suffix('.oxy.new')
        staged = stage.read_bytes()
        self.song.write_bytes(bytes(reversed(data)))
        self.assertEqual(self.invoke('read').stdout, '/0\n')
        self.assertIn('Project saved; companion save failed', self.invoke().stderr)
        self.assertEqual(self.song.read_bytes(), data)
        self.assertEqual(self.file.read_bytes(), prior)
        self.assertEqual(stage.read_bytes(), staged)

    def test_lone_stage_after_first_publication_failure_is_recoverable(self):
        self.file.unlink()
        self.assertIn('Project saved; companion save failed', self.invoke(OPXY_TEST_PROJECT_FAILURE='publish-write').stderr)
        self.assertFalse(self.file.exists())
        stage = self.song.with_suffix('.oxy.new')
        self.assertEqual(saved_numbers(parse(stage.read_bytes()), self.song.read_bytes()), SAVED)
        self.assertEqual(self.invoke('read').stdout, '73746174ff/5\n')
        self.assertEqual(self.invoke(OPXY_TEST_CHANGED_PROJECT='1').stderr, '')
        self.assertEqual(saved_numbers(parse(self.file.read_bytes()), self.song.read_bytes()), SAVED)
        self.assertFalse(stage.exists())

    def test_oversized_merge_is_not_a_license_to_drop_foreign_state(self):
        raw = raw_companion([], [('someone.data', '{"version":1,"payload":""}')])
        raw = raw.replace(b'"payload":""', b'"payload":"' + b'x' * (LIMIT - len(raw)) + b'"')
        self.assertEqual(len(raw), LIMIT)
        self.file.write_bytes(raw)
        self.assertIn('Project saved; companion save failed', self.invoke().stderr)
        self.assertEqual(self.file.read_bytes(), raw)

    def test_never_truncate_an_oversized_prior_file_or_a_lone_recovery_copy(self):
        prior = self.file.read_bytes()
        for suffix in ('.oxy.new', '.oxy.bak'):
            with self.subTest(suffix=suffix):
                self.song.write_bytes(PROJECT)
                pending = self.song.with_suffix(suffix)
                pending.write_bytes(b'pending recovery')
                self.assertIn('Project saved; companion save failed', self.invoke().stderr)
                self.assertEqual(pending.read_bytes(), b'pending recovery')
                self.assertEqual(self.file.read_bytes(), prior)
                pending.unlink()
        self.song.write_bytes(PROJECT)
        oversized = prior.ljust(LIMIT + 1)
        self.file.write_bytes(oversized)
        self.assertIn('Project saved; companion save failed', self.invoke().stderr)
        self.assertEqual(self.file.read_bytes(), oversized)

    def test_interrupted_or_failed_restore_leaves_both_verified_copies_and_blocks_retry(self):
        prior = self.file.read_bytes()
        for failure in ('interrupted', 'failed-restore'):
            with self.subTest(failure=failure):
                self.song.write_bytes(PROJECT)
                self.file.write_bytes(prior)
                run = subprocess.run([str(self.writer), str(self.song), '1'], capture_output=True, text=True,
                                     env=dict(os.environ, OPXY_TEST_PROJECT_FAILURE=failure), timeout=10)
                self.assertEqual(run.returncode, 17 if failure == 'interrupted' else 0)
                backup, stage = (self.song.with_suffix(suffix) for suffix in ('.oxy.bak', '.oxy.new'))
                self.assertEqual(backup.read_bytes(), prior)
                new = stage.read_bytes()
                self.assertEqual(saved_numbers(parse(new), self.song.read_bytes()), SAVED)
                self.assertIn('Project saved; companion save failed', self.invoke().stderr)
                self.assertEqual(backup.read_bytes(), prior)
                self.assertEqual(stage.read_bytes(), new)
                # Recovery does not depend on any in-memory state of the interrupted process.
                stage.replace(self.file)
                self.assertEqual(self.invoke('read').stdout, '73746174ff/5\n')
                backup.unlink()


# The reader fixture's firmware (tests/fixtures/project_load.cpp): what each machine is here.
HERE = {'fm2op': {'engine': 35, 'page': 60}, 'karplus': {'engine': 41, 'page': 90},
        'macroosc': {'engine': 36, 'page': 61}, 'pingpong': {'effect': 40, 'page': 21},
        'ringmod': {'effect': 36, 'page': 21}}
# Saved patterns by track: instrument tracks 0-7 and the CV track 11 hold engines, sends
# 14 and 15 effects, the other aux tracks no machine. 36 is karplus's old engine and
# ringmod's effect here.
TRACKS = {0: [36, 35, 18, 41, 50], 7: [36], 9: [36, 35], 11: [36, 18], 14: [40, 36, 5], 15: [36]}
PRISM, NO_EFFECT = FALLBACK['engine'], FALLBACK['effect']


def reference(raw, data, tracks):
    """What tooling/projects.py makes of the project's numbers: a missing machine, or a
    number two listed machines claim, becomes stock's fallback for the track."""
    try:
        saved = saved_numbers(parse(raw), data)
    except ValueError:
        saved = None
    if saved is None:
        return tracks
    table = translation(saved, HERE)
    slot = lambda track: 'engine' if track < 14 else 'effect'
    return {t: [n if (8 <= t < 14 and t != 11) or (slot(t), n) not in table else
                FALLBACK[slot(t)] if table[(slot(t), n)] is None else table[(slot(t), n)] for n in numbers]
            for t, numbers in tracks.items()}


def machines_section(machines, profile=None):
    """An open-xy.machines section's text: `machines` as (ID, value text) pairs, kept in
    order and repeated as given, which json.dumps cannot write."""
    listed = ', '.join(f'"{name}": {value}' for name, value in machines)
    return '{"version": 1, "profile": "%s", "machines": {%s}}' % (profile or config()['id'], listed)


def raw_companion(machines, sections=None, data=PROJECT):
    """A companion for `data` whose machines section lists `machines`, then `sections`
    as (name, value text) pairs."""
    members = [(MACHINES, machines_section(machines))] + list(sections or ())
    listed = ', '.join(f'"{name}": {value}' for name, value in members)
    return ('{"format": "open-xy-project", "version": 1, "project": %s, "sections": {%s}}' %
            (json.dumps(binding(data)), listed)).encode()


class FirmwareReader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_sample_services import HOST_CXX
        if not HOST_CXX:
            raise unittest.SkipTest('No working host C++ compiler (set OPXY_TEST_HOST_CXX)')
        cls.folder = tempfile.TemporaryDirectory(prefix='companion-reader-')
        cls.reader = host_writer(Path(cls.folder.name), 'project_load.cpp')

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def load(self, raw, data=PROJECT, tracks=TRACKS, result=1, project=PROJECT):
        """The tracks after the firmware loads `project` beside companion bytes `raw`."""
        with tempfile.TemporaryDirectory(prefix='companion-') as directory:
            song = Path(directory) / 'song.xy'
            song.write_bytes(project)
            if raw is not None:
                (Path(directory) / 'song.oxy').write_bytes(raw)
            specs = [f"{t}:{','.join(map(str, n))}" for t, n in tracks.items()]
            run = subprocess.run([str(self.reader), str(song), str(result), *specs], capture_output=True, text=True,
                                 timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        return {int(t): [int(n) for n in numbers.split(',')]
                for t, numbers in (line.split(':') for line in run.stdout.split())}

    def check(self, raw, expected, **kwargs):
        loaded = self.load(raw, **kwargs)
        self.assertEqual(loaded, expected)
        self.assertEqual(loaded, reference(raw, PROJECT, kwargs.get('tracks', TRACKS)), 'tooling/projects.py agrees')

    def test_maps_listed_numbers_by_machine_id_per_track_kind(self):
        self.check(companion(PROJECT, SAVED), {
            0: [41, PRISM, 18, 41, 50],       # karplus renumbered; timestretch missing, its 35 now fm2op's
            7: [41],                            # every instrument track
            9: [36, 35],                        # the other aux tracks hold no machine
            11: [41, 18],                       # the CV track: a machine per pattern, or CV (18)
            14: [40, 36, 5],                    # pingpong kept; effect 36 is not karplus's engine 36
            15: [36]})

    def test_numbers_trade_places_at_once(self):
        saved = {'fm2op': {'engine': 41, 'page': 60}, 'karplus': {'engine': 35, 'page': 90},
                 'pingpong': {'effect': 36, 'page': 21}, 'ringmod': {'effect': 40, 'page': 21}}
        self.check(companion(PROJECT, saved), {0: [35, 41], 14: [36, 40]}, tracks={0: [41, 35], 14: [40, 36]})

    def test_missing_machines_fall_back_and_never_open_another(self):
        saved = {'gone': {'engine': 50, 'page': 99},       # free here
                 'macroosc': {'engine': 37, 'page': 61},
                 'skipped': {'engine': 38, 'page': 98},    # in this kit but left out
                 'pingpong': {'engine': 39, 'page': 21},   # an effect here
                 'ringmod': {'effect': 40, 'page': 21}}    # 40 is pingpong's here
        self.check(companion(PROJECT, saved), {0: [PRISM, 36, PRISM, PRISM], 14: [36]},
                   tracks={0: [50, 37, 38, 39], 14: [40]})

    def test_two_machines_at_one_number_trust_neither(self):
        raw = companion(PROJECT, SAVED).replace(b'"engine": 35', b'"engine": 36')
        self.check(raw, {0: [PRISM, 35], 14: [40]}, tracks={0: [36, 35], 14: [40]})
        # Engines and effects alike, whether or not each machine is here.
        saved = {'karplus': {'engine': 36, 'page': 84}, 'twin': {'engine': 36, 'page': 85},
                 'pingpong': {'effect': 40, 'page': 21}, 'ringmod': {'effect': 40, 'page': 21}}
        self.check(companion(PROJECT, saved), {0: [PRISM], 14: [NO_EFFECT]}, tracks={0: [36], 14: [40]})

    def test_a_repeated_key_counts_once_its_last_value_deciding(self):
        engine = lambda n, page=84: '{"engine": %s, "page": %s}' % (n, page)
        cases = {
            'a machine listed again': ([('karplus', engine(36)), ('karplus', engine(37))], None),
            'an invalid entry replaced': ([('karplus', '5'), ('karplus', engine(37))], None),
            'a valid entry replaced by an invalid one': ([('karplus', engine(37)), ('karplus', engine(1.5))], None),
            'a field given twice': ([('karplus', '{"engine": 1.5, "engine": 37, "page": 84}')], None),
            'a claim withdrawn': ([('karplus', engine(36)), ('twin', engine(36)), ('twin', engine(37))], None),
            'a claim added': ([('karplus', engine(37)), ('twin', engine(38)), ('twin', engine(37))], None),
            'an invalid section replaced': ([('karplus', engine(37))], [('a.b', '{}'), ('a.b', '{"version": 1}')]),
            'a valid section replaced by an invalid one': ([('karplus', engine(37))],
                                                         [('a.b', '{"version": 1}'), ('a.b', '[]')]),
            'the machines section given twice': ([('karplus', engine(36))],
                                                 [(MACHINES, machines_section([('karplus', engine(37))]))]),
        }
        tracks = {0: [36, 37, 38]}
        expected = {'a machine listed again': {0: [36, 41, 38]},
                    'an invalid entry replaced': {0: [36, 41, 38]},
                    'a valid entry replaced by an invalid one': tracks,
                    'a field given twice': {0: [36, 41, 38]},
                    'a claim withdrawn': {0: [41, PRISM, 38]},
                    'a claim added': {0: [36, PRISM, 38]},
                    'an invalid section replaced': {0: [36, 41, 38]},
                    'a valid section replaced by an invalid one': tracks,
                    'the machines section given twice': {0: [36, 41, 38]}}
        for name, (machines, sections) in cases.items():
            with self.subTest(name):
                self.check(raw_companion(machines, sections), expected[name], tracks=tracks)
        # Only the last sections object counts, and the last binding.
        raw = raw_companion([('karplus', engine(37))]).decode()
        self.check(('{"sections": {}, ' + raw[1:]).encode(), {0: [36, 41, 38]}, tracks=tracks)
        self.check((raw[:-1] + ', "sections": {}}').encode(), tracks, tracks=tracks)
        self.check((raw[:-1] + ', "project": {"bytes": 1, "crc32": "00000000"}}').encode(), tracks, tracks=tracks)

    def test_both_readers_use_one_machine_id_rule_and_limit(self):
        tracks = {0: [36, 50]}
        listed = lambda *names: [(name, '{"engine": 50, "page": 99}') for name in names]
        for names, expected in (((), {0: [36, 50]}),
                                (('int', 'prism', 'sdk_x', 'a', 'a_2345678901234'), {0: [36, PRISM]}),
                                (('Karplus',), tracks), (('a23456789012345x',), tracks), (('_a',), tracks),
                                (('caf\\u00e9',), tracks), (('9lives',), tracks), (('',), tracks)):
            with self.subTest(names=names):
                self.check(raw_companion(listed(*names)), expected, tracks=tracks)
        many = [(f'm{i}', '{"engine": 99, "page": 99}') for i in range(MACHINE_LIMIT - 1)]
        karplus = ('karplus', '{"engine": 36, "page": 84}')
        self.check(raw_companion(many + [karplus, ('m0', '{"engine": 98, "page": 1}')]), {0: [41, 50]}, tracks=tracks)
        self.check(raw_companion(many + [karplus, ('m', '{"engine": 99, "page": 1}')]), tracks, tracks=tracks)

    def test_numbers_beyond_the_records_are_never_mapped(self):
        tracks = {0: [36, 0, 62]}
        machines = [('karplus', '{"engine": -36, "page": 84}'), ('fm2op', '{"engine": -0, "page": 60}'),
                    ('macroosc', '{"engine": 256, "page": 61}'), ('gone', '{"engine": 62, "page": 61}')]
        self.check(raw_companion(machines), {0: [36, 35, PRISM]}, tracks=tracks)

    def test_numbers_above_the_stock_imm7_bound_are_mapped(self):
        # The relocated engine table runs to 256: a machine numbered past 63 there that
        # this firmware lacks falls back like any other.
        tracks = {0: [36, 200, 255]}
        machines = [('karplus', '{"engine": 36, "page": 84}'), ('high', '{"engine": 200, "page": 200}'),
                    ('top', '{"engine": 255, "page": 255}')]
        self.check(raw_companion(machines), {0: [41, PRISM, PRISM]}, tracks=tracks)

    def test_any_json_form_reads_the_same(self):
        document = json.loads(companion(PROJECT, SAVED))
        document['later'] = [1, {'nested': [True, None, -2.5e3]}]
        document['sections']['someone.tuning'] = {'version': 3, 'scale': [0, 2, 4], 'name': 'café \U0001d11e'}
        compact = json.dumps(dict(reversed(list(document.items()))), separators=(',', ':'), ensure_ascii=True)
        compact = compact.replace('open-xy-project', 'open-xy-pr\\u006fject')
        expected = self.load(companion(PROJECT, SAVED))
        # Lone surrogate halves, kept as Python keeps them, whatever escape follows.
        lone = compact[:-1] + r', "lone": "\ud800\n\udbff\ud800\udc00x\udc00\ud800\"\ud800"}'
        for raw in (compact.encode(), json.dumps(document, ensure_ascii=False, indent='\t').encode('utf-8'),
                    b'\r\n ' + compact.encode() + b' \n', lone.encode()):
            with self.subTest(raw=raw[:40]):
                self.check(raw, expected)

    def test_a_companion_that_does_not_apply_leaves_the_project_as_saved(self):
        document = json.loads(companion(PROJECT, SAVED))
        machines = document['sections'][MACHINES]
        cases = {
            'binding: project saved since': companion(PROJECT + b'!', SAVED),
            'binding: same size, other bytes': companion(bytes(reversed(PROJECT)), SAVED),
            'newer envelope': edited(document, version=2),
            'newer section': edited(document, sections={MACHINES: dict(machines, version=2)}),
            'other profile': companion(PROJECT, SAVED, profile='opxy-9.9.9'),
            'other format': edited(document, format='other'),
            'no binding': json.dumps({k: v for k, v in document.items() if k != 'project'}).encode(),
            'uppercase crc': edited(document, project={'bytes': len(PROJECT), 'crc32': document['project']['crc32'].upper()}),
            'float bytes': edited(document, project={'bytes': float(len(PROJECT)), 'crc32': document['project']['crc32']}),
            'bad section name': edited(document, sections=dict(document['sections'], Bad={'version': 1})),
            'section without version': edited(document, sections=dict(document['sections'], **{'a.b': {}})),
            'machine with a float': edited(document, sections={MACHINES: dict(machines, machines={'karplus': {'engine': 41.0, 'page': 90}})}),
            'machine without page': edited(document, sections={MACHINES: dict(machines, machines={'karplus': {'engine': 41}})}),
            'truncated': companion(PROJECT, SAVED)[:-3],
            'trailing data': companion(PROJECT, SAVED) + b'{}',
            'invalid utf-8': companion(PROJECT, SAVED).replace(b'"version": 1\n}', b'"version": 1, "x": "\xc0\xaf"\n}'),
            'over 64 KiB': companion(PROJECT, SAVED) + b' ' * LIMIT,
            'NaN': edited(document, later=float('nan')),
            'Infinity': edited(document, later=[float('-inf'), float('inf')]),
            'a lone high half before an invalid escape':
                companion(PROJECT, SAVED).replace(b'"version": 1\n}', b'"version": 1, "x": "\\ud800\\q"\n}'),
            'empty': b'',
        }
        for name, raw in cases.items():
            with self.subTest(name):
                self.check(raw, TRACKS)

    def test_exactly_64_kib_is_read(self):
        raw = companion(PROJECT, SAVED)
        raw += b' ' * (LIMIT - len(raw))
        self.check(raw, self.load(companion(PROJECT, SAVED)))

    def test_no_companion_or_a_failed_load_changes_nothing(self):
        self.assertEqual(self.load(None), TRACKS)
        self.assertEqual(self.load(companion(PROJECT, SAVED), result=0), TRACKS)

    def test_every_load_reaches_the_reader_through_one_reviewed_call(self):
        hooks = [p for p in config()['patches'] if p.get('symbol') == 'sdk_project_load']
        self.assertEqual([(p['address'], p['file_offset'], p['before'], p['call']) for p in hooks],
                         [('0x8d58913e', '0x1c039a', '00e3e984', True)])


class EffectNumbersGivenUp(unittest.TestCase):
    """Earlier SDKs gave engines effect numbers; a layout now lets those go (tooling.machines
    number_layout). A project an earlier firmware saved reopens with its machines on the
    firmware built from that firmware's layout, through the companion the earlier one wrote."""

    def test_a_project_saved_before_the_move_opens_with_the_same_machines(self):
        from test_sample_services import HOST_CXX
        from tooling.machines import FIXED_NUMBERS, number_layout
        if not HOST_CXX:
            self.skipTest('No working host C++ compiler (set OPXY_TEST_HOST_CXX)')
        rules = config()['identities']
        fixed = [(name, None, identity) for name, identity in FIXED_NUMBERS.items()]
        # The earlier firmware's layout.json, and the machines its companion lists: two synths
        # and a sample engine at effect numbers, one since dropped, and others outside them.
        earlier = {'bells': {'engine': 52, 'page': 130}, 'drone': {'engine': 40, 'page': 120},
                   'echo': {'effect': 23, 'page': 21}, 'fm2op': {'engine': 34, 'page': 82},
                   'gone': {'engine': 41, 'page': 140}, 'keys': {'engine': 45, 'page': 2},
                   'pad': {'engine': 98, 'page': 248}}
        # This build: the same machines less the dropped one, and an effect asking for drone's old
        # number, as an SDK 1.4 effect may.
        machines = [('bells', 'synth', {'engine': None, 'page': None}), ('drone', 'synth', {'engine': None, 'page': None}),
                    ('echo', 'effect', {'effect': None, 'page': 21}), ('fm2op', 'synth', {'engine': None, 'page': None}),
                    ('keys', 'sample', {'engine': None, 'page': 2}), ('pad', 'synth', {'engine': None, 'page': None}),
                    ('shimmer', 'effect', {'effect': 40, 'page': 21})]
        now = number_layout(rules, fixed, earlier, machines)
        for name in ('bells', 'drone', 'keys', 'gone'):
            self.assertEqual(now[name]['page'], earlier[name]['page'], name)
            self.assertNotIn(now[name]['engine'], rules['effects'], name)
        for name in ('echo', 'fm2op', 'pad'):
            self.assertEqual(now[name], earlier[name], name)
        self.assertEqual(now['shimmer'], {'effect': 40, 'page': 21})
        here = {name: now[name] for name, _kind, _requested in machines}
        rows = ''.join('{"%s", number(%d), number(%d), %s},\n' % (name, n.get('engine', n.get('effect')), n['page'],
                                                                  'true' if 'effect' in n else 'false')
                       for name, n in sorted(here.items()))
        # Instrument tracks and the CV track hold engines, sends effects (FirmwareReader).
        tracks = {0: [52, 40, 98, 34, 45, 41], 11: [40, 18], 14: [23, 40]}
        expected = {0: [here['bells']['engine'], here['drone']['engine'], 98, 34, here['keys']['engine'], PRISM],
                    11: [here['drone']['engine'], 18],
                    # Effect 40 was no machine's on the earlier firmware: a send never held it.
                    14: [23, 40]}
        with tempfile.TemporaryDirectory(prefix='companion-moved-') as directory:
            folder = Path(directory)
            (folder / 'rows.hpp').write_text(rows, encoding='utf-8')
            reader = host_writer(folder, 'project_load.cpp', ['-DCOMPANION_ROWS=<rows.hpp>'])
            song = folder / 'song.xy'
            song.write_bytes(PROJECT)
            (folder / 'song.oxy').write_bytes(companion(PROJECT, earlier))
            run = subprocess.run([str(reader), str(song), '1', *[f"{t}:{','.join(map(str, n))}" for t, n in tracks.items()]],
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        loaded = {int(t): [int(n) for n in numbers.split(',')]
                  for t, numbers in (line.split(':') for line in run.stdout.split())}
        self.assertEqual(loaded, expected)
        # tooling/projects.py, the reference reader, agrees.
        table = translation(earlier, here)
        slot = lambda track: 'engine' if track < 14 else 'effect'
        self.assertEqual({t: [n if (slot(t), n) not in table else FALLBACK[slot(t)] if table[(slot(t), n)] is None
                              else table[(slot(t), n)] for n in numbers] for t, numbers in tracks.items()}, expected)


if __name__ == '__main__':
    unittest.main()
