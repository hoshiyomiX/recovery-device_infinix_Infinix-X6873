import os
from pathlib import Path
import shutil
import tempfile
import unittest


ROOT = Path('recovery/root')
FIRST = 'first_stage_ramdisk/fstab.mt6897'
PLATFORM = {FIRST:'ded82af2ebe93d361bce0b6ae45859931f47e4a434f91b22e4bc921175a02751',
            'system/etc/recovery.fstab':'d6e725da93b32186c60fd3ed396b3581401df7f4ec11491454b45c6598ae540c'}


class FstabTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.etc = self.root/'system/etc'
        self.etc.mkdir(parents=True)
        for f in ('recovery.fstab','twrp.flags'):
            shutil.copy(ROOT/'system/etc'/f, self.etc/f)

    def test_metadata_is_f2fs(self):
        for name, point, fs in [('recovery.fstab',1,2), ('twrp.flags',0,1)]:
            rows = [l.split() for l in (self.etc/name).read_text().splitlines()
                    if l.strip() and not l.lstrip().startswith('#')]
            for path in ('/metadata','/data'):
                with self.subTest(name=name,path=path):
                    self.assertEqual([r[fs] for r in rows if r[point] == path], ['f2fs'])

    def test_policy_matches_sp02(self):
        from tools.check_fstab import check_fstabs
        self.assertEqual(check_fstabs(ROOT, PLATFORM, []), [])
        f = self.etc/'recovery.fstab'
        text = f.read_text()
        for old,new in [('v2+inlinecrypt_optimized','v1'),('v2+inlinecrypt_optimized','v2'),
                        ('/metadata/vold','/data/vold'), ('fsverity','fsverity,resize'),
                        ('quota','quota,formattable'),('checkpoint=fs','check'),('first_stage_mount','check')]:
            with self.subTest(new=new):
                self.assertIn(old,text)
                f.write_text(text.replace(old,new))
                self.assertTrue(check_fstabs(self.root, PLATFORM, []))
        f.write_text(text+text)
        self.assertTrue(check_fstabs(self.root, PLATFORM, []))
        f.write_text(text)
        for name in ('twrp.fstab','additional.fstab','fstab.emmc'):
            (self.etc/name).touch()
            self.assertTrue(check_fstabs(self.root, PLATFORM, []))
            (self.etc/name).unlink()
        self.assertTrue(check_fstabs(self.root, PLATFORM, [{'mount_point':'/metadata','fs_type':'ext4'}]))
        self.assertTrue(check_fstabs(self.root, {FIRST:'bad'}, []))

    def test_nondestructive_startup(self):
        from tools.check_fstab import check_fstabs
        self.assertEqual(check_fstabs(self.root, PLATFORM, []), [])
        for command in ('mount_all /fstab.mt6897 --late','mount f2fs /dev/block/by-name/userdata /data',
                        'exec -- /system/bin/fsck.f2fs -f /dev/block/by-name/metadata',
                        'exec -- /system/bin/mkfs.f2fs /dev/block/by-name/userdata',
                        'mkdir /mnt/vendor/persist/mcRegistry','start vold','service tee /vendor/bin/mcDriverDaemon --sfs-reformat'):
            with self.subTest(command=command):
                (self.root/'init.test.rc').write_text('on fs\n    '+command+'\n')
                self.assertTrue(check_fstabs(self.root, PLATFORM, []))

    def test_flags_reject_raw_operations(self):
        from tools.check_fstab import check_fstabs
        flags = self.etc/'twrp.flags'
        for device in ('metadata','persist','frp','boot','init_boot','vendor_boot','boot_b','super'):
            with flags.open('a') as stream:
                stream.write(f'/alias emmc /dev/block/by-name/{device} flags=backup;flashimg\n')
            self.assertTrue(check_fstabs(self.root, PLATFORM, []))
            shutil.copy(ROOT/'system/etc/twrp.flags', flags)

    def test_merged_root_requires_entrypoint_and_etc(self):
        from tools.check_fstab import check_fstabs
        first = self.root/FIRST
        first.parent.mkdir()
        shutil.copy('payload/sp02/docs/stock/vendor/etc/fstab.mt6897', first)
        self.assertTrue(check_fstabs(self.root, PLATFORM, []))
        binary = self.root/'system/bin/recovery'
        binary.parent.mkdir()
        binary.touch(mode=0o755)
        self.assertTrue(check_fstabs(self.root, PLATFORM, []))
        (self.root/'etc').symlink_to('system/etc')
        self.assertEqual(check_fstabs(self.root, PLATFORM, []), [])
        first.unlink()
        self.assertTrue(check_fstabs(self.root, PLATFORM, []))

    def test_platform_ownership(self):
        for p in (ROOT/FIRST,Path('root/fstab.mt6897'),Path('root/fstab.emmc')):
            self.assertFalse(p.exists(), p)
        board = Path('BoardConfig.mk').read_text()
        self.assertIn('BOARD_SUPER_PARTITION_SIZE := 12967088128', board)
        self.assertIn('BOARD_MAIN_SIZE := 12964990976', board)
        self.assertIn('TW_SKIP_ADDITIONAL_FSTAB := true', board)

    @unittest.skipUnless(os.getenv('STOCK'), 'private stock required')
    def test_stock_contract(self):
        from tools.check_fstab import platform_files, check_fstabs
        platform = platform_files(Path(os.environ['STOCK']))
        self.assertEqual(check_fstabs(ROOT, platform, []), [])
