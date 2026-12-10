import importlib.util
from pathlib import Path
import unittest

TOOL = Path(__file__).resolve().parents[1] / 'tools/validate-init.py'


class InitValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tool = None
        if TOOL.exists():
            spec = importlib.util.spec_from_file_location('validate_init', TOOL)
            cls.tool = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.tool)

    def module(self):
        self.assertIsNotNone(self.tool, 'init validator is not implemented')
        return self.tool

    def test_aidl_service_syntax_rejects_pseudo_hidl_name(self):
        t = self.module()
        parsed = t.parse_init('service g /vendor/bin/g\n    interface android.hardware.gatekeeper-V1::IGatekeeper default\n', 'init.g.rc')
        self.assertTrue(any('interface' in e for e in parsed['errors']))
        parsed = t.parse_init('service g /vendor/bin/g\n    interface aidl android.hardware.gatekeeper.IGatekeeper/default\n', 'init.g.rc')
        self.assertEqual(parsed['errors'], [])

    def test_symbolic_chmod_is_rejected(self):
        t = self.module()
        result = t.parse_init('on boot\n    chmod a+x /config/g1\n', 'init.usb.rc')
        self.assertTrue(any('chmod' in e for e in result['errors']))

    def test_continued_daemon_arguments_remain_in_service_header(self):
        t = self.module()
        parsed = t.parse_init('service m /vendor/bin/m \\\n    -r /vendor/app/mcRegistry/a.drbin\n    disabled\n', 'init.tee.rc')
        self.assertEqual(parsed['services']['m']['argv'], ['/vendor/bin/m', '-r', '/vendor/app/mcRegistry/a.drbin'])
        self.assertTrue(parsed['services']['m']['disabled'])

    def test_duplicate_services_and_missing_start_are_reported(self):
        t = self.module()
        files = {'a.rc': 'service m /vendor/bin/m\n',
                 'b.rc': 'service m /vendor/bin/m\non boot\n    start absent\n'}
        report = t.analyze(files, external_services=set())
        self.assertTrue(any('duplicate service' in e for e in report['errors']))
        self.assertTrue(any('absent' in e for e in report['errors']))

    def test_ready_property_and_binder_gate_hal_start(self):
        t = self.module()
        files = {'a.rc': 'service g /vendor/bin/g\n    disabled\non property:ro.vendor.trustonic.ready=true && property:servicemanager.ready=true\n    start g\n'}
        report = t.analyze(files, external_services=set())
        self.assertEqual(t.starts_for(report, {'ro.vendor.trustonic.ready': 'false', 'servicemanager.ready': 'true'}), [])
        self.assertEqual(t.starts_for(report, {'ro.vendor.trustonic.ready': 'true', 'servicemanager.ready': 'true'}), ['g'])

    def test_device_tree_init_has_no_unresolved_service_or_syntax_errors(self):
        report = self.module().validate_tree(TOOL.parents[1])
        self.assertEqual(report['errors'], [])

    def test_crypto_services_wait_for_tee_and_binder_and_stay_available(self):
        t = self.module()
        report = t.validate_tree(TOOL.parents[1])
        crypto = {'gatekeeper-1-0', 'keymint-3-0', 'tee-1-1', 'keystore2'}
        props = {'ro.vendor.trustonic.ready': 'false', 'servicemanager.ready': 'true',
                 'hwservicemanager.ready': 'true', 'vendor.recovery.tee_fs_configured': '1'}
        self.assertFalse(crypto & set(t.starts_for(report, props)))
        props['ro.vendor.trustonic.ready'] = 'true'
        self.assertEqual(crypto & set(t.starts_for(report, props)), crypto)
        for name in crypto: self.assertTrue(report['services'][name]['disabled'], name)
        self.assertFalse(any(command[0] == 'export' and command[1] == 'LD_LIBRARY_PATH'
                             for action in report['actions'] for command in action['commands']))
        done = [a for a in report['actions'] if 'property:twrp.decrypt.done=true' in a['trigger']]
        self.assertFalse(any(c[0] == 'stop' and c[1] in crypto | {'mobicore'} for a in done for c in a['commands']))

    def test_usb_function_bindings_match_requested_mode_and_readiness(self):
        report = self.module().validate_tree(TOOL.parents[1])
        for action in report['actions']:
            for command in action['commands']:
                if command[0] == 'symlink' and '/functions/ffs.' in command[1]:
                    function = command[1].rsplit('.', 1)[-1]
                    if function == 'fastboot': self.assertIn('property:sys.usb.config=fastboot', action['trigger'])
                    if function == 'mtp': self.assertIn('property:sys.usb.ffs.mtp.ready=1', action['trigger'])
                self.assertFalse(any('mtp.gs0' in word for word in command))

    def test_metadata_and_data_flags_match_live_fbe_layout(self):
        root = TOOL.parents[1] / 'recovery/root'
        for rel in ['first_stage_ramdisk/fstab.mt6897', 'system/etc/recovery.fstab', 'system/etc/twrp.flags']:
            lines = [line.split() for line in (root / rel).read_text().splitlines() if line and not line.lstrip().startswith('#')]
            metadata = [words for words in lines if '/metadata' in words]
            self.assertTrue(metadata, rel)
            self.assertTrue(all('f2fs' in words and 'ext4' not in words for words in metadata), rel)
        flags = (root / 'system/etc/twrp.flags').read_text()
        self.assertNotIn('encryptable=footprint', flags)
        self.assertNotIn('length=-16384', flags)
        self.assertFalse(any('/dev/block/sda' in line for line in flags.splitlines() if line.startswith('/usb_otg')))

    def test_static_driver_preloads_exist_and_tee_nodes_match_stock(self):
        root = TOOL.parents[1] / 'recovery/root'
        report = self.module().validate_tree(TOOL.parents[1])
        argv = report['services']['mobicore']['argv']
        for index, value in enumerate(argv):
            if value == '-r': self.assertTrue((root / argv[index + 1].lstrip('/')).is_file(), argv[index + 1])
        expected = {'/dev/mobicore': '0600', '/dev/mobicore-user': '0660',
                    '/dev/t-base-tui': '0660', '/dev/teeperf': '0660'}
        for rel in ['ueventd.rc', 'vendor/etc/ueventd.rc']:
            rules = {w[0]: w[1:] for line in (root / rel).read_text().splitlines()
                     if (w := line.split()) and w[0].startswith('/dev/')}
            for path, mode in expected.items(): self.assertEqual(rules.get(path), [mode, 'system', 'system'], rel + ': ' + path)


if __name__ == '__main__':
    unittest.main()
