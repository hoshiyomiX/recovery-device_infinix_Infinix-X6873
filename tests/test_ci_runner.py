import os
import subprocess
import unittest
import tempfile
import json
from pathlib import Path
from tools.ci.runner import budget
from tools.ci.report import public_report


class PilotTests(unittest.TestCase):
    def test_budget_edges(self):
        for phase,disk,inodes in [('build',60,1000000),('post-sync',28,300000)]:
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
            self.assertEqual(data['gap'],{'free_bytes':20<<30})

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

    def test_pilot_dispatch_matrix(self):
        env = dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REPOSITORY='hoshiyomiX/recovery-device_infinix_Infinix-X6873',
                   GITHUB_REF='refs/heads/x6873/fox14-sp02', GITHUB_ACTOR_ID='1', OWNER_ID='1',
                    GITHUB_ACTOR='owner', TRIGGERING_ACTOR='owner', GITHUB_RUN_ATTEMPT='1',
                    GITHUB_SHA='a'*40,GITHUB_RUN_ID='42')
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
        self.assertEqual(public_report({}, run)['result'], 'MISSING-EVIDENCE')
        run.update(sync='failure', verify='skipped')
        report = public_report({'log':'private'}, run)
        self.assertEqual(report['first_failure'], 'sync')
        self.assertNotIn('private', str(report))
