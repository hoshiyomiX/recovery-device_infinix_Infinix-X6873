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
            or not re.fullmatch('[A-Za-z0-9_./-]+', path) or not re.fullmatch('[a-f0-9]{%d}' % size, sha)):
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


def load_sync_pins(locks):
    data = (locks / 'sync.sha256').read_bytes()
    if digest(data) != '835809c9908658cf05f66eebbcc747d325eeadc19a13eabf2c468aaa340b20b7':
        raise ValueError('modified lock: sync.sha256')
    pins = {}
    for line in data.decode().splitlines():
        sha, path = line.split()
        insert(pins, path, sha, 64)
    return pins


def load_locks(locks):
    load_sync_pins(locks)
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
    if Path(git(root, 'rev-parse', '--show-toplevel').decode().strip()).resolve() != root.resolve():
        return 'wrong checkout root'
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
    pins = load_sync_pins(locks)
    scripts = {p: h for p, h in pins.items() if not p.startswith('manifests/')}
    errors = check_sync_tree(sync, SYNC, top=top)
    if errors:
        return errors
    return [p for p, h in scripts.items() if digest((sync / p).read_bytes()) != h]


def clone_branch(path):
    return 'main' if path == 'vendor/recovery' else 'fox_14.1'


def valid_clone(root, path):
    suffix = 'bootable/Recovery' if path == 'bootable/recovery' else path
    url = git(root, 'remote', 'get-url', 'origin').decode().strip()
    return (url.removesuffix('.git') == 'https://gitlab.com/OrangeFox/' + suffix
            and git(root, 'branch', '--show-current').decode().strip() == clone_branch(path))


def align_fox_clones(top, locks):
    _, critical, _, _ = load_locks(locks)
    observed = {}
    for path in sorted(CLONES):
        root = top / path
        if root.resolve() != top.resolve()/path or not (root/'.git').is_dir() or (root/'.git').is_symlink():
            return [path + ': invalid clone']
        head = git(root, 'rev-parse', 'HEAD').decode().strip()
        if not valid_clone(root, path) or check_project(root, head) or git(root, 'ls-files', '--others'):
            return [path + ': unexpected clone state']
        observed[path] = head
    for path, head in observed.items():
        root, rev = top/path, critical[path]
        if head != rev:
            if subprocess.run(['git', '-C', root, 'cat-file', '-e', rev+'^{commit}'],
                              stderr=subprocess.DEVNULL).returncode:
                git(root, 'fetch', 'origin', rev)
            git(root, 'checkout', '-B', clone_branch(path), rev)
        print(f'{path}: observed_head={head} locked_head={rev}')
    return []


def check_manifest(man):
    ref = man.parent / 'manifest.xml'
    if ref.is_symlink():
        if ref.resolve() != man.resolve()/'default.xml':
            return 'wrong manifest target'
    else:
        wrapper = ET.parse(ref).getroot()
        if (wrapper.tag != 'manifest' or len(wrapper) != 1 or wrapper[0].tag != 'include'
                or wrapper[0].attrib != {'name':'default.xml'} or len(wrapper[0])):
            return 'wrong manifest wrapper'
    if (git(man, 'diff', '--cached', '--name-only', 'HEAD') or git(man, 'ls-files', '--others')
            or git(man, 'diff', '--name-status', 'HEAD') != b'M\tremove-minimal.xml\n'
            or git(man, 'diff', '--summary', 'HEAD')
            or any(not x.startswith(b'H ') for x in git(man, 'ls-files', '-v', '-z').split(b'\0')[:-1])):
        return 'unexpected manifest checkout changes'


def verify_source(top, sync, locks):
    return inspect_source(top, sync, locks)[0]


def check_preflight(source, receipt):
    if (receipt.is_symlink() or not receipt.is_file() or
            receipt.read_bytes() != (digest(source.read_bytes())+'\n').encode('ascii')):
        raise ValueError('missing or stale Linux product preflight')


def check_after_lunch(top, baseline, expected_diffs):
    errors, record = inspect_source(top, None, LOCKS, post_diffs=expected_diffs)
    if errors:
        return errors
    return [] if record['baseline'] == baseline else ['SOURCE-DRIFT']


def inspect_source(top, sync, locks, *, post_diffs=None):
    try:
        projects, critical, dirty, files = load_locks(locks)
        errors = [] if post_diffs is not None else verify_post_sync(sync, locks, top)
        if errors:
            return errors, {}
        manifests = top / '.repo/manifests'
        if git(manifests, 'rev-parse', 'HEAD').decode().strip() != MANIFEST:
            return ['manifest HEAD mismatch'], {}
        local = top/'.repo/local_manifests'
        legacy = top/'.repo/local_manifest.xml'
        if (legacy.exists() or legacy.is_symlink() or local.is_symlink() or
                (local.exists() and (post_diffs is None or not local.is_dir() or any(local.iterdir())))):
            return ['unexpected local manifest' if post_diffs is None else 'LOCAL-MANIFEST'], {}
        if post_diffs is not None:
            if not dirty.keys() <= post_diffs.keys() <= (projects | critical).keys():
                return ['invalid postimage set'], {}
            dirty = post_diffs
        failure = check_manifest(manifests)
        if failure:
            return [failure], {}
        xml_hashes = {}
        for path, sha in load_sync_pins(locks).items():
            if path.startswith('manifests/'):
                name = Path(path).name
                if digest(git(manifests, 'show', 'HEAD:' + name)) != sha:
                    errors.append(path + ': original')
                expected = PATCHED_XML if name == 'remove-minimal.xml' else sha
                xml_hashes[name] = digest((manifests / name).read_bytes())
                if xml_hashes[name] != expected:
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
            elif path in CLONES and not valid_clone(root, path):
                errors.append(path + ': wrong remote or branch')
        errors.extend(p for p, h in files.items() if not (top/p).is_file() or digest((top/p).read_bytes()) != h)
        if errors:
            return errors, {}
        device = top/'device/infinix/Infinix-X6873'
        head = git(device, 'rev-parse', 'HEAD').decode().strip()
        if check_project(device, head):
            return ['device checkout dirty'], {}
        external = {k:v for k,v in critical.items() if k not in actual}
        baseline = dict(project_heads=actual, external_heads=external, xml_sha256=xml_hashes, device_sha=head)
        return [], dict(projects=len(actual), critical=len(critical), external=len(external), errors=0,
                        sync_diffs=len(dirty), file_pins=len(files), baseline=baseline, manifest=MANIFEST,
                        sync=SYNC, locks={p.name:digest(p.read_bytes()) for p in locks.iterdir()})
    except (ValueError, OSError, subprocess.CalledProcessError, ET.ParseError) as exc:
        return [type(exc).__name__], {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    for name in ('check-locks', 'bootstrap', 'align'):
        modes.add_argument('--'+name, action='store_true')
    for name in ('top', 'sync', 'report'):
        parser.add_argument('--' + name, type=Path)
    args = parser.parse_args()
    load_locks(LOCKS)
    if args.check_locks:
        return
    if args.bootstrap and args.sync:
        errors = verify_bootstrap(args.sync, LOCKS)
    elif args.align and args.top:
        errors = align_fox_clones(args.top, LOCKS)
    elif not (args.bootstrap or args.align) and args.top and args.sync and args.report:
        errors, report = inspect_source(args.top, args.sync, LOCKS)
    else:
        parser.error('missing mode arguments')
    if errors:
        raise SystemExit('\n'.join(errors))
    if args.bootstrap or args.align:
        return
    with args.report.open('x') as output:
        json.dump(report, output, sort_keys=True)
    print(' '.join(f'{key}={report[key]}' for key in ('projects','critical','external','sync_diffs','file_pins','errors')))


if __name__ == '__main__':
    main()
