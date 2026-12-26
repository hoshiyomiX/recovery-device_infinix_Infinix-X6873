"""Inspect X6873 images using a private, non-executed ramdisk projection."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import stat
import struct
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.stock_image import ROOT, PINS, cpio_entries, digest, inspect_vendor_boot, legacy_lz4, require
from tools.check_fstab import check_fstabs

CONFIG = ROOT/'config/sp02'
PAGE = 4096


def inspect_footer(data, extent):
    require(len(data) >= extent+320, 'footer extent')
    fields = struct.unpack_from('>4sIIQQQ',data,len(data)-64)
    magic, major, minor, size, start, length = fields
    require((magic,major,minor,size,start) == (b'AVBf',1,0,extent,extent) and
            not any(data[-28:]) and 256 <= length <= len(data)-64-start, 'footer')
    vb = bytes(data[start:start+length])
    require(data.count(b'\0',start+length,len(data)-64) == len(data)-64-start-length, 'footer padding')
    auth, aux = struct.unpack_from('>QQ',vb,12)
    require(vb[:4] == b'AVB0' and 256+auth+aux == length and not (auth%64 or aux%64), 'vbmeta')
    offset, count = struct.unpack_from('>QQ',vb,96)
    require(offset+count <= aux, 'descriptor extent')
    pos = 256+auth+offset
    end = pos+count
    found = None
    while pos < end:
        require(end-pos >= 16, 'descriptor header')
        tag, n = struct.unpack_from('>QQ',vb,pos)
        require(n%8 == 0 and pos+16+n <= end, 'descriptor size')
        if tag == 2:
            require(found is None and n >= 116, 'hash descriptor')
            size, algorithm, names, salts, hashes, flags = struct.unpack_from('>Q32s4I',vb,pos+16)
            require(size == extent and algorithm == b'sha256'.ljust(32,b'\0') and names == 11
                    and hashes == 32 and flags == 0 and 132+names+salts+hashes <= n+16,
                    'hash descriptor fields')
            require(vb[pos+132:pos+143] == b'vendor_boot', 'partition name')
            pos_for_size = pos+16
            found = pos+143+salts
            hashed = hashlib.sha256(vb[pos+143:found])
            hashed.update(memoryview(data)[:extent])
            require(hashed.digest() == vb[found:found+32], 'descriptor digest')
        pos += 16+n
    require(found is not None, 'missing hash descriptor')
    # Normalize only the two fields derived from the replaced ramdisk.
    return vb[:pos_for_size] + vb[pos_for_size+8:found] + vb[found+32:]


def parse_intermediate(data):
    require(PAGE*2 <= len(data) <= 64 << 20, 'intermediate size')
    magic, version, page, _, _, total = struct.unpack_from('<8s5I', data)
    require((magic,version,page) == (b'VNDRBOOT',4,PAGE), 'intermediate header')
    header, dtb, _, size, count, stride, config = struct.unpack_from('<IIQIIII',data,2096)
    require((header,dtb,size,count,stride,config) == (2128,0,216,2,108,0), 'intermediate geometry')
    table = page + total + (-total % page)
    require(table + page <= len(data) and not any(data[page+total:table]) and
            not any(data[header:page]) and not any(data[table+size:table+page]), 'intermediate extent')
    if len(data) != table+page:
        inspect_footer(data,table+page)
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
    return entries, fragment


def inspect_intermediate(data):
    return parse_intermediate(data)[0]


def bound_entries(built, record):
    require(built.name=='vendor_boot.img' and built.resolve()==built.absolute() and built.is_file()
            and built.stat().st_size<=64<<20, 'intermediate path')
    data = built.read_bytes()
    rows, fragment = parse_intermediate(data)
    entries = {r['path']:r for r in rows}
    recovery = entries['system/bin/recovery']
    require(recovery['type']=='file' and recovery['size'] and recovery['mode'] & 0o111, 'recovery executable')
    hashes = dict(intermediate_sha256=digest(data),fragment_sha256=digest(fragment),
                  ramdisk_sha256=digest(legacy_lz4(fragment)),recovery_sha256=recovery['sha256'])
    require(all(record[k]==v for k,v in hashes.items()), 'intermediate digests')
    return entries, hashes


def verify_intermediate(built,record):
    try:
        bound_entries(built,record)
    except (OSError,ValueError,KeyError,struct.error) as error:
        return [str(error)]
    return []


def check_owners(entries,owners,plan):
    require(owners==[{k:v for k,v in item.items() if k!='data'} for item in plan],'owner receipt')
    require({p for p in entries if p.endswith('.ko')}==
            {r['destination'] for r in plan if r['destination'].endswith('.ko')},'module inventory')
    for row in plan:
        entry = entries.get(row['destination'],{})
        require(entry.get('type')=='file' and entry['mode']==stat.S_IFREG|row['mode'] and
                all(entry[k]==row[k] for k in ('uid','gid','sha256')), 'staged file')


def inspect_ci(built,audit):
    from tools.ci import build
    from tools.stage_recovery import indexed_plan
    from tools import fox_source as fox
    top = ROOT.parents[2]
    out = top/build.PRODUCT
    require(built==out/'vendor_boot.img' and audit==top.parent/'audit','CI paths')
    record = json.loads(build.read(audit/'build.json'))
    entries, hashes = bound_entries(built,record)
    sha = fox.git(ROOT,'rev-parse','HEAD').decode().strip()
    require(record['device_commit']==sha and record['status']=='COMPILED-UNREVIEWED' and
            record['device']=='X6873' and record['stock_input']=='index','build identity')
    build.check_source_receipt(audit,sha)
    fox.check_preflight(audit/'source.json',audit/'ci-preflight/source.sha256')
    for key,path in [('source_lock',audit/'source.json'),('series',build.SERIES),('graph',audit/'graph.json'),
                     ('owners',audit/'owners.json'),('recovery',out/'recovery/root/system/bin/recovery')]:
        require(record[key+'_sha256']==digest(build.read(path)),key)
    diffs = fox.load_locks(fox.LOCKS)[2]
    diffs.update(json.loads(build.read(audit/'verified.json')))
    require(record['postimages']==diffs and build.read(audit/'verified.json')==build.read(audit/'postimages.json')
            and record['lunch_sha256']==build.read(audit/'lunch.sha256').decode().split()[0], 'patch or lunch')
    receipt = json.loads(build.read(audit/'owners.json'))
    require(receipt['stock_input']=='index' and all(receipt[k]==record[k]==PINS[k]
            for k in ('platform_index_sha256','install_plan_sha256')),'staging pins')
    check_owners(entries,receipt['owners'],indexed_plan())
    require(not {'lib/modules/modules.load','lib/modules/modules.softdep','first_stage_ramdisk/fstab.mt6897'}
            .intersection(entries),'PLATFORM duplicate')
    for path,rule in json.loads((CONFIG/'shadows.json').read_bytes()).items():
        require(entries[path]['type']=='file' and entries[path]['sha256']==rule['sha256'],'shadow')
    flags = 'system/etc/twrp.flags'
    require(entries[flags]['sha256']==digest(build.read(ROOT/'recovery/root'/flags)), 'flags')
    result = dict(result='PASS-CI-BUILD',device_sha=sha,stock_input='index',effective_image='NOT-RUN',
                  hardware='NOT-RUN',**hashes)
    build.save(audit/'inspection.json',result)
    return result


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


def verify_manifest(manifest, seed):
    require(manifest.get('status') == 'FINAL' and seed.get('entries') and
            all(manifest.get(k) == seed.get(k) for k in ('entries','recovery_changes',
                'stock_sha256','built_sha256','recovery_sha256')),
            'reviewed ramdisk manifest')
    reasons = manifest.get('reasons',{})
    paths = set(seed['entries']) | set(seed['recovery_changes'])
    require(isinstance(reasons,dict) and set(reasons) == paths and
            all(isinstance(r,str) and r.strip() for r in reasons.values()),
            'review reasons')


def stock_dt_entries(dtb):
    # Only the reviewed single-tree SP02 container is covered, not bootloader overlays.
    require(digest(dtb) == PINS['dtb'] and struct.unpack_from('>10I',dtb) ==
            (0xd7b7ab1e,401160,32,32,1,32,2048,0,401096,64) and
            struct.unpack_from('>II',dtb,64) == (0xd00dfeed,401096) and
            b'fstab' not in dtb.lower(), 'unreviewed DTB')
    return []


def effective_errors(merged, layers, platform, dt_entries):
    bodies, decoded = {}, {}
    for raw in layers:
        for entry in cpio_entries(raw,bodies=bodies):
            decoded[entry['path']] = entry
    require(decoded == merged, 'merged archive mismatch')
    require(merged.get('etc',{}).get('target') in ('system/etc','/system/etc'), '/etc alias')
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for name,item in merged.items():
            if item['type'] != 'file':
                continue
            path = root/name
            path.parent.mkdir(parents=True,exist_ok=True)
            with path.open('xb') as output:
                output.write(bodies[name])
            path.chmod(0o700 if item['mode'] & 0o111 else 0o600)
        # Never create arbitrary archive links or restore privileged modes/owners.
        (root/'etc').symlink_to('system/etc')
        errors = check_fstabs(root,platform,dt_entries,merged=True)
        analyze = runpy.run_path(str(ROOT/'tools/validate-init.py'))['analyze_root']
        errors.extend(analyze(root,'mt6897',effective=True)['errors'])
        return [error.replace(str(root),'') for error in errors]


def review(stock, built):
    source = inspect_vendor_boot(stock)
    require(built.is_file() and not built.is_symlink() and built.stat().st_size <= 64 << 20, 'built image')
    data = built.read_bytes()
    entries, recovery = parse_intermediate(data)
    merged = merge_entries(source['entries']['platform'], entries,
                           json.loads((CONFIG/'shadows.json').read_bytes()))
    base = stock.read_bytes()
    require(digest(base) == source['sha256'], 'stock changed')
    platform = {e['path']:e['sha256'] for e in source['entries']['platform'] if e['type']=='file'}
    errors = effective_errors(merged,(legacy_lz4(base[PAGE:PAGE+29206137]),legacy_lz4(recovery)),
                              platform,stock_dt_entries(base[32333824:32734984]))
    original = {e['path']:e for e in source['entries']['recovery']}
    current = {e['path']:e for e in entries}
    changes = {p:{'before':original.get(p),'after':current.get(p)} for p in original.keys() | current.keys()
               if original.get(p) != current.get(p)}
    return dict(status='SEED',effective_errors=errors,stock_sha256=source['sha256'],built_sha256=digest(data),
                recovery_sha256=digest(recovery),recovery_size=len(recovery),entries=merged,recovery_changes=changes)


def verify_image(stock: Path, built: Path, final: Path | None):
    try:
        seed = review(stock,built)
        if seed['effective_errors']:
            return seed['effective_errors']
        require(final and not final.is_symlink() and final.is_file() and final.stat().st_size == 64 << 20
                and not final.samefile(stock) and not final.samefile(built), 'final image')
        from tools.repack_vendor_boot import verify_repack
        data = built.read_bytes()
        require(digest(data) == seed['built_sha256'], 'intermediate changed')
        verify_repack(stock.read_bytes(),final.read_bytes(),parse_intermediate(data)[1])
        verify_manifest(json.loads((CONFIG/'ramdisk.manifest').read_bytes()),seed)
    except (OSError,ValueError,KeyError,struct.error) as error:
        return [str(error)]
    return ['BLOCKED: candidate provenance, external AVB trust and effective runtime review outstanding']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--review',action='store_true')
    mode.add_argument('--strict',action='store_true')
    mode.add_argument('--intermediate',action='store_true')
    for key in ('stock','built','audit','final'):
        parser.add_argument('--'+key,type=Path,required=key in ('built','audit'))
    args = parser.parse_args()
    if args.intermediate:
        if args.stock or args.final:
            parser.error('intermediate inspection does not accept stock or final')
        print(inspect_ci(args.built,args.audit)['result'])
        raise SystemExit(0)
    if not args.stock:
        parser.error('private stock required')
    if args.strict:
        raise SystemExit('\n'.join(verify_image(args.stock,args.built,args.final)))
    try:
        result = review(args.stock,args.built)
        with (args.audit/'ramdisk.seed.json').open('x') as handle:
            json.dump(result,handle,sort_keys=True,indent=2)
        print('SEED: INTERMEDIATE-NOT-FLASHABLE')
    except (OSError,ValueError) as error:
        raise SystemExit(str(error))
