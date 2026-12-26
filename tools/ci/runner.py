"""Measure the filesystem and effective Linux container limits."""
import json
import os
import argparse
import subprocess
from pathlib import Path


def measure(root):
    fs = os.statvfs(root)
    memory = {s.split(':')[0]:int(s.split()[1])*1024 for s in Path('/proc/meminfo').read_text().splitlines()
              if s.startswith(('MemTotal:', 'SwapTotal:'))}
    ram = memory['MemTotal']
    cpu = len(os.sched_getaffinity(0))
    cpu, ram = effective_limits(Path('/sys/fs/cgroup'),cpu,ram)
    return dict(free_bytes=fs.f_bavail*fs.f_frsize, free_inodes=fs.f_favail, cpu=cpu,
                ram_bytes=ram, swap_bytes=memory['SwapTotal'], image_version=os.getenv('ImageVersion'))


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
    missing = [key for key, value in limits.items() if sample[key] < value]
    return dict(ok=not missing, reason=missing, required_bytes=disk << 30,
                limits=limits, gap={k:limits[k]-sample[k] for k in missing},
                jobs=max(1, min(sample['cpu'], 4, ((sample['ram_bytes'] >> 30)-3)//3)))


UNUSED_TOOLS = tuple(map(Path,('/usr/share/dotnet','/opt/ghc','/usr/local/lib/android/sdk')))
CLEANER_DIRS = tuple(map(Path, ('/usr/local/.ghcup', '/usr/share/swift',
                                '/opt/hostedtoolcache/CodeQL', '/usr/share/miniconda')))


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
    if budget(sample, 'build')['reason'] != ['free_bytes']:
        return ()
    mounts = mount_points()
    return tuple(path for path in CLEANER_DIRS if safe_tree(root, path, mounts))


def reserve_build_space(root):
    validate_runner(root)
    sample = measure(root)
    for path in UNUSED_TOOLS:
        if budget(sample,'build')['reason']!=['free_bytes']:
            break
        release_tool(root,path)
        sample = measure(root)
    return sample


def record(root, phase, name, sample):
    result = budget(sample, phase)
    if name:
        with (root/'audit'/(name+'.json')).open('x') as out:
            json.dump(dict(sample,**result),out)
    if not result['ok'] and name!='after-build':
        raise SystemExit('BLOCKED-CAPACITY')
    print(result['jobs'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('--phase', choices=['source','setup','build','post-sync'], default='source')
    parser.add_argument('--sample', choices=['before-setup','before-sync','after-sync','before-soong','after-build'])
    args = parser.parse_args()
    if args.phase=='build' and args.sample=='before-sync':
        subprocess.run(['bash','tools/ci/run.sh','authorize'],check=True)
        sample = reserve_build_space(args.root)
    else:
        sample = measure(args.root)
    record(args.root,args.phase,args.sample,sample)
