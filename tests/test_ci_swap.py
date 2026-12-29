import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.ci import swap


G = 1 << 30
F = 9663684608


class StorageTests(unittest.TestCase):
    def test_swap_page_rounding(self):
        self.assertEqual(swap.extra_file_bytes(3221221376, 4096), 9663684608)
        self.assertEqual(swap.extra_file_bytes(12<<30, 4096), 0)
        self.assertEqual(swap.extra_file_bytes(13<<30, 4096), 0)
        self.assertEqual(swap.extra_file_bytes((12<<30)-1, 4096), 8192)
        self.assertEqual(swap.extra_file_bytes(12*G-65537, 65536), 196608)
        for total, page in ((-1,4096), (True,4096), (1.0,4096), (0,True), (0,0),
                            (0,-1), (0,1), (0,4095), (0,4096.0), (12*G,6000)):
            with self.subTest(total=total, page=page), self.assertRaises(ValueError):
                swap.extra_file_bytes(total, page)

    def test_storage_boundaries(self):
        work = dict(device=2049, mount_id=33, free_bytes=110*G, free_inodes=1000000)
        other = dict(device=2065, mount_id=55, free_bytes=F+G, free_inodes=5000)
        shared = dict(work, free_bytes=110*G+F)
        short = dict(other, free_bytes=F+G-1)
        for workspace, candidate, size, placement, required, gap in (
                (work, other, F, 'separate', 110*G, 0),
                (shared, other, F, 'separate', 110*G, 0),
                (dict(work, free_bytes=110*G-1), other, F, 'blocked', 110*G, 1),
                (work, short, F, 'blocked', 110*G+F, F),
                (shared, short, F, 'workspace', 110*G+F, 0),
                (shared, None, F, 'workspace', 110*G+F, 0),
                (dict(work, free_bytes=110*G+F-1), None, F, 'blocked', 110*G+F, 1),
                (work, other, 0, 'existing', 110*G, 0),
                (dict(work, free_bytes=110*G-1), None, 0, 'blocked', 110*G, 1),
                (dict(work, free_bytes=81*G+32513908736), None, F, 'blocked', 110*G+F, 8288288768)):
            with self.subTest(placement=placement, gap=gap):
                self.assertEqual(swap.choose_storage(workspace, candidate, size),
                                 dict(placement=placement, file_bytes=size,
                                      required_workspace_bytes=required, gap_bytes=gap))
        for delta in (dict(device=2049), dict(mount_id=33), dict(free_bytes=None),
                      dict(free_inodes=0), dict(device=None), dict(mount_id=None)):
            self.assertEqual(swap.choose_storage(shared, dict(other, **delta), F)['placement'], 'workspace')
        for invalid in (None, True, -1):
            self.assertEqual(swap.choose_storage(dict(work, free_bytes=invalid), other, F)['placement'], 'blocked')
            with self.assertRaises(ValueError):
                swap.choose_storage(work, other, invalid)

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.work = tmp/'private runner'
        self.work.mkdir(mode=0o700)
        self.mnt = tmp/'mnt'
        self.mnt.mkdir(mode=0o755)
        self.proc = tmp/'proc'
        (self.proc/'self').mkdir(parents=True)
        self.info = self.proc/'self/mountinfo'
        self.root_row = '33 1 8:1 / / rw,relatime shared:1 - ext4 /dev/root rw,discard\n'
        self.mnt_row = f'55 33 8:17 / {self.mnt} rw,relatime - xfs /dev/sdb1 rw\n'
        self.info.write_text(self.root_row+self.mnt_row)

    def probe(self, *, device=2065, flags=0, available=12*G, change=None):
        # Keep real paths, permissions and symlinks; simulate two Linux block devices.
        real_stat = Path.stat

        def inspect(path, **kwargs):
            st = real_stat(path, **kwargs)
            if path not in (self.work, self.mnt):
                return st
            fields = list(st)
            fields[stat.ST_DEV] = device if path == self.mnt else 2049
            if path == self.mnt:
                fields[stat.ST_UID] = 0
            return os.stat_result(fields)

        def space(path):
            if path == self.mnt and change:
                self.info.write_text(change)
            return SimpleNamespace(f_bavail=(available if path == self.mnt else 125*G)//4096,
                                   f_frsize=4096, f_favail=2000000,
                                   f_flag=flags if path == self.mnt else 0)

        with (patch.object(swap, 'MNT', self.mnt), patch.object(Path, 'stat', inspect),
              patch('os.statvfs', side_effect=space)):
            return swap.storage_samples(self.work, self.proc)

    def test_linux_root_and_privileged_mnt_parent(self):
        work, candidate = self.probe()
        self.assertEqual((work['free_bytes'], work['mount_id'], work['device']), (125*G, 33, 2049))
        self.assertEqual((candidate['free_bytes'], candidate['mount_id'], candidate['device']), (12*G, 55, 2065))
        self.assertEqual(swap.choose_storage(work, candidate, F)['placement'], 'separate')

    def test_mnt_is_not_proof(self):
        row = self.mnt_row
        for entry, kwargs in (
                ('', {}), (row.replace(' / ', ' /sub '), {}),
                (row.replace('relatime', 'bind'), {}),
                (row+f'70 33 8:17 / /other rw - xfs /dev/sdb1 rw\n', {}),
                (row.replace('8:17', '8:1'), dict(device=2049)), (row, dict(device=2049)),
                (row.replace('rw,', 'ro,'), {}), (row.replace(' rw\n', ' ro\n'), {}),
                (row, dict(flags=os.ST_RDONLY)), (row.replace('xfs', 'overlay'), {}),
                (row.replace('xfs', 'tmpfs'), {}), (row.replace('/dev/sdb1', 'host:/share'), {}),
                (row.replace('/dev/sdb1', '/dev/loop0'), {}),
                (row.replace('/dev/sdb1', '/dev/root'), {}),
                (row, dict(change=self.root_row+row.replace('55 ', '66 '))),
                (row, dict(available=-4096)), (row, dict(available=(2**64-1)*4096))):
            with self.subTest(entry=entry, kwargs=kwargs):
                self.info.write_text(self.root_row+entry)
                self.assertEqual(swap.choose_storage(*self.probe(**kwargs), F)['placement'], 'workspace')
        self.info.write_text(self.root_row+row)
        self.mnt.rmdir()
        self.assertEqual(swap.choose_storage(*self.probe(), F)['placement'], 'workspace')
        self.mnt.symlink_to(self.work)
        self.assertEqual(swap.choose_storage(*self.probe(), F)['placement'], 'workspace')

    def test_workspace_must_be_private_and_on_verified_mount(self):
        changed = self.root_row.replace('33 ', '41 ')+self.mnt_row
        self.assertEqual(swap.choose_storage(*self.probe(change=changed), F)['placement'], 'blocked')
        escaped = str(self.work).replace(' ', r'\040')
        self.info.write_text(self.root_row+f'40 33 8:1 /sub {escaped} rw - ext4 /dev/root rw\n')
        self.assertEqual(swap.choose_storage(*self.probe(), F)['placement'], 'blocked')
        self.info.write_text(self.root_row.replace('ext4', 'overlay'))
        self.assertEqual(swap.choose_storage(*self.probe(), F)['placement'], 'blocked')
        self.info.write_text(self.root_row+self.mnt_row)
        self.work.chmod(0o755)
        self.assertEqual(swap.choose_storage(*self.probe(), F)['placement'], 'blocked')
