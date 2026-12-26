import json
from pathlib import Path
import subprocess
import tempfile
import unittest


class SlotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.binary = Path(tmp.name)/'slot'
        subprocess.run(['c++','-std=c++17','-Wall','-Werror','-Iinit','tests/slot_test.cpp','-o',cls.binary],check=True)

    def test_active_only_matrix(self):
        rows = []
        for part in ('boot','init_boot','vendor_boot'):
            for op in ('flash','restore','backup'):
                for suffix,slot,request,target,allowed in json.loads(Path('tests/fixtures/slot_cases.json').read_text()):
                    rows.append('|'.join([part,op,suffix,slot,request,part+target,str(int(allowed))]))
        subprocess.run([self.binary],input='\n'.join(rows)+'\n',text=True,check=True)

    def test_no_io_on_denial(self):
        subprocess.run([self.binary],input='boot|flash|_a|a|active|vendor_boot_a|0\nboot|erase|_a|a|active|boot_a|0\n',text=True,check=True)

    def test_no_boot_hal(self):
        mk = Path('device.mk').read_text()
        for package in ('mtkimpl','bootctl','update_engine_sideload'):
            self.assertNotIn(package,mk)
        self.assertNotIn('TW_INCLUDE_REPACKTOOLS := true',Path('BoardConfig.mk').read_text())
        self.assertTrue(Path('recovery/root/system/etc/init/android.hardware.boot-service.mtk_recovery.rc').is_file())

    def test_blocked_profile(self):
        folder = Path('patches/fox-14.1')
        for name in ('bootable_recovery/0003-active-slot.patch','system_core/0002-fastboot-slot.patch'):
            self.assertTrue((folder/name).is_file())
            patch = (folder/name).read_text()
            self.assertIn('fox::physical_slot',patch)
            self.assertNotIn('+    return "_b";',patch)
            if name.startswith('bootable'):
                self.assertNotIn('void TWPartitionManager::Get_Partition_List',patch)
                self.assertIn('-\tActive_Slot_Display = Slot;',patch)
            else:
                for command in ('FLASH','ERASE','FETCH','SET_ACTIVE','DOWNLOAD'):
                    self.assertIn('-              {FB_CMD_'+command+',',patch)
