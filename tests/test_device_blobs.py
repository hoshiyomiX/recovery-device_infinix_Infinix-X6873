import importlib.util
import contextlib
import io
import json
import pathlib
import struct
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock

TOOL = pathlib.Path(__file__).resolve().parents[1] / 'tools/extract-device-blobs.py'


def elf_fixture(modinfo=b'depends=ffa_v10,tnek\0vermagic=6.1 test\0'):
    names = b'\0.shstrtab\0.modinfo\0'
    header = bytearray(64)
    header[:7] = b'\x7fELF\x02\x01\x01'
    struct.pack_into('<HHI', header, 16, 1, 183, 1)
    shoff = 64 + len(names) + len(modinfo)
    struct.pack_into('<Q', header, 40, shoff)
    struct.pack_into('<HHHHHH', header, 52, 64, 0, 0, 64, 3, 1)
    sections = bytearray(192)
    struct.pack_into('<IIQQQQIIQQ', sections, 64, 1, 3, 0, 0, 64, len(names), 0, 0, 1, 0)
    struct.pack_into('<IIQQQQIIQQ', sections, 128, 11, 1, 0, 0, 64 + len(names), len(modinfo), 0, 0, 1, 0)
    return bytes(header) + names + modinfo + sections


class DeviceBlobsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tool = None
        if TOOL.exists():
            spec = importlib.util.spec_from_file_location('device_blobs', TOOL)
            cls.tool = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.tool)

    def module(self):
        self.assertIsNotNone(self.tool, 'validated extractor is not implemented')
        return self.tool

    def test_html_rejected_without_overwriting_existing_blob(self):
        tool = self.module()
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / 'x.so'
            p.write_bytes(b'original')
            with self.assertRaises(ValueError):
                tool.write_asset(p, b'<!doctype html>oops', 'elf', 0o644)
            self.assertEqual(p.read_bytes(), b'original')

    def test_empty_firmware_config_is_preserved(self):
        tool = self.module()
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / 'connfem.cfg'
            tool.write_asset(p, b'', 'firmware', 0o644)
            self.assertEqual(p.read_bytes(), b'')

    def test_malformed_vintf_is_rejected_before_replacement(self):
        tool = self.module()
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / 'manifest.xml'
            p.write_bytes(b'original')
            with self.assertRaises(ValueError):
                tool.write_asset(p, b'<manifest><hal>', 'vintf', 0o644)
            self.assertEqual(p.read_bytes(), b'original')

    def test_android_dt_table_container_is_validated_without_stripping_header(self):
        tool = self.module()
        b = struct.pack('>8I', 0xd7b7ab1e, 108, 32, 32, 1, 32, 4096, 0)
        b += struct.pack('>8I', 44, 64, 0, 0, 0, 0, 0, 0)
        b += struct.pack('>10I', 0xd00dfeed, 44, 40, 40, 40, 17, 16, 0, 0, 0) + b'\0' * 4
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / 'dtb.img'
            try:
                tool.write_asset(p, b, 'dtb', 0o644)
            except ValueError as e:
                self.fail(f'valid Android DT table rejected: {e}')
            self.assertEqual(p.read_bytes(), b)
            with self.assertRaises(ValueError):
                tool.write_asset(p, b[:-1], 'dtb', 0o644)

    def test_module_modinfo_and_truncation(self):
        tool = self.module()
        info = tool.elf_info(elf_fixture())
        self.assertEqual(info['depends'], ['ffa_v10', 'tnek'])
        self.assertEqual(info['vermagic'], '6.1 test')
        with self.assertRaises(ValueError):
            tool.elf_info(elf_fixture()[:-10])

    def test_dependency_closure_orders_provider_before_consumer(self):
        tool = self.module()
        mods = {'mcDrvModule-ffa.ko': {'depends': ['ffa_v10', 'tnek']},
                'ffa_v10.ko': {'depends': []}, 'tnek.ko': {'depends': []}}
        self.assertEqual(tool.module_order(mods, ['mcDrvModule-ffa.ko']),
                         ['ffa_v10.ko', 'tnek.ko', 'mcDrvModule-ffa.ko'])

    def test_missing_dependency_and_cycle_are_errors(self):
        tool = self.module()
        with self.assertRaisesRegex(ValueError, 'missing'):
            tool.module_order({'a.ko': {'depends': ['b']}}, ['a.ko'])
        with self.assertRaisesRegex(ValueError, 'cycle'):
            tool.module_order({'a.ko': {'depends': ['b']}, 'b.ko': {'depends': ['a']}}, ['a.ko'])

    def test_stale_modinfo_dependency_requires_loaded_consumer_evidence(self):
        tool = self.module()
        self.assertTrue(hasattr(tool, 'effective_dependencies'), 'runtime dependency reconciliation missing')
        mods = {'adaptive-ts.ko': {'depends': ['tnek', 'opsMediator']}, 'tnek.ko': {'depends': []}}
        result, notes = tool.effective_dependencies(mods, {'adaptive_ts', 'tnek'})
        self.assertEqual(result['adaptive-ts.ko']['depends'], ['tnek'])
        self.assertEqual(notes[0]['dependency'], 'opsMediator')
        with self.assertRaisesRegex(ValueError, 'missing'):
            tool.effective_dependencies(mods, {'tnek'})

    def test_unsafe_export_path_is_rejected(self):
        tool = self.module()
        for path in ['../outside', '/data/private', 'recovery/../../outside']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                tool.relative_path(path)

    def test_root_elf_sources_exclude_private_stores_and_runtime_linker(self):
        tool = self.module()
        self.assertTrue(hasattr(tool, 'public_elf_path'), 'public ELF source allowlist missing')
        self.assertEqual(tool.public_elf_path('vendor/lib64/libMcClient.so'), '/vendor/lib64/libMcClient.so')
        for rel in ['data/misc/keystore/private.so', 'metadata/key.so', 'mnt/vendor/persist/key.so', 'vendor/../data/x.so']:
            with self.subTest(path=rel), self.assertRaises(ValueError): tool.public_elf_path(rel)
        self.assertIn('ld-android.so', tool.CORE)
        self.assertIn('libdl_android.so', tool.CORE)

    def test_manifest_exceptions_survive_json_key_sorting(self):
        tool = self.module()
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            modules = root / 'recovery/root/lib/modules'
            modules.mkdir(parents=True)
            for name, dependency in [('a', 'z_missing'), ('b', 'a_missing')]:
                (modules / (name + '.ko')).write_bytes(elf_fixture(('depends=' + dependency + '\0').encode()))
            infos = {p.name: tool.elf_info(p.read_bytes()) for p in modules.glob('*.ko')}
            _, notes = tool.effective_dependencies(infos, {'a', 'b'})
            meta = {'assets': [], 'removed': [], 'dependencies': [], 'firmware': 'fixture',
                    'module_runtime_loaded': ['a', 'b'], 'module_dependency_waivers': notes}
            (root / 'BLOB_MANIFEST.json').write_text(json.dumps(meta, sort_keys=True))
            for name in ['modules.load', 'modules.load.recovery']:
                (modules / name).write_text('a.ko\nb.ko\n')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(tool.verify(root))

    def test_verify_normalizes_hyphenated_dependency_names(self):
        tool = self.module()
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            modules = root / 'recovery/root/lib/modules'
            modules.mkdir(parents=True)
            (modules / 'uart-provider.ko').write_bytes(elf_fixture(b'depends=\0'))
            (modules / 'consumer.ko').write_bytes(elf_fixture(b'depends=uart-provider\0'))
            meta = {'assets': [], 'removed': [], 'dependencies': [], 'firmware': 'fixture'}
            (root / 'BLOB_MANIFEST.json').write_text(json.dumps(meta))
            for name in ['modules.load', 'modules.load.recovery']:
                (modules / name).write_text('uart-provider.ko\nconsumer.ko\n')
            with contextlib.redirect_stdout(io.StringIO()): self.assertTrue(tool.verify(root))

    def sync_fixture(self, root, payloads, removed=()):
        """Replace only the su boundary with a public-asset export stream."""
        tool = self.module()
        meta = {'firmware': 'fixture', 'assets': [], 'removed': list(removed), 'dependencies': []}
        for path, payload in payloads.items():
            meta['assets'].append({'path': path, 'source': '/vendor/app/mcRegistry/' + pathlib.Path(path).name,
                'kind': 'trustlet', 'mode': 0o644, 'size': len(payload),
                'sha256': tool.hashlib.sha256(payload).hexdigest()})

        def export(command, *, input, stdout):
            with tarfile.open(fileobj=stdout, mode='w') as archive:
                entries = dict(payloads, **{'BLOB_MANIFEST.json': json.dumps(meta).encode()})
                for path, payload in entries.items():
                    member = tarfile.TarInfo(path)
                    member.size = len(payload)
                    archive.addfile(member, io.BytesIO(payload))
            return subprocess.CompletedProcess(command, 0)

        with mock.patch.object(tool.subprocess, 'run', side_effect=export), \
                mock.patch.object(tool.sys, 'argv', [str(TOOL), 'sync', '--repo', str(root)]), \
                contextlib.redirect_stdout(io.StringIO()):
            tool.main()

    def prepare_sync_fixture(self, root):
        for rel in ['recovery/root/lib/modules', 'recovery/root/vendor/firmware',
                    'recovery/root/vendor/app/mcRegistry']:
            (root / rel).mkdir(parents=True)
        for name in ['modules.load', 'modules.load.recovery']:
            (root / 'recovery/root/lib/modules' / name).write_text('')

    def test_refresh_restores_asset_after_previous_removal(self):
        path = 'recovery/root/vendor/app/mcRegistry/driver.drbin'
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            self.prepare_sync_fixture(root)
            self.sync_fixture(root, {path: b'first firmware'})
            self.sync_fixture(root, {}, [{'path': path, 'reason': 'absent from public firmware'}])
            self.assertFalse((root / path).exists())
            try:
                self.sync_fixture(root, {path: b'restored firmware'})
            except SystemExit as e:
                self.fail(f'restored asset was removed during sync: {e}')
            self.assertEqual((root / path).read_bytes(), b'restored firmware')
            manifest = json.loads((root / 'BLOB_MANIFEST.json').read_text())
            self.assertNotIn(path, [a['path'] for a in manifest['removed']])

    def test_conflicting_current_removal_is_rejected_before_writes(self):
        path = 'recovery/root/vendor/app/mcRegistry/driver.drbin'
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            self.prepare_sync_fixture(root)
            self.sync_fixture(root, {path: b'original'})
            before = (root / 'BLOB_MANIFEST.json').read_bytes()
            try:
                with self.assertRaisesRegex(ValueError, 'overlap'):
                    self.sync_fixture(root, {path: b'replacement'}, [{'path': path, 'reason': 'conflict'}])
            except SystemExit as e:
                self.fail(f'conflicting export reached post-write verification: {e}')
            self.assertEqual((root / path).read_bytes(), b'original')
            self.assertEqual((root / 'BLOB_MANIFEST.json').read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
