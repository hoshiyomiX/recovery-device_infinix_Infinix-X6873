"""Verify the OrangeFox workspace before applying X6873 patches."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import xml.etree.ElementTree as ET

LOCKS = Path(__file__).resolve().parents[1] / 'config/fox-14.1'
SYNC = '361607de14684e0b32f5c691d17a2b9d67e683f0'
MANIFEST = '49f2d6950edd2dc87c213636a8a680ca5c97e52c'
PATCHED_XML = '4bd58967f630055e432cc71f744346ebd3228e4a03bf72d2e63d389c059143af'
CLONES = {'vendor/recovery', 'external/se_omapi', 'bootable/recovery', 'system/update_engine'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def insert(mapping, path, sha, size=40):
    if (not path or path in mapping or any(part in ('', '.', '..') for part in path.split('/'))
            or '\\' in path or not re.fullmatch('[a-f0-9]{%d}' % size, sha)):
        raise ValueError(f'invalid or duplicate pin: {path}')
    mapping[path] = sha


def parse_manifest(xml: bytes) -> dict[str, str]:
    root = ET.fromstring(xml)
    if root.tag != 'manifest' or root.findall('include') or root.findall('submanifest'):
        raise ValueError('expected resolved manifest')
    pins = {}
    for project in root.iter('project'):
        insert(pins, project.get('path', project.get('name')), project.get('revision', ''))
    if not pins:
        raise ValueError('empty manifest')
    return pins


def load_locks(locks):
    projects, critical, dirty, files = {}, {}, {}, {}
    for name, target, expected in [
        ('source-pins-all.txt', projects, 'c3ba512dc641269395d1620db4780c837134d41358766e7aaea19dcb39a70959'),
        ('source-pins.txt', critical, '16509a1081122573df1a386e437269cab014ca01f30c62af61519500e7e242a3'),
    ]:
        data = (locks / name).read_bytes()
        if digest(data) != expected:
            raise ValueError('modified lock: ' + name)
        for line in data.decode().splitlines():
            fields = line.partition('#')[0].split()
            if not fields or '=' in fields[0]:
                continue
            if fields[0] in ('dirty-baseline', 'file-pin'):
                insert(dirty if fields[0] == 'dirty-baseline' else files, *fields[1:], size=64)
            else:
                insert(target, *fields)
    if (tuple(map(len, (projects, critical, dirty, files))) != (660, 32, 4, 1)
            or critical.keys() - projects.keys() != {'vendor/recovery', 'external/se_omapi'}
            or any(projects[p] != critical[p] for p in projects.keys() & critical.keys())
            or not dirty.keys() <= critical.keys()):
        raise ValueError('inconsistent locks')
    return projects, critical, dirty, files


def git(root, *args):
    return subprocess.check_output(['git', '-C', root, *args], stderr=subprocess.PIPE)


def diff_hash(root):
    return digest(git(root, 'diff', 'HEAD', '--full-index', '--no-color', '--no-ext-diff',
                      '--no-textconv', '--no-renames', '-U3', '--diff-algorithm=myers',
                      '--src-prefix=a/', '--dst-prefix=b/', '--'))


def check_tracked(root, rev, dirty=None):
    if root.is_symlink() or not (root / '.git').exists():
        return 'missing checkout'
    if git(root, 'rev-parse', 'HEAD').decode().strip() != rev:
        return 'HEAD mismatch'
    if git(root, 'diff', '--cached', '--name-only', 'HEAD'):
        return 'staged changes'
    if any(item and not item.startswith(b'H ') for item in git(root, 'ls-files', '-v', '-z').split(b'\0')):
        return 'unexpected index flags'
    if diff_hash(root) != (dirty or digest(b'')):
        return 'unexpected working diff'
    return None


def check_project(root, rev, dirty=None):
    error = check_tracked(root, rev, dirty)
    if error:
        return error
    if git(root, 'ls-files', '-o', '--exclude-standard'):
        return 'untracked files'


def check_sync_tree(sync, rev, *, top):
    error = check_tracked(sync, rev)
    if error:
        return ['sync: ' + error]
    marker = sync / 'fox_14.1_manifest.sav'
    names = git(sync, 'ls-files', '--others', '-z').split(b'\0')[:-1]
    try:
        mode = marker.lstat().st_mode
    except FileNotFoundError:
        if top is not None:
            return ['SYNC-MISSING']
        return ['SYNC-EXTRA'] if names else []
    if top is None:
        return ['SYNC-PREEXISTING']
    if not stat.S_ISREG(mode):
        return ['SYNC-TYPE']
    if names != [marker.name.encode()]:
        return ['SYNC-EXTRA']
    expected = f'#\nMANIFEST_DIR={top.resolve(strict=True)}\n#\n'.encode()
    with marker.open('rb') as stream:
        return [] if stream.read(len(expected)+1) == expected else ['SYNC-CONTENT']


def verify_bootstrap(sync, locks):
    return verify_sync(sync, locks, None)


def verify_post_sync(sync, locks, top):
    return verify_sync(sync, locks, top)


def verify_sync(sync, locks, top):
    pins = {}
    for line in (locks / 'sync.sha256').read_text().splitlines():
        sha, path = line.split()
        insert(pins, path, sha, 64)
    scripts = {p: h for p, h in pins.items() if not p.startswith('manifests/')}
    if len(scripts) != 5 or 'orangefox_sync.sh' not in scripts or len(pins) != 8:
        return ['incomplete sync pins']
    errors = check_sync_tree(sync, SYNC, top=top)
    if errors:
        return errors
    return [p for p, h in scripts.items() if digest((sync / p).read_bytes()) != h]


def verify_source(top: Path, sync: Path, locks: Path) -> list[str]:
    try:
        projects, critical, dirty, files = load_locks(locks)
        errors = verify_post_sync(sync, locks, top)
        if errors:
            return errors
        manifests = top / '.repo/manifests'
        if git(manifests, 'rev-parse', 'HEAD').decode().strip() != MANIFEST:
            return ['manifest HEAD mismatch']
        if any((top / '.repo' / p).exists() for p in ('local_manifests', 'local_manifest.xml')):
            return ['unexpected local manifest']
        for line in (locks / 'sync.sha256').read_text().splitlines():
            sha, path = line.split()
            if path.startswith('manifests/'):
                name = Path(path).name
                if digest(git(manifests, 'show', 'HEAD:' + name)) != sha:
                    errors.append(path + ': original')
                expected = PATCHED_XML if name == 'remove-minimal.xml' else sha
                if digest((manifests / name).read_bytes()) != expected:
                    errors.append(path + ': effective')
        xml = subprocess.check_output(['repo', 'manifest', '-r', '--suppress-upstream-revision'], cwd=top)
        actual = parse_manifest(xml)
        errors.extend('manifest: ' + p for p in sorted(actual.keys() | projects.keys())
                      if actual.get(p) != projects.get(p))
        for path, rev in (projects | critical).items():
            root = top / path
            reason = check_project(root, rev, dirty.get(path))
            if reason:
                errors.append(f'{path}: {reason}')
            elif path in CLONES:
                branch = 'main' if path == 'vendor/recovery' else 'fox_14.1'
                url = git(root, 'remote', 'get-url', 'origin').decode().strip()
                if (url.removesuffix('.git').lower() != 'https://gitlab.com/orangefox/' + path
                        or git(root, 'branch', '--show-current').decode().strip() != branch):
                    errors.append(path + ': wrong remote or branch')
        errors.extend(p for p, h in files.items() if digest((top / p).read_bytes()) != h)
        return errors
    except (ValueError, OSError, subprocess.CalledProcessError, ET.ParseError) as exc:
        return [str(exc)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('top', 'sync', 'report'):
        parser.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args()
    errors = verify_source(args.top, args.sync, LOCKS)
    if errors:
        raise SystemExit('\n'.join(errors))
    report = dict(projects=660, critical=32, external=2, sync_diffs=4, file_pins=1, errors=0,
                  manifest=MANIFEST, sync=SYNC, locks={p.name: digest(p.read_bytes()) for p in LOCKS.iterdir()})
    with args.report.open('x') as output:
        json.dump(report, output, sort_keys=True)
    print('projects=660 critical=32 external=2 sync_diffs=4 file_pins=1 errors=0')


if __name__ == '__main__':
    main()
