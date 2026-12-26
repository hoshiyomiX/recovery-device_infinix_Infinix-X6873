import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import fox_source as fox


class SyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.top = self.root / 'android'
        self.sync = self.root / 'sync'
        self.man = self.top / '.repo/manifests'

    def test_bad_lock_stops_before_network(self):
        locks = shutil.copytree(fox.LOCKS, self.root / 'locks')
        path = locks / 'sync.sha256'
        path.write_text(path.read_text().replace('default.xml', 'other.xml'))
        with self.assertRaises(ValueError):
            fox.load_locks(locks)

    def test_manifest_parser(self):
        with self.assertRaises(ValueError):
            fox.parse_manifest(b'<manifest><project name="a b" revision="'+b'a'*40+b'"/></manifest>')

    def repo(self, path, files, branch='main'):
        path.mkdir(parents=True)
        fox.git(path, 'init', '-q', '-b', branch)
        for name in files:
            (path/name).write_bytes(b'original')
        fox.git(path, 'add', '.')
        fox.git(path, '-c', 'user.name=ci', '-c', 'user.email=ci@example.org', 'commit', '-qm', 'fixture')
        return fox.git(path, 'rev-parse', 'HEAD').decode().strip()

    def fixture(self):
        pins = {'orangefox_sync.sh': fox.digest(b'original')}
        rev = self.repo(self.sync, pins)
        (self.sync/'fox_14.1_manifest.sav').write_text(f'#\nMANIFEST_DIR={self.top}\n#\n')
        xml = ['default.xml', 'twrp-default.xml', 'remove-minimal.xml']
        manifest = self.repo(self.man, xml)
        pins.update({'manifests/'+n: fox.digest(b'original') for n in xml})
        (self.man/xml[-1]).write_bytes(b'patched')
        (self.top/'.repo/manifest.xml').write_text('<manifest><include name="default.xml"/></manifest>')
        self.device = self.top/'device/infinix/Infinix-X6873'
        self.repo(self.device, ['device.mk'])
        self.critical = {}
        for name in fox.CLONES:
            root = self.top/name
            branch = 'main' if name == 'vendor/recovery' else 'fox_14.1'
            self.critical[name] = self.repo(root, ['a'], branch)
            url = 'https://gitlab.com/OrangeFox/'+name.replace('bootable/recovery','bootable/Recovery')+'.git'
            fox.git(root, 'remote', 'add', 'origin', url)
        projects = {k:v for k,v in self.critical.items() if k.startswith(('bootable/', 'system/'))}
        core = self.top/'system/core'
        projects['system/core'] = self.repo(core, ['file'])
        (core/'file').write_bytes(b'patch')
        self.xml = ('<manifest>'+''.join(f'<project path="{p}" revision="{r}"/>' for p,r in projects.items())+'</manifest>').encode()
        locks = projects, self.critical, {'system/core':fox.diff_hash(core)}, {'vendor/recovery/a':fox.digest(b'original')}
        self.enterContext(patch.multiple(fox, SYNC=rev, MANIFEST=manifest, PATCHED_XML=fox.digest(b'patched')))
        self.enterContext(patch.object(fox, 'load_locks', return_value=locks))
        self.enterContext(patch.object(fox, 'load_sync_pins', return_value=pins))
        real = subprocess.check_output
        def command(args, **kwargs):
            return self.xml if args[0]=='repo' else real(args, **kwargs)
        self.enterContext(patch.object(subprocess, 'check_output', side_effect=command))

    def verify(self):
        return fox.verify_source(self.top, self.sync, fox.LOCKS)

    def test_lunch_keeps_checkout(self):
        self.fixture()
        errors, record = fox.inspect_source(self.top, self.sync, fox.LOCKS)
        self.assertEqual(errors, [])
        dirty = fox.load_locks(fox.LOCKS)[2]
        def after():
            return fox.check_after_lunch(self.top, record['baseline'], dirty)
        local = self.top/'.repo/local_manifests'
        local.mkdir()
        self.assertIn('unexpected local manifest', self.verify())
        self.assertEqual(after(), [])
        extra = local/'roomservice.xml'
        extra.touch()
        self.assertIn('LOCAL-MANIFEST', after())
        extra.unlink()
        (self.top/'system/core/file').write_text('changed')
        self.assertIn('system/core: unexpected working diff', after())

    def test_missing_external_after_valid_sync(self):
        self.fixture()
        errors, record = fox.inspect_source(self.top, self.sync, fox.LOCKS)
        self.assertEqual(errors, [])
        self.assertEqual(record['external'], 2)
        self.assertEqual(record['projects'], 3)
        for name in ('external/se_omapi', 'vendor/recovery'):
            (self.top/name).rename(self.root/'removed')
            self.assertIn(name+': missing checkout', self.verify())
            (self.root/'removed').rename(self.top/name)

    def test_manifest_checkout(self):
        self.fixture()
        (self.man/'unexpected.xml').touch()
        self.assertTrue(self.verify())
        (self.man/'unexpected.xml').unlink()
        (self.top/'.repo/manifest.xml').write_text('<manifest/>')
        self.assertTrue(self.verify())

    def test_sync_exit_zero_is_insufficient(self):
        self.fixture()
        (self.top/'system/core/file').write_bytes(b'original')
        self.assertIn('system/core: unexpected working diff', self.verify())
        (self.top/'vendor/recovery/a').write_bytes(b'altered')
        self.assertIn('vendor/recovery/a', self.verify())

    def test_only_fresh_fox_clone_can_align(self):
        self.fixture()
        root = self.top/'bootable/recovery'
        fox.git(root, '-c', 'user.name=ci', '-c', 'user.email=ci@example.org', 'commit', '--allow-empty', '-qm', 'advance')
        head = fox.git(root, 'rev-parse', 'HEAD')
        (root/'extra').touch()
        self.assertTrue(fox.align_fox_clones(self.top, fox.LOCKS))
        self.assertEqual(fox.git(root, 'rev-parse', 'HEAD'), head)
        (root/'extra').unlink()
        self.assertEqual(fox.align_fox_clones(self.top, fox.LOCKS), [])
        self.assertEqual(self.verify(), [])
        fox.git(root, 'remote', 'set-url', 'origin', 'https://example.invalid')
        self.assertTrue(fox.align_fox_clones(self.top, fox.LOCKS))
