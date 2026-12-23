import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools/check-alpha.py'


class AlphaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tool = None
        if TOOL.is_file():
            spec = importlib.util.spec_from_file_location('alpha', TOOL)
            cls.tool = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.tool)

    def gate(self):
        self.assertIsNotNone(self.tool, 'standalone alpha gate is not implemented')
        return self.tool

    def record(self, root, path='recovery/root/test.cfg', data=b'fixture'):
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o644)
        return {'path': path, 'source': '/vendor/test.cfg', 'kind': 'config',
                'mode': 0o644, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}

    def clone_snapshot(self, destination):
        for path in ['recovery', 'prebuilt', 'docs/stock']:
            shutil.copytree(ROOT / path, destination / path)
        shutil.copy2(ROOT / 'BLOB_MANIFEST.json', destination / 'BLOB_MANIFEST.json')

    def test_regular_fixture_passes(self):
        gate = self.gate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            record = self.record(root)
            self.assertEqual(gate.check_files(root, [record]), [])

    def test_missing_and_duplicate_assets_fail(self):
        gate = self.gate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            record = self.record(root)
            self.assertIn('duplicate', ' '.join(gate.check_files(root, [record, record])))
            (root / record['path']).unlink()
            self.assertTrue(gate.check_files(root, [record]))

    def test_noncanonical_paths_are_rejected(self):
        gate = self.gate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            record = self.record(root)
            for name in ['/outside', '../outside', 'recovery/../outside',
                         'recovery//root/test.cfg', './recovery/root/test.cfg', '']:
                with self.subTest(path=name):
                    self.assertIn('unsafe path', ' '.join(gate.check_files(root, [dict(record, path=name)])))

    def test_symlink_leaf_and_ancestor_are_rejected(self):
        gate = self.gate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            record = self.record(root)
            dest = root / record['path']
            dest.rename(root / 'real')
            for target in [root / 'real', root / 'absent']:
                dest.symlink_to(target)
                self.assertIn('symlink', ' '.join(gate.check_files(root, [record])))
                dest.unlink()
            (root / 'recovery/root').rmdir()
            (root / 'recovery/root').symlink_to(root, target_is_directory=True)
            self.assertIn('symlink', ' '.join(gate.check_files(root, [record])))

    def test_changed_bytes_and_executable_mode_fail(self):
        gate = self.gate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            record = self.record(root)
            dest = root / record['path']
            dest.write_bytes(b'changed')
            self.assertIn('hash/size', ' '.join(gate.check_files(root, [record])))
            dest.write_bytes(b'fixture')
            dest.chmod(0o755)
            self.assertIn('mode', ' '.join(gate.check_files(root, [record])))

    def test_invalid_elf_and_special_file_fail(self):
        gate = self.gate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            record = self.record(root, data=b'<html>not ELF</html>')
            self.assertTrue(gate.check_files(root, [dict(record, kind='elf')]))
            (root / record['path']).unlink()
            os.mkfifo(root / record['path'])
            self.assertIn('regular file', ' '.join(gate.check_files(root, [record])))

    def test_overlay_symlinks_and_fifo_are_rejected(self):
        gate = self.gate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.record(root)
            target = root / 'recovery/root/extra'
            for directory in [False, True]:
                target.symlink_to(root / 'missing', target_is_directory=directory)
                with self.assertRaisesRegex(ValueError, 'symlink'):
                    gate.overlay_records(root)
                target.unlink()
            os.mkfifo(target)
            with self.assertRaisesRegex(ValueError, 'regular file'):
                gate.overlay_records(root)

    def test_real_snapshot_is_complete(self):
        gate = self.gate()
        self.assertEqual(gate.check_snapshot(ROOT), [])
        self.assertEqual(len(gate.overlay_records(ROOT)), 492)

    def test_uninventoried_overlay_extra_fails(self):
        gate = self.gate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.clone_snapshot(root)
            self.record(root, 'recovery/root/unexpected.cfg')
            self.assertIn('overlay pin', ' '.join(gate.check_snapshot(root)))

    def test_deleted_blob_with_edited_manifest_still_fails(self):
        gate = self.gate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.clone_snapshot(root)
            manifest = root / 'BLOB_MANIFEST.json'
            meta = json.loads(manifest.read_text())
            name = 'recovery/root/system/lib64/android.hardware.security.keymint-V4-ndk.so'
            (root / name).unlink()
            meta['assets'] = [item for item in meta['assets'] if item['path'] != name]
            manifest.write_text(json.dumps(meta))
            errors = ' '.join(gate.check_snapshot(root))
            self.assertIn('asset pin', errors)
            self.assertIn('overlay pin', errors)


if __name__ == '__main__':
    unittest.main()
