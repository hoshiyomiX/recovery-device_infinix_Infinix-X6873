"""Check SP02 repack geometry. Candidate production requires verified stock and signing policy."""
import argparse
import struct
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.check_image import PAGE, inspect_footer, review
from tools.stock_image import PINS, digest, require

PLATFORM = 29206137
DTB_PAGES = 98
STOCK_END = 32739328


def image_extent(recovery_size):
    # Header, combined fragments, padded DTB, table and at least one integrity page.
    def padded(n):
        return n + (-n % PAGE)
    extent = 3*PAGE + padded(PLATFORM + recovery_size) + DTB_PAGES*PAGE
    require(recovery_size > 0 and extent <= 64 << 20, 'repack budget')
    return extent


def compare_layout(stock, final, recovery):
    """Compare all regions against a pinned base and exact compressed RECOVERY."""
    require(len(final) == 64 << 20, 'final size')
    end = image_extent(len(recovery))-PAGE
    table = end-PAGE
    dtb = table-DTB_PAGES*PAGE
    original_table = STOCK_END-PAGE
    original_dtb = original_table-DTB_PAGES*PAGE
    header = bytearray(stock[:PAGE])
    struct.pack_into('<I',header,24,PLATFORM+len(recovery))
    require(final[:PAGE] == header, 'header')
    start = PAGE+PLATFORM
    require(memoryview(final)[PAGE:start] == memoryview(stock)[PAGE:start], 'PLATFORM')
    require(memoryview(final)[start:start+len(recovery)] == recovery and
            not any(final[start+len(recovery):dtb]), 'RECOVERY or alignment')
    require(final[dtb:table] == stock[original_dtb:original_table], 'DTB')
    expected = bytearray(stock[original_table:STOCK_END])
    struct.pack_into('<I',expected,108,len(recovery))
    require(final[table:end] == expected, 'table')
    require(inspect_footer(final,end) == inspect_footer(stock,STOCK_END), 'vbmeta policy')


def verify_repack(stock, final, recovery):
    require(digest(stock) == PINS['sha256'], 'stock base')
    require(digest(recovery) != PINS['recovery'], 'unchanged stock recovery')
    compare_layout(stock,final,recovery)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('stock','built','audit','output'):
        parser.add_argument('--'+key,type=Path,required=True)
    args = parser.parse_args()
    try:
        require(not args.output.exists() and not args.output.is_symlink()
                and args.output.parent.resolve() == args.audit.resolve(), 'output')
        seed = review(args.stock,args.built)
        require(not seed['effective_errors'], 'effective root')
        print('minimum extent:',image_extent(seed['recovery_size']))
    except (OSError,ValueError) as error:
        raise SystemExit(str(error))
    raise SystemExit('BLOCKED: stock provenance and external AVB trust unresolved; no candidate written')
