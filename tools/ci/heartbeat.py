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


def sample(work: Path, proc: Path) -> dict:
    phase = read(work/'audit/phase').strip()
    memory = read(proc/'meminfo')
    available = number(memory, r'^MemAvailable: +(\d+) kB$')
    total = number(memory, r'^SwapTotal: +(\d+) kB$')
    free = number(memory, r'^SwapFree: +(\d+) kB$')
    try:
        fs = os.statvfs(work)
        disk, inodes = fs.f_bavail * fs.f_frsize, fs.f_favail
    except OSError:
        disk = inodes = None
    return dict(
        phase=phase if phase in PHASES else 'unknown',
        available_bytes=available * 1024 if available is not None else None,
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
