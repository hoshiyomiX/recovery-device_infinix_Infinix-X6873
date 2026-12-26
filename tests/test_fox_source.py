import os
import subprocess
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from tools import fox_source as fox


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sync = Path(tmp.name) / 'sync'
        self.sync.mkdir()
        self.top = self.sync.parent / 'android'
        self.top.mkdir()
        self.marker = self.sync / 'fox_14.1_manifest.sav'
        self.content = f'#\nMANIFEST_DIR={self.top}\n#\n'.encode()
        fox.git(self.sync, 'init', '-q')
        self.tracked = self.sync / 'tracked'
        self.tracked.write_text('original')
        fox.git(self.sync, 'add', '.')
        fox.git(self.sync, '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                'commit', '-qm', 'initial')
        self.rev = fox.git(self.sync, 'rev-parse', 'HEAD').decode().strip()

    def post(self):
        return fox.check_sync_tree(self.sync, self.rev, top=self.top)

    def test_official_marker_is_phase_specific(self):
        self.marker.write_bytes(self.content)
        with patch.object(fox, 'SYNC', self.rev):
            errors = fox.verify_source(self.top, self.sync, fox.LOCKS)
            self.assertNotIn('sync: untracked files', errors)
        self.assertIn('SYNC-PREEXISTING', fox.check_sync_tree(self.sync, self.rev, top=None))
        self.assertEqual(self.post(), [])
        self.assertEqual(fox.check_project(self.sync, self.rev), 'untracked files')
        self.marker.unlink()
        self.assertEqual(fox.check_sync_tree(self.sync, self.rev, top=None), [])

    def test_marker_rejected(self):
        self.assertIn('SYNC-MISSING', self.post())
        for data in (b'', self.content+b'X', self.content.replace(b'\n', b'\r\n'),
                     self.content.replace(b'android', b'other')):
            self.marker.write_bytes(data)
            self.assertIn('SYNC-CONTENT', self.post())
        self.marker.unlink()
        self.marker.mkdir()
        self.assertIn('SYNC-TYPE', self.post())
        self.marker.rmdir()
        for target in (self.tracked, 'missing'):
            self.marker.symlink_to(target)
            self.assertIn('SYNC-TYPE', self.post())
            self.marker.unlink()
        os.mkfifo(self.marker)
        self.assertIn('SYNC-TYPE', self.post())

    def test_valid_marker_never_masks_drift(self):
        self.marker.write_bytes(self.content)
        (self.sync / '.git/info/exclude').write_text('*.sav\n')
        for name in ('other.sav', 'line\nbreak', 'sub/extra'):
            path = self.sync / name
            path.parent.mkdir(exist_ok=True)
            path.touch()
            self.assertIn('SYNC-EXTRA', self.post())
            path.unlink()
        self.assertTrue(fox.check_sync_tree(self.sync, '0'*40, top=self.top))
        fox.git(self.sync, 'update-index', '--skip-worktree', 'tracked')
        self.assertTrue(self.post())
        fox.git(self.sync, 'update-index', '--no-skip-worktree', 'tracked')
        self.tracked.write_text('changed')
        self.assertTrue(self.post())
        fox.git(self.sync, 'add', 'tracked')
        self.assertTrue(self.post())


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
