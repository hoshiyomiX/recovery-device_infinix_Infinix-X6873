import fcntl
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.ci import runner, swap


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
        self.blocks = tmp/'sys/dev/block'
        self.block('8:1', 'sda1')
        self.block('8:17', 'sdb1')

    def block(self, device, name, kind='partition'):
        major, minor = device.split(':')
        path = self.blocks/device
        path.mkdir(parents=True, exist_ok=True)
        (path/'uevent').write_text(f'MAJOR={major}\nMINOR={minor}\nDEVNAME={name}\nDEVTYPE={kind}\n')
        return path

    def probe(self, *, device=2065, work_device=2049, flags=0, available=12*G, change=None,
              diagnostic=None, work_inodes=2000000):
        # Keep real paths, permissions and symlinks; simulate two Linux block devices.
        real_stat = Path.stat

        def inspect(path, **kwargs):
            st = real_stat(path, **kwargs)
            if path not in (self.work, self.mnt):
                return st
            fields = list(st)
            fields[stat.ST_DEV] = device if path == self.mnt else work_device
            if path == self.mnt:
                fields[stat.ST_UID] = 0
            return os.stat_result(fields)

        def space(path):
            if path == self.mnt and change:
                self.info.write_text(change)
            return SimpleNamespace(f_bavail=(available if path == self.mnt else 125*G)//4096,
                                   f_frsize=4096, f_favail=2000000 if path == self.mnt else work_inodes,
                                   f_flag=flags if path == self.mnt else 0)

        with (patch.object(swap, 'MNT', self.mnt), patch.object(swap, 'SYS_BLOCK', self.blocks),
              patch.object(Path, 'stat', inspect),
              patch('os.statvfs', side_effect=space)):
            if diagnostic is None:
                return swap.storage_samples(self.work, self.proc)
            return swap.storage_samples(self.work, self.proc, diagnostic=diagnostic)

    def test_mountinfo_only_space_and_lf_delimit_fields_and_records(self):
        for char in ('\u00a0', '\u2028', '\r'):
            with self.subTest(char=char):
                row = f'42 33 8:1 /src{char}dir /opt/foo{char}bar\\040baz rw - ext4 /dev/root rw\n'
                self.info.write_bytes((self.root_row+row).encode())
                root, bind = swap._mounts(self.info)
                self.assertEqual(root.target, Path('/'))
                self.assertEqual(bind.root, f'/src{char}dir')
                self.assertEqual(bind.target, Path(f'/opt/foo{char}bar baz'))

    def test_malformed_mount_target_invalidates_storage_snapshot(self):
        for target in ('relative', '', '/opt/../bad', '/opt/\\bad', '/opt/\\000', '//opt/bad',
                       '/opt/unescaped space', '/shifted /opt/bound'):
            with self.subTest(target=target):
                row = f'42 33 8:1 /src {target} rw - ext4 /dev/root rw\n'
                self.info.write_text(self.root_row+self.mnt_row+row)
                self.assertEqual(self.probe(), ({}, None))

    def test_candidate_reason(self):
        def check(reason, **kwargs):
            diagnostic = {}
            work, other = self.probe(diagnostic=diagnostic, **kwargs)
            if reason == 'eligible':
                self.assertIsNotNone(other)
                expected = dict(mnt_status=reason, mnt_free_bytes=12*G, mnt_free_inodes=2000000)
            else:
                self.assertIsNone(other)
                expected = dict(mnt_status=reason)
            self.assertEqual(swap.candidate_status(work, other, F, diagnostic), expected)
            self.assertEqual(swap.candidate_status(work, other, 0, diagnostic), dict(mnt_status='not-needed'))

        row = self.mnt_row
        for entry, kwargs, reason in (
                (row, {}, 'eligible'),  # /dev/root alias
                ('', dict(device=2049), 'not-mounted'),
                (row.replace(' / ', ' /sub '), {}, 'unsupported-mount'),
                (row.replace('relatime', 'bind'), {}, 'unsupported-mount'),
                (row.replace('rw,', 'ro,'), {}, 'unsupported-mount'),
                (row, dict(flags=os.ST_RDONLY), 'unsupported-mount'),
                (row, dict(available=-4096), 'probe-error'),
                (row, dict(change=self.root_row+row.replace('55 ', '66 ')), 'identity-changed'),
                (row, dict(change=self.root_row), 'identity-changed'),
                (row, dict(change=self.root_row.replace('33 ', '41 ')+row), 'workspace-invalid'),
                (row.replace('55 ', '33 '), {}, 'shared'),
                (row.replace('8:17', '8:1'), dict(device=2049), 'unsupported-mount')):
            with self.subTest(reason=reason, entry=entry):
                self.info.write_text(self.root_row+entry)
                check(reason, **kwargs)

        for major, name in ((7, 'loop0'), (43, 'nbd0')):
            self.block(f'{major}:0', name, 'disk')
            self.info.write_text(self.root_row.replace('8:1', f'{major}:0')+row)
            check('workspace-backing-unverified', work_device=os.makedev(major, 0))
            self.info.write_text(self.root_row+row.replace('8:17', f'{major}:0').replace('sdb1', name))
            check('mnt-backing-unverified', device=os.makedev(major, 0))

        self.info.write_text(self.root_row+row)
        for device, reason in (('8:1', 'workspace-backing-unverified'), ('8:17', 'mnt-backing-unverified')):
            event = self.blocks/device/'uevent'
            original = event.read_text()
            event.write_text(original.replace('MAJOR=8', 'MAJOR=9'))
            check(reason)
            event.write_text(original)
        self.mnt.rmdir()
        self.mnt.symlink_to(self.work)
        check('unsafe-parent')

    def test_exhausted_workspace_preserves_verified_cleanup_identity(self):
        diagnostic = {}
        work, other = self.probe(work_inodes=0, diagnostic=diagnostic)
        self.assertIsNotNone(other)
        self.assertEqual(other['mount_id'], 55)
        self.assertEqual(swap.candidate_status(work, other, F, diagnostic), dict(mnt_status='workspace-invalid'))
        self.assertEqual(swap.choose_storage(work, other, F)['placement'], 'blocked')

    def test_candidate_boundary_receipt(self):
        size = swap.extra_file_bytes(3221221376, 4096)
        self.assertEqual(size, 9663684608)
        work, other = self.probe()
        for available, inodes, reason in ((10737426431, 2, 'short-bytes'),
                                          (10737426431, 0, 'short-inodes'),
                                          (10737426432, 1, 'short-inodes'),
                                          (10737426432, 2, 'eligible')):
            with self.subTest(available=available, inodes=inodes):
                candidate = dict(other, free_bytes=available, free_inodes=inodes)
                self.assertEqual(swap.candidate_status(work, candidate, size, {}),
                                 dict(mnt_status=reason, mnt_free_bytes=available, mnt_free_inodes=inodes))
                self.assertEqual(swap.choose_storage(work, candidate, size)['placement'],
                                 'separate' if reason == 'eligible' else 'workspace')
        self.assertEqual(swap.candidate_status(work, other, 0, {}), dict(mnt_status='not-needed'))
        for change in (dict(device=work['device']), dict(mount_id=work['mount_id'])):
            self.assertEqual(swap.candidate_status(work, dict(other, **change), size, {}),
                             dict(mnt_status='shared'))

    def test_linux_root_and_privileged_mnt_parent(self):
        work, candidate = self.probe()
        self.assertEqual((work['free_bytes'], work['mount_id'], work['device']), (125*G, 33, 2049))
        self.assertEqual((candidate['free_bytes'], candidate['mount_id'], candidate['device']), (12*G, 55, 2065))
        self.assertEqual(swap.choose_storage(work, candidate, F)['placement'], 'separate')
        self.info.write_text(self.root_row.replace('/dev/root', '/dev/sda1')+self.mnt_row)
        self.assertEqual(swap.choose_storage(*self.probe(), F)['placement'], 'separate')

    def test_workspace_backed_by_mnt_is_not_independent(self):
        loop = self.block('7:0', 'loop0', 'disk')/'loop'
        loop.mkdir()
        (loop/'backing_file').write_text(str(self.mnt/'sparse.img')+'\n')
        self.block('43:0', 'nbd0', 'disk')
        for major, source in ((7,'loop0'), (43,'nbd0'), (7,'root'), (43,'root'), (7,'sda1')):
            with self.subTest(major=major, source=source):
                row = self.root_row.replace('8:1', f'{major}:0').replace('/dev/root', '/dev/'+source)
                self.info.write_text(row+self.mnt_row)
                work, other = self.probe(work_device=os.makedev(major, 0))
                plan = swap.choose_storage(work, other, F)
                self.assertEqual(plan['placement'], 'workspace')
                self.assertEqual(plan['required_workspace_bytes'], 110*G+F)
                short = swap.choose_storage(dict(work, free_bytes=110*G), other, F)
                self.assertEqual((short['placement'], short['gap_bytes']), ('blocked', F))

    def test_independence_requires_matching_block_evidence_on_both_sides(self):
        for device in ('8:1', '8:17'):
            path = self.blocks/device/'uevent'
            original = path.read_text()
            mismatch = original.replace('sda1', 'dm-0').replace('sdb1', 'vdb1')
            for evidence in (None, '', original.replace('MINOR=', 'MINOR=9'), mismatch):
                with self.subTest(device=device, evidence=evidence):
                    if evidence is None:
                        path.unlink()
                    else:
                        path.write_text(evidence)
                    self.assertEqual(swap.choose_storage(*self.probe(), F)['placement'], 'workspace')
                    path.write_text(original)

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


class LifecycleTests(unittest.TestCase):
    # Use only a tiny real allocation. No command (including authorize) runs.
    total = 12*G-128*1024
    size = 132*1024
    header = 'Filename\t\t\tType\t\tSize\t\tUsed\t\tPriority\n'

    def setUp(self):
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('unexpected process')))
        self.enterContext(patch('subprocess.run', side_effect=self.command))
        self.enterContext(patch.object(runner, '_extra_identity', create=True, return_value=None))
        self.enterContext(patch.object(runner, 'measure', side_effect=self.measure))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, dict(RUNNER_KIND='github-hosted', RUNNER_ARCH='X64',
            RUNNER_OS='Linux', GITHUB_ACTIONS='true', GITHUB_RUN_ID='42', GITHUB_RUN_ATTEMPT='1',
            GITHUB_SHA='a'*40, RUNNER_TEMP=str(self.tmp))))
        self.root = self.tmp/'fox14-42-1'
        self.audit = self.root/'audit'
        self.root.mkdir(mode=0o700)
        self.audit.mkdir(mode=0o700)
        self.mnt = self.tmp/'mnt'
        self.mnt.mkdir()
        self.proc = self.tmp/'proc'
        (self.proc/'self').mkdir(parents=True)
        (self.proc/'self/cgroup').write_text('0::/\n')
        self.cg = self.tmp/'cg'
        self.cg.mkdir()
        self.swaps = self.proc/'swaps'
        self.table()
        self.memory(self.total)
        self.space = 115*G
        self.inodes = 2000000
        self.mount_id = 33
        self.separate = False
        self.ops = []
        self.fail_ops = set()
        self.after = {}
        self.enterContext(patch.object(swap, 'PROC', self.proc, create=True))
        self.enterContext(patch.object(swap, 'CGROUP', self.cg, create=True))
        self.enterContext(patch.object(swap, 'MNT', self.mnt))
        self.enterContext(patch.object(swap, 'storage_samples', side_effect=self.storage))
        self.enterContext(patch('os.sysconf', return_value=4096))
        self.enterContext(patch.object(swap, '_trusted', create=True, side_effect=lambda path: str(path)))
        self.mounts()

    def mounts(self):
        (self.proc/'self/mountinfo').write_text(
            f'{self.mount_id} 1 8:1 / / rw - ext4 /dev/root rw\n55 33 8:17 / {self.mnt} rw - xfs /dev/sdb1 rw\n')

    def memory(self, total):
        (self.proc/'meminfo').write_text(f'MemTotal: {16*G//1024} kB\nMemAvailable: 500 kB\n'
                                         f'SwapTotal: {total//1024} kB\nSwapFree: 200 kB\n')

    def table(self, active=False, original=True):
        old = f'/dev/sda2 partition {self.total//1024} {int(active)} {-3 if active else -2}\n'
        new = f'{self.file} file 128 0 -2\n' if active else ''
        self.swaps.write_text(self.header+(old if original else '')+new)

    @property
    def directory(self):
        return (self.mnt if self.separate else self.root)/'.fox14-swap-42-1'

    @property
    def file(self):
        return self.directory/'swapfile'

    def storage(self, root, *args, diagnostic=None):
        self.assertEqual(root, self.root)
        used = len(list(self.audit.iterdir()))
        if not self.separate:
            used += int(self.directory.exists())+int(self.file.exists())
        work = dict(device=root.stat().st_dev, inode=root.stat().st_ino, mount_id=self.mount_id,
                    free_bytes=self.space, free_inodes=self.inodes-used)
        if not self.separate:
            if diagnostic is not None:
                diagnostic['mnt_status'] = 'not-mounted'
            return work, None
        # Simulate the workspace on a different disk from the real temporary file.
        return dict(work, device=work['device']+1), dict(
            work, inode=self.mnt.stat().st_ino, mount_id=55,
            free_bytes=self.size+G-int(self.file.exists())*self.size)

    def plan(self):
        return runner.plan_capacity(*self.storage(self.root), runner.memory_sample(self.proc, self.cg), 4096)

    def measure(self, root):
        self.assertEqual(root, self.root)
        return dict(runner.memory_sample(self.proc, self.cg), cpu=2, free_bytes=self.space, free_inodes=self.inodes)

    def command(self, argv, *, check, **kwargs):
        self.assertTrue(check)
        if argv[-1] == 'authorize':
            self.assertEqual(Path(argv[1]).resolve(), Path('tools/ci/run.sh').resolve())
            op = 'authorize'
        else:
            self.assertEqual(argv[:2], ['/usr/bin/sudo', '-n'])
            op = Path(argv[2]).name
            if op in ('mkdir', 'chown', 'rmdir'):
                self.assertTrue(self.separate)
                self.assertEqual(argv[2], '/usr/bin/'+op)
                self.assertEqual(argv[-2:], ['--', str(self.directory)])
                if op == 'mkdir':
                    self.assertEqual(argv[3:-2], ['-m', '0700'])
                    self.directory.mkdir(mode=0o700)
                elif op == 'chown':
                    self.assertEqual(argv[3:-2], ['--no-dereference', '--from=0', str(os.getuid())])
                else:
                    self.directory.rmdir()
            else:
                self.assertIn(op, ('mkswap','swapon','swapoff'))
                self.assertEqual(argv[2:], ['/usr/sbin/'+op, '--', str(self.file)])
                self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
                st = self.file.stat()
                self.assertEqual((stat.S_IMODE(st.st_mode), st.st_size), (0o600, self.size))
                self.assertGreaterEqual(st.st_blocks*512, self.size)
        self.ops.append(op)
        if op in ('mkswap','swapon','swapoff'):
            state = self.record('swap-state')
            self.assertEqual((state.get('device'), state.get('inode')), (st.st_dev, st.st_ino))
        if op in self.fail_ops:
            raise subprocess.CalledProcessError(1, argv)
        if op in ('swapon','swapoff'):
            self.table(active=op=='swapon')
            self.memory(12*G if op=='swapon' else self.total)
        if op in self.after:
            self.after[op]()
        return subprocess.CompletedProcess(argv, 0)

    def record(self, name):
        path = self.audit/(name+'.json')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        return json.loads(path.read_bytes())

    def cli(self, action='activate'):
        return swap.main([action, str(self.root)])

    def test_activation_scope(self):
        self.total = 12*G
        self.memory(self.total)
        self.table()
        self.assertEqual(self.cli(), 0)
        self.assertEqual(self.record('swap-plan')['file_bytes'], 0)
        self.assertEqual(self.record('swap-active')['placement'], 'existing')
        self.assertEqual(self.cli('cleanup'), 0)
        self.assertFalse(self.directory.exists())
        self.assertEqual(self.ops, ['authorize', 'authorize'])

    def test_unauthorized_or_wrong_runner(self):
        self.fail_ops.add('authorize')
        self.assertNotEqual(self.cli(), 0)
        self.fail_ops.clear()
        for key, value in [('RUNNER_KIND','self-hosted'), ('GITHUB_RUN_ID','43'), ('GITHUB_RUN_ATTEMPT','2')]:
            with self.subTest(key=key), patch.dict(os.environ, {key:value}):
                self.assertNotEqual(self.cli(), 0)
        with patch('os.getuid', return_value=os.getuid()+1):
            self.assertNotEqual(self.cli(), 0)
        self.assertFalse(list(self.audit.iterdir()))
        self.assertNotIn('mkswap', self.ops)

    def test_preexisting_path(self):
        foreign = self.tmp/'foreign'
        foreign.mkdir()
        (foreign/'swapfile').write_text('keep')
        self.directory.symlink_to(foreign)
        self.assertNotEqual(self.cli(), 0)
        self.assertEqual((foreign/'swapfile').read_text(), 'keep')
        self.assertTrue(self.directory.is_symlink())
        self.assertNotIn('mkswap', self.ops)

    def test_missing_swapoff_prevents_creation(self):
        def tool(path):
            if Path(path).name == 'swapoff':
                raise FileNotFoundError()
            return str(path)
        with patch.object(swap,'_trusted',side_effect=tool,create=True):
            self.assertNotEqual(self.cli(), 0)
        self.assertFalse(self.directory.exists())
        self.assertNotIn('mkswap', self.ops)

    def test_new_gap_blocks_advisory_plan(self):
        old = self.plan()
        self.space = 110*G+self.size-1
        with self.assertRaises(ValueError):
            swap.activate(self.root, old)
        self.assertEqual(self.record('swap-plan')['gap_bytes'], 1)
        self.assertFalse(self.directory.exists())

    def test_blocked_candidate_receipt_uses_planning_snapshot(self):
        self.space = 110*G+self.size-1
        with patch.object(swap, 'storage_samples', side_effect=self.storage) as samples:
            self.assertNotEqual(self.cli(), 0)
        self.assertEqual(samples.call_count, 1)
        plan = self.record('swap-plan')
        self.assertEqual((plan['placement'], plan['mnt_status']), ('blocked', 'not-mounted'))
        self.assertNotIn('mnt_free_bytes', plan)
        self.assertNotIn('mnt_free_inodes', plan)
        self.assertEqual(self.ops, ['authorize'])

    def test_changed_but_viable_plan_is_rejected(self):
        old = self.plan()
        self.separate = True
        with self.assertRaises(ValueError):
            swap.activate(self.root, old)
        plan = self.record('swap-plan')
        self.assertEqual((plan['placement'], plan['mnt_status']), ('separate', 'eligible'))
        self.assertEqual((plan['mnt_free_bytes'], plan['mnt_free_inodes']), (self.size+G, self.inodes))
        self.assertEqual(self.ops, ['authorize'])

    def test_mount_changed_before_creation(self):
        initial = self.storage(self.root)
        self.mount_id += 1
        self.mounts()
        with patch.object(swap, 'storage_samples', side_effect=[initial, self.storage(self.root)]):
            self.assertNotEqual(self.cli(), 0)
        self.assertFalse(self.directory.exists())

    def test_shared_inodes_one_short(self):
        # plan, state, active, private directory and swap file consume five inodes.
        self.inodes = 1000004
        with patch.object(os, 'posix_fallocate', create=True) as allocate:
            self.assertNotEqual(self.cli(), 0)
        self.assertEqual(self.record('swap-plan')['placement'], 'blocked')
        allocate.assert_not_called()
        self.assertFalse(self.directory.exists())

    def test_shared_inodes_exactly_enough(self):
        self.inodes = 1000005
        active = swap.activate(self.root, self.plan())
        self.assertEqual(self.record('swap-active'), active)
        self.assertEqual(active['effective_swap_bytes'], 12*G)
        self.assertEqual(self.storage(self.root)[0]['free_inodes'], 1000000)
        self.assertEqual(self.ops, ['authorize','mkswap','swapon'])
        swap.cleanup(self.root)
        swap.cleanup(self.root)
        self.assertEqual(self.ops.count('swapoff'), 1)
        self.assertFalse(self.directory.exists())
        self.assertIn('/dev/sda2', self.swaps.read_text())

    def root_owned_parent(self):
        self.separate = True
        real = Path.lstat

        def inspect(path, **kwargs):
            st = real(path, **kwargs)
            if path == self.directory and 'chown' not in self.ops:
                fields = list(st)
                fields[stat.ST_UID] = 0
                return os.stat_result(fields)
            return st

        return patch.object(Path, 'lstat', inspect)

    def test_root_owned_parent(self):
        with self.root_owned_parent():
            self.assertEqual(self.cli(), 0)
            self.assertEqual(self.record('swap-active')['placement'], 'separate')
            self.assertEqual(self.cli('cleanup'), 0)
        self.assertEqual(self.ops, ['authorize','mkdir','chown','mkswap','swapon','authorize','swapoff','rmdir'])
        self.assertFalse(self.directory.exists())

    def test_verify_active_swap(self):
        self.after['swapon'] = lambda: self.table(active=True, original=False)
        self.assertNotEqual(self.cli(), 0)
        self.assertIn('swapoff', self.ops)
        self.assertFalse(self.directory.exists())

    def assert_unresolved_setup(self):
        self.assertNotEqual(self.cli(), 0)
        self.assertIn('swapon', self.ops)
        self.assertFalse((self.audit/'swap-active.json').exists())
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertNotIn('swapoff', self.ops)
        self.assertTrue(self.file.exists())
        self.assertIn(str(self.file), self.swaps.read_text())

    def test_missing_armed_record_prevents_success(self):
        self.after['swapon'] = (self.audit/'swap-state.json').unlink
        self.assert_unresolved_setup()

    def test_missing_record_and_failed_final_verification(self):
        def lose_state():
            (self.audit/'swap-state.json').unlink()
            self.memory(self.total)
        self.after['swapon'] = lose_state
        self.assert_unresolved_setup()
        # The run-specific directory or table entry alone still proves unresolved setup.
        self.table()
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertTrue(self.file.exists())
        self.table(active=True)
        self.directory.rename(self.tmp/'hidden')
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertNotIn('swapoff', self.ops)

    def test_changed_armed_record_prevents_success(self):
        def change_state():
            state = self.record('swap-state')
            state['inode'] += 1
            (self.audit/'swap-state.json').write_text(json.dumps(state))
        self.after['swapon'] = change_state
        self.assert_unresolved_setup()

    def test_changed_record_blocks_rollback_on_failed_verification(self):
        def change_state():
            state = self.record('swap-state')
            state['unexpected'] = True
            (self.audit/'swap-state.json').write_text(json.dumps(state))
            self.memory(self.total)
        self.after['swapon'] = change_state
        self.assert_unresolved_setup()

    def test_missing_plan_and_state_with_separate_activity(self):
        self.separate = True
        self.table(active=True)
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertEqual(self.ops, ['authorize'])

    def test_no_state_after_planning_only(self):
        plan = self.audit/'swap-plan.json'
        plan.write_text(json.dumps(self.plan()))
        plan.chmod(0o600)
        self.assertEqual(self.cli('cleanup'), 0)
        self.swaps.write_text('malformed\n')
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertEqual(self.ops, ['authorize', 'authorize'])

    def test_missing_active_file(self):
        self.after['swapon'] = self.table
        self.assertNotEqual(self.cli(), 0)
        self.assertNotIn('swapoff', self.ops)

    def test_effective_limit_dropped(self):
        self.after['swapon'] = lambda: (self.cg/'memory.swap.max').write_text(str(12*G-1))
        self.assertNotEqual(self.cli(), 0)
        self.assertIn('swapoff', self.ops)
        self.assertFalse(self.directory.exists())

    def test_space_dropped(self):
        self.after['swapon'] = lambda: setattr(self, 'space', 110*G-1)
        self.assertNotEqual(self.cli(), 0)
        self.assertIn('swapoff', self.ops)
        self.assertFalse(self.directory.exists())

    def test_preallocation_failure(self):
        with patch.object(os, 'posix_fallocate', side_effect=OSError(), create=True):
            self.assertNotEqual(self.cli(), 0)
        self.assertNotIn('mkswap', self.ops)
        self.assertFalse(self.directory.exists())

    def test_partial_activation_cleanup(self):
        for op in ('mkswap', 'swapon'):
            with self.subTest(op=op):
                self.fail_ops = {op}
                self.assertNotEqual(self.cli(), 0)
                self.assertIn(op, self.ops)
                self.assertFalse(self.directory.exists())
                self.assertEqual(self.cli('cleanup'), 0)
                self.assertNotIn('swapoff', self.ops)
                self.root.rename(self.tmp/op)
                self.root.mkdir(mode=0o700)
                self.audit.mkdir(mode=0o700)

    def test_cleanup_preserves_original_failure(self):
        def interrupted():
            raise subprocess.CalledProcessError(143, ['swapon'])
        self.after['swapon'] = interrupted
        self.fail_ops = {'swapoff'}
        self.assertEqual(self.cli(), 143)
        self.assertIn('swapoff', self.ops)
        self.assertTrue(self.file.exists())
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertTrue(self.file.exists())
        self.fail_ops.clear()
        self.assertEqual(self.cli('cleanup'), 0)
        self.assertFalse(self.directory.exists())

    def test_still_active_or_unknown_never_unlinked(self):
        self.assertEqual(self.cli(), 0)
        self.after['swapoff'] = lambda: self.table(active=True)
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertTrue(self.file.exists())
        self.swaps.write_text('malformed\n')
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertTrue(self.file.exists())

    def test_cleanup_requires_original_run_mount_and_file(self):
        self.assertEqual(self.cli(), 0)
        with patch.dict(os.environ, {'GITHUB_SHA':'b'*40}):
            self.assertNotEqual(self.cli('cleanup'), 0)
        self.mount_id += 1
        self.mounts()
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.mount_id -= 1
        self.mounts()
        self.file.rename(self.tmp/'original')
        self.file.write_text('foreign')
        self.file.chmod(0o600)
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertEqual(self.file.read_text(), 'foreign')
        self.assertNotIn('swapoff', self.ops)

    def test_incomplete_ownership_never_authorizes_swapoff(self):
        self.assertEqual(self.cli(), 0)
        state = self.record('swap-state')
        del state['inode']
        (self.audit/'swap-state.json').write_text(json.dumps(state))
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertNotIn('swapoff', self.ops)
        self.assertTrue(self.file.exists())

    def test_contradictory_cleanup_state(self):
        self.assertEqual(self.cli(), 0)
        state = self.record('swap-state')
        for phase in ('cleaned', 'planned'):
            with self.subTest(phase=phase):
                (self.audit/'swap-state.json').write_text(json.dumps(dict(state, phase=phase)))
                self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertNotIn('swapoff', self.ops)
        self.assertTrue(self.file.exists())

    def test_nested_mount_after_format(self):
        def remount():
            with (self.proc/'self/mountinfo').open('a') as stream:
                stream.write(f'67 33 8:1 /source {self.file} rw - ext4 /dev/root rw\n')
        self.after['mkswap'] = remount
        self.assertNotEqual(self.cli(), 0)
        self.assertNotIn('swapon', self.ops)
        self.assertTrue(self.file.exists())
        self.assertNotEqual(self.cli('cleanup'), 0)

    def test_foreign_replacement_after_swapoff(self):
        def replace():
            self.file.rename(self.tmp/'original')
            self.file.symlink_to(self.tmp/'original')
        self.assertEqual(self.cli(), 0)
        self.after['swapoff'] = replace
        self.assertNotEqual(self.cli('cleanup'), 0)
        self.assertTrue(self.file.is_symlink())

    def test_budget_lost_after_directory_creation(self):
        def changing(root, *args, diagnostic=None):
            if self.directory.exists():
                self.inodes = 1000004
            return self.storage(root)
        with (patch.object(swap, 'storage_samples', side_effect=changing),
              patch.object(os, 'posix_fallocate', side_effect=OSError()) as allocate):
            self.assertNotEqual(self.cli(), 0)
        allocate.assert_not_called()
        self.assertFalse(self.directory.exists())

    def test_refuse_second_activation(self):
        self.assertEqual(self.cli(), 0)
        original = self.record('swap-state')
        self.assertNotEqual(self.cli(), 0)
        self.assertEqual(self.record('swap-state'), original)
        self.assertEqual(self.ops.count('swapon'), 1)
        self.assertEqual(self.cli('cleanup'), 0)

    def test_cleanup_without_setup(self):
        self.assertEqual(self.cli('cleanup'), 0)
        self.assertEqual(self.ops, ['authorize'])

    def extra_pass(self, failure=None):
        (self.audit/'before-cleaner.json').write_text('{"cleaner_required":true}')
        self.space = 110*G+self.size-51
        path = '/usr/share/az_15.6.1'
        def process(argv, **kwargs):
            if argv[0] == '/usr/bin/du':
                self.assertEqual(argv, ['/usr/bin/du', '-sx', '-B1', '--', path])
                self.assertEqual(self.ops, ['authorize'])
                fd = os.open(self.audit, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)
                self.ops.append('du')
                return subprocess.CompletedProcess(argv, 0, b'99\t'+path.encode()+b'\n', b'')
            if argv[:3] == ['/usr/bin/sudo', '-n', '/usr/bin/rm']:
                self.assertEqual(argv[3:], ['-rf', '--one-file-system', '--', path])
                self.assertFalse((self.audit/'swap-plan.json').exists())
                self.assertEqual(self.record('reclaim')['items'][-1]['status'], 'pending')
                self.ops.append('rm')
                self.space += 51
                if failure:
                    raise subprocess.CalledProcessError(failure, argv, stderr=b'PRIVATE')
                return subprocess.CompletedProcess(argv, 0)
            return self.command(argv, **kwargs)
        self.enterContext(patch('subprocess.run', side_effect=process))
        self.enterContext(patch.object(runner, '_extra_identity', create=True,
                          side_effect=lambda root, p: (1,2) if str(p)==path else None))

    def test_extra_activation_order(self):
        self.extra_pass()
        with self.assertRaisesRegex(SystemExit, 'MISSING-EVIDENCE'):
            runner.check_capacity(self.root, 'skipped')
        with patch.dict(os.environ, RUNNER_KIND='self-hosted'), self.assertRaisesRegex(SystemExit, 'INVALID-RUNNER'):
            runner.check_capacity(self.root, 'success')
        self.assertFalse(self.ops)
        self.fail_ops.add('authorize')
        with self.assertRaises(SystemExit):
            runner.check_capacity(self.root, 'success')
        self.assertFalse((self.audit/'reclaim.json').exists())
        self.assertEqual(self.ops, ['authorize'])
        self.ops.clear()
        self.fail_ops.clear()
        runner.check_capacity(self.root, 'success')
        self.assertEqual(self.ops, ['authorize','du','rm','mkswap','swapon'])
        self.assertEqual(self.record('reclaim')['items'][0]['status'], 'removed')
        plan = self.record('swap-plan')
        self.assertEqual((plan['free_bytes'], plan['mnt_status']), (110*G+self.size, 'not-mounted'))
        self.assertEqual(self.record('swap-active')['placement'], 'workspace')
        self.assertEqual(self.cli('cleanup'), 0)

    def test_extra_replay_fences(self):
        self.extra_pass()
        for name in ('swap-plan','swap-state','swap-active','swap-failed','swap-preallocation-failed','reclaim'):
            entry = self.audit/(name+'.json')
            entry.symlink_to(self.tmp/'absent')
            with self.subTest(name=name), self.assertRaises(SystemExit):
                runner.check_capacity(self.root, 'success')
            self.assertTrue(entry.is_symlink())
            entry.unlink()
            self.assertFalse((self.audit/'swap-plan.json').exists())
            self.assertFalse((self.audit/'reclaim.json').exists())
        self.assertEqual(self.ops, ['authorize']*6)

    def test_extra_receipt_consumes_last_spare_inode(self):
        self.extra_pass()
        self.inodes = 1000006  # handoff + five lifecycle objects, no room for reclaim receipt
        with self.assertRaises(SystemExit):
            runner.check_capacity(self.root, 'success')
        self.assertEqual(self.record('reclaim')['items'], [])
        self.assertEqual(self.record('swap-plan')['free_inodes'], 1000004)
        self.assertEqual(self.ops, ['authorize'])

    def test_extra_missing_post_removal_measurement(self):
        self.extra_pass()
        def missing(root):
            if 'rm' in self.ops:
                raise OSError('PRIVATE')
            return self.measure(root)
        with patch.object(runner, 'measure', side_effect=missing), self.assertRaises(SystemExit):
            runner.check_capacity(self.root, 'success')
        self.assertEqual((self.audit/'reason').read_text(), 'MISSING-EVIDENCE\n')
        receipt = self.record('reclaim')
        self.assertEqual(receipt['items'][0]['status'], 'removed')
        self.assertIsNone(receipt['items'][0]['after_bytes'])
        self.assertIsNone(receipt['after_bytes'])
        self.assertEqual(self.ops, ['authorize','du','rm'])

    def test_extra_native_failure_precedes_diagnostics(self):
        for native, code in ((1,1), (137,137), (-9,137)):
            with self.subTest(native=native):
                self.extra_pass(native)
                publish = swap._write
                def write(path, data, **kwargs):
                    if native == -9 and 'rm' in self.ops:
                        raise OSError('PRIVATE')
                    publish(path, data, **kwargs)
                with patch.object(swap, '_write', side_effect=write), self.assertRaises(SystemExit) as failure:
                    runner.check_capacity(self.root, 'success')
                self.assertEqual(failure.exception.code, code)
                self.assertEqual((self.audit/'reason').read_text(), 'EXTRA-CLEANUP\n')
                self.assertEqual(self.ops, ['authorize','du','rm'])
                self.assertFalse((self.audit/'swap-plan.json').exists())
                item = self.record('reclaim')['items'][0]
                self.assertEqual(item['status'], 'pending' if native == -9 else 'failed')
                self.assertEqual(item['after_bytes'], None if native == -9 else self.space)
                (self.audit/'reclaim.json').unlink()
                self.ops.clear()

    def test_driver_activates_before_resampling(self):
        (self.audit/'before-cleaner.json').write_text('{"cleaner_required":false}')
        def measured(root):
            if 'swapon' not in self.ops:
                return self.measure(root)
            self.assertEqual(self.record('swap-active')['placement'],'workspace')
            return dict(runner.memory_sample(self.proc,self.cg),cpu=2,free_bytes=110*G,free_inodes=1000000)
        with patch.object(runner,'measure',side_effect=measured):
            runner.check_capacity(self.root,'skipped')
        saved = json.loads((self.audit/'before-sync.json').read_bytes())
        self.assertEqual((saved['effective_swap_bytes'],saved['jobs']),(12*G,2))
        self.assertEqual(self.cli('cleanup'),0)

    def test_driver_records_final_gap_without_activation(self):
        (self.audit/'before-cleaner.json').write_text('{"cleaner_required":true}')
        self.space = 110*G+self.size-51
        with self.assertRaises(SystemExit):
            runner.check_capacity(self.root,'success')
        self.assertEqual(self.record('swap-plan')['gap_bytes'],51)
        self.assertEqual(len(self.record('reclaim')['items']),14)
        self.assertEqual((self.audit/'reason').read_text(), 'BLOCKED-CAPACITY\n')
        self.assertFalse((self.audit/'before-sync.json').exists())
        self.assertEqual(self.ops,['authorize'])

    def failed_capacity(self, reason):
        from tools.ci.report import load_audit, capacity_summary, public_report
        (self.audit/'before-cleaner.json').write_text('{"cleaner_required":false}')
        with self.assertRaises(SystemExit) as failure:
            runner.check_capacity(self.root,'skipped')
        self.assertFalse((self.audit/'swap-active.json').exists())
        self.assertFalse((self.audit/'before-sync.json').exists())
        audit = load_audit(self.audit)
        audit['capacity-time'] = dict(code=failure.exception.code,seconds=1)
        run = dict(sha='a'*40,run_id='42',attempt='1',prepare='success',cleaner='skipped',capacity='failure',
                   sync='skipped',compile='skipped',inspect='skipped',swap_cleanup='failure')
        report = public_report(audit,run)
        self.assertEqual((report['first_failure'],report['reason'],report['exit_code']),('capacity',reason,1))
        return report['resource_samples'], capacity_summary(audit,'capacity')

    def test_existing_swap_verification_workspace_gap(self):
        self.total = 12*G
        self.memory(self.total)
        self.table()
        self.space = 110*G+4096
        initial = self.storage(self.root)
        self.space -= 8192
        with patch.object(swap,'storage_samples',side_effect=[initial,initial,self.storage(self.root)]):
            samples, row = self.failed_capacity('BLOCKED-CAPACITY')
        self.assertEqual(samples['swap-plan']['gap'],{})
        self.assertEqual(samples['swap-failed']['gap'],{'free_bytes':4096})
        self.assertIs(self.record('swap-failed')['ok'],False)
        self.assertEqual((row['free_bytes'],row['gap_bytes']),(110*G-4096,4096))
        self.assertEqual(self.ops,['authorize'])

    def test_failed_rollback_preserves_effective_gaps(self):
        def shrink():
            (self.cg/'memory.swap.max').write_text(str(12*G-17))
            (self.cg/'memory.max').write_text(str(12*G-31))
            self.inodes = 1000005  # plan, state, handoff, file and directory: 1,000,000 left
        self.after['swapon'] = shrink
        self.fail_ops.add('swapoff')
        samples,row = self.failed_capacity('BLOCKED-CAPACITY')
        self.assertIn('swapoff',self.ops)
        self.assertEqual(samples['swap-failed']['gap'],dict(effective_swap_bytes=17,ram_bytes=31,free_inodes=1))
        self.assertEqual((row['swap_gap_bytes'],row['ram_gap_bytes'],row['inode_gap']),(17,31,1))
        self.assertNotEqual(self.cli('cleanup'),0)

    def test_separate_volume_verification_gap(self):
        def changed(root,*args,diagnostic=None):
            work,other = self.storage(root)
            if 'swapon' in self.ops:
                other['free_bytes'] = G-41
            return work,other
        with self.root_owned_parent(), patch.object(swap,'storage_samples',side_effect=changed):
            samples,row = self.failed_capacity('BLOCKED-CAPACITY')
        self.assertEqual(samples['swap-failed']['gap'],{'separate_free_bytes':41})
        self.assertEqual((row['separate_free_bytes'],row['separate_gap_bytes']),(G-41,41))
        self.assertEqual(row['gap_bytes'],0)
        self.assertFalse(self.directory.exists())

    def test_unavailable_verification_measurement(self):
        self.after['swapon'] = (self.proc/'meminfo').unlink
        samples,row = self.failed_capacity('MISSING-EVIDENCE')
        self.assertNotIn('swap-failed',samples)
        self.assertIsNone(row['gap_bytes'])

    def test_swapon_operation_failure_is_not_a_measured_gap(self):
        self.fail_ops.add('swapon')
        samples,_ = self.failed_capacity('SWAP-SETUP')
        self.assertNotIn('swap-failed',samples)

    def test_lost_swap_table_is_missing_evidence(self):
        self.after['swapon'] = self.swaps.unlink
        samples,row = self.failed_capacity('MISSING-EVIDENCE')
        self.assertNotIn('swap-failed',samples)
        self.assertIsNone(row['gap_bytes'])
        self.assertNotIn('swapoff',self.ops)

    def test_unwritable_failure_sample_cannot_certify_or_replay_plan(self):
        def obstruct():
            self.space = 110*G-7
            (self.audit/'swap-failed.json').mkdir()
        self.after['swapon'] = obstruct
        samples,row = self.failed_capacity('MISSING-EVIDENCE')
        self.assertNotIn('swap-failed',samples)
        self.assertIsNone(row['gap_bytes'])
        self.assertIn('swapoff',self.ops)

    def preallocation_loss(self,separate,after_directory,*,inode_only=False):
        if separate:
            self.enterContext(self.root_owned_parent())
        self.space = 110*G+(0 if separate else self.size)
        def changed(root,*args,diagnostic=None):
            work,other = self.storage(root)
            if (self.audit/'swap-state.json').exists() and (not after_directory or self.directory.exists()):
                volume = other if separate else work
                if not inode_only:
                    volume['free_bytes'] -= 4096
                if inode_only:
                    volume['free_inodes'] = (0 if separate else 1000001)+int(not after_directory)
            return work,other
        with (patch.object(swap,'storage_samples',side_effect=changed),
              patch.object(os,'posix_fallocate',create=True) as allocate):
            samples,row = self.failed_capacity('BLOCKED-CAPACITY')
        allocate.assert_not_called()
        self.assertNotIn('mkswap',self.ops)
        self.assertFalse(self.directory.exists())
        self.assertEqual(samples['swap-plan']['gap'],{})
        self.assertNotIn('swap-failed',samples)
        name = 'swap-preallocation-failed'
        self.assertIs(self.record(name)['ok'],False)
        failed = samples[name]
        self.assertEqual(failed['checkpoint'],'before-file' if after_directory else 'before-directory')
        self.assertEqual(failed['placement'],'separate' if separate else 'workspace')
        prefix = 'separate_' if separate else ''
        if inode_only:
            self.assertEqual(failed['gap'],{prefix+'free_inodes':1})
            self.assertEqual(row[prefix+'inode_gap'],1)
        else:
            self.assertEqual(failed['gap'],{prefix+'free_bytes':4096})
            self.assertEqual(row[prefix+'gap_bytes'],4096)
            self.assertEqual(row[prefix+'free_bytes'],(G if separate else 110*G)+self.size-4096)
        self.assertEqual(row['swap_gap_bytes'],0)
        if separate:
            self.assertEqual(row['gap_bytes'],0)
            self.assertEqual(self.ops,['authorize','mkdir','chown','rmdir'] if after_directory else ['authorize'])

    def test_workspace_loss_after_audit_writes(self):
        self.preallocation_loss(False,False)

    def test_workspace_loss_after_directory(self):
        self.preallocation_loss(False,True)

    def test_separate_loss_after_audit_writes(self):
        self.preallocation_loss(True,False)

    def test_separate_loss_after_directory(self):
        self.preallocation_loss(True,True)

    def test_workspace_inode_loss_before_directory(self):
        self.preallocation_loss(False,False,inode_only=True)

    def test_workspace_inode_loss_before_file(self):
        self.preallocation_loss(False,True,inode_only=True)

    def test_separate_inode_loss_before_directory(self):
        self.preallocation_loss(True,False,inode_only=True)

    def test_separate_inode_loss_before_file(self):
        self.preallocation_loss(True,True,inode_only=True)

    def test_unavailable_preallocation_volume(self):
        self.separate = True
        def missing(root,*args,diagnostic=None):
            work,other = self.storage(root)
            return work,None if (self.audit/'swap-state.json').exists() else other
        with patch.object(swap,'storage_samples',side_effect=missing):
            samples,row = self.failed_capacity('MISSING-EVIDENCE')
        self.assertNotIn('swap-preallocation-failed',samples)
        self.assertIsNone(row['gap_bytes'])

    def test_fallocate_error_is_not_a_measured_deficit(self):
        with patch.object(os,'posix_fallocate',side_effect=OSError(),create=True):
            samples,_ = self.failed_capacity('SWAP-SETUP')
        self.assertNotIn('swap-preallocation-failed',samples)

    def test_incomplete_mount_record_never_authorizes_cleanup(self):
        self.assertEqual(self.cli(),0)
        state = self.record('swap-state')
        del state['work']['inode']
        (self.audit/'swap-state.json').write_text(json.dumps(state))
        self.assertNotEqual(self.cli('cleanup'),0)
        self.assertNotIn('swapoff',self.ops)
        self.assertTrue(self.file.exists())

    def test_separate_workspace_and_volume_reserves_before_file(self):
        def changed(root,*args,diagnostic=None):
            work,other = self.storage(root)
            if 'chown' in self.ops:
                work.update(free_bytes=110*G-3,free_inodes=1000000)
                other.update(free_bytes=self.size+G-17,free_inodes=0)
                (self.cg/'memory.max').write_text(str(12*G-5))
                (self.cg/'memory.swap.max').write_text(str(12*G-9))
            return work,other
        with self.root_owned_parent(), patch.object(swap,'storage_samples',side_effect=changed):
            samples,row = self.failed_capacity('BLOCKED-CAPACITY')
        self.assertEqual(samples['swap-preallocation-failed']['gap'],dict(free_bytes=3,free_inodes=1,
                         separate_free_bytes=17,separate_free_inodes=1,ram_bytes=5,swap_max_bytes=9))
        self.assertEqual((row['gap_bytes'],row['separate_gap_bytes'],row['ram_gap_bytes'],row['swap_gap_bytes']),
                         (3,17,5,9))
        self.assertEqual(self.ops,['authorize','mkdir','chown','rmdir'])
