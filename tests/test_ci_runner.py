import os
import subprocess
import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import Mock, patch
from tools.ci import runner
from tools.ci.runner import budget
from tools.ci.report import public_report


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
        s = dict(cpu=4, ram_bytes=16759283712, free_inodes=18784496, free_bytes=109186637824)
        expected = tuple(map(Path, ('/usr/local/.ghcup', '/usr/share/swift',
                                    '/opt/hostedtoolcache/CodeQL', '/usr/share/miniconda')))
        return self.hosted_root(), s, expected

    def test_run_51946602281_cleaner_selection(self):
        root, s, expected = self.cleaner_fixture()
        with patch('subprocess.run') as run, patch.object(runner, 'safe_tree', return_value=True):
            self.assertEqual(budget(s, 'build')['gap'], {'free_bytes': 7851220992})
            self.assertEqual(runner.cleaner_folders(root, s), expected)
            for delta in (dict(free_bytes=109<<30), dict(ram_bytes=(12<<30)-1), dict(free_inodes=999999)):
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
                self.assertEqual(observation['gap'], {'free_bytes':7851220992})
                reserve.reset_mock()
                os.environ['CLEANER'] = 'success' if required else 'skipped'
                final = sample if required else dict(sample, free_bytes=109<<30)
                with patch.object(runner, 'measure', return_value=final) as measure:
                    if required:
                        with self.assertRaisesRegex(SystemExit, 'BLOCKED-CAPACITY'):
                            runner.main(args+['before-sync'])
                    else:
                        runner.main(args+['before-sync'])
                    measure.assert_called_once_with(root)
                reserve.assert_not_called()
                saved = json.loads((root/'audit/before-sync.json').read_bytes())
                self.assertEqual(saved['gap'], {'free_bytes':7851220992} if required else {})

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
            with patch.object(runner,'measure') as measure, self.assertRaisesRegex(SystemExit,'MISSING-EVIDENCE'):
                runner.check_capacity(root, outcome)
            measure.assert_not_called()

    def test_hosted_reclaim_stops_at_budget(self):
        root = self.hosted_root()
        with patch.object(runner,'release_tool') as release:
            sample = dict(cpu=4,ram_bytes=16760315904,free_inodes=17512180,free_bytes=90604179456)
            enough = dict(sample,free_bytes=109<<30)
            with patch.object(runner,'measure',side_effect=[sample,enough]):
                self.assertEqual(runner.reserve_build_space(root),enough)
                release.assert_called_once_with(root,Path('/usr/share/dotnet'))
            release.reset_mock()
            with patch.object(runner,'measure',return_value=enough):
                self.assertEqual(runner.reserve_build_space(root),enough)
                release.assert_not_called()
            with patch.object(runner,'measure',return_value=sample):
                with self.assertRaisesRegex(SystemExit,'BLOCKED-CAPACITY'):
                    runner.record(root,'build','before-sync',runner.reserve_build_space(root))
                self.assertEqual(release.call_count,3)
            release.reset_mock()
            with patch.dict(os.environ,RUNNER_KIND='self-hosted'):
                with self.assertRaises(SystemExit):
                    runner.reserve_build_space(root)
                release.assert_not_called()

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
                record(root,'build','before-sync',dict(cpu=4,ram_bytes=16<<30,free_inodes=1000000,free_bytes=40<<30))
            data = json.loads((root/'audit/before-sync.json').read_bytes())
            self.assertEqual(data['gap'],{'free_bytes':69<<30})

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
