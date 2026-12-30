"""Measure the filesystem and effective Linux container limits."""
import json
import os
import argparse
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

if __package__:
    from . import swap
else:
    import swap


def _cgroup_chain(proc, cgroup):
    lines = (proc/'self/cgroup').read_text().splitlines()
    if not lines or any(not re.fullmatch(r'(?:0::|[1-9][0-9]*:[^:]+:)/.*', line) for line in lines):
        raise ValueError('invalid cgroup membership')
    paths = [line[3:] for line in lines if line.startswith('0::')]
    if not paths:  # No unified hierarchy.
        return []
    relative = Path(paths[0][1:])
    if len(paths) != 1 or relative.is_absolute() or '..' in relative.parts:
        raise ValueError('invalid cgroup path')
    active = cgroup/relative
    if not active.is_dir() or active.resolve() != cgroup.resolve()/relative:
        raise ValueError('missing active cgroup')
    return [active, *(cgroup/parent for parent in relative.parents)]


def _controller(path):
    try:
        value = path.read_text().strip()
    except FileNotFoundError:
        return None
    if path.suffix == '.max' and value == 'max':
        return value
    if not re.fullmatch(r'[0-9]+', value) or int(value) >= 1<<63:
        raise ValueError('invalid cgroup measurement')
    return int(value)


def _capacity(chain, resource, total, free):
    # Ancestor usage includes siblings: subtract current at the same level
    # as each finite max, not the leaf usage from the smallest max.
    limits = []
    current = maximum = None
    headroom = free
    for index, group in enumerate(chain):
        usage = _controller(group/(resource+'.current'))
        limit = _controller(group/(resource+'.max'))
        if index == 0:
            current = usage
        if limit == 'max':
            maximum = 'max'
        elif limit is not None:
            limits.append(limit)
            headroom = (max(0, min(headroom, limit-usage))
                        if usage is not None and headroom is not None else None)
    if limits:
        maximum = min(limits)
        total = min(total, maximum)
    return current, maximum, total, headroom


def memory_sample(proc: Path, cgroup: Path) -> dict:
    """Read host bytes and visible cgroup v2 limits, preserving absent vs max vs zero."""
    fields = ('MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree')
    host = {}
    for line in (proc/'meminfo').read_text().splitlines():
        key, _, value = line.partition(':')
        if key in fields:
            match = re.fullmatch(r'\s*([0-9]+)\s+kB', value)
            if not match or key in host:
                raise ValueError('invalid host memory')
            host[key] = int(match[1])*1024
    if (len(host) != len(fields) or host['MemAvailable'] > host['MemTotal']
            or host['SwapFree'] > host['SwapTotal']):
        raise ValueError('incomplete or inconsistent host memory')
    chain = _cgroup_chain(proc, cgroup)
    ram_used, ram_max, ram, ram_free = _capacity(chain, 'memory', host['MemTotal'], host['MemAvailable'])
    used, limit, effective, free = _capacity(chain, 'memory.swap', host['SwapTotal'], host['SwapFree'])
    return dict(ram_bytes=ram, available_bytes=host['MemAvailable'], memory_current_bytes=ram_used,
                memory_max_bytes=ram_max, ram_headroom_bytes=ram_free, swap_bytes=host['SwapTotal'],
                swap_free_bytes=host['SwapFree'], swap_current_bytes=used, swap_max_bytes=limit,
                effective_swap_bytes=effective, swap_headroom_bytes=free)


def plan_capacity(work: dict, candidate: dict | None, memory: dict, page: int | None = None) -> dict:
    """Pre-allocation only. Re-plan after each eligible workspace cleanup."""
    size = swap.extra_file_bytes(memory['swap_bytes'], os.sysconf('SC_PAGE_SIZE') if page is None else page)
    plan = swap.choose_storage(work, candidate, size)
    limit = memory['swap_max_bytes']
    feasible = (limit in (None, 'max') or (type(limit) is int and limit >= swap.TARGET))
    if (not feasible or memory['ram_bytes'] < 12<<30 or not work
            or type(work.get('free_inodes')) is not int or work['free_inodes'] < 1000000):
        return dict(plan, placement='blocked', cleanup_required=False)
    return dict(plan, cleanup_required=plan['gap_bytes'] > 0)


def measure(root):
    fs = os.statvfs(root)
    memory = memory_sample(swap.PROC, swap.CGROUP)
    cpu = len(os.sched_getaffinity(0))
    for group in _cgroup_chain(swap.PROC, swap.CGROUP):
        cpu, memory['ram_bytes'] = effective_limits(group,cpu,memory['ram_bytes'])
    return dict(memory, free_bytes=fs.f_bavail*fs.f_frsize, free_inodes=fs.f_favail, cpu=cpu,
                image_version=os.getenv('ImageVersion'))


def effective_limits(cg, cpu, ram):
    if (cg/'memory.max').exists():
        limit = (cg/'memory.max').read_text().strip()
        if limit != 'max':
            ram = min(ram, int(limit))
    if (cg/'cpu.max').exists():
        quota, period = (cg/'cpu.max').read_text().split()
        if quota != 'max':
            cpu = min(cpu, max(1, int(quota)//int(period)))
    return cpu, ram


def budget(sample, phase):
    # Run 51940928383 consumed 86,957,400,064 bytes during sync (~81 GiB).
    disk, inodes, ram = {'source':(36,700000,6), 'setup':(60,1000000,12), 'build':(81+28,1000000,12),
                         'probe':(60,1000000,12), 'post-sync':(28,300000,12)}[phase]
    limits = dict(free_bytes=disk << 30, free_inodes=inodes, ram_bytes=ram << 30)
    return _evaluate(sample, limits)


def stage2b_budget(sample, checkpoint):
    """Post-activation checks, including both sync and pre-Soong margins."""
    disk, inodes = {'before-sync':(swap.BEFORE_SYNC,1000000), 'after-sync':(29<<30,300000),
                    'before-soong':(28<<30,300000)}[checkpoint]
    return _evaluate(sample, dict(free_bytes=disk, free_inodes=inodes, ram_bytes=12<<30,
                                  effective_swap_bytes=swap.TARGET))


def verification_gap(sample):
    gap = stage2b_budget(sample,'before-sync')['gap']
    # Verification precedes publication of the active receipt by one inode.
    if sample['free_inodes'] < 1000001:
        gap['free_inodes'] = 1000001-sample['free_inodes']
    if sample['placement']=='separate' and sample['separate_free_bytes'] < swap.G:
        gap['separate_free_bytes'] = swap.G-sample['separate_free_bytes']
    return gap


def _evaluate(sample, limits):
    missing = [key for key, value in limits.items() if sample[key] < value]
    return dict(ok=not missing, reason=missing, required_bytes=limits['free_bytes'],
                limits=limits, gap={k:limits[k]-sample[k] for k in missing},
                jobs=max(1, min(sample['cpu'], 4, ((sample['ram_bytes'] >> 30)-3)//3)))


UNUSED_TOOLS = tuple(map(Path,('/usr/share/dotnet','/opt/ghc','/usr/local/lib/android/sdk')))
CLEANER_DIRS = tuple(map(Path, ('/usr/local/.ghcup', '/usr/share/swift',
                                '/opt/hostedtoolcache/CodeQL', '/usr/share/miniconda')))
EXTRA_TOOLS = {
    'az-modules': Path('/usr/share/az_15.6.1'),
    'julia': Path('/usr/local/julia1.13.4'),
    'azure': Path('/opt/az'),
    'gcloud': Path('/usr/lib/google-cloud-sdk'),
    'aws': Path('/usr/local/aws-cli'),
    'sam': Path('/usr/local/aws-sam-cli'),
    'chromium': Path('/usr/local/share/chromium'),
    'chrome': Path('/opt/google/chrome'),
    'edge': Path('/opt/microsoft/msedge'),
    'firefox': Path('/usr/lib/firefox'),
    'sqlpackage': Path('/usr/local/sqlpackage'),
    'vcpkg': Path('/usr/local/share/vcpkg'),
    'kotlin': Path('/usr/share/kotlinc'),
    'powershell': Path('/opt/microsoft/powershell/7'),
}


def mount_points():
    return [Path(line.split()[4]) for line in Path('/proc/self/mountinfo').read_text().splitlines()]


def safe_tree(root, path, mounts):
    return (path.is_dir() and path.resolve()==path and path.stat().st_dev==root.stat().st_dev
            and not path.is_mount() and not any(m.is_relative_to(path) for m in mounts))


def release_tool(root, path):
    if path not in UNUSED_TOOLS:
        return
    if safe_tree(root,path,mount_points()):
        subprocess.run(['/usr/bin/sudo','-n','/usr/bin/rm','-rf','--one-file-system','--',str(path)],check=True)


def validate_runner(root):
    required = dict(RUNNER_KIND='github-hosted',RUNNER_ARCH='X64',RUNNER_OS='Linux',
                    GITHUB_ACTIONS='true',GITHUB_RUN_ATTEMPT='1')
    run_id = os.getenv('GITHUB_RUN_ID','')
    if (any(os.getenv(k)!=v for k,v in required.items()) or not run_id.isdecimal()
            or root!=Path(os.environ['RUNNER_TEMP'])/f'fox14-{run_id}-1' or root.resolve()!=root
            or root.stat().st_uid!=os.getuid() or root.stat().st_mode & 0o777 != 0o700):
        raise SystemExit('INVALID-RUNNER')


def cleaner_folders(root: Path, sample: dict) -> tuple[Path, ...]:
    validate_runner(root)
    if sample.get('cleanup_required') is not True:
        return ()
    mounts = mount_points()
    return tuple(path for path in CLEANER_DIRS if safe_tree(root, path, mounts))


def preallocation_gap(plan):
    # Account for the lifecycle's durable records and, on shared storage,
    # the directory and file. A disk cleanup cannot fix another failed gate.
    reserve = 2 if not plan['file_bytes'] else (5 if plan['required_workspace_bytes'] > swap.BEFORE_SYNC else 3)
    limits = dict(free_bytes=plan['required_workspace_bytes'], free_inodes=1000000+reserve, ram_bytes=12<<30)
    if type(plan['swap_max_bytes']) is int:
        limits['swap_max_bytes'] = swap.TARGET
    return {k:v-plan[k] for k,v in limits.items() if type(plan[k]) is int and plan[k]<v}


def allocation_limits(placement, size, checkpoint, swap_limit):
    # Plan and state are durable. Still reserve the active receipt on the
    # workspace, and only the objects yet to be created on the chosen volume.
    pending = {'before-directory':2, 'before-file':1}[checkpoint]
    limits = dict(free_bytes=swap.BEFORE_SYNC, free_inodes=1000001, ram_bytes=swap.TARGET)
    if placement=='workspace':
        limits['free_bytes'] += size
        limits['free_inodes'] += pending
    elif placement=='separate':
        limits.update(separate_free_bytes=size+swap.G, separate_free_inodes=pending)
    else:
        raise ValueError('invalid allocation placement')
    if type(swap_limit) is int:
        limits['swap_max_bytes'] = swap.TARGET
    return limits


def allocation_gap(sample, limits):
    return {k:v-sample[k] for k,v in limits.items() if sample[k]<v}


def allocation_sample(root):
    sample = measure(root)
    work, other = swap.storage_samples(root)
    plan = plan_capacity(work,other,sample)
    sample.update(plan,free_bytes=work.get('free_bytes'),free_inodes=work.get('free_inodes'))
    sample['gap'] = preallocation_gap(sample)
    sample['cleanup_required'] = plan['cleanup_required'] and list(sample['gap'])==['free_bytes']
    return sample


def reserve_build_space(root):
    validate_runner(root)
    sample = allocation_sample(root)
    for path in UNUSED_TOOLS:
        if not sample['cleanup_required']:
            break
        release_tool(root,path)
        sample = allocation_sample(root)
    return sample


def _extra_identity(root, path):
    if path not in EXTRA_TOOLS.values():
        return None
    try:
        mounts = [m.target for m in swap._mounts(swap.PROC/'self/mountinfo')]
        # A same-device bind can redirect the tree without changing its inode.
        if any(m != Path('/') and m in path.parents for m in mounts):
            return None
        if not mounts or not safe_tree(root, path, mounts):
            return None
        for entry in (*reversed(path.parents), path):
            st = entry.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
                return None
        return st.st_dev, st.st_ino
    except (OSError, ValueError, RuntimeError):
        return None


def _estimate(path, remaining):
    try:
        result = subprocess.run(['/usr/bin/du', '-sx', '-B1', '--', str(path)],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=min(5, remaining))
    except (OSError, subprocess.SubprocessError):
        return None
    size, _, suffix = result.stdout.partition(b'\t')
    if (result.returncode or result.stderr or suffix != os.fsencode(path)+b'\n'
            or not re.fullmatch(rb'[0-9]{1,19}', size)):
        return None
    value = int(size)
    return value if 0 < value < 1<<63 else None


def _disk_only(sample):
    return sample['cleanup_required'] is True and list(sample['gap']) == ['free_bytes']


def _remove_extra(root, path, identity, deadline, receipt, record):
    item = record['items'][-1]
    item['status'] = 'pending'
    swap._write(receipt, record, replace=True)
    sample = allocation_sample(root)
    item['before_bytes'] = sample['free_bytes']
    if not _disk_only(sample) or _extra_identity(root, path) != identity or time.monotonic() >= deadline:
        item['status'] = 'skipped'
        return sample

    try:
        swap._sudo('/usr/bin/rm', '-rf', '--one-file-system', '--', str(path))
    except (subprocess.CalledProcessError, OSError, ValueError) as error:
        code = error.returncode if isinstance(error, subprocess.CalledProcessError) else 1
        item['status'] = 'failed'
        try:
            item['after_bytes'] = allocation_sample(root)['free_bytes']
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            pass
        record['after_bytes'] = item['after_bytes']
        try:
            swap._write(receipt, record, replace=True)
        finally:
            raise swap.ExtraCleanupError(code, 'rm') from None
    item['status'] = 'removed'
    try:
        sample = allocation_sample(root)
    except (OSError, ValueError, RuntimeError):
        record['after_bytes'] = None
        swap._write(receipt, record, replace=True)
        raise
    item['after_bytes'] = sample['free_bytes']
    return sample


def reclaim_extra(root: Path) -> dict:
    """Under the activation lock, credit only observed workspace free space."""
    deadline = time.monotonic()+90
    receipt = root/'audit/reclaim.json'
    sample = allocation_sample(root)
    record = dict(before_bytes=sample['free_bytes'], after_bytes=sample['free_bytes'], items=[])
    if not _disk_only(sample):
        return record
    swap._write(receipt, record)
    sample = allocation_sample(root)  # The receipt itself consumed an inode.
    for name, path in EXTRA_TOOLS.items():
        if not _disk_only(sample) or time.monotonic() >= deadline:
            break
        item = dict(id=name, status='skipped', estimated_bytes=None, before_bytes=None, after_bytes=None)
        record['items'].append(item)
        identity = _extra_identity(root, path)
        remaining = deadline-time.monotonic()
        if identity is not None and remaining > 0:
            item.update(status='unmeasured', estimated_bytes=_estimate(path, remaining))
        sample = allocation_sample(root)
        if item['estimated_bytes'] is not None:
            item.update(status='skipped', before_bytes=sample['free_bytes'])
            if _disk_only(sample) and time.monotonic() < deadline:
                sample = _remove_extra(root, path, identity, deadline, receipt, record)
        record['after_bytes'] = sample['free_bytes']
        swap._write(receipt, record, replace=True)
    if not record['items']:
        record['after_bytes'] = sample['free_bytes']
        swap._write(receipt, record, replace=True)
    return record


def record(root, phase, name, sample):
    if (phase,name) in (('build','before-sync'),('post-sync','after-sync'),('post-sync','before-soong')):
        result = stage2b_budget(sample,name)
    else:
        result = budget(sample, phase)
    if name:
        with (root/'audit'/(name+'.json')).open('x') as out:
            json.dump(dict(sample,**result),out)
    if not result['ok'] and name!='after-build':
        raise SystemExit('BLOCKED-CAPACITY')
    print(result['jobs'])


def plan_cleaner(root: Path, output: Path) -> None:
    subprocess.run(['bash','tools/ci/run.sh','authorize'],check=True)
    sample = reserve_build_space(root)
    folders = cleaner_folders(root, sample)
    with (root/'audit/before-cleaner.json').open('x') as out:
        json.dump(dict(sample, cleaner_required=bool(folders)), out)
    if folders and (not shutil.which('bc') or not os.getenv('AGENT_TOOLSDIRECTORY')):
        (root/'audit/reason').write_text('MISSING-DEPENDENCY\n')
        raise SystemExit('MISSING-DEPENDENCY')
    with output.open('a') as out:
        print('folders='+' '.join(map(str,folders)), file=out)


def unique_object(pairs):
    data = dict(pairs)
    if len(data)!=len(pairs):
        raise ValueError('duplicate JSON key')
    return data


def cleaner_ok(required: object, outcome: str) -> bool:
    return type(required) is bool and outcome == ('success' if required else 'skipped')


def check_capacity(root: Path, outcome: str) -> None:
    validate_runner(root)
    path = root/'audit/before-cleaner.json'
    try:
        if path.resolve()!=path or not path.is_file() or path.stat().st_size>2**20:
            raise SystemExit('MISSING-EVIDENCE')
        observation = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    except (OSError, ValueError, RecursionError, RuntimeError):
        raise SystemExit('MISSING-EVIDENCE') from None
    if not isinstance(observation,dict) or not cleaner_ok(observation.get('cleaner_required'), outcome):
        raise SystemExit('MISSING-EVIDENCE')
    # The cleaner snapshot is advisory. Activation checks the runner again,
    # re-probes both mounts and journals the final plan even when blocked.
    try:
        swap.activate(root, {}, reclaim=True)
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError, TypeError, RuntimeError, SystemExit) as error:
        code = error.returncode if isinstance(error,subprocess.CalledProcessError) else 1
        try:
            if isinstance(error, swap.ExtraCleanupError):
                reason = 'EXTRA-CLEANUP'
            elif isinstance(error, swap.CapacityBlocked):
                reason = 'BLOCKED-CAPACITY'
            elif isinstance(error, swap.CapacityEvidenceError):
                reason = 'MISSING-EVIDENCE'
            else:
                reason = 'SWAP-SETUP'
            (root/'audit/reason').write_text(reason+'\n')
        finally:
            raise SystemExit(code if code>0 else 128-code) from None
    record(root,'build','before-sync',measure(root))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('--phase', choices=['source','setup','build','post-sync'], default='source')
    parser.add_argument('--sample', choices=['before-setup','before-cleaner','before-sync','after-sync','before-soong','after-build'])
    args = parser.parse_args(argv)
    if args.phase=='build' and args.sample=='before-cleaner':
        plan_cleaner(args.root, Path(os.environ['GITHUB_OUTPUT']))
    elif args.phase=='build' and args.sample=='before-sync':
        check_capacity(args.root, os.getenv('CLEANER',''))
    else:
        record(args.root,args.phase,args.sample,measure(args.root))


if __name__ == '__main__':
    main()
