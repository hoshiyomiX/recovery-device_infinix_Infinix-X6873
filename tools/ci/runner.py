"""Measure the filesystem and effective Linux container limits."""
import json
import os
import argparse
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
    disk, inodes, ram = {'source':(36,700000,6), 'build':(60,1000000,12),
                         'probe':(60,1000000,12), 'post-sync':(28,300000,12)}[phase]
    limits = dict(free_bytes=disk << 30, free_inodes=inodes, ram_bytes=ram << 30)
    missing = [key for key, value in limits.items() if sample[key] < value]
    return dict(ok=not missing, reason=missing, required_bytes=disk << 30,
                limits=limits, gap={k:limits[k]-sample[k] for k in missing},
                jobs=max(1, min(sample['cpu'], 4, ((sample['ram_bytes'] >> 30)-3)//3)))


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
    parser.add_argument('--phase', choices=['source','build','post-sync'], default='source')
    parser.add_argument('--sample', choices=['before-setup','before-sync','after-sync','before-soong','after-build'])
    args = parser.parse_args()
    record(args.root,args.phase,args.sample,measure(args.root))
