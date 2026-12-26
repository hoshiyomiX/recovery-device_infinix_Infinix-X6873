"""Measure the filesystem and effective Linux container limits."""
import json
import os
import sys
from pathlib import Path


def measure(root):
    fs = os.statvfs(root)
    memory = {s.split(':')[0]:int(s.split()[1])*1024 for s in Path('/proc/meminfo').read_text().splitlines()
              if s.startswith(('MemTotal:', 'SwapTotal:'))}
    ram = memory['MemTotal']
    cpu = len(os.sched_getaffinity(0))
    cg = Path('/sys/fs/cgroup')
    if (cg/'memory.max').exists():
        limit = (cg/'memory.max').read_text().strip()
        if limit != 'max':
            ram = min(ram, int(limit))
    if (cg/'cpu.max').exists():
        quota, period = (cg/'cpu.max').read_text().split()
        if quota != 'max':
            cpu = min(cpu, max(1, int(quota)//int(period)))
    return dict(free_bytes=fs.f_bavail*fs.f_frsize, free_inodes=fs.f_favail, cpu=cpu,
                ram_bytes=ram, swap_bytes=memory['SwapTotal'], image_version=os.getenv('ImageVersion'))


def budget(sample, phase):
    disk, inodes, ram = {'source':(36,700000,6), 'build':(60,1000000,12),
                         'probe':(60,1000000,12), 'post-sync':(28,300000,12)}[phase]
    limits = dict(free_bytes=disk << 30, free_inodes=inodes, ram_bytes=ram << 30)
    missing = [key for key, value in limits.items() if sample[key] < value]
    return dict(ok=not missing, reason=missing, required_bytes=disk << 30,
                jobs=max(1, min(sample['cpu'], 4, ((sample['ram_bytes'] >> 30)-3)//3)))


if __name__ == '__main__':
    sample = measure(sys.argv[1])
    print(json.dumps(sample))
    if not budget(sample, 'source')['ok']:
        raise SystemExit('BLOCKED-CAPACITY')
