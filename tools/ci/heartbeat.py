"""Emit only allowlisted compile progress and host measurements."""
import json
import os
from pathlib import Path
import re
import sys
import time

if __package__:
    from .report import PHASES
else:
    from report import PHASES


def read(path):
    try:
        return path.read_text(encoding='ascii')
    except (OSError, UnicodeError):
        return ''


def number(text, pattern, convert=int):
    match = re.search(pattern, text, re.MULTILINE)
    return convert(match[1]) if match else None


def soong_sample(out: Path, proc: Path):
    candidate = None
    try:
        for entry in proc.iterdir():
            if not re.fullmatch(r'[1-9][0-9]{0,6}', entry.name):
                continue
            try:
                target = (entry/'exe').readlink()
            except OSError:
                continue
            if target.name != 'soong_build' or '..' in target.parts or out not in target.parents:
                continue
            if candidate is not None:
                return None, None
            candidate = entry, target

        if candidate is None:
            return None, None
        entry, target = candidate
        try:
            cpus = len(os.sched_getaffinity(int(entry.name)))
        except (PermissionError, AttributeError):
            cpus = None
        rss = number(read(entry/'status'), r'^VmRSS:[ \t]+([0-9]{1,20}) kB$')
        # Discard both measurements if the process exited or exec'd mid-sample.
        if (entry/'exe').readlink() == target:
            return cpus, rss * 1024 if rss is not None else None
    except OSError:
        pass
    return None, None


def sample(work: Path, proc: Path) -> dict:
    phase = read(work/'audit/phase').strip()
    memory = read(proc/'meminfo')
    available = number(memory, r'^MemAvailable: +(\d+) kB$')
    total = number(memory, r'^SwapTotal: +([0-9]{1,20}) kB$')
    free = number(memory, r'^SwapFree: +(\d+) kB$')
    cpus, rss = soong_sample(work/'fox_14.1/out', proc)
    try:
        fs = os.statvfs(work)
        disk, inodes = fs.f_bavail * fs.f_frsize, fs.f_favail
    except OSError:
        disk = inodes = None
    return dict(
        phase=phase if phase in PHASES else 'unknown',
        available_bytes=available * 1024 if available is not None else None,
        swap_total_bytes=total * 1024 if total is not None else None,
        soong_cpu_count=cpus, soong_rss_bytes=rss,
        swap_used_bytes=(total-free) * 1024 if None not in (total, free) else None,
        load1=number(read(proc/'loadavg'), r'\A(\d+(?:\.\d+)?)\b(?=\s|$)', float),
        psi_some10=number(read(proc/'pressure/memory'), r'^some avg10=(\d+(?:\.\d+)?)(?=\s|$)', float),
        free_bytes=disk, free_inodes=inodes,
        oom_kill=number(read(proc/'vmstat'), r'^oom_kill (\d+)$'),
    )


def main(work):
    start = deadline = time.monotonic()
    while True:
        elapsed = int(time.monotonic() - start)
        row = sample(work, Path('/proc'))
        print(json.dumps(dict(elapsed_seconds=elapsed, **row), allow_nan=False), flush=True)
        deadline += 30
        time.sleep(max(0, deadline - time.monotonic()))


if __name__ == '__main__':
    main(Path(sys.argv[1]))
