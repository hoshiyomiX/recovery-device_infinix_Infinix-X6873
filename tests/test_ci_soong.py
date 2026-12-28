import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class SoongTests(unittest.TestCase):
    def test_select_cpus(self):
        from tools.ci.soong import select_cpus
        self.assertEqual(select_cpus({7,3,9},4), (3,7))
        self.assertEqual(select_cpus({6},4), (6,))
        self.assertEqual(select_cpus({3,7},1), (3,))
        for allowed, jobs in [(set(),4), ({3},0), ({3},5)]:
            with self.assertRaises(ValueError):
                select_cpus(allowed, jobs)

    def test_setup_fails_closed(self):
        from tools.ci import soong
        for jobs, error, readback in [('4', PermissionError(), {3,7}), ('4', None, {3}),
                                      ('x', None, {3,7}), ('0', None, {3,7}), ('5', None, {3,7})]:
            with self.subTest(jobs=jobs, error=error), \
                    patch.object(os, 'sched_getaffinity', side_effect=[{7,3,9}, readback]), \
                    patch.object(os, 'sched_setaffinity', side_effect=error), \
                    patch.object(os, 'execv') as execute, contextlib.redirect_stderr(io.StringIO()) as log:
                self.assertEqual(soong.main([jobs,'X6873_CI=1','X6873_AUDIT=a']), 125)
                execute.assert_not_called()
                self.assertEqual(log.getvalue(), 'error: soong-affinity-setup\n')

    def test_exec_inherits_only_selected_cpus(self):
        launcher = Path('tools/ci/soong.py').resolve()
        parent = os.sched_getaffinity(0)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/'build/soong/soong_ui.bash'
            target.parent.mkdir(parents=True)
            target.write_text(f'#!{sys.executable}\nimport json, os, sys\n'
                              'print(json.dumps([sys.argv[1:], sorted(os.sched_getaffinity(0))]))\n')
            target.chmod(0o755)
            opts = ['X6873_CI=1', 'X6873_AUDIT=a b; $HOME']
            proc = subprocess.run([sys.executable,'-B',launcher,'4',*opts], cwd=tmp,
                                  text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cpus = sorted(parent)[:2]
            self.assertEqual(json.loads(proc.stdout),
                             [['--make-mode', f'-j{len(cpus)}', 'nothing', *opts], cpus])
            self.assertEqual(os.sched_getaffinity(0), parent)
