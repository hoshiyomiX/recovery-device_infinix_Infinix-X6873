import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class InitTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        source = Path('recovery/root')
        for f in source.rglob('*'):
            if f.suffix in ('.rc','.xml','.fstab'):
                target = self.root/f.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, target)

    def analyze(self, **kwargs):
        return runpy.run_path('tools/validate-init.py')['analyze_root'](self.root, 'mt6897', **kwargs)

    def test_import_graph(self):
        self.assertNotIn('mtk_plpath_utils',Path('device.mk').read_text())
        rc = self.root/'init.recovery.mt6897.rc'
        self.assertNotIn('mtk.plpath', rc.read_text())
        self.assertEqual(self.analyze()['errors'], [])
        self.assertTrue(self.analyze(effective=True)['errors'])
        original = rc.read_text()
        shadow = self.root/'system/etc/init/servicemanager.recovery.rc'
        shadow.write_text('on boot\n    start servicemanager\n')
        self.assertTrue(self.analyze()['errors'])
        shutil.copyfile('recovery/root/system/etc/init/servicemanager.recovery.rc',shadow)
        for text in ['import /absent.rc','service keystore2 /system/bin/keystore2',
                     'service other /system/bin/servicemanager','on fs\n    start vold',
                     'import /system/etc/init/trustonic_keymint.recovery.rc']:
            rc.write_text(original+'\n'+text+'\n')
            self.assertTrue(self.analyze()['errors'], text)

    def test_trustonic_gate(self):
        rc = self.root/'system/etc/init/trustonic_keymint.recovery.rc'
        self.assertTrue(rc.is_file())
        text = rc.read_text()
        for old,new in [('ro nosuid nodev noatime noload','rw'), ('setprop vendor.recovery.persist_ready 0',
                        'setprop vendor.recovery.persist_ready 1'), ('oneshot',''),
                        ('start tee_mount_check','start mobicore')]:
            self.assertIn(old,text)
            rc.write_text(text.replace(old,new))
            self.assertTrue(self.analyze()['errors'],new)

    def test_vintf_providers(self):
        self.assertEqual(self.analyze()['errors'], [])
        xml = self.root/'vendor/etc/vintf/manifest/extra.xml'
        xml.parent.mkdir(exist_ok=True)
        for fmt in ('hidl','aidl'):
            xml.write_text(f'<manifest type="device"><hal format="{fmt}"><name>android.hardware.gatekeeper</name>'
                           '<fqname>IGatekeeper/default</fqname></hal></manifest>')
            self.assertTrue(self.analyze()['errors'])

    def test_candidate_service_order(self):
        candidate = Path('config/sp02/trustonic.rc.in')
        self.assertTrue(candidate.exists())
        start = {}
        for line in candidate.read_text().splitlines():
            if line.startswith('on '):
                guards = dict(p.removeprefix('property:').split('=') for p in line[3:].split(' && '))
            if line.strip().startswith('start '):
                name = line.split()[1]
                self.assertNotIn(name, start)
                start[name] = guards
        state = {'vendor.recovery.persist_ready':'1','init.svc.servicemanager':'running',
                 'init.svc.mobicore':'running','ro.vendor.trustonic.ready':'true'}
        def enabled(**changes):
            current = state | changes
            return {s for s,g in start.items() if g.items() <= current.items()}
        self.assertEqual(enabled(), {'mobicore','vendor.keymint-trustonic','vendor.gatekeeper-default'})
        for key in ('vendor.recovery.persist_ready','init.svc.servicemanager'):
            self.assertEqual(enabled(**{key:'0'}),set())
        self.assertEqual(enabled(**{'init.svc.mobicore':'restarting'}),{'mobicore'})
        self.assertEqual(enabled(**{'ro.vendor.trustonic.ready':''}),{'mobicore','vendor.keymint-trustonic'})

    def test_legacy_providers(self):
        root = Path('recovery/root/vendor')
        self.assertFalse(list(root.rglob('*gatekeeper*')))
        self.assertFalse(list(root.rglob('*Gatekeeper*')))
        self.assertFalse(list(root.rglob('*keymint-service.trustonic')))
        for prefix in ('035c','0803','8b22'):
            self.assertFalse(list((root/'app/mcRegistry').glob(prefix+'*')))

    def test_unsafe_overrides(self):
        rc = self.root/'init.recovery.mt6897.rc'
        original = rc.read_text()
        for cmd in ['setprop ro.vendor.trustonic.ready true','exec -- /vendor/bin/mcDriverDaemon',
                    'setprop ctl.start mobicore', 'chmod 0777 /dev/mobicore', 'start tee_mount_check']:
            rc.write_text(original+'\non boot\n    '+cmd+'\n')
            self.assertTrue(self.analyze()['errors'], cmd)

    def test_usb_transitions(self):
        self.assertIn('TW_EXCLUDE_DEFAULT_USB_INIT := true',Path('BoardConfig.mk').read_text())
        usb = self.root/'init.recovery.usb.rc'
        text = usb.read_text()
        self.assertIn('stop fastbootd',text)
        self.assertIn('start fastbootd',text)
        self.assertIn('setprop sys.usb.controller 11201000.usb0', text)
        self.assertEqual(self.analyze()['errors'], [])
        for old,new in [('ffs.fastboot /config','ffs.adb /config'),
                        ('mount functionfs adb','mount functionfs mtp'),
                        ('rm /config/usb_gadget/g1/configs/b.1/f2',''),
                        ('11201000.usb0','missing')]:
            usb.write_text(text.replace(old,new))
            self.assertTrue(self.analyze()['errors'],old)

    def test_native_guard(self):
        binary = self.root/'mount-test'
        self.assertTrue(Path('init/tee_mount_check.cpp').is_file())
        subprocess.run(['c++','-std=c++17','-Wall','-Wextra','-Werror','-Iinit',
                        'tests/tee_mount_test.cpp','-o',binary],check=True)
        subprocess.run([binary],check=True)
