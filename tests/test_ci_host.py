import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class HostTests(unittest.TestCase):
    def test_host_requires_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree('tools', root/'tools')
            shutil.copytree('config/fox-14.1', root/'config/fox-14.1')
            (root/'tests').mkdir()
            def run():
                return subprocess.run([sys.executable, '-B', 'tools/check_fox.py', 'host'],
                                      cwd=root, capture_output=True, text=True)
            self.assertIn('empty suite', run().stderr)
            test = root/'tests/test_example.py'
            for result in (False, True):
                test.write_text(f'import unittest\nclass T(unittest.TestCase):\n def test_one(self): self.assertTrue({result})\n')
                self.assertEqual(run().returncode == 0, result)
            self.assertFalse(list(root.rglob('*.pyc')))
