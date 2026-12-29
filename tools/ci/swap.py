"""Read-only Linux storage probes and Stage 2B swap placement."""
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path


G = 1 << 30
TARGET = 12*G
BEFORE_SYNC = 110*G
MNT = Path('/mnt')
SYS_BLOCK = Path('/sys/dev/block')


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
    for line in info.read_text().splitlines():
        left, right = line.split(' - ', 1)
        mid, _, device, root, target, options, *_ = left.split()
        kind, source, super_options = right.split()
        target = Path(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), target))
        mounts.append(_Mount(target, device, root, int(mid), kind, source, options, super_options))
    return mounts


def _mount(path, mounts):
    # The longest covering mount matters, including / itself. A bind of a
    # whole filesystem may have root=/ and no explicit bind option.
    mount = max((m for m in mounts if path.is_relative_to(m.target)), key=lambda m: len(m.target.parts))
    if (mount.root != '/' or mount.kind not in ('ext4', 'xfs') or not mount.source.startswith('/dev/')
            or sum(m.target == mount.target for m in mounts) != 1
            or (mount.target != Path('/') and sum(m.device == mount.device and m.root == '/' for m in mounts) != 1)):
        raise ValueError('unverified mount')
    if path == MNT and mount.target != MNT:
        raise ValueError('not a separate mount')
    for flags in (mount.options, mount.super_options):
        values = set(flags.split(','))
        if 'rw' not in values or values.intersection(('ro', 'bind', 'rbind')):
            raise ValueError('unsupported mount options')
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
        raise ValueError('noncanonical directory')
    st = path.stat()
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError('not a directory')
    if path == MNT:
        # Ubuntu's /mnt can be root:root 0755. Only the later privileged
        # setup may create a private directory there; no test write here.
        if st.st_uid != 0 or st.st_mode & 0o022 or st.st_mode & 0o700 != 0o700:
            raise ValueError('unsafe mount parent')
    elif st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise ValueError('workspace not private')
    mount = _mount(path, mounts)
    major, minor = os.major(st.st_dev), os.minor(st.st_dev)
    if not major or mount.device != f'{major}:{minor}':
        raise ValueError('unverified device')
    return mount, st.st_dev, st.st_ino


def _probe(path, mounts):
    mount, device, inode = _identity(path, mounts)
    fs = os.statvfs(path)
    if (fs.f_flag & os.ST_RDONLY or fs.f_frsize <= 0 or not _count(fs.f_bavail)
            or not _count(fs.f_favail) or not _count(fs.f_bavail*fs.f_frsize)):
        raise ValueError('unavailable filesystem')
    sample = dict(device=device, mount_id=mount.mount_id, inode=inode,
                  free_bytes=fs.f_bavail*fs.f_frsize, free_inodes=fs.f_favail)
    return (mount, device, inode), sample


def storage_samples(work: Path, proc: Path = Path('/proc')) -> tuple[dict, dict | None]:
    """Private snapshots only. An unverified /mnt leaves workspace as the sole option."""
    info = proc/'self/mountinfo'
    if work == MNT:
        return {}, None
    try:
        before = _mounts(info)
        probes = {}
        for path in (work, MNT):
            try:
                probes[path] = _probe(path, before)
            except (OSError, ValueError, RuntimeError):
                continue
        after = _mounts(info)
        samples = {}
        local = set()
        for path, (identity, sample) in probes.items():
            try:
                if _identity(path, after) == identity:
                    samples[path] = sample
                    name = _local_device(identity[0])
                    if name:
                        local.add(name)
            except (OSError, ValueError, RuntimeError):
                continue
        return samples.get(work, {}), samples.get(MNT) if len(local) == 2 else None
    except (OSError, ValueError):
        return {}, None


def _known(sample):
    return (isinstance(sample, dict) and _count(sample.get('free_bytes'))
            and all(_count(sample.get(k)) and sample[k] > 0 for k in ('device', 'mount_id', 'free_inodes')))


def choose_storage(work: dict, candidate: dict | None, file_bytes: int) -> dict:
    """Decide from private storage_samples; expose only the workspace deficit."""
    if not _count(file_bytes):
        raise ValueError('invalid file size')
    placement = 'existing'
    required = BEFORE_SYNC
    valid = _known(work)
    if file_bytes:
        if (valid and _known(candidate) and candidate['device'] != work['device']
                and candidate['mount_id'] != work['mount_id'] and candidate['free_inodes'] >= 2
                and candidate['free_bytes'] >= file_bytes+G):
            placement = 'separate'
        else:
            placement = 'workspace'
            required += file_bytes
    gap = max(0, required-work['free_bytes']) if valid else 0
    return dict(placement='blocked' if gap or not valid else placement,
                file_bytes=file_bytes, required_workspace_bytes=required, gap_bytes=gap)
