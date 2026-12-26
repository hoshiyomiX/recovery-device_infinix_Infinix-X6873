"""Offline host checks, invoked from the device checkout."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import fox_source


if __name__ == '__main__':
    if sys.argv[1:] != ['host'] or sys.version_info < (3, 11):
        raise SystemExit('usage: python3.11+ -B tools/check_fox.py host')
    fox_source.load_locks(fox_source.LOCKS)
    suite = unittest.defaultTestLoader.discover('tests')
    if not suite.countTestCases():
        raise SystemExit('empty suite')
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)
    print('HOST-SOURCE-ONLY')
