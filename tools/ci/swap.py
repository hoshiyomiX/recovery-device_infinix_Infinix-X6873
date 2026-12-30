"""Stage 2B storage probes and hosted-runner supplemental swap lifecycle."""
import argparse
import fcntl
import json
import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from . import runner
else:
    import runner


G = 1 << 30
TARGET = 12*G
BEFORE_SYNC = 110*G
MNT = Path('/mnt')
SYS_BLOCK = Path('/sys/dev/block')
PROC = Path('/proc')
CGROUP = Path('/sys/fs/cgroup')


class CapacityEvidenceError(ValueError):
    """No verified activation measurement is available for a success claim."""


class CapacityBlocked(CapacityEvidenceError):
    """A measured shortfall was journaled before setup stopped."""


class ExtraCleanupError(subprocess.CalledProcessError):
    """Selective removal failed before swap setup."""


def _measurement(probe, *args):
    try:
        return probe(*args)
    except (OSError, ValueError, RuntimeError) as error:
        raise CapacityEvidenceError('missing capacity measurement') from error


def _count(value):
    return type(value) is int and 0 <= value < 1<<63


def extra_file_bytes(total: int, page: int) -> int:
    if not _count(total) or not _count(page) or not 4096 <= page <= 65536 or page & (page-1):
        raise ValueError('invalid swap total or page size')
    deficit = max(0, TARGET-total)
    return ((deficit+page-1)//page + 1)*page if deficit else 0


@dataclass(frozen=True)
class _Mount:
    target: Path
    device: str
    root: str
    mount_id: int
    kind: str
    source: str
    options: str
    super_options: str


def _mounts(info):
    mounts = []
    # Only LF and ASCII space delimit mountinfo. CR and Unicode whitespace
    # can be literal path characters, including in the root of a bind mount.
    for line in info.read_bytes().decode().removesuffix('\n').split('\n'):
        left, right = line.split(' - ', 1)
        mid, _, device, root, target, options, *_ = left.split(' ')
        kind, source, super_options = right.split(' ')
        if options.partition(',')[0] not in ('rw', 'ro') or re.search(r'\\(?![0-3][0-7]{2})|\t', target):
            raise ValueError('invalid mount target')
        decoded = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), target)
        target = Path(decoded)
        if target.anchor != '/' or '..' in target.parts or '\0' in decoded or str(target) != decoded:
            raise ValueError('invalid mount target')
        mounts.append(_Mount(target, device, root, int(mid), kind, source, options, super_options))
    return mounts


class _ProbeError(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _mount(path, mounts):
    # The longest covering mount matters, including / itself. A bind of a
    # whole filesystem may have root=/ and no explicit bind option.
    mount = max((m for m in mounts if path.is_relative_to(m.target)), key=lambda m: len(m.target.parts))
    if path == MNT and mount.target != MNT:
        raise _ProbeError('not-mounted')
    if (mount.root != '/' or mount.kind not in ('ext4', 'xfs') or not mount.source.startswith('/dev/')
            or sum(m.target == mount.target for m in mounts) != 1
            or (mount.target != Path('/') and sum(m.device == mount.device and m.root == '/' for m in mounts) != 1)):
        raise _ProbeError('unsupported-mount')
    for flags in (mount.options, mount.super_options):
        values = set(flags.split(','))
        if 'rw' not in values or values.intersection(('ro', 'bind', 'rbind')):
            raise _ProbeError('unsupported-mount')
    return mount


def _local_device(mount):
    # A loop filesystem can consume space on the other volume. Verify both
    # devices by kernel number, including Ubuntu's /dev/root mount alias.
    try:
        lines = (SYS_BLOCK/mount.device/'uevent').read_text().splitlines()
        fields = dict(line.split('=', 1) for line in lines)
    except (OSError, ValueError):
        return None
    name = fields.get('DEVNAME', '')
    if (len(fields) != len(lines) or f"{fields.get('MAJOR')}:{fields.get('MINOR')}" != mount.device
            or fields.get('DEVTYPE') not in ('disk', 'partition')
            or not re.fullmatch(r'(?:(?:sd|vd|xvd)[a-z]+[0-9]*|nvme[0-9]+n[0-9]+(?:p[0-9]+)?)', name)):
        return None
    if mount.source == '/dev/'+name or (mount.target == Path('/') and mount.source == '/dev/root'):
        return name
    return None


def _identity(path, mounts):
    if path.resolve(strict=True) != path:
        raise _ProbeError('unsafe-parent')
    st = path.stat()
    if not stat.S_ISDIR(st.st_mode):
        raise _ProbeError('unsafe-parent')
    if path == MNT:
        # Ubuntu's /mnt can be root:root 0755. Only the later privileged
        # setup may create a private directory there; no test write here.
        if st.st_uid != 0 or st.st_mode & 0o022 or st.st_mode & 0o700 != 0o700:
            raise _ProbeError('unsafe-parent')
    elif st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise _ProbeError('workspace-invalid')
    mount = _mount(path, mounts)
    major, minor = os.major(st.st_dev), os.minor(st.st_dev)
    if not major or mount.device != f'{major}:{minor}':
        raise _ProbeError('unsupported-mount')
    return mount, st.st_dev, st.st_ino


def _probe(path, mounts):
    mount, device, inode = _identity(path, mounts)
    fs = os.statvfs(path)
    if fs.f_flag & os.ST_RDONLY:
        raise _ProbeError('unsupported-mount')
    if (fs.f_frsize <= 0 or not _count(fs.f_bavail)
            or not _count(fs.f_favail) or not _count(fs.f_bavail*fs.f_frsize)):
        raise _ProbeError('probe-error')
    sample = dict(device=device, mount_id=mount.mount_id, inode=inode,
                  free_bytes=fs.f_bavail*fs.f_frsize, free_inodes=fs.f_favail)
    return (mount, device, inode), sample


def _known(sample, *, min_inodes=1):
    return (isinstance(sample, dict) and _count(sample.get('free_bytes'))
            and _count(sample.get('free_inodes')) and sample['free_inodes'] >= min_inodes
            and all(_count(sample.get(k)) and sample[k] > 0 for k in ('device', 'mount_id')))


def _shared(work, other):
    return work['device'] == other['device'] or work['mount_id'] == other['mount_id']


def storage_samples(work: Path, proc: Path = Path('/proc'), *,
                    diagnostic: dict | None = None) -> tuple[dict, dict | None]:
    """Private snapshots only. An unverified /mnt leaves workspace as the sole option."""
    def reject(sample, reason):
        if diagnostic is not None:
            diagnostic['mnt_status'] = reason
        return sample, None

    info = proc/'self/mountinfo'
    if work == MNT:
        return reject({}, 'workspace-invalid')
    try:
        before = _mounts(info)
        identity, sample = _probe(work, before)
        try:
            candidate, other = _probe(MNT, before)
        except _ProbeError as error:
            reason = error.reason
            other = None
        except (OSError, ValueError, RuntimeError):
            reason = 'probe-error'
            other = None
        after = _mounts(info)
        if _identity(work, after) != identity:
            return reject({}, 'workspace-invalid')
    except (OSError, ValueError, RuntimeError):
        return reject({}, 'workspace-invalid')
    # Zero free inodes blocks planning but is still a measurement for rollback.
    if not _known(sample, min_inodes=0):
        return reject(sample, 'workspace-invalid')
    if other is None:
        return reject(sample, reason)
    try:
        if _identity(MNT, after) != candidate:
            return reject(sample, 'identity-changed')
    except (OSError, ValueError, RuntimeError):
        return reject(sample, 'identity-changed')
    if not _known(other, min_inodes=0):
        return reject(sample, 'probe-error')
    if _shared(sample, other):
        return reject(sample, 'shared')
    backing = _local_device(identity[0])
    if not backing:
        return reject(sample, 'workspace-backing-unverified')
    other_backing = _local_device(candidate[0])
    if not other_backing:
        return reject(sample, 'mnt-backing-unverified')
    if backing == other_backing:
        return reject(sample, 'shared')
    return sample, other


def candidate_status(work: dict, other: dict | None, file_bytes: int, diagnostic: dict) -> dict:
    """Describe the candidate from the planning snapshot without disclosing its identity."""
    if not _count(file_bytes):
        raise ValueError('invalid file size')
    if not file_bytes:
        return dict(mnt_status='not-needed')
    if not _known(work):
        return dict(mnt_status='workspace-invalid')
    if other is None:
        reason = diagnostic.get('mnt_status')
        if reason in ('not-mounted', 'unsafe-parent', 'unsupported-mount', 'identity-changed',
                      'shared', 'workspace-backing-unverified', 'mnt-backing-unverified'):
            return dict(mnt_status=reason)
        return dict(mnt_status='probe-error')
    if not _known(other, min_inodes=0):
        return dict(mnt_status='probe-error')
    if _shared(work, other):
        return dict(mnt_status='shared')
    if other['free_inodes'] < 2:
        reason = 'short-inodes'
    elif other['free_bytes'] < file_bytes+G:
        reason = 'short-bytes'
    else:
        reason = 'eligible'
    return dict(mnt_status=reason, mnt_free_bytes=other['free_bytes'], mnt_free_inodes=other['free_inodes'])


def choose_storage(work: dict, candidate: dict | None, file_bytes: int) -> dict:
    """Decide from private storage_samples; expose only the workspace deficit."""
    status = candidate_status(work, candidate, file_bytes, {})
    placement = 'existing'
    required = BEFORE_SYNC
    valid = _known(work)
    if file_bytes:
        if status['mnt_status'] == 'eligible':
            placement = 'separate'
        else:
            placement = 'workspace'
            required += file_bytes
    gap = max(0, required-work['free_bytes']) if valid else 0
    return dict(placement='blocked' if gap or not valid else placement,
                file_bytes=file_bytes, required_workspace_bytes=required, gap_bytes=gap)


def _trusted(path):
    path = Path(path)
    for entry in (path, *path.parents):
        st = entry.lstat()
        kind = stat.S_ISREG if entry == path else stat.S_ISDIR
        if st.st_uid != 0 or st.st_mode & 0o022 or not kind(st.st_mode):
            raise ValueError('untrusted system tool')
    if not os.access(path, os.X_OK):
        raise ValueError('missing system tool')
    return str(path)


def _run(*argv):
    subprocess.run(list(argv), check=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _sudo(tool, *args):
    _run(_trusted('/usr/bin/sudo'), '-n', _trusted(tool), *args)


def _private(path, uid, directory=True):
    st = path.lstat()
    kind, mode = (stat.S_ISDIR, 0o700) if directory else (stat.S_ISREG, 0o600)
    if (not kind(st.st_mode) or st.st_uid != uid or stat.S_IMODE(st.st_mode) != mode
            or not directory and st.st_nlink != 1):
        raise ValueError('unsafe private path')
    return st


def _run_identity(root):
    runner.validate_runner(root)
    uid = os.getuid()
    work = _private(root, uid)
    audit = _private(root/'audit', uid)
    if audit.st_dev != work.st_dev or re.search(r'[\s\\]', str(root)):
        raise ValueError('unsafe work directory')
    return dict(run_id=os.environ['GITHUB_RUN_ID'], attempt=os.environ['GITHUB_RUN_ATTEMPT'],
                sha=os.environ['GITHUB_SHA'], uid=uid, work_inode=work.st_ino, audit_inode=audit.st_ino)


@contextmanager
def _authorized(root):
    _run(_trusted('/usr/bin/bash'), str(Path(__file__).resolve().with_name('run.sh')), 'authorize')
    run = _run_identity(root)
    fd = os.open(root/'audit', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield run
    finally:
        os.close(fd)


def _write(path, record, *, replace=False):
    # Publish complete 0600 records only. An existing plan fences out a second activation.
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(record, stream)
            stream.flush()
            os.fsync(fd)
        if replace:
            _private(path, os.getuid(), False)
        elif os.path.lexists(path):
            raise FileExistsError('existing swap record')
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _read(path):
    st = _private(path, os.getuid(), False)
    if st.st_size > 16384:
        raise ValueError('oversized swap record')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'r') as stream:
        record = json.load(stream)
    if not isinstance(record, dict):
        raise ValueError('invalid swap record')
    return record


def _swaps():
    # Used and kernel-assigned priorities can change while the same swap stays active.
    rows = (PROC/'swaps').read_text().splitlines()
    if not rows or rows[0].split() != ['Filename','Type','Size','Used','Priority']:
        raise ValueError('invalid swap table')
    active = {}
    for row in rows[1:]:
        name, kind, size, used, priority = row.split()
        if (not name.startswith('/') or name in active or kind not in ('file', 'partition')
                or not size.isdecimal() or not used.isdecimal() or not 0 <= int(used) <= int(size)
                or not int(size) or not re.fullmatch(r'-?[0-9]+', priority)):
            raise ValueError('invalid active swap')
        active[name] = (kind, int(size)*1024)
    return active


def _location(sample):
    return {key:sample[key] for key in ('device','inode','mount_id')}


def _check_mounts(root, state):
    if _run_identity(root) != state['run']:
        raise ValueError('changed run identity')
    work, other = _measurement(storage_samples, root, PROC)
    parent = other if state['placement'] == 'separate' else work
    for volume in (work, parent):
        if not isinstance(volume, dict) or not all(_count(volume.get(k)) for k in
                ('device', 'inode', 'mount_id', 'free_bytes', 'free_inodes')):
            raise CapacityEvidenceError('missing storage measurement')
    if _location(work) != state['work'] or _location(parent) != state['parent']:
        raise CapacityEvidenceError('changed storage')
    return work, other


def _path(root, state):
    placement = state['placement']
    if placement not in ('workspace', 'separate'):
        raise ValueError('invalid swap placement')
    parent = MNT if placement == 'separate' else root
    run = state['run']
    return parent/f".fox14-swap-{run['run_id']}-{run['attempt']}"/'swapfile'


def _check_file(root, state, *, root_owned=False):
    _check_mounts(root, state)
    path = _path(root, state)
    # A child bind mount could retain the same st_dev and even the same inode.
    mounts = _mounts(PROC/'self/mountinfo')
    if any(_mount(p, mounts).mount_id != state['parent']['mount_id'] for p in (path.parent, path)):
        raise ValueError('nested mount')
    directory = _private(path.parent, 0 if root_owned else os.getuid())
    if directory.st_dev != state['parent']['device'] or directory.st_ino != state['directory_inode']:
        raise ValueError('changed private directory')
    if state['phase'] in ('file', 'armed'):
        st = _private(path, os.getuid(), False)
        if (not _count(state.get('inode')) or not _count(state.get('device'))
                or st.st_dev != directory.st_dev or st.st_dev != state['device'] or st.st_ino != state['inode']
                or state['phase'] == 'armed' and (st.st_size != state['file_bytes'] or st.st_blocks*512 < st.st_size)):
            raise ValueError('changed or sparse swap file')
    return path


def _failed_measurement(root, name, sample):
    # Rollback may restore free space or change the swap total. Never publish
    # a successful activation receipt for an earlier failed checkpoint.
    try:
        _write(root/'audit'/(name+'.json'), dict(sample, ok=False))
    except OSError as error:
        raise CapacityEvidenceError('missing failure receipt') from error
    raise CapacityBlocked('insufficient capacity')


def _check_allocation(root, state, before, checkpoint):
    work, other = _check_mounts(root, state)
    memory = _measurement(runner.memory_sample, PROC, CGROUP)
    placement, size = state['placement'], state['file_bytes']
    if (memory['swap_bytes'] != sum(n for _,n in before.values())
            or extra_file_bytes(memory['swap_bytes'], os.sysconf('SC_PAGE_SIZE')) != size):
        raise CapacityEvidenceError('changed initial swap total')
    limits = runner.allocation_limits(placement, size, checkpoint, memory['swap_max_bytes'])
    sample = dict(memory, placement=placement, file_bytes=size, checkpoint=checkpoint, limits=limits,
                  free_bytes=work['free_bytes'], free_inodes=work['free_inodes'])
    if placement == 'separate':
        sample.update(separate_free_bytes=other['free_bytes'], separate_free_inodes=other['free_inodes'])
    if runner.allocation_gap(sample, limits):
        _failed_measurement(root, 'swap-preallocation-failed', sample)
    if checkpoint == 'before-directory' and runner.plan_capacity(work, other, memory)['placement'] != placement:
        raise CapacityEvidenceError('changed swap placement')


def _allocate(root, state, before):
    path = _path(root, state)
    separate = state['placement'] == 'separate'
    record = root/'audit/swap-state.json'
    for tool in ('/usr/bin/sudo', '/usr/sbin/mkswap', '/usr/sbin/swapon', '/usr/sbin/swapoff'):
        _trusted(tool)
    if separate:
        for tool in ('mkdir', 'chown', 'rmdir'):
            _trusted('/usr/bin/'+tool)
    if str(path) in before:
        raise ValueError('swap path already active')
    _check_allocation(root, state, before, 'before-directory')
    if separate:
        _sudo('/usr/bin/mkdir', '-m', '0700', '--', str(path.parent))
    else:
        path.parent.mkdir(mode=0o700)
    state.update(directory_inode=_private(path.parent, 0 if separate else os.getuid()).st_ino,
                 phase='root' if separate else 'directory')
    _write(record, state, replace=True)
    if separate:
        _check_file(root, state, root_owned=True)
        _sudo('/usr/bin/chown', '--no-dereference', '--from=0', str(os.getuid()), '--', str(path.parent))
        state['phase'] = 'directory'
        _write(record, state, replace=True)
    _check_file(root, state)
    _check_allocation(root, state, before, 'before-file')
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        st = os.fstat(fd)
        state.update(phase='file', device=st.st_dev, inode=st.st_ino)
        _write(record, state, replace=True)
        _check_file(root, state)
        os.posix_fallocate(fd, 0, state['file_bytes'])
        os.fsync(fd)
    finally:
        os.close(fd)
    armed = dict(state, phase='armed')
    _check_file(root, armed)
    _sudo('/usr/sbin/mkswap', '--', str(path))
    _write(record, armed, replace=True)
    state['phase'] = 'armed'
    _check_file(root, state)
    if _measurement(_swaps) != before:
        raise ValueError('changed active swaps')
    _sudo('/usr/sbin/swapon', '--', str(path))


def _verify(root, state, before):
    expected = before.copy()
    size = state['file_bytes']
    if size:
        path = _check_file(root, state)
        expected[str(path)] = ('file', size-os.sysconf('SC_PAGE_SIZE'))
    work, other = _check_mounts(root, state)
    memory = _measurement(runner.memory_sample, PROC, CGROUP)
    if _measurement(_swaps) != expected or sum(n for _, n in expected.values()) != memory['swap_bytes']:
        raise ValueError('unverified active swaps')
    sample = dict(memory, placement=state['placement'], file_bytes=size,
                  free_bytes=work['free_bytes'], free_inodes=work['free_inodes'],
                  cpu=len(_measurement(os.sched_getaffinity, 0)))
    if state['placement'] == 'separate':
        sample['separate_free_bytes'] = other['free_bytes']
    if runner.verification_gap(sample):
        _failed_measurement(root, 'swap-failed', sample)
    if size and (state['phase'] != 'armed' or _read(root/'audit/swap-state.json') != state):
        raise ValueError('changed swap ownership')
    return dict(sample, ok=True)


def activate(root: Path, plan: dict, *, reclaim=False) -> dict:
    """Re-plan locally. The caller may supply runner.plan_capacity as a stale-plan guard."""
    with _authorized(root) as run:
        if reclaim:
            for name in ('swap-plan', 'swap-state', 'swap-active', 'swap-failed', 'swap-preallocation-failed', 'reclaim'):
                if os.path.lexists(root/'audit'/(name+'.json')):
                    raise CapacityEvidenceError('existing activation receipt')
            _measurement(runner.reclaim_extra, root)
        return _activate(root, plan, run)


def _activate(root, plan, run):
    audit = root/'audit'
    diagnostic = {}
    work, other = storage_samples(root, PROC, diagnostic=diagnostic)
    memory = _measurement(runner.memory_sample, PROC, CGROUP)
    current = runner.plan_capacity(work, other, memory)
    placement = current['placement']
    # Count all durable audit records plus a shared private directory and file.
    reserve = {'existing':2, 'separate':3, 'workspace':5}.get(placement, 0)
    if reserve and work['free_inodes'] < 1000000+reserve:
        current.update(placement='blocked', cleanup_required=False)
    status = candidate_status(work, other, current['file_bytes'], diagnostic)
    _write(audit/'swap-plan.json', dict(current, **status, **memory, free_bytes=work.get('free_bytes'),
                                       free_inodes=work.get('free_inodes'), page_bytes=os.sysconf('SC_PAGE_SIZE')))
    if current['placement'] == 'blocked':
        if not _known(work, min_inodes=0):
            raise CapacityEvidenceError('missing workspace measurement')
        raise CapacityBlocked('blocked swap plan')
    if plan and plan != current:
        raise ValueError('changed swap plan')
    before = _measurement(_swaps)
    if sum(size for _, size in before.values()) != memory['swap_bytes']:
        raise ValueError('inconsistent initial swap total')
    state = dict(run=run, placement=placement, file_bytes=current['file_bytes'], phase='planned',
                 work=_location(work), parent=_location(other if placement == 'separate' else work))
    if placement != 'existing':
        _write(audit/'swap-state.json', state)
    try:
        if placement != 'existing':
            _allocate(root, state, before)
        active = _verify(root, state, before)
        _write(audit/'swap-active.json', active)
        return active
    except BaseException:
        if 'directory_inode' in state:
            try:
                _cleanup(root, run, expected=state)
            except (Exception, SystemExit):
                # Leave private recovery evidence for the independent cleanup step.
                pass
        raise


def cleanup(root: Path) -> None:
    """Only disarm the recorded inode. Missing/ambiguous proof never authorizes deletion."""
    with _authorized(root) as run:
        _cleanup(root, run)


def _check_no_setup(root, run):
    audit = root/'audit'
    try:
        plan = _read(audit/'swap-plan.json')
    except FileNotFoundError:
        plan = None
    try:
        active = _read(audit/'swap-active.json')
    except FileNotFoundError:
        active = None
    if plan is not None and plan['placement'] not in ('existing', 'blocked', 'workspace', 'separate'):
        raise ValueError('invalid swap plan')
    if active is not None and (active['placement'] != 'existing' or active['file_bytes'] != 0
                               or plan is None or plan['placement'] != 'existing'):
        raise ValueError('missing swap ownership')
    # A plan can precede setup. Even if it was lost, neither run path may remain.
    swaps = _swaps()
    for placement in ('workspace', 'separate'):
        path = _path(root, dict(run=run, placement=placement))
        if str(path) in swaps:
            raise ValueError('unowned active swap')
        try:
            path.parent.lstat()
        except FileNotFoundError:
            continue
        raise ValueError('unowned swap directory')


def _cleanup(root, run, *, expected=None):
    record = root/'audit/swap-state.json'
    try:
        state = _read(record)
    except FileNotFoundError:
        if expected is not None:
            raise
        _check_no_setup(root, run)
        return
    if expected is not None and state != expected:
        raise ValueError('changed swap ownership')
    if state['run'] != run:
        raise ValueError('changed run')
    phase = state['phase']
    if phase in ('planned', 'cleaned'):
        if 'inode' in state or os.path.lexists(_path(root, state).parent):
            raise ValueError('unresolved swap ownership')
        return
    if phase not in ('root', 'directory', 'file', 'armed'):
        raise ValueError('unknown swap phase')
    if phase == 'armed' and set(state) != {'run', 'placement', 'file_bytes', 'phase', 'work', 'parent',
                                          'directory_inode', 'device', 'inode'}:
        raise ValueError('invalid armed record')
    path = _check_file(root, state, root_owned=phase=='root')
    if phase in ('file', 'armed'):
        entry = _swaps().get(str(path))
        if entry is not None:
            if phase != 'armed' or entry != ('file', state['file_bytes']-os.sysconf('SC_PAGE_SIZE')):
                raise ValueError('unexpected active swap')
            _sudo('/usr/sbin/swapoff', '--', str(path))
        _check_file(root, state)
        if str(path) in _swaps():
            raise ValueError('swap still active')
        path.unlink()
        del state['inode']
        state['phase'] = 'directory'
        _write(record, state, replace=True)
    _check_file(root, state, root_owned=phase=='root')
    if state['placement'] == 'separate':
        _sudo('/usr/bin/rmdir', '--', str(path.parent))
    else:
        path.parent.rmdir()
    _write(record, dict(state, phase='cleaned'), replace=True)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['activate', 'cleanup'])
    parser.add_argument('root', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == 'activate':
            activate(args.root, {})
        else:
            cleanup(args.root)
    except subprocess.CalledProcessError as error:
        return error.returncode if error.returncode > 0 else 128-error.returncode
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, SystemExit):
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
