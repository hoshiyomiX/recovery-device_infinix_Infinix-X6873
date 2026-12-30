import os
import stat
import subprocess
import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import Mock, patch
from tools.ci import runner
from tools.ci.runner import budget
from tools.ci.report import public_report


G = 1 << 30


class Stage2BCapacityTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.proc = tmp/'proc'
        (self.proc/'self').mkdir(parents=True)
        (self.proc/'self/cgroup').write_text('0::/actions/job\n')
        (self.proc/'meminfo').write_text('MemTotal: 16777216 kB\nMemAvailable: 4194304 kB\n'
                                         'SwapTotal: 3145724 kB\nSwapFree: 1048576 kB\n')
        self.cg = tmp/'cgroup'
        self.job = self.cg/'actions/job'
        self.job.mkdir(parents=True)
        self.work = dict(device=2049, mount_id=33, free_bytes=111*G, free_inodes=1000000)

    def sample(self):
        return runner.memory_sample(self.proc, self.cg)

    def test_effective_swap_limits(self):
        sample = self.sample()
        self.assertEqual((sample['swap_bytes'], sample['swap_free_bytes']), (3221221376, G))
        self.assertIsNone(sample['swap_max_bytes'])
        self.assertIsNone(sample['swap_current_bytes'])
        self.assertEqual(sample['effective_swap_bytes'], 3221221376)
        self.assertEqual(sample['swap_headroom_bytes'], G)
        other = dict(self.work, device=2065, mount_id=55, free_bytes=11*G)
        self.assertEqual(runner.plan_capacity(self.work, other, sample, 4096)['placement'], 'separate')
        (self.job/'memory.swap.current').write_text('0')
        for limit, effective, placement in (('max', 3221221376, 'separate'), (0, 0, 'blocked'),
                                             (8*G, 3221221376, 'blocked'), (12*G, 3221221376, 'separate')):
            with self.subTest(limit=limit):
                (self.job/'memory.swap.max').write_text(str(limit))
                sample = self.sample()
                self.assertEqual(sample['swap_max_bytes'], limit)
                self.assertEqual(sample['effective_swap_bytes'], effective)
                self.assertEqual(sample['swap_headroom_bytes'], min(G, effective))
                plan = runner.plan_capacity(self.work, other, sample, 4096)
                self.assertEqual(plan['placement'], placement)
                self.assertFalse(plan['cleanup_required'])
        (self.job.parent/'memory.swap.max').write_text(str(2*G))
        (self.job.parent/'memory.swap.current').write_text(str(2*G-500))
        sample = self.sample()
        self.assertEqual(sample['effective_swap_bytes'], 2*G)
        self.assertEqual(sample['swap_headroom_bytes'], 500)
        self.assertEqual(sample['swap_current_bytes'], 0)
        plan = runner.plan_capacity(self.work, None, sample, 4096)
        self.assertEqual(plan['placement'], 'blocked')
        self.assertFalse(plan['cleanup_required'])

    def test_ram_headroom_uses_each_ancestor_usage(self):
        (self.job/'memory.max').write_text(str(13*G))
        (self.job/'memory.current').write_text(str(7*G))
        (self.cg/'memory.max').write_text(str(14*G))
        (self.cg/'memory.current').write_text(str(14*G-1))
        sample = self.sample()
        self.assertEqual((sample['available_bytes'], sample['ram_bytes']), (4*G, 13*G))
        self.assertEqual(sample['memory_current_bytes'], 7*G)
        self.assertEqual(sample['ram_headroom_bytes'], 1)
        self.assertTrue(runner.plan_capacity(self.work, None, sample, 4096)['cleanup_required'])
        (self.cg/'memory.max').write_text(str(11*G))
        self.assertEqual(self.sample()['ram_headroom_bytes'], 0)
        self.assertFalse(runner.plan_capacity(self.work, None, self.sample(), 4096)['cleanup_required'])

    def test_corrupt_measurements_are_not_absent_controllers(self):
        for file, bad in ((self.job/'memory.swap.max',''), (self.job/'memory.swap.current','max'),
                          (self.job.parent/'memory.swap.max','-1'), (self.cg/'memory.max','1_000'),
                          (self.job/'memory.current','unknown'), (self.job/'memory.swap.max',str(1<<64)),
                          (self.proc/'self/cgroup','0::/../other'),
                          (self.proc/'self/cgroup','garbage'), (self.proc/'meminfo','SwapTotal: -10 kB')):
            with self.subTest(file=file, bad=bad):
                original = file.read_text() if file.exists() else None
                file.write_text(bad)
                with self.assertRaises(ValueError):
                    self.sample()
                if original is None:
                    file.unlink()
                else:
                    file.write_text(original)

    def test_cleanup_reserves_swap(self):
        sample = self.sample()
        with patch('os.sysconf', side_effect={'SC_PAGE_SIZE':4096}.__getitem__):
            plan = runner.plan_capacity(self.work, None, sample)
        self.assertEqual(plan['placement'], 'blocked')
        self.assertEqual(plan['file_bytes'], 9663684608)
        self.assertEqual(plan['gap_bytes'], 8589942784)
        self.assertTrue(plan['cleanup_required'])
        other = dict(self.work, device=2065, mount_id=55, free_bytes=11*G)
        separate = runner.plan_capacity(self.work, other, sample, 4096)
        self.assertEqual(separate['placement'], 'separate')
        self.assertFalse(separate['cleanup_required'])
        for work, memory in ((dict(self.work, free_inodes=999999), sample),
                             (self.work, dict(sample, ram_bytes=12*G-1)),
                             (dict(self.work, free_bytes=None), sample), ({}, sample)):
            for candidate in (None, other):
                plan = runner.plan_capacity(work, candidate, memory, 4096)
                self.assertEqual(plan['placement'], 'blocked')
                self.assertFalse(plan['cleanup_required'])

    def test_post_allocation_capacity(self):
        for checkpoint, disk, inodes in (('before-sync',110,1000000), ('after-sync',29,300000),
                                         ('before-soong',28,300000)):
            sample = dict(cpu=4, ram_bytes=12*G, free_bytes=disk*G, free_inodes=inodes,
                          swap_bytes=13*G, effective_swap_bytes=12*G)
            self.assertTrue(runner.stage2b_budget(sample, checkpoint)['ok'])
            for key in ('free_bytes', 'free_inodes', 'ram_bytes', 'effective_swap_bytes'):
                result = runner.stage2b_budget({**sample, key:sample[key]-1}, checkpoint)
                self.assertFalse(result['ok'])
                self.assertEqual(result['gap'], {key:1})


class ExtraReclaimTests(unittest.TestCase):
    start = 119482998784
    needed = 127775285248
    paths = ('/usr/share/az_15.6.1', '/usr/local/julia1.13.4', '/opt/az',
             '/usr/lib/google-cloud-sdk', '/usr/local/aws-cli', '/usr/local/aws-sam-cli',
             '/usr/local/share/chromium', '/opt/google/chrome', '/opt/microsoft/msedge',
             '/usr/lib/firefox', '/usr/local/sqlpackage', '/usr/local/share/vcpkg',
             '/usr/share/kotlinc', '/opt/microsoft/powershell/7')

    def setUp(self):
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('unexpected process')))
        self.enterContext(patch('subprocess.run', side_effect=self.du))
        self.enterContext(patch.object(runner.swap, '_sudo', side_effect=self.remove))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root/'audit').mkdir(mode=0o700)
        self.receipt = self.root/'audit/reclaim.json'
        self.work = dict(device=self.root.stat().st_dev, mount_id=33, free_bytes=self.start, free_inodes=2000000)
        self.other = None
        self.memory = dict(cpu=4, ram_bytes=16*G, swap_bytes=3221221376, swap_max_bytes='max')
        self.enterContext(patch.object(runner, 'measure', side_effect=lambda root: self.memory.copy()))
        self.enterContext(patch.object(runner.swap, 'storage_samples', side_effect=lambda root: (self.work, self.other)))
        self.enterContext(patch('os.sysconf', side_effect={'SC_PAGE_SIZE':4096}.__getitem__))
        self.enterContext(patch.object(runner.swap, 'PROC', self.root))
        (self.root/'self').mkdir()
        self.info = self.root/'self/mountinfo'
        self.info.write_text('33 1 8:1 / / rw - ext4 /dev/root rw\n')
        self.now = 0
        self.enterContext(patch('time.monotonic', side_effect=lambda: self.now))
        self.probes, self.removed, self.gains = [], [], []
        self.entries = {}
        self.first = Path(self.paths[0])
        self.install(self.first)
        real_stat, real_resolve = Path.stat, Path.resolve

        def inspect(path, **kwargs):
            if path.is_relative_to(self.root):
                return real_stat(path, **kwargs)
            if path not in self.entries:
                raise FileNotFoundError()
            return self.entries[path]

        self.enterContext(patch.object(Path, 'stat', inspect))
        self.enterContext(patch.object(Path, 'lstat', lambda p: inspect(p, follow_symlinks=False)))
        self.enterContext(patch.object(Path, 'is_dir', lambda p: stat.S_ISDIR(inspect(p).st_mode)))
        self.enterContext(patch.object(Path, 'resolve', lambda p, **kw: real_resolve(p, **kw)
                                if p.is_relative_to(self.root) else p))
        self.enterContext(patch.object(Path, 'is_mount', return_value=False))

    def install(self, path):
        for entry in (path, *path.parents):
            self.entries[entry] = Mock(st_uid=0, st_mode=stat.S_IFDIR|0o755,
                                       st_ino=10, st_dev=self.work['device'])

    def du(self, argv, **kwargs):
        self.assertIn(argv[-1], self.paths)
        self.assertEqual(argv[:-1], ['/usr/bin/du', '-sx', '-B1', '--'])
        self.assertGreater(kwargs['timeout'], 0)
        self.assertLessEqual(kwargs['timeout'], min(5, 90-self.now))
        self.assertTrue(kwargs.get('capture_output') or kwargs.get('stderr') == subprocess.PIPE)
        self.probes.append(argv[-1])
        return subprocess.CompletedProcess(argv, 0, f'{9*G}\t{argv[-1]}\n'.encode(), b'')

    def remove(self, *argv):
        self.assertEqual(argv, ('/usr/bin/rm', '-rf', '--one-file-system', '--', self.probes[-1]))
        pending = runner.swap._read(self.receipt)['items'][-1]
        self.assertEqual((pending['status'], pending['before_bytes'], pending['after_bytes']),
                         ('pending', self.work['free_bytes'], None))
        self.removed.append(argv[-1])
        self.work['free_bytes'] += self.gains.pop(0)

    def reclaim(self):
        result = runner.reclaim_extra(self.root)
        if self.receipt.exists():
            self.assertEqual(runner.swap._read(self.receipt), result)
            self.receipt.unlink()
        return result

    def test_extra_capacity_replay(self):
        for path in self.paths:
            self.install(Path(path))
        self.gains = [0, 8292286463, 1]
        result = self.reclaim()
        self.assertEqual((result['before_bytes'], result['after_bytes']), (self.start, self.needed))
        self.assertEqual(self.probes, list(self.paths[:3]))
        self.assertEqual(self.removed, self.probes)
        self.assertEqual(result['items'], [
            dict(id=name, status='removed', estimated_bytes=9*G, before_bytes=before, after_bytes=after)
            for name, before, after in [('az-modules', self.start, self.start),
                ('julia', self.start, self.needed-1), ('azure', self.needed-1, self.needed)]])
        self.work['free_bytes'] = self.start
        self.gains = [9*G]
        self.assertEqual(self.reclaim()['after_bytes']-self.needed, 1371389952)
        self.work['free_bytes'] = self.start
        self.gains = [0]*14
        ids = 'az-modules julia azure gcloud aws sam chromium chrome edge firefox sqlpackage vcpkg kotlin powershell'
        self.assertEqual([item['id'] for item in self.reclaim()['items']], ids.split())
        self.assertEqual(self.removed[4:], list(self.paths))

    def test_extra_receipt_reaches_capacity_summary(self):
        from tools.ci.report import capacity_summary, load_audit
        for path in self.paths:
            self.install(Path(path))
        self.gains = [0]*13+[8292286464]
        runner.reclaim_extra(self.root)
        row = capacity_summary(load_audit(self.root/'audit'),'capacity')
        self.assertIsInstance(row.get('reclaim'),dict)
        receipt = row['reclaim']
        self.assertEqual(receipt['delta_bytes'],8292286464)
        self.assertEqual([item['delta_bytes'] for item in receipt['items']],[0]*13+[8292286464])
        self.assertEqual(receipt['items'][-1]['id'],'powershell')
        self.assertNotIn('/usr/',str(row))

    def test_extra_refuses_unsafe_or_unnecessary(self):
        for field, value in [('ram_bytes', 12*G-1), ('swap_max_bytes', 12*G-1),
                             ('free_inodes', 1000004), ('free_bytes', self.needed)]:
            with self.subTest(field=field), patch.dict(self.memory if field in self.memory else self.work, {field:value}):
                self.reclaim()
        self.other = dict(self.work, device=self.work['device']+1, mount_id=55)
        self.reclaim()
        self.other = None
        self.assertFalse(self.probes)
        for path, changes in [(self.first, dict(st_dev=self.work['device']+1)),
                              (self.first, dict(st_uid=1)), (self.first, dict(st_mode=stat.S_IFLNK|0o755)),
                              (self.first.parent, dict(st_mode=stat.S_IFLNK|0o755)),
                              (self.first.parent, dict(st_mode=stat.S_IFDIR|0o775)),
                              (Path('/usr'), dict(st_uid=1)), (Path('/'), dict(st_mode=stat.S_IFDIR|0o757))]:
            with self.subTest(path=path, changes=changes), patch.multiple(self.entries[path], **changes):
                self.assertEqual(self.reclaim()['items'][0]['status'], 'skipped')
        self.install(Path('/opt/foreign'))
        self.assertIsNone(runner._extra_identity(self.root, Path('/opt/foreign')))
        self.assertFalse(self.probes)

    def test_extra_rejects_ancestor_bind_before_probe_and_removal(self):
        self.check_bind_guard('/unrelated /opt/google')

    def test_extra_rejects_nested_bind_with_nbsp_root_before_probe_and_removal(self):
        self.check_bind_guard('/src\u00a0dir /opt/google/chrome/bound')

    def check_bind_guard(self, root_and_target):
        root_mount = self.info.read_text()
        redirected = root_mount+f'42 33 8:1 {root_and_target} rw - ext4 /dev/root rw\n'
        chrome = Path('/opt/google/chrome')
        del self.entries[self.first]
        self.install(chrome)

        def bind_after_probe(argv, **kwargs):
            result = self.du(argv, **kwargs)
            self.info.write_text(redirected)
            return result

        for late in (False, True):
            with self.subTest(late=late), patch('subprocess.run', side_effect=bind_after_probe):
                self.info.write_text(root_mount if late else redirected)
                self.probes.clear()
                self.removed.clear()
                self.gains = [0]
                result = self.reclaim()
                self.assertEqual(self.removed, [])
                self.assertEqual(self.probes, [str(chrome)] if late else [])
                self.assertEqual(next(i for i in result['items'] if i['id']=='chrome')['status'], 'skipped')

    def test_extra_rechecks_after_pending_receipt(self):
        publish = runner.swap._write
        def changed(path, data, **kwargs):
            publish(path, data, **kwargs)
            if data['items'] and data['items'][-1]['status']=='pending':
                if change == 'mount':
                    with self.info.open('a') as stream:
                        stream.write('42 33 8:1 /bind /usr/share/az_15.6.1\\057child\\040dir rw - ext4 /dev/root rw\n')
                elif change == 'capacity':
                    self.work['free_bytes'] = self.needed
                else:
                    self.entries[self.first].st_ino += 1
        for change in ('inode', 'capacity', 'mount'):
            self.work['free_bytes'] = self.start
            with self.subTest(change=change), patch.object(runner.swap, '_write', side_effect=changed):
                self.assertEqual(self.reclaim()['items'][0]['status'], 'skipped')
        self.assertEqual(self.probes, [str(self.first)]*3)
        self.assertFalse(self.removed)

    def test_extra_measurement_limits(self):
        def probe(argv, **kwargs):
            result = self.du(argv, **kwargs)
            if case == 'timeout':
                raise subprocess.TimeoutExpired(argv, 1)
            if case == 'stderr':
                result.stderr = b'PRIVATE'
            elif case == 'expired':
                self.now = 90
            elif case == 'enough':
                self.work['free_bytes'] = self.needed
            elif case == 'failed':
                result.returncode = 1
            else:
                result.stdout = case
            return result
        for case in ('timeout', 'stderr', 'failed', b'', b'-1', b'0', b'12MB', b'9'*100, 'expired', 'enough'):
            self.now = 0
            with self.subTest(case=case), patch('subprocess.run', side_effect=probe):
                result = self.reclaim()
                self.assertNotIn('PRIVATE', str(result))
                self.assertEqual(result['items'][0]['status'], 'skipped' if case in ('expired','enough') else 'unmeasured')
        self.assertFalse(self.removed)

    def test_extra_external_closure_after_skipped_or_unmeasured(self):
        self.install(Path(self.paths[1]))
        identity = runner._extra_identity

        def check(root, path):
            if path == self.first and status == 'skipped':
                self.work['free_bytes'] = self.needed
                return None
            return identity(root, path)

        def probe(argv, **kwargs):
            result = self.du(argv, **kwargs)
            if argv[-1] == str(self.first):
                self.work['free_bytes'] = self.needed
                result.returncode = 1
            return result

        for status in ('skipped', 'unmeasured'):
            with (self.subTest(status=status), patch.object(runner, '_extra_identity', side_effect=check),
                  patch('subprocess.run', side_effect=probe)):
                self.work['free_bytes'] = self.start
                self.probes.clear()
                result = self.reclaim()
                self.assertEqual(self.probes, [] if status == 'skipped' else [str(self.first)])
                self.assertEqual(self.removed, [])
                self.assertEqual((result['before_bytes'], result['after_bytes']), (self.start, self.needed))
                self.assertEqual([(i['id'], i['status']) for i in result['items']], [('az-modules', status)])

    def test_extra_deadline_limits_next_probe(self):
        for path in self.paths[1:3]:
            self.install(Path(path))
        def slow(argv, **kwargs):
            result = self.du(argv, **kwargs)
            self.now = 89 if len(self.probes)==1 else 90
            return result
        self.gains = [0]
        with patch('subprocess.run', side_effect=slow):
            self.reclaim()
        self.assertEqual(self.probes, list(self.paths[:2]))
        self.assertEqual(self.removed, [str(self.first)])


class PilotTests(unittest.TestCase):
    def test_run_51940928383_needs_space_before_sync(self):
        sample = dict(cpu=4,ram_bytes=16760315904,free_inodes=17512180,free_bytes=3646779392)
        self.assertEqual(budget(sample,'post-sync')['gap'],{'free_bytes':26417991680})
        sample['free_bytes'] = 90604179456
        self.assertFalse(budget(sample,'build')['ok'])
        self.assertTrue(budget(dict(sample,free_bytes=109<<30),'build')['ok'])

    def hosted_root(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(tmp)/'fox14-42-1'
        root.mkdir(mode=0o700)
        (root/'audit').mkdir()
        env = dict(RUNNER_TEMP=tmp,RUNNER_KIND='github-hosted',RUNNER_ARCH='X64',RUNNER_OS='Linux',
                   GITHUB_RUN_ID='42',GITHUB_RUN_ATTEMPT='1',GITHUB_ACTIONS='true')
        self.enterContext(patch.dict(os.environ,env,clear=True))
        return root

    def cleaner_fixture(self):
        s = dict(cpu=4, ram_bytes=16759283712, free_inodes=18784496, free_bytes=109186637824,
                 swap_bytes=12*G, effective_swap_bytes=12*G, cleanup_required=True, gap={'free_bytes':8924962816})
        expected = tuple(map(Path, ('/usr/local/.ghcup', '/usr/share/swift',
                                    '/opt/hostedtoolcache/CodeQL', '/usr/share/miniconda')))
        return self.hosted_root(), s, expected

    def test_run_51946602281_cleaner_selection(self):
        root, s, expected = self.cleaner_fixture()
        with patch('subprocess.run') as run, patch.object(runner, 'safe_tree', return_value=True):
            self.assertEqual(budget(s, 'build')['gap'], {'free_bytes': 7851220992})
            self.assertEqual(runner.cleaner_folders(root, s), expected)
            for delta in (dict(cleanup_required=False), dict(cleanup_required=1)):
                self.assertEqual(runner.cleaner_folders(root, {**s, **delta}), ())
            run.assert_not_called()

    def test_cleaner_boundaries(self):
        root, s, expected = self.cleaner_fixture()
        path = root/'audit'
        link = root/'link'
        link.symlink_to(path)
        self.assertFalse(runner.safe_tree(root, root/'missing', []))
        self.assertFalse(runner.safe_tree(root, link, []))
        self.assertFalse(runner.safe_tree(root, path, [path]))
        self.assertFalse(runner.safe_tree(root, path, [path/'bind']))
        other = Mock(spec=Path)
        other.stat.return_value.st_dev = path.stat().st_dev + 1
        self.assertFalse(runner.safe_tree(other, path, []))
        with patch('subprocess.run') as run:
            with patch.object(runner, 'safe_tree', side_effect=[True, False, True, False]):
                self.assertEqual(runner.cleaner_folders(root, s), expected[::2])
            with patch.object(runner, 'safe_tree', return_value=False):
                self.assertEqual(runner.cleaner_folders(root, s), ())
            for delta in (dict(RUNNER_KIND='self-hosted'), dict(GITHUB_RUN_ATTEMPT='2')):
                with patch.dict(os.environ, delta), self.assertRaisesRegex(SystemExit, '^INVALID-RUNNER$'):
                    runner.cleaner_folders(root, s)
            root.chmod(0o755)
            with self.assertRaisesRegex(SystemExit, '^INVALID-RUNNER$'):
                runner.cleaner_folders(root, s)
            run.assert_not_called()

    def test_cleaner_handoff_and_final_capacity(self):
        for required in (True, False):
            root, sample, paths = self.cleaner_fixture()
            output = root/'output'
            args = [str(root), '--phase', 'build', '--sample']
            with (patch.dict(os.environ, GITHUB_OUTPUT=str(output), AGENT_TOOLSDIRECTORY='/opt/hostedtoolcache'),
                  patch('shutil.which', return_value='/usr/bin/bc'), patch('subprocess.run') as auth,
                  patch.object(runner, 'safe_tree', side_effect=lambda _, p, mounts: required and p in paths[::2]),
                  patch.object(runner, 'reserve_build_space', return_value=sample) as reserve):
                runner.main(args+['before-cleaner'])
                auth.assert_called_once_with(['bash','tools/ci/run.sh','authorize'], check=True)
                reserve.assert_called_once_with(root)
                if required:
                    self.assertEqual(output.read_text(), 'folders=/usr/local/.ghcup /opt/hostedtoolcache/CodeQL\n')
                else:
                    self.assertEqual(output.read_text(), 'folders=\n')
                observation = json.loads((root/'audit/before-cleaner.json').read_bytes())
                self.assertIs(observation['cleaner_required'], required)
                self.assertEqual(observation['gap'], {'free_bytes':8924962816})
                reserve.reset_mock()
                os.environ['CLEANER'] = 'success' if required else 'skipped'
                final = sample if required else dict(sample, free_bytes=110<<30)
                with patch.object(runner.swap,'activate',return_value=final), patch.object(runner, 'measure', return_value=final) as measure:
                    if required:
                        with self.assertRaisesRegex(SystemExit, 'BLOCKED-CAPACITY'):
                            runner.main(args+['before-sync'])
                    else:
                        runner.main(args+['before-sync'])
                    measure.assert_called_once_with(root)
                reserve.assert_not_called()
                saved = json.loads((root/'audit/before-sync.json').read_bytes())
                self.assertEqual(saved['gap'], {'free_bytes':8924962816} if required else {})

    def test_missing_cleaner_dependency_never_exports_folders(self):
        for bc, tools in ((None, '/opt/tools'), ('/usr/bin/bc', '')):
            root, sample, _ = self.cleaner_fixture()
            with (patch.object(runner,'reserve_build_space',return_value=sample), patch('subprocess.run'),
                  patch.object(runner,'safe_tree',return_value=True), patch('shutil.which',return_value=bc),
                  patch.dict(os.environ, AGENT_TOOLSDIRECTORY=tools), self.assertRaisesRegex(SystemExit,'MISSING-DEPENDENCY')):
                runner.plan_cleaner(root, root/'output')
            self.assertFalse((root/'output').exists())
            self.assertEqual((root/'audit/reason').read_text().strip(),'MISSING-DEPENDENCY')

    def test_invalid_handoff_never_measures(self):
        valid = '{"cleaner_required":true}'
        for raw, outcome in [(None,'success'), ('[]','success'), ('{','success'), ('{"cleaner_required":1}','success'),
                             (valid+' '*(1<<20),'success'), ('link','success'), (valid,''), (valid,'skipped'),
                             ('{"cleaner_required":false}','success')]:
            root = self.hosted_root()
            path = root/'audit/before-cleaner.json'
            if raw == 'link':
                (root/'target').write_text(valid)
                path.symlink_to(root/'target')
            elif raw:
                path.write_text(raw)
            with (patch.object(runner,'measure') as measure, patch.object(runner.swap,'activate') as activate,
                  self.assertRaisesRegex(SystemExit,'MISSING-EVIDENCE')):
                runner.check_capacity(root, outcome)
            measure.assert_not_called()
            activate.assert_not_called()

    def test_duplicate_cleaner_handoff_never_activates_measures_or_removes(self):
        for raw, outcome in [('{"cleaner_required":false,"cleaner_required":true}', 'success'),
                             ('{"cleaner_required":true,"cleaner_required":false}', 'skipped')]:
            root, sample, _ = self.cleaner_fixture()
            (root/'audit/before-cleaner.json').write_text(raw)
            with (self.subTest(outcome=outcome), patch('subprocess.Popen', side_effect=AssertionError),
                  patch('subprocess.run') as run, patch.object(runner.swap, '_sudo') as remove,
                  patch.object(runner.swap, 'activate') as activate,
                  patch.object(runner, 'measure', return_value=dict(sample,free_bytes=110*G)) as measure):
                with self.assertRaisesRegex(SystemExit, '^MISSING-EVIDENCE$'):
                    runner.check_capacity(root, outcome)
                activate.assert_not_called()
                measure.assert_not_called()
                remove.assert_not_called()
                run.assert_not_called()

    def test_hosted_reclaim_stops_at_budget(self):
        root = self.hosted_root()
        work = dict(device=10,mount_id=1,free_bytes=111*G,free_inodes=2000000)
        other = dict(work,device=20,mount_id=2)
        enough = dict(work,free_bytes=110*G+9663684608)
        sample = dict(cpu=4,ram_bytes=16*G,swap_bytes=3221221376,swap_max_bytes='max')
        for storage, changes, count, gap in [
                ([(work,None),(enough,None)],{},1,0), ([(work,None)]*4,{},3,8589942784),
                ([(work,other)],{},0,0), ([(work,None)],dict(swap_bytes=12*G),0,0),
                ([(work,None)],dict(swap_max_bytes=0),0,8589942784),
                ([(work,None)],dict(ram_bytes=11*G),0,8589942784),
                ([(dict(work,free_inodes=1000001),None)],{},0,8589942784)]:
            with (self.subTest(changes=changes,count=count), patch.object(runner,'release_tool') as release,
                  patch.object(runner.swap,'storage_samples',side_effect=storage),
                  patch.object(runner,'measure',return_value=dict(sample,**changes)),patch('os.sysconf',return_value=4096)):
                result = runner.reserve_build_space(root)
                self.assertEqual(result['gap_bytes'],gap)
                self.assertEqual(release.call_count,count)
                if count:
                    self.assertEqual(release.call_args_list[0].args,(root,Path('/usr/share/dotnet')))
        with patch.dict(os.environ,RUNNER_KIND='self-hosted'), patch.object(runner,'release_tool') as release:
            with self.assertRaises(SystemExit):
                runner.reserve_build_space(root)
            release.assert_not_called()

    def test_post_sync_driver_rejects_shortfall(self):
        root = self.hosted_root()
        for name, disk in [('after-sync',29), ('before-soong',28)]:
            sample = dict(cpu=4,ram_bytes=12*G,free_inodes=300000,free_bytes=disk*G-1,effective_swap_bytes=12*G-2)
            with patch.object(runner,'measure',return_value=sample),self.assertRaisesRegex(SystemExit,'BLOCKED-CAPACITY'):
                runner.main([str(root),'--phase','post-sync','--sample',name])
            saved = json.loads((root/'audit'/(name+'.json')).read_bytes())
            self.assertEqual(saved['gap'],{'free_bytes':1,'effective_swap_bytes':2})

    def test_no_removal_outside_allowlist(self):
        with tempfile.TemporaryDirectory() as tmp, patch('subprocess.run') as run:
            root = Path(tmp)
            runner.release_tool(root,root)
            run.assert_not_called()
            self.assertTrue(runner.safe_tree(root,root,[]))

    def test_budget_edges(self):
        for phase,disk,inodes in [('setup',60,1000000),('build',109,1000000),('post-sync',28,300000)]:
            sample = dict(cpu=8, ram_bytes=12<<30, free_bytes=disk<<30, free_inodes=inodes)
            self.assertEqual(budget(sample,phase)['jobs'],3)
            self.assertEqual(budget(dict(sample,ram_bytes=16<<30),phase)['jobs'],4)
            for key in ('ram_bytes','free_bytes','free_inodes'):
                self.assertEqual(budget({**sample,key:sample[key]-1},phase)['gap'],{key:1})

    def test_cgroup_limit(self):
        from tools.ci.runner import effective_limits
        with tempfile.TemporaryDirectory() as tmp:
            cg = Path(tmp)
            (cg/'cpu.max').write_text('200000 100000')
            (cg/'memory.max').write_text(str(8<<30))
            self.assertEqual(effective_limits(cg,8,16<<30),(2,8<<30))

    def test_failed_measurement_stops_next_stage(self):
        from tools.ci.runner import record
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'audit').mkdir()
            with self.assertRaisesRegex(SystemExit,'BLOCKED-CAPACITY'):
                record(root,'build','before-sync',dict(cpu=4,ram_bytes=16<<30,free_inodes=1000000,free_bytes=40<<30,
                                                       effective_swap_bytes=12*G))
            data = json.loads((root/'audit/before-sync.json').read_bytes())
            self.assertEqual(data['gap'],{'free_bytes':70<<30})

    def test_no_privileged_setup_on_wrong_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(['bash','tools/ci/prepare.sh',tmp,'build'], capture_output=True,
                                    env={'PATH':os.environ['PATH'],'RUNNER_KIND':'self-hosted'})
            self.assertIn(b'INVALID-RUNNER', result.stderr)

    def test_source_budget(self):
        sample = dict(cpu=4, ram_bytes=6 << 30, free_inodes=700000, free_bytes=36 << 30)
        self.assertTrue(budget(sample, 'source')['ok'])
        self.assertFalse(budget(sample, 'build')['ok'])
        for key in ('ram_bytes', 'free_inodes', 'free_bytes'):
            self.assertFalse(budget({**sample, key: sample[key]-1}, 'source')['ok'])

    def dispatch(self):
        return dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REPOSITORY='hoshiyomiX/recovery-device_infinix_Infinix-X6873',
                   GITHUB_REF='refs/heads/x6873/fox14-sp02', GITHUB_ACTOR_ID='1', OWNER_ID='1',
                    GITHUB_ACTOR='owner', TRIGGERING_ACTOR='owner', GITHUB_RUN_ATTEMPT='1',
                    GITHUB_SHA='a'*40,GITHUB_RUN_ID='42')

    def test_capacity_shell_propagates_invalid_handoff(self):
        path = os.environ['PATH']
        root = self.hosted_root()
        (root/'audit/before-cleaner.json').write_text('{"cleaner_required":true}')
        stub = root/'noble.sh'
        stub.write_text('grep() { [[ $* == "-qx VERSION_CODENAME=noble /etc/os-release" ]]; }\n'
                        'cut() { [[ $* == "-d. -f1 /proc/uptime" ]] && echo 42; }\n')
        env = dict(os.environ, **self.dispatch(), PATH=path, USER='runner', CLEANER='skipped', BASH_ENV=str(stub))
        result = subprocess.run(['bash','tools/ci/run.sh','capacity'],env=env,capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('MISSING-EVIDENCE',(root/'audit/capacity.log').read_text())
        self.assertEqual(json.loads((root/'audit/capacity-time.json').read_bytes())['code'],result.returncode)

    def test_pilot_dispatch_matrix(self):
        env = self.dispatch()
        def allowed(**changes):
            return subprocess.run(['bash','tools/ci/run.sh','authorize'],env={'PATH':os.environ['PATH'], **env, **changes}).returncode == 0
        self.assertTrue(allowed())
        self.assertFalse(allowed(GITHUB_EVENT_NAME='push'))
        self.assertFalse(allowed(GITHUB_RUN_ATTEMPT='2'))
        self.assertFalse(allowed(GITHUB_EVENT_NAME='pull_request'))
        for ref in ('refs/heads/alpha','refs/heads/twrp-12.1','refs/tags/test'):
            self.assertFalse(allowed(GITHUB_REF=ref))
        for key in env:
            self.assertFalse(allowed(**{key:'other'}), key)

    def test_missing_source_evidence(self):
        run = dict(sha='a'*40, attempt='1', run_id='42',prepare='success',sync='success',compile='success',inspect='success')
        run.update(cleaner='skipped',capacity='success')
        audit = {'before-cleaner':{'cleaner_required':False}, 'log':'private',
                 'before-sync':dict(cpu=4,ram_bytes=12<<30,free_bytes=109<<30,free_inodes=1000000)}
        self.assertEqual(public_report(audit, run)['result'], 'MISSING-EVIDENCE')
        run.update(sync='failure', compile='skipped', inspect='skipped')
        report = public_report(audit, run)
        self.assertEqual(report['first_failure'], 'sync')
        self.assertNotIn('private', str(report))

    def test_sync_failure_distinguishes_missing_and_blocked_measurement(self):
        from tools.ci.report import load_audit
        import shutil
        path, bash = os.environ['PATH'], shutil.which('bash')
        for sync, probe, expected in [(143,0,'SYNC'),(0,143,'MISSING-EVIDENCE'),(0,1,'BLOCKED-CAPACITY')]:
            with self.subTest(sync=sync,probe=probe):
                root = self.hosted_root()
                audit = root/'audit'
                (audit/'before-cleaner.json').write_text('{"cleaner_required":false}')
                (root/'bin').mkdir()
                fake = root/'bin/bash'
                fake.write_text(f'#!{bash}\necho PRIVATE\nexit {sync}\n')
                fake.chmod(0o700)
                stub = root/'noble.sh'
                stub.write_text('''grep() { [[ $* == "-qx VERSION_CODENAME=noble /etc/os-release" ]]; }
cut() { echo 42; }
python3() {
    if [[ $2 == tools/ci/runner.py ]]; then
        echo PRIVATE >&2
        if [[ $PROBE == 1 ]]; then
            echo '{"free_bytes":31138512895,"gap":{"free_bytes":1}}' > "$audit/after-sync.json"
        fi
        return "$PROBE"
    fi
    command python3 "$@"
}
''')
                env = dict(os.environ,**self.dispatch(),PATH=path,USER='runner',BASH_ENV=str(stub),
                           GITHUB_WORKSPACE=str(root),PROBE=str(probe))
                result = subprocess.run([bash,'tools/ci/run.sh','sync'],env=env,capture_output=True,text=True,timeout=8)
                self.assertEqual(result.returncode,sync or probe,result.stderr)
                self.assertNotIn('PRIVATE',result.stdout+result.stderr)
                run = dict(sha='a'*40,run_id='42',attempt='1',prepare='success',cleaner='skipped',capacity='success',
                           sync='failure',compile='skipped',inspect='skipped',swap_cleanup='failure')
                report = public_report(load_audit(audit),run)
                self.assertEqual((report['first_failure'],report['reason'],report['exit_code']),('sync',expected,sync or probe))
                if sync:
                    self.assertEqual(result.stdout,'')
                    self.assertFalse((audit/'jobs').exists())
                else:
                    self.assertEqual(json.loads(result.stdout)['gap_bytes'],1 if probe==1 else None)

    def test_private_signal_diagnostics(self):
        import shutil
        path, bash, python = os.environ['PATH'], shutil.which('bash'), shutil.which('python3')
        for stage, victim in [('capacity','runner'),('sync','sync'),('sync','runner'),('capacity','report')]:
            with self.subTest(stage=stage,victim=victim):
                root = self.hosted_root()
                audit = root/'audit'
                (root/'bin').mkdir()
                fake = root/'bin/bash'
                fake.write_text(f'#!{bash}\n'+('kill -KILL "$$"' if victim=='sync' else 'exit 0')+'\n')
                fake.chmod(0o700)
                # Use an external executable: a shell function would itself
                # surround its child with the command-local redirections.
                shim = root/'python3'
                shim.write_text(f'''#!{bash}
if [[ $2 == tools/ci/{victim}.py ]]; then kill -KILL "$$"; fi
if [[ $2 == tools/ci/runner.py ]]; then echo 3; exit 0; fi
exec "{python}" "$@"
''')
                shim.chmod(0o700)
                stub = root/'noble.sh'
                stub.write_text('grep() { [[ $* == "-qx VERSION_CODENAME=noble /etc/os-release" ]]; }\ncut() { echo 42; }\n')
                env = dict(os.environ,**self.dispatch(),PATH=str(root)+':'+path,USER='runner',
                           BASH_ENV=str(stub),GITHUB_WORKSPACE=str(root))
                result = subprocess.run([bash,'tools/ci/run.sh',stage],env=env,capture_output=True,text=True,timeout=8)
                self.assertEqual(result.stderr,'')
                self.assertEqual(result.returncode,137)
                self.assertEqual(json.loads((audit/(stage+'-time.json')).read_text())['code'],137)
                if victim=='runner':
                    self.assertEqual(json.loads(result.stdout)['checkpoint'],'capacity' if stage=='capacity' else 'after-sync')
                    if stage=='sync':
                        self.assertEqual((audit/'reason').read_text(),'AFTER-SYNC\n')
                else:
                    self.assertEqual(result.stdout,'')
