"""Inspect X6873 intermediate bytes without materializing Android paths on the host."""
import argparse
import json
from pathlib import Path
import stat
import struct
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.stock_image import ROOT, cpio_entries, digest, inspect_vendor_boot, legacy_lz4, require

CONFIG = ROOT/'config/sp02'
PAGE = 4096


def inspect_intermediate(data):
    require(PAGE*2 <= len(data) <= 64 << 20, 'intermediate size')
    magic, version, page, _, _, total = struct.unpack_from('<8s5I', data)
    require((magic,version,page) == (b'VNDRBOOT',4,PAGE), 'intermediate header')
    header, dtb, _, size, count, stride, config = struct.unpack_from('<IIQIIII',data,2096)
    require((header,dtb,size,count,stride,config) == (2128,0,216,2,108,0), 'intermediate geometry')
    table = page + total + (-total % page)
    require(table + page <= len(data) and not any(data[page+total:table]), 'intermediate extent')
    pos = 0
    for index,name in enumerate((b'',b'recovery')):
        length, offset, kind, label, board = struct.unpack_from('<III32s64s',data,table+index*stride)
        require(offset == pos and offset+length <= total and kind == index+1 and
                label == name.ljust(32,b'\0') and board == bytes(64), 'fragment table')
        pos += length
        fragment = data[page+offset:page+pos]
        raw = legacy_lz4(fragment) if fragment else b''
        if not index:
            require(not raw or not cpio_entries(raw), 'nonempty PLATFORM')
        else:
            entries = cpio_entries(raw)
            require(entries and pos == total, 'RECOVERY')
    return entries


def merge_entries(platform, recovery, ledger):
    merged, used = {}, set()
    for layer in (platform,recovery):
        seen = set()
        for item in layer:
            name = item['path']
            require(not any(p in ('','.','..') for p in name.split('/')) and '\0' not in name
                    and name not in seen and not name.startswith(('payload/','staging/')), 'path '+name)
            seen.add(name)
            kind = item['type']
            require(stat.S_IFMT(item['mode']) == {'dir':stat.S_IFDIR,'file':stat.S_IFREG,
                    'symlink':stat.S_IFLNK}.get(kind,-1), 'mode '+name)
            if kind == 'symlink':
                target = item['target']
                require(target and '\0' not in target and '..' not in target.split('/')
                        and digest(target.encode()) == item['sha256'], 'link '+name)
            if name in merged:
                old = merged[name]
                if kind == 'dir' and old == item:
                    continue
                rule = ledger.get(name,{})
                require(kind == old['type'] == 'file' and rule.get('reason') and
                        rule.get('previous') == old['sha256'] and rule.get('sha256') == item['sha256'] and
                        all(item[k] == old[k] for k in ('mode','uid','gid')), 'shadow '+name)
                used.add(name)
            merged[name] = item
    require(used == set(ledger), 'unused shadows: '+str(sorted(set(ledger)-used)))
    for name in merged:
        for parent in Path(name).parents:
            require(merged.get(str(parent),{}).get('type','dir') == 'dir', 'parent '+name)
    return merged


def verify_manifest(manifest, merged):
    require(manifest.get('status') == 'FINAL' and merged and manifest.get('entries') == merged,
            'reviewed ramdisk manifest')
    reasons = manifest.get('reasons',{})
    require(set(reasons) == set(merged) and all(isinstance(r,str) and r.strip() for r in reasons.values()),
            'review reasons')


def review(stock, built):
    source = inspect_vendor_boot(stock)
    require(built.is_file() and not built.is_symlink() and built.stat().st_size <= 64 << 20, 'built image')
    data = built.read_bytes()
    entries = inspect_intermediate(data)
    merged = merge_entries(source['entries']['platform'], entries,
                           json.loads((CONFIG/'shadows.json').read_bytes()))
    original = {e['path']:e for e in source['entries']['recovery']}
    current = {e['path']:e for e in entries}
    changes = {p:{'before':original.get(p),'after':current.get(p)} for p in original.keys() | current.keys()
               if original.get(p) != current.get(p)}
    return dict(status='SEED',stock_sha256=source['sha256'],built_sha256=digest(data),
                entries=merged,recovery_changes=changes)


def verify_image(stock: Path, built: Path, final: Path | None):
    try:
        seed = review(stock,built)
        verify_manifest(json.loads((CONFIG/'ramdisk.manifest').read_bytes()),seed['entries'])
        require(final and not final.is_symlink() and final.is_file() and final.stat().st_size == 64 << 20
                and not final.samefile(stock) and not final.samefile(built), 'final image')
    except (OSError,ValueError,KeyError,struct.error) as error:
        return [str(error)]
    return ['BLOCKED: candidate provenance, external AVB trust and effective runtime review outstanding']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--review',action='store_true')
    mode.add_argument('--strict',action='store_true')
    for key in ('stock','built','audit','final'):
        parser.add_argument('--'+key,type=Path,required=key!='final')
    args = parser.parse_args()
    if args.strict:
        raise SystemExit('\n'.join(verify_image(args.stock,args.built,args.final)))
    try:
        result = review(args.stock,args.built)
        with (args.audit/'ramdisk.seed.json').open('x') as handle:
            json.dump(result,handle,sort_keys=True,indent=2)
        print('SEED: INTERMEDIATE-NOT-FLASHABLE')
    except (OSError,ValueError) as error:
        raise SystemExit(str(error))
