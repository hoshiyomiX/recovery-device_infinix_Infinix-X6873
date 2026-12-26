import unittest
import os
import subprocess
import sys
import tempfile
from pathlib import Path


class ModuleTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv('STOCK'), 'private stock required')
    def test_apply_is_scoped(self):
        driver = Path('tools/stage_recovery.py').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp)
            root = top/'out/target/product/Infinix-X6873/recovery/root'
            root.mkdir(parents=True)
            audit = top/'audit'
            audit.mkdir()
            def run(target):
                return subprocess.run([sys.executable,'-B',driver,'--apply','--root',target],
                                      env=dict(os.environ,AUDIT=str(audit)),cwd=top,capture_output=True)
            self.assertNotEqual(run(top).returncode, 0)
            makefile = f'''include {driver.parents[1]}/BoardConfig.mk
DEVICE_PATH := {driver.parents[1]}
TARGET_RECOVERY_ROOT_OUT := out/target/product/Infinix-X6873/recovery/root
all:
\t$(BOARD_RECOVERY_IMAGE_PREPARE)
\ttouch next-step
'''
            def prepare(stock):
                return subprocess.run(['make','-f','-',f'X6873_STOCK={stock}',f'X6873_AUDIT={audit}'],
                                      input=makefile, text=True, cwd=top, capture_output=True)
            self.assertNotEqual(prepare('').returncode, 0)
            self.assertFalse((top/'next-step').exists())
            result = prepare(os.environ['STOCK'])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((top/'next-step').exists())
            self.assertTrue((audit/'owners.json').is_file())
            self.assertFalse((root/'owners.json').exists())
            self.assertNotEqual(run(root).returncode, 0)

    def test_elf_inventory(self):
        from tools.stage_recovery import audit_elf
        report = audit_elf()
        self.assertEqual((report['elf'], report['providers'], report['pending']), (93,232,438))
        self.assertIn('libbase.so', report['source_required'])

    @unittest.skipUnless(os.getenv('STOCK'), 'private stock required')
    def test_staging_reproducible(self):
        from tools.stage_recovery import checked_plan, stage
        plan = checked_plan(Path(os.environ['STOCK']))
        self.assertEqual(len([r for r in plan if r['destination'].endswith('.ko')]), 2)
        with tempfile.TemporaryDirectory() as tmp:
            def snapshot(name):
                root = Path(tmp)/name
                root.mkdir()
                stage(root, plan)
                return {p.relative_to(root): (p.stat().st_mode, p.read_bytes())
                        for p in root.rglob('*') if p.is_file()}
            first = snapshot('a')
            self.assertEqual(first, snapshot('b'))
            self.assertNotIn(Path('lib/modules/modules.load'), first)
            self.assertEqual(len(first[Path('lib/modules/modules.load.recovery')][1].splitlines()), 239)
            self.assertEqual(len(first[Path('lib/modules/modules.dep')][1].splitlines()), 246)
            for name in ['bad.ko','libverbose_abort_shim.so','link','collision']:
                root = Path(tmp)/name
                root.mkdir()
                if name == 'link':
                    (root/'lib').symlink_to(tmp)
                elif name == 'collision':
                    (root/'vendor/firmware').mkdir(parents=True)
                    (root/'vendor/firmware/focaltech_ts_fw.bin').touch()
                else:
                    (root/name).touch()
                with self.assertRaises(ValueError):
                    stage(root, plan)
                self.assertFalse((root/'lib/modules').exists())

    def test_recipe_not_legacy_overlay(self):
        self.assertIn('PRODUCT_VIRTUAL_AB_COMPRESSION := true', Path('device.mk').read_text())
        self.assertNotIn('vendor_ramdisk/', Path('device.mk').read_text())
        self.assertFalse(list(Path('recovery/root').rglob('*.ko')))
        self.assertNotIn('TARGET_PREBUILT_DTB', Path('BoardConfig.mk').read_text())

    def test_module_sources(self):
        from tools.module_audit import audit
        report = audit()
        self.assertEqual(report['platform'], 244)
        self.assertEqual(report['missing_providers'], ['mt6368_accdet', 'mtk_ccu'])
        self.assertEqual(report['external_crc']['mtk_ccu_rproc_ipc_send'], '0x30f71cfb')
        self.assertIn('ufs_mtk_rpmb_get_raw_dev', report['matched'])
        self.assertIn('register_scpsys_notifier', report['matched'])
        self.assertEqual(report['weak_unresolved'], ['tran_register_tp_func'])
        self.assertIn('adaptive_ts', report['dependencies']['focaltech_ft3683g'])
        self.assertIn('mtk_scpsys', report['dependencies']['mtk_dvfsrc'])
        self.assertNotIn('opsMediator', report['dependencies']['adaptive_ts'])

    def test_provider_collision(self):
        from tools.module_audit import check_edge
        for exports in [[], [('other', 42)], [('provider', 43)], [('provider', 42), ('other', 42)]]:
            with self.assertRaises(ValueError):
                check_edge('symbol', 42, 'provider', exports)
