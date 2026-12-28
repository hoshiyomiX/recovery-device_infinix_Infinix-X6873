"""Limit only the initial CI Soong invocation and its descendants."""
import os
import sys


SOONG = 'build/soong/soong_ui.bash'


def select_cpus(allowed: set[int], jobs: int) -> tuple[int, ...]:
    if not allowed or not 1 <= jobs <= 4:
        raise ValueError
    return tuple(sorted(allowed)[:min(2, jobs)])


def main(argv):
    try:
        jobs, ci, audit = argv
        if ci != 'X6873_CI=1' or not audit.startswith('X6873_AUDIT='):
            raise ValueError
        selected = select_cpus(os.sched_getaffinity(0), int(jobs))
        os.sched_setaffinity(0, selected)
        if os.sched_getaffinity(0) != set(selected):
            raise ValueError
    except (OSError, ValueError, AttributeError):
        print('error: soong-affinity-setup', file=sys.stderr)
        return 125

    os.execv(SOONG, [SOONG, '--make-mode', f'-j{len(selected)}', 'nothing', ci, audit])


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
