#!/usr/bin/env python3
"""Read-only SP02 source-completeness gate; not an image or hardware check."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys


HERE = Path(__file__).resolve().parent
# Independent pins derived from 021f131 Git bytes/modes, not mutable inventory.
ASSET_PIN = 'ef8d473ea7679419619efadaf28b5ff27a146e17b319fa2fa6ce886a3a8db976'
OVERLAY_PIN = '21d715a7431abc675bfc47c0a5f8e81faf429235bc028798b395a0fd4f00dda1'
# Only three dependency-source corrections distinguish this from original SP02.
MANIFEST_PIN = 'dad00c431d097eb909ea12798506fc0b2e9be2a1204245d0f331de08c0e1522a'


def load_tool(path):
    spec = importlib.util.spec_from_file_location(path.stem.replace('-', '_'), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def regular_path(repo, name):
    if not isinstance(name, str):
        raise ValueError('unsafe path: not a string')
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or '..' in path.parts
            or str(path) != name or '\\' in name or '\0' in name or name == '.'):
        raise ValueError('unsafe path: ' + repr(name))
    current = repo
    for index, part in enumerate(path.parts):
        current = current / part
        mode = current.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise ValueError('symlink: ' + name)
        if index < len(path.parts) - 1:
            if not stat.S_ISDIR(mode):
                raise ValueError('not a directory: ' + name)
        elif not stat.S_ISREG(mode):
            raise ValueError('not a regular file: ' + name)
    return current


def check_files(repo: Path, records: list[dict]) -> list[str]:
    errors, seen = [], set()
    validator = load_tool(HERE / 'extract-device-blobs.py')
    for item in records:
        try:
            name = item['path']
            path = regular_path(repo, name)
            if name in seen:
                raise ValueError('duplicate path: ' + name)
            seen.add(name)
            payload = path.read_bytes()
            if (len(payload) != item['size']
                    or hashlib.sha256(payload).hexdigest() != item['sha256']):
                raise ValueError('hash/size mismatch: ' + name)
            # Git stores executable/non-executable, not checkout read/write bits.
            if 'mode' in item and bool(path.stat().st_mode & 0o111) != bool(item['mode'] & 0o111):
                raise ValueError('mode mismatch: ' + name)
            validator.validate_asset(payload, item['kind'])
        except (KeyError, TypeError, OSError, ValueError) as exc:
            errors.append(str(exc))
    return errors


def overlay_records(repo: Path) -> list[dict]:
    # Validate ancestors too; os.walk alone would follow a symlink root.
    for name in ['recovery', 'recovery/root']:
        path = repo / name
        if path.is_symlink():
            raise ValueError('symlink: ' + name)
        if not path.is_dir():
            raise ValueError('missing overlay directory: ' + name)
    records = []

    def visit(directory):
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                name = path.relative_to(repo).as_posix()
                if entry.is_symlink():
                    raise ValueError('symlink: ' + name)
                if entry.is_dir(follow_symlinks=False):
                    visit(path)
                elif entry.is_file(follow_symlinks=False):
                    payload = path.read_bytes()
                    executable = entry.stat(follow_symlinks=False).st_mode & 0o111
                    records.append({'path': name, 'mode': 0o100755 if executable else 0o100644,
                                    'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()})
                else:
                    raise ValueError('not a regular file: ' + name)
    visit(repo / 'recovery/root')
    return sorted(records, key=lambda item: item['path'])


def check_snapshot(repo: Path) -> list[str]:
    errors = []
    try:
        payload = regular_path(repo, 'BLOB_MANIFEST.json').read_bytes()
        meta = json.loads(payload)
        assets = meta['assets']
        rows = ''.join(f"{x['mode']:04o}\t{x['size']}\t{x['sha256']}\t{x['path']}\t{x['source']}\n"
                       for x in sorted(assets, key=lambda item: item['path']))
        if len(assets) != 490 or hashlib.sha256(rows.encode()).hexdigest() != ASSET_PIN:
            errors.append('asset pin mismatch: expected complete 490-entry SP02 inventory')
        if hashlib.sha256(payload).hexdigest() != MANIFEST_PIN:
            errors.append('manifest pin mismatch: expected reviewed provenance and runtime evidence')
        # Do not follow paths from an inventory that failed independent pins.
        if not errors:
            errors += check_files(repo, assets + meta.get('generated_assets', []))
        for item in meta['removed'] if not errors else []:
            name = item['path']
            if os.path.lexists(repo / name):
                errors.append('removed asset returned: ' + name)
    except (KeyError, TypeError, OSError, ValueError) as exc:
        errors.append('inventory: ' + str(exc))
    try:
        overlay = overlay_records(repo)
        rows = ''.join(f"{x['mode']:06o} {x['sha256']} {x['size']} {x['path']}\n" for x in overlay)
        if len(overlay) != 492 or hashlib.sha256(rows.encode()).hexdigest() != OVERLAY_PIN:
            errors.append('overlay pin mismatch: expected all 492 original overlay files')
    except (OSError, ValueError) as exc:
        errors.append('overlay pin: ' + str(exc))
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=HERE.parent)
    args = parser.parse_args()
    repo = args.repo.resolve()
    errors = check_snapshot(repo)
    if errors:
        print('\n'.join('FAIL: ' + error for error in errors), file=sys.stderr)
        return 1
    print('PASS: pinned 490 assets and 492 overlay files', flush=True)
    for command in [
        [sys.executable, '-B', str(HERE / 'extract-device-blobs.py'), 'verify', '--repo', str(repo)],
        [sys.executable, '-B', str(HERE / 'validate-init.py'), '--repo', str(repo)],
        [sys.executable, '-B', '-m', 'unittest', 'discover', '-s', str(repo / 'tests'), '-v'],
    ]:
        result = subprocess.run(command, cwd=repo, check=False)
        if result.returncode:
            return result.returncode
    print('PASS: X6873 alpha host/source checks (not an image build or hardware test)', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
