"""Check SP02 repack geometry. Candidate production requires verified stock and signing policy."""
import argparse
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.check_image import PAGE, review
from tools.stock_image import require


def image_extent(recovery_size):
    # Header, combined fragments, padded DTB, table and at least one integrity page.
    def padded(n):
        return n + (-n % PAGE)
    extent = 3*PAGE + padded(29206137 + recovery_size) + padded(401160)
    require(recovery_size > 0 and extent <= 64 << 20, 'repack budget')
    return extent


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('stock','built','audit','output'):
        parser.add_argument('--'+key,type=Path,required=True)
    args = parser.parse_args()
    try:
        require(not args.output.exists() and not args.output.is_symlink()
                and args.output.parent.resolve() == args.audit.resolve(), 'output')
        review(args.stock,args.built)
    except (OSError,ValueError) as error:
        raise SystemExit(str(error))
    raise SystemExit('BLOCKED: stock provenance and external AVB trust unresolved; no candidate written')
