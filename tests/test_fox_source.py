import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import fox_source as fox


class SourceTests(unittest.TestCase):
    def test_source_lock_is_complete(self):
        all_pins, critical, dirty, files = fox.load_locks(fox.LOCKS)
        self.assertEqual((len(all_pins), len(critical), len(dirty), len(files)), (660, 32, 4, 1))
        self.assertEqual(set(critical) - set(all_pins), {'vendor/recovery', 'external/se_omapi'})
        xml = '<manifest>' + ''.join(f'<project name="{p}" revision="{r}"/>' for p, r in all_pins.items()) + '</manifest>'
        self.assertEqual(fox.parse_manifest(xml.encode()), all_pins)
        self.assertEqual(all_pins['external/gflags'], '08ab5237c114d5c0eac1090c56f941d3f639d7d3')

    def test_wrong_or_missing_project(self):
        project = '<project name="p" revision="' + 'a'*40 + '"/>'
        for bad in (project*2, project.replace('a'*40, 'main'), project.replace('"p"', '"../p"')):
            with self.assertRaises(ValueError):
                fox.parse_manifest(f'<manifest>{bad}</manifest>'.encode())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertTrue(fox.verify_source(root, root, fox.LOCKS))

    def test_sync_not_device_patches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(['git', '-C', tmp, *args]).decode().strip()
            git('init', '-q')
            f = root / 'tracked'
            f.write_text('original')
            git('add', '.')
            git('-c', 'user.name=test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'initial')
            rev = git('rev-parse', 'HEAD')
            self.assertFalse(fox.check_project(root, rev))
            self.assertTrue(fox.check_project(root, '0'*40))
            f.write_text('patch')
            digest = fox.diff_hash(root)
            self.assertFalse(fox.check_project(root, rev, digest))
            f.write_text('another patch')
            self.assertTrue(fox.check_project(root, rev, digest))
            git('add', '.')
            self.assertTrue(fox.check_project(root, rev, fox.diff_hash(root)))
            git('restore', '--staged', 'tracked')
            (root / 'unknown').touch()
            self.assertTrue(fox.check_project(root, rev, fox.diff_hash(root)))
