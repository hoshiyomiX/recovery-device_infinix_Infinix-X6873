import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


class HeartbeatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()/'fox14-42-1'
        self.audit = self.work/'audit'
        self.audit.mkdir(parents=True)
        self.proc = self.work/'proc'
        self.proc.mkdir()
        self.out = self.work/'fox_14.1/out'

    def test_public_measurements(self):
        from tools.ci.heartbeat import sample
        (self.audit/'phase').write_text('soong\n::error::PRIVATE\n')
        (self.proc/'meminfo').write_text('MemAvailable: 123 kB\nSwapTotal: 80 kB\nSwapFree: 30 kB\n')
        (self.proc/'loadavg').write_text('2.75 1.0 0.1 1/100 123\n')
        (self.proc/'vmstat').write_text('pgfree 1234\noom_kill 7\n')
        row = sample(self.work, self.proc)
        self.assertEqual(row['oom_kill'], 7)
        self.assertIsNone(row['psi_some10'])
        self.assertEqual(row['phase'], 'unknown')
        self.assertEqual(row['available_bytes'], 123*1024)
        self.assertEqual(row['swap_used_bytes'], 50*1024)
        self.assertEqual(row.get('swap_total_bytes'), 81920)
        self.assertEqual(row['load1'], 2.75)
        self.assertGreater(row['free_bytes'], 0)
        self.assertGreater(row['free_inodes'], 0)
        self.assertNotIn('PRIVATE', json.dumps(row))

    def test_partial_proc(self):
        from tools.ci.heartbeat import sample
        (self.audit/'phase').write_text('mka\n')
        (self.proc/'pressure').mkdir()
        (self.proc/'pressure/memory').write_text('some avg10=1.25 avg60=0.50\nfull avg10=0.01\n')
        (self.proc/'meminfo').write_text('SwapTotal: 100 kB\n')
        (self.proc/'loadavg').write_text('NaN')
        row = sample(self.work, self.proc)
        self.assertEqual(row['phase'], 'mka')
        self.assertEqual(row['psi_some10'], 1.25)
        for key in ('oom_kill', 'available_bytes', 'swap_used_bytes', 'load1'):
            self.assertIsNone(row[key])

    def process(self, pid, target):
        entry = self.proc/str(pid)
        entry.mkdir()
        (entry/'exe').symlink_to(target)
        (entry/'status').write_text('Name:\tPRIVATE\nVmRSS:\t123 kB\n')
        return entry

    def assert_soong(self, cpus, rss):
        from tools.ci.heartbeat import sample
        row = sample(self.work, self.proc)
        for key, expected in [('soong_cpu_count', cpus), ('soong_rss_bytes', rss),
                              ('swap_total_bytes', None)]:
            self.assertIn(key, row)
            self.assertIs(type(row[key]), type(expected))
            self.assertEqual(row[key], expected)
        public = json.dumps(row, allow_nan=False)
        for private in ('PRIVATE', str(self.work), 'soong_build', '"pid"'):
            self.assertNotIn(private, public)
        self.assertNotIn(831927, row.values())

    def test_build_process_across_phases(self):
        entry = self.process(831927, self.out/'soong/host/linux-x86/bin/soong_build')
        for phase, subdir in [('soong', 'soong'), ('host-tools', ''), ('mka', '')]:
            with self.subTest(phase=phase):
                (self.audit/'phase').write_text(phase)
                (entry/'exe').unlink()
                (entry/'exe').symlink_to(self.out/subdir/'host/linux-x86/bin/soong_build')
                with patch('os.sched_getaffinity', side_effect={831927: {3, 7}}.__getitem__):
                    self.assert_soong(2, 125952)

    @patch('os.sched_getaffinity', return_value={4})
    def test_no_unique_build_process(self, affinity):
        self.assert_soong(None, None)
        self.process(100, self.out.parent/'out-other/soong_build')
        self.process(101, self.out/'soong_build.old')
        self.process(102, self.out/'../PRIVATE/soong_build')
        self.assert_soong(None, None)
        self.process(103, self.out/'host/linux-x86/bin/soong_build')
        self.assert_soong(1, 125952)
        self.process(104, self.out/'soong/host/linux-x86/bin/soong_build')
        self.assert_soong(None, None)

    def test_unavailable_process_evidence(self):
        entry = self.process(831927, self.out/'host/linux-x86/bin/soong_build')
        with patch('os.sched_getaffinity', side_effect=PermissionError('PRIVATE')):
            self.assert_soong(None, 125952)
        (entry/'status').write_text('VmRSS: -1 kB\n')
        with patch('os.sched_getaffinity', return_value={7}):
            self.assert_soong(1, None)
        (entry/'status').write_text('VmRSS: 123 kB\n')
        with patch('os.sched_getaffinity', side_effect=lambda pid: shutil.rmtree(entry) or {7}):
            self.assert_soong(None, None)
        self.proc.rmdir()
        self.assert_soong(None, None)

    def compile_fixture(self, fail, timing=True):
        tools = self.work/'fox_14.1/device/infinix/Infinix-X6873/tools'
        (tools/'ci').mkdir(parents=True)
        (tools/'ci/runner.py').write_text('print("PRIVATE after build")\n')
        (tools/'build-fox.sh').write_text('echo PRIVATE\necho PRIVATE >&2\nsleep 0.5\nexit 143\n')
        (self.work/'bin').mkdir()
        for name in ('bash', 'sleep'):
            (self.work/'bin'/name).symlink_to(shutil.which(name))
        (self.audit/'jobs').write_text('4\n')
        stub = self.work/'noble.sh'
        stub.write_text('''grep() { [[ $* == "-qx VERSION_CODENAME=noble /etc/os-release" ]]; }
cut() { [[ $* == "-d. -f1 /proc/uptime" ]] && echo 42; }
python3() {
    if [[ $* == *heartbeat.py* ]]; then
        echo "$BASHPID" > "$audit/pid"
        echo PRIVATE >&2
        if [[ $FAIL == 1 ]]; then exit 9; fi
        exec python3 "$@"
    fi
    command python3 "$@"
}
''')
        env = dict(PATH=os.environ['PATH'], USER='runner', BASH_ENV=str(stub), FAIL=str(int(fail)),
                   RUNNER_TEMP=str(self.work.parent), RUNNER_KIND='github-hosted', RUNNER_ARCH='X64',
                   RUNNER_OS='Linux', GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_RUN_ATTEMPT='1',
                   GITHUB_REPOSITORY='hoshiyomiX/recovery-device_infinix_Infinix-X6873',
                   GITHUB_REF='refs/heads/x6873/fox14-sp02', GITHUB_ACTOR_ID='1', OWNER_ID='1',
                   GITHUB_ACTOR='owner', TRIGGERING_ACTOR='owner', GITHUB_SHA='a'*40, GITHUB_RUN_ID='42')
        if not timing:
            (self.audit/'compile-time.json').mkdir()
        result = subprocess.run(['bash', 'tools/ci/run.sh', 'compile'], env=env,
                                capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 143, result.stderr)
        if timing:
            self.assertEqual(json.loads((self.audit/'compile-time.json').read_text())['code'], 143)
        self.assertIn('PRIVATE after build', (self.audit/'compile.log').read_text())
        self.assertNotIn('PRIVATE', result.stdout + result.stderr)
        self.assertTrue((self.audit/'pid').exists(), 'monitor never started')
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.audit/'pid').read_text()), 0)
        return result.stdout

    def test_immediate_public_sample_and_cleanup(self):
        row = json.loads(self.compile_fixture(False))
        self.assertEqual(row['elapsed_seconds'], 0)
        self.assertEqual(row['phase'], 'unknown')

    def test_monitor_failure_preserves_compile_status(self):
        self.assertEqual(self.compile_fixture(True), '')

    def test_capacity_summary_is_public_safe(self):
        from tools.ci.heartbeat import sample
        (self.audit/'phase').write_text('capacity\n')
        self.assertEqual(sample(self.work,self.proc)['phase'],'capacity')
        stub = self.work/'noble.sh'
        stub.write_text('''grep() { [[ $* == "-qx VERSION_CODENAME=noble /etc/os-release" ]]; }
cut() { echo 42; }
python3() {
    if [[ $2 == tools/ci/runner.py ]]; then
        command python3 "$work/private.py"
    else
        command python3 "$@"
    fi
}
''')
        (self.work/'private.py').write_text('''import os, sys
for fd in range(3,256):
    try: os.write(fd,b'PRIVATE')
    except OSError: pass
print('PRIVATE',file=sys.stderr)
print(3)
sys.exit(int(os.environ['STATUS']))
''')
        (self.work/'bin').mkdir()
        (self.work/'bin/bash').write_text('#!'+shutil.which('bash')+'\necho PRIVATE\necho PRIVATE >&2\n')
        (self.work/'bin/bash').chmod(0o700)
        env = dict(PATH=os.environ['PATH'],USER='runner',BASH_ENV=str(stub),GITHUB_WORKSPACE=str(self.work),
                   RUNNER_TEMP=str(self.work.parent),RUNNER_KIND='github-hosted',RUNNER_ARCH='X64',RUNNER_OS='Linux',
                   GITHUB_EVENT_NAME='workflow_dispatch',GITHUB_RUN_ATTEMPT='1',GITHUB_RUN_ID='42',GITHUB_SHA='a'*40,
                   GITHUB_REPOSITORY='hoshiyomiX/recovery-device_infinix_Infinix-X6873',GITHUB_ACTOR_ID='1',OWNER_ID='1',
                   GITHUB_REF='refs/heads/x6873/fox14-sp02',GITHUB_ACTOR='owner',TRIGGERING_ACTOR='owner')
        data = dict(placement='workspace',file_bytes=9663684608,swap_bytes=12<<30,effective_swap_bytes=12<<30,
                    free_bytes=110<<30,swap_free_bytes=11<<30,available_bytes=7<<30,swap_max_bytes='max',
                    pid=93939,argv=['PRIVATE'],path='/PRIVATE',memory_current_bytes='PRIVATE',gap={})
        for name in ('swap-active','before-sync','after-sync'):
            (self.audit/(name+'.json')).write_text(json.dumps(data))
        for stage, checkpoint, code in [('capacity','capacity',0),('sync','after-sync',0),('capacity','capacity',143)]:
            if code:
                for name in ('swap-active','before-sync'):
                    (self.audit/(name+'.json')).unlink()
                plan = dict(data,placement='blocked',gap_bytes=51,required_workspace_bytes=(110<<30)+51)
                (self.audit/'swap-plan.json').write_text(json.dumps(plan))
            result = subprocess.run(['bash','tools/ci/run.sh',stage],env=dict(env,STATUS=str(code)),
                                    capture_output=True,text=True,timeout=8)
            self.assertEqual(result.returncode,code,result.stderr)
            self.assertEqual(len(result.stdout.splitlines()),1)
            for secret in ('PRIVATE','93939','argv','pid',str(self.work)):
                self.assertNotIn(secret,result.stdout+result.stderr)
            row = json.loads(result.stdout)
            self.assertEqual(row['checkpoint'],checkpoint)
            self.assertEqual(row['placement'],'blocked' if code else 'workspace')
            self.assertEqual(row['gap_bytes'],51 if code else 0)
            for key in ('swap_bytes','effective_swap_bytes','free_bytes','swap_free_bytes','available_bytes'):
                self.assertEqual(row[key],data[key])
            self.assertTrue(all(v is None or type(v) is int for k,v in row.items() if k not in ('checkpoint','placement')))
            if stage=='sync':
                self.assertEqual((self.audit/'jobs').read_text(),'3\n')

    def test_timing_failure_preserves_compile_status(self):
        self.assertEqual(self.compile_fixture(True,timing=False), '')

    def test_absent_after_sync_does_not_replay_active_sample(self):
        from tools.ci.report import capacity_summary
        row = capacity_summary({'swap-active':dict(placement='workspace',free_bytes=111<<30)},'after-sync')
        self.assertIsNone(row['free_bytes'])
        self.assertIsNone(row['gap_bytes'])
