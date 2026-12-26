import json
import shutil
import tempfile
import unittest
from pathlib import Path
from tools import payload


class PayloadTests(unittest.TestCase):
    def setUp(self):
        self.payload = payload
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'payload/sp02'
        shutil.copytree('payload/sp02', self.root, symlinks=True)

    def test_snapshot_and_target_are_distinct(self):
        rc = self.root.parents[1]/'recovery/root/init.recovery.mt6897.rc'
        rc.parent.mkdir(parents=True)
        rc.write_text('on init\n')
        self.assertEqual(self.payload.verify_archive(self.root), [])
        assets = self.payload.load_assets(self.root)
        self.assertEqual(len(assets), 490)
        self.assertNotIn('recovery/root/vendor/lib64/libverbose_abort_shim.so', assets)

    def test_private_checkout_preserves_git_executable_bit(self):
        for path, record in payload.load_assets(self.root).items():
            (self.root/path).chmod(record['mode'] & 0o700)
        self.assertEqual(payload.verify_archive(self.root), [])

    def test_payload_tamper(self):
        root = self.root
        manifest = root/'BLOB_MANIFEST.json'
        raw = manifest.read_bytes()
        def rejects():
            self.assertTrue(self.payload.verify_archive(root))

        for field, value in [('source', 'other'), ('provider', 'fox'), ('path', '../outside')]:
            changed = json.loads(raw)
            changed['assets'][0][field] = value
            manifest.write_text(json.dumps(changed))
            rejects()
        manifest.write_bytes(raw)
        extra = root/'.extra'
        extra.touch()
        rejects()
        extra.unlink()
        parent = root/'recovery'
        moved = parent.rename(root.parent/'real')
        parent.symlink_to(moved)
        rejects()
        parent.unlink()
        moved.rename(parent)
        for name in ('android.hardware.confirmationui-V1-ndk', 'android.hardware.security.keymint-V4-ndk',
                     'android.hardware.security.rkp-V3-ndk', 'android.hardware.security.secureclock-V1-ndk',
                     'android.security.aaid_aidl-cpp', 'android.system.keystore2-V5-ndk'):
            lib = root/'recovery/root/system/lib64'/(name+'.so')
            saved = lib.rename(root.parent/'removed')
            rejects()
            saved.rename(lib)
        exe = next(root/x['path'] for x in json.loads(raw)['assets'] if x['mode'] == 0o755)
        exe.chmod(0o644)
        rejects()
        exe.chmod(0o755)
        self.assertEqual(self.payload.verify_archive(root), [])
        with exe.open('r+b') as handle:
            handle.write(b'BAD!')
        rejects()
