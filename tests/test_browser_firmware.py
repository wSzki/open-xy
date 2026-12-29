"""The independent release checker honors selected extension services and settings."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tooling.formats import sha
from tooling.pipeline import config, save_json
from tools import check_browser_firmware as release


class BrowserFirmware(unittest.TestCase):
    def test_an_explicit_fit_reference_is_not_a_native_package(self):
        machines = [SimpleNamespace(id=n) for n in ('fm2op', 'custom')]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source'
            (source / 'analysis').mkdir(parents=True)
            firmware = root / 'selection.ldr'
            firmware.write_bytes(b'checked reference bytes')
            report = dict(status='browser-fit-only', requested=['fm2op', 'custom'], linked=['fm2op'],
                          omitted=['custom'], overflow='2080772/2080768 bytes', profiling=True)
            save_json(source / 'analysis/compile-report.json', report)
            save_json(source / 'browser-fit.json', dict(report, os_sha256=sha(firmware.read_bytes())))
            fit = release.browser_reference(source)
            release.check_reference(source, fit, machines, ['fm2op'], firmware)
            firmware.write_bytes(b'wrong image')
            with self.assertRaisesRegex(ValueError, 'fit reference'):
                release.check_reference(source, fit, machines, ['fm2op'], firmware)
            (source / 'candidate').mkdir()
            with self.assertRaisesRegex(ValueError, 'cannot contain a native deployment'):
                release.browser_reference(source)
            (source / 'browser-fit.json').unlink()
            save_json(source / 'manifest.json', dict(profiling=True))
            (source / 'candidate/os.ldr').write_bytes(firmware.read_bytes())
            with self.assertRaisesRegex(ValueError, 'complete native package'):
                release.check_reference(source, release.browser_reference(source), machines, ['fm2op'], firmware)
            release.check_reference(source, None, machines, ['fm2op', 'custom'], firmware)

    def test_drumline_services_apply_only_when_its_extension_is_selected(self):
        kit = {'profile': config(), 'machines': [{'id': 'synth', 'kind': 'synth'}],
               'extensions': [{'id': 'drumline_page', 'drumline_page': {'label': 'Drumline'}}]}
        result = {'selected': ['synth'], 'extensions': []}
        self.assertEqual(release.selection_services(kit, result), set())
        result['extensions'] = ['drumline_page']
        self.assertEqual(release.selection_services(kit, result),
                         {'extensions', 'samples', 'drums', 'octaves', 'mixer', 'drum_sends', 'track_call', 'drum_locks', 'drumline'})
        self.assertEqual(release.selection_settings(kit, result), {})

    def test_expanded_firmware_uses_selected_extension_settings_in_both_modes(self):
        kit = {'profile': config(), 'machines': [], 'extensions': [
            {'id': 'chosen', 'linked': False, 'settings': {'release_floor': {'value': 12}}},
            {'id': 'unused', 'linked': False, 'settings': {'release_floor': {'value': 24}}}]}
        result = {'name': 'selection', 'selected': [], 'extensions': ['chosen']}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            reference = directory / 'reference'
            reference.mkdir()
            (reference / 'selections-expanded.json').write_text(json.dumps([result]))
            for suffix in ('.ldr', '.profiling-off.ldr'):
                (reference / ('selection' + suffix)).write_bytes(b'fixture')
            with patch.object(release, 'check_module', return_value=(b'module', {})), \
                    patch.object(release, 'check_numbers'), \
                    patch.object(release, 'assembled', return_value=b'fixture') as assembled:
                self.assertEqual(release.check_expanded(directory, kit, b'stock', b'label'), 1)
            self.assertEqual([(call.args[5], call.args[6]) for call in assembled.call_args_list],
                             [(True, {'release_floor': 12}), (False, {'release_floor': 12})])

    def test_a_shared_hook_enters_the_handler_of_its_active_service(self):
        """A hook several services share enters the handler the builder links for the active one
        (tooling.firmware.hook_symbol), not always its default `symbol`: the track call hook of a
        selection with a track stage but no drum sends links only the stage's handler."""
        hook = next(p for p in config()['patches'] if p['kind'] == 'hook' and p.get('service') == 'track_call')
        site = int(hook['address'], 16)
        handlers = {symbol: site + 0x100 * (i + 1) for i, symbol in enumerate(hook['symbols'].values())}
        for service, symbol in hook['symbols'].items():
            with patch.object(release, 'assemble', return_value=b'') as assemble:
                release.assembled(b'stock', b'module', {symbol: {'value': handlers[symbol]}},
                                  {'patches': [hook]}, {hook['service'], service}, True)
            self.assertEqual(assemble.call_args.args[2]['patches'][0]['after'],
                             release.hook_instruction(hook, handlers[symbol]).hex())
        with patch.object(release, 'assemble', return_value=b'') as assemble:
            release.assembled(b'stock', b'module', {s: {'value': v} for s, v in handlers.items()},
                              {'patches': [hook]}, {hook['service'], *hook['symbols']}, True)
        first = next(iter(hook['symbols'].values()))
        self.assertEqual(assemble.call_args.args[2]['patches'][0]['after'],
                         release.hook_instruction(hook, handlers[first]).hex())


if __name__ == '__main__':
    unittest.main()
