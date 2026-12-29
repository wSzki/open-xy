"""Deploy the requested set or fail. Only browser analysis may use a subset."""
from dataclasses import replace
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tooling import native
from tooling.formats import elf32
from machine_fixtures import fixture_entries
from off_path_code import toolchain

FM, MACRO, BIG, SMALL = (SimpleNamespace(id=i) for i in ('fm2op', 'macroosc', 'big', 'small'))
PAGE, MASTER = (SimpleNamespace(id=i) for i in ('page', 'master'))


def linked(machines, too_big, extensions=(), *, browser_fit=True):
    """linked_machines with GNU ld replaced: a selection overflows when too_big says so.
    Each call lists its machines, then its extensions as 'extension:<id>'."""
    calls = []
    collection = native.Collection(machines, extensions)

    def link(_directory, _tools, _profile, _definitions, machines_, selected, name='module', runtime_members=(),
             chosen_extensions=None):
        chosen = native.extensions_of(native.subset(machines_, selected, chosen_extensions))
        ids = [m.id for m in selected] + ['extension:' + e.id for e in chosen]
        calls.append((ids, name))
        return '2100.0 of 2032 KiB' if too_big(ids) else None
    with patch.object(native, 'link', link):
        (result, _overflow) = native.linked_machines(Path('unused'), {}, {}, collection, {}, browser_fit=browser_fit)
        return result, calls


class LinkedMachines(unittest.TestCase):
    def test_a_collection_that_fits_links_everything_once(self):
        machines = [FM, MACRO, BIG, SMALL]
        result, calls = linked(machines, lambda ids: False, browser_fit=False)
        self.assertEqual(result, machines)
        self.assertEqual(calls, [(['fm2op', 'macroosc', 'big', 'small'], 'module')])

    def test_native_never_replaces_requested_machines_with_an_official_subset(self):
        with self.assertRaisesRegex(ValueError, '2100.0 of 2032 KiB.*omitted.*fm2op, big, macroosc, small'):
            linked([FM, BIG, MACRO, SMALL], lambda ids: len(ids) == 4, browser_fit=False)

    def test_browser_analysis_may_link_the_official_machines_once_each_other_fits_beside_them(self):
        result, calls = linked([FM, BIG, MACRO, SMALL], lambda ids: len(ids) == 4)
        self.assertEqual(result, [FM, MACRO])
        self.assertEqual(calls[1:], [(['fm2op', 'big', 'macroosc'], 'fit'), (['fm2op', 'macroosc', 'small'], 'fit'),
                                     (['fm2op', 'macroosc'], 'module')])

    def test_a_machine_too_big_beside_the_official_ones_fails_by_name(self):
        with self.assertRaisesRegex(ValueError, 'big does not fit beside the official machines, 2100.0 of 2032 KiB'):
            linked([FM, MACRO, BIG, SMALL], lambda ids: 'big' in ids)

    def test_each_machine_and_each_extension_fits_beside_the_official_machines_alone(self):
        # Extensions are chosen like machines: a big machine needn't fit beside them.
        result, calls = linked([FM, MACRO, BIG], lambda ids: len(ids) > 4, [PAGE, MASTER])
        self.assertEqual(list(result), [FM, MACRO])
        self.assertEqual(list(result.extensions), [PAGE, MASTER])
        self.assertEqual(calls[1:], [(['fm2op', 'macroosc', 'big'], 'fit'),
                                     (['fm2op', 'macroosc', 'extension:page'], 'fit'),
                                     (['fm2op', 'macroosc', 'extension:master'], 'fit'),
                                     (['fm2op', 'macroosc', 'extension:page', 'extension:master'], 'module')])

    def test_an_extension_too_big_beside_the_official_ones_fails_by_name(self):
        with self.assertRaisesRegex(ValueError, 'The page extension does not fit beside the official machines'):
            linked([FM, MACRO, SMALL], lambda ids: 'extension:page' in ids, [PAGE])

    def test_official_machines_alone_with_extensions_may_still_overflow_together(self):
        with self.assertRaisesRegex(ValueError, 'The official machines and the extensions exceed'):
            linked([FM, MACRO], lambda ids: len(ids) == 4, [PAGE, MASTER])

    def test_a_collection_without_official_machines_must_fit_at_once(self):
        with self.assertRaisesRegex(ValueError, 'Machines exceed the shared module memory, 2100.0 of 2032 KiB'):
            linked([BIG, SMALL], lambda ids: len(ids) == 2)

    @unittest.skipUnless(toolchain(), 'Set OPXY_TEST_COMPILER to the pinned Blackfin toolchain')
    def test_native_link_at_the_reservation_and_one_word_over(self):
        # The real script, objects and generated table, without compiling a full
        # firmware. BSS uses no file bytes and can hit the exact memory boundary.
        profile, machines, definitions = native.configuration(fixture_entries('probesynth', 'probesources', 'probefx'))
        machines[0] = replace(machines[0], id='fm2op')
        definitions.update(native.machine_numbers(machines[0]))
        tools = native.tool_paths(toolchain() / 'bin')
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)

            def assemble(obj, text):
                source = obj.with_suffix('.s')
                source.write_text(text + '\n', encoding='utf-8')
                native.assemble_unit(tools['as'], source, obj)

            empty = root / 'empty.o'
            assemble(empty, '.text')
            for name, owner, step in native.plan(machines, profile):
                obj = root / name
                obj.parent.mkdir(exist_ok=True)
                if step != 'record':
                    shutil.copyfile(empty, obj)
                    continue
                symbol = native.records.symbol(owner)
                assemble(obj, f'.section .rodata\n.global {symbol}\n{symbol}:\n.long 1')
            voice = root / 'fm2op/voice.o'
            entry = '.text\n.global extensions_synth_exit\nextensions_synth_exit:\n nop;'
            assemble(voice, entry)
            args = root, tools, profile, machines, definitions
            native.linked_machines(*args)
            limit = native.module_bytes(profile)

            def size():
                symbols = elf32((root / 'module.elf').read_bytes())[1]
                return symbols['__extensions_module_end']['value'] - profile['module_base']

            space = limit - size()
            assemble(voice, entry + f'\n.section .bss\n.space {space}')
            complete, overflow = native.linked_machines(*args)
            self.assertEqual((complete, overflow, size()), (machines, None, limit))
            assemble(voice, entry + f'\n.section .bss\n.space {space + 4}')
            with self.assertRaisesRegex(ValueError, f'{limit + 4}/{limit} bytes.*fm2op, probesources, probefx'):
                native.linked_machines(*args)
            subset, overflow = native.linked_machines(*args, browser_fit=True)
            self.assertEqual([m.id for m in subset], ['fm2op'])
            self.assertIn(f'{limit + 4}/{limit} bytes', overflow)
            self.assertLess(size(), limit)



class AbsentExtensions(unittest.TestCase):
    def test_an_unchosen_extensions_accessors_resolve_to_kit_absent_as_in_the_builder(self):
        page = SimpleNamespace(id='page', master_processor=None)
        master = SimpleNamespace(id='master', master_processor={'artwork': 'a.svg'})
        self.assertEqual(native.absent_extension_symbols(page), {'sdk_extension_page_hooks': 'kit_absent'})
        self.assertEqual(native.absent_extension_symbols(master), dict.fromkeys(
            ('sdk_extension_master_hooks', 'sdk_extension_master_processor', 'sdk_extension_master_panel'), 'kit_absent'))

    def test_a_subset_keeps_every_extension_unless_told_which(self):
        collection = native.Collection([FM, BIG], [PAGE, MASTER])
        self.assertEqual(native.subset(collection, [FM]).extensions, (PAGE, MASTER))
        self.assertEqual(native.subset(collection, [FM], (MASTER,)).extensions, (MASTER,))
        self.assertEqual(native.subset(collection, [FM], ()).extensions, ())


if __name__ == '__main__':
    unittest.main()
