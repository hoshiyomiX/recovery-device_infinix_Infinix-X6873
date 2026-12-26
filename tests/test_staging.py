import unittest
import os
import subprocess
import shutil
import sys
import tempfile
from pathlib import Path


class ModuleTests(unittest.TestCase):
    def test_index_requires_pins(self):
        from tools.stage_recovery import indexed_plan, plan_digest
        from tools.stock_image import PINS
        plan = indexed_plan()
        self.assertEqual(plan_digest(plan), PINS['install_plan_sha256'])
        self.assertEqual(len(plan), 6)
        if os.getenv('STOCK'):
            from tools.stage_recovery import checked_plan
            self.assertEqual(plan, checked_plan(Path(os.environ['STOCK'])))

    def test_input_exclusive(self):
        for flags in [['--stock','bad'],['--compare-index','bad']]:
            result = subprocess.run([sys.executable,'-B','tools/stage_recovery.py','--check','--ci-index',*flags],
                                    capture_output=True)
            self.assertEqual(result.returncode,2)

    def test_index_hook_without_stock(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp).resolve()
            root = top/'out/target/product/Infinix-X6873/recovery/root'
            audit = top/'audit'
            audit.mkdir()
            etc = root/'system/etc'
            etc.mkdir(parents=True)
            for name in ('recovery.fstab','twrp.flags'):
                shutil.copy(Path('recovery/root/system/etc')/name, etc/name)
            recipe = f'''include {Path.cwd()}/BoardConfig.mk
DEVICE_PATH := {Path.cwd()}
TARGET_RECOVERY_ROOT_OUT := out/target/product/Infinix-X6873/recovery/root
all:
\t$(BOARD_RECOVERY_IMAGE_PREPARE)
'''
            def run(*args):
                return subprocess.run(['make','-f','-',f'X6873_AUDIT={audit}',*args],input=recipe,
                                      cwd=top,text=True,capture_output=True,env={'PATH':os.environ['PATH']})
            for args in [[],['X6873_CI=1','X6873_STOCK=bad'],['X6873_CI=1','STOCK=bad'],['X6873_CI=2']]:
                self.assertNotEqual(run(*args).returncode,0)
                self.assertFalse((root/'lib').exists())
            result = run('X6873_CI=1')
            self.assertEqual(result.returncode,0,result.stderr)
            receipt = json.loads((audit/'owners.json').read_bytes())
            self.assertEqual(receipt['stock_input'],'index')
            self.assertEqual(len(receipt['owners']),6)
            self.assertNotEqual(run('X6873_CI=1').returncode,0)

    @unittest.skipUnless(os.getenv('STOCK'), 'private stock required')
    def test_stage_parity(self):
        from tools.platform_index import canonical, platform_index
        from tools.stock_image import inspect_vendor_boot
        from tools.stage_recovery import compare_index
        stock = Path(os.environ['STOCK'])
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp)/'index.json'
            candidate.write_bytes(canonical(platform_index(inspect_vendor_boot(stock,include_module_lists=True))))
            proof = compare_index(stock,candidate)
            self.assertEqual((proof['plan_diff'],proof['staged_diff']), (0,0))
            candidate.write_bytes(candidate.read_bytes()+b' ')
            with self.assertRaises(ValueError):
                compare_index(stock,candidate)

    @unittest.skipUnless(shutil.which('clang') and shutil.which('ld.lld'), 'AArch64 cross linker required')
    def test_effective_service_requires_real_providers(self):
        from tools import elf_audit
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = 'system/bin/recovery'
            dirs = ['system/lib64', 'vendor/lib64']
            for d in dirs + ['system/bin']:
                (root/d).mkdir(parents=True)
            def compile(path, code, *flags):
                subprocess.run(['clang','--target=aarch64-linux-android34','-fuse-ld=lld','-nostdlib',
                                '-x','c','-',*flags,'-o',root/path],input=code,text=True,check=True)
            lib = 'system/lib64/libtest.so'
            def provider(symbol):
                compile(lib, 'void '+symbol+'(void) {}', '-shared','-Wl,-soname,libtest.so')
            provider('foo')
            compile(service, 'void foo(void); void _start(void){foo();}', '-pie',
                    '-Wl,--dynamic-linker=/system/bin/linker64','-L'+str(root/dirs[0]),'-ltest')
            compile('system/bin/linker64', 'void entry(void) {}', '-shared')
            def check():
                return elf_audit.check_service(root, service, dirs)
            self.assertEqual(check()['resolved']['foo'], lib)
            provider('wrong')
            with self.assertRaisesRegex(ValueError, 'foo'):
                check()
            second = root/'vendor/lib64/libtest.so'
            shutil.copy(root/lib, second)
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                check()
            second.unlink()
            (root/lib).unlink()
            with self.assertRaisesRegex(ValueError, 'missing.*libtest'):
                check()
            (root/lib).symlink_to('/system/lib64/libtest.so')
            with self.assertRaisesRegex(ValueError, 'symlink'):
                check()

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
            etc = root/'system/etc'
            etc.mkdir(parents=True)
            for name in ('recovery.fstab','twrp.flags'):
                shutil.copy(Path('recovery/root/system/etc')/name, etc/name)
            fstab = etc/'recovery.fstab'
            original = fstab.read_bytes()
            fstab.write_bytes(original+b'# unexpected second producer\n')
            self.assertNotEqual(prepare(os.environ['STOCK']).returncode, 0)
            self.assertFalse((top/'next-step').exists())
            self.assertFalse((root/'lib/modules').exists())
            fstab.write_bytes(original)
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
        self.assertEqual(len(report.get('services', {})), 6)
        gate = report['services']['vendor/bin/hw/android.hardware.gatekeeper-service.trustonic']
        self.assertEqual(gate['interpreter'], '/system/bin/linker64')
        self.assertEqual(gate['resolved']['mcOpenDevice'], 'vendor/lib64/libMcClient.so')
        self.assertIn('__libc_init@LIBC', gate['unresolved'])
        self.assertIn('libc.so', gate['missing'])
        self.assertEqual(len(report['files']), 93)

    def test_same_version_different_libraries(self):
        from tools.elf_audit import inspect
        node = inspect(Path('payload/sp02/recovery/root/system_ext/lib64/libTeeClient.so'), False)
        self.assertEqual(node['versions']['memcpy@LIBC'], 'libc.so')
        self.assertEqual(node['versions']['dlopen@LIBC'], 'libdl.so')

    def test_versioned_symbols_are_scoped(self):
        from tools import elf_audit as sr
        def node(needed=(), imports=(), exports=()):
            return dict(needed=needed, imports=list(imports), exports=exports, interpreter='/system/bin/linker64',
                        versions={'open@API_2':'b.so'}, weak=[])
        graph = {'bin': node(['a.so','b.so'], ['open@API_2','plain','hidden','other']),
                 'a.so': node(['b.so'], exports=['open@@API_2']),
                 'b.so': node(['a.so'], exports=['open@@API_1','plain@@API_1','hidden@OLD']),
                 'unused.so': node(exports=['other'])}
        paths = {(p,n):n for p,f in graph.items() for n in f['needed']}
        result = sr.trace_service('bin', graph, paths)
        self.assertEqual(result['unresolved'], ['hidden','open@API_2','other'])
        self.assertEqual(result['resolved'], {'plain':'b.so'})
        graph['b.so']['exports'].append('open@API_2')
        self.assertEqual(sr.trace_service('bin', graph, paths)['resolved']['open@API_2'], 'b.so')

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
        self.assertEqual(report.get('archive_edges'), 2003)
        self.assertEqual(report['versioned_symbols'], 3694)
        self.assertEqual(report['quarantined_external_consumers'], ['imgsensor','tran_audio_typec'])
        self.assertEqual(sorted(report['vermagic'].values()), [1,296])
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

    def test_quarantined_provider_cannot_supply_recovery(self):
        from tools import module_audit
        modules = {'touch': ({'vermagic':'test'}, {'module_layout':1,'probe':42}, {'probe':'strong'})}
        with self.assertRaisesRegex(ValueError, 'quarantine'):
            module_audit.archive_edges(modules, {'probe':[('camera',42)]}, {'touch'})
        modules['camera'] = ({'vermagic':'test'}, {'module_layout':2}, {})
        with self.assertRaisesRegex(ValueError, 'module_layout'):
            module_audit.archive_edges(modules, {'probe':[('camera',42)]}, {'touch','camera'})
