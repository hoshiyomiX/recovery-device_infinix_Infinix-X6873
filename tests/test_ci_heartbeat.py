import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class HeartbeatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()/'fox14-42-1'
        self.audit = self.work/'audit'
        self.audit.mkdir(parents=True)
        self.proc = self.work/'proc'
        self.proc.mkdir()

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

    def compile_fixture(self, fail):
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
        result = subprocess.run(['bash', 'tools/ci/run.sh', 'compile'], env=env,
                                capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 143, result.stderr)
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
