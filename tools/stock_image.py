"""Read-only inspection of the pinned SP02 candidate. Never extract CPIO paths."""
import argparse
from collections import Counter
import ctypes
import ctypes.util
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct

if __package__:
    from . import payload
else:
    import payload


ROOT = Path(__file__).resolve().parents[1]
PINS = json.loads((ROOT/'config/sp02/stock.json').read_bytes())


def require(ok, field):
    if not ok:
        raise ValueError('invalid ' + field)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def legacy_lz4(data):
    require(data[:4] == bytes.fromhex('02214c18'), 'legacy LZ4 magic')
    library = ctypes.util.find_library('lz4')
    require(library, 'liblz4 availability')
    decode = ctypes.CDLL(library).LZ4_decompress_safe
    decode.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    decode.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(8 << 20)
    output = bytearray()
    pos = 4
    while pos < len(data):
        require(pos+4 <= len(data), 'block length')
        size, = struct.unpack_from('<I', data, pos)
        pos += 4
        if not size and pos == len(data):
            break
        require(0 < size <= 9 << 20 and pos+size <= len(data), 'block extent')
        count = decode(data[pos:pos+size], buf, size, len(buf))
        require(count > 0 and len(output)+count <= 256 << 20, 'decompressed size')
        output.extend(buf[:count])
        pos += size
    return bytes(output)


def cpio_entries(data):
    entries, seen = [], {}
    pos = 0
    while pos+110 <= len(data):
        header = data[pos:pos+110]
        require(re.fullmatch(rb'070701[0-9a-fA-F]{104}', header), 'newc header')
        fields = [int(header[i:i+8], 16) for i in range(6, 110, 8)]
        mode, uid, gid, links = fields[1:5]
        size, length = fields[6], fields[11]
        pos += 110
        require(1 < length <= 4096 and pos+length <= len(data), 'name length')
        name = data[pos:pos+length]
        require(name[-1] == 0 and b'\0' not in name[:-1], 'name terminator')
        name = name[:-1].decode()
        pos = (pos+length+3) & ~3
        body = data[pos:pos+size]
        pos = (pos+size+3) & ~3
        require(pos <= len(data), 'entry extent')
        if name == 'TRAILER!!!':
            require(not size and not any(data[pos:]), 'trailer')
            for item in entries:
                for parent in Path(item['path']).parents:
                    require(seen.get(str(parent), 'dir') == 'dir', 'non-directory parent')
            return entries
        require(not any(p in ('', '.', '..') for p in name.split('/')), 'entry path')
        require(name not in seen and len(seen) < 65536, 'entry count or duplicate')
        kind = {stat.S_IFREG:'file', stat.S_IFDIR:'dir', stat.S_IFLNK:'symlink'}.get(stat.S_IFMT(mode))
        require(kind and (kind != 'dir' or not size) and (kind != 'file' or links == 1), 'entry type')
        seen[name] = kind
        entry = dict(path=name, type=kind, mode=mode, uid=uid, gid=gid, size=size, sha256=digest(body))
        if kind == 'symlink':
            # Absolute links belong to the Android root, never the host.
            target = body.decode()
            require(target and '\0' not in target and '..' not in target.split('/'), 'link target')
            entry['target'] = target
        entries.append(entry)
    raise ValueError('missing newc trailer')


def inspect_avb(data):
    magic, major, minor, size, start, length = struct.unpack_from('>4sIIQQQ', data, len(data)-64)
    require((magic, major, minor, size, start, length) == (b'AVBf', 1, 0, 32739328, 32739328, 640), 'footer')
    vb = data[start:start+length]
    require(vb[:4] == b'AVB0' and struct.unpack_from('>QQI', vb, 12) == (0, 384, 0), 'vbmeta')
    require(struct.unpack_from('>QQ', vb, 96) == (0, 352), 'descriptors')
    desc = vb[256:464]
    require(struct.unpack_from('>QQQ32s4I', desc) ==
            (2, 192, size, b'sha256'.ljust(32,b'\0'), 11, 32, 32, 0), 'hash descriptor')
    require(desc[132:143] == b'vendor_boot', 'partition')
    hashed = hashlib.sha256(desc[143:175])
    hashed.update(memoryview(data)[:size])
    require(hashed.digest() == desc[175:207], 'descriptor digest')
    require(struct.unpack_from('>4Q', vb, 464) == (0, 128, 41, 66) and
            vb[496:605] == b'com.android.build.vendor_boot.fingerprint\0'+PINS['fingerprint'].encode()+b'\0',
            'fingerprint')
    return dict(algorithm=0, image_size=size, digest=hashed.hexdigest(), fingerprint=PINS['fingerprint'])


def inspect_vendor_boot(path: Path) -> dict:
    require(not path.is_symlink() and path.is_file() and path.stat().st_size == 64 << 20, 'image size')
    data = path.read_bytes()
    magic, version, page, kernel, ramdisk, total = struct.unpack_from('<8s5I', data)
    require((magic, version, page, kernel, ramdisk, total) ==
            (b'VNDRBOOT', 4, 4096, 0x40000000, 0x66f00000, 32327185), 'vendor header')
    require(struct.unpack_from('<IIQIIII', data, 2096) ==
            (2128, 401160, 0x47c80000, 216, 2, 108, 0), 'table geometry')
    def align(n):
        return (n+page-1)//page*page
    dtb = page+align(total)
    table = dtb+align(401160)
    require(table+page == 32739328 and digest(data[dtb:dtb+401160]) == PINS['dtb'], 'DTB')
    fragments = []
    offset = 0
    for index, (key, name, length) in enumerate([('platform', '', 29206137), ('recovery', 'recovery', 3121048)]):
        fields = struct.unpack_from('<III32s64s', data, table+index*108)
        require(fields == (length, offset, index+1, name.encode().ljust(32,b'\0'), bytes(64)), 'fragment table')
        require(digest(data[page+offset:page+offset+length]) == PINS[key], key)
        fragments.append(dict(type=index+1, name=name, size=length, offset=offset, sha256=PINS[key]))
        offset += length
    avb = inspect_avb(data)
    sha = digest(data)
    require(sha == PINS['sha256'] and PINS['provenance'] == 'candidate', 'stock pin')
    entries = {}
    for key, fragment in zip(('platform','recovery'), fragments):
        start = page+fragment['offset']
        entries[key] = cpio_entries(legacy_lz4(data[start:start+fragment['size']]))
    return dict(header=dict(version=version, page_size=page, ramdisk_size=total), fragments=fragments,
                dtb=PINS['dtb'], bootconfig=0, avb=avb, entries=entries, sha256=sha, provenance='candidate')


def compare_platform(stock: dict, assets: dict) -> dict:
    files = {x['path']:x['sha256'] for x in stock['entries']['platform'] if x['type']=='file'}
    matches = 0
    for asset in assets.values():
        if ':PLATFORM:' in asset['source']:
            name = asset['source'].split(':PLATFORM:')[1]
            require(files.get(name) == asset['sha256'], name)
            matches += 1
    mods = {p:h for p,h in files.items() if p.endswith('.ko')}
    donor = {p.removeprefix('recovery/root/'):x['sha256'] for p,x in assets.items() if x['kind']=='module'}
    require(mods.items() <= donor.items(), 'module subset')
    require(matches == 195 and len(mods) == 244 and len(donor) == 297, 'inventory')
    require(stock['dtb'] == assets['prebuilt/dtb.img']['sha256'], 'donor DTB')
    return dict(platform_matches=matches, dtb_match=True, stock_modules=len(mods), extra_modules=len(donor)-len(mods))


def validate_ledger(ledger, assets, stock=None):
    """T4 records existing owners only. New installs require T5 provider review."""
    donor = json.loads(payload.DONOR.read_bytes())
    extras = {x['path']:x for x in donor['overlay_extras']}
    require(set(ledger) == {'assets','overlay_extras','base_only'}, 'ledger sections')
    require(digest(json.dumps(ledger['base_only'], sort_keys=True).encode()) ==
            'b63b7da62b494d60640f421794b62f502839b03dcf9eb11cb9b96ed7939d5e41', 'base-only inventory')
    platform = {} if stock is None else {x['path']:x['sha256'] for x in stock['entries']['platform']
                                         if x['type']=='file'}
    counts = Counter()
    destinations = set()
    for section, inventory in [('assets', assets), ('overlay_extras', extras)]:
        rows = ledger[section]
        require(len(rows) == len(inventory) and {r['path'] for r in rows} == set(inventory), section)
        for record in rows:
            path = record['path']
            sha = inventory[path]['sha256']
            action = record['disposition']
            require(record['source_sha256'] == sha and record['reason'].strip() and
                    record['consumers'] == [], 'provenance: '+path)
            dest = record['destination']
            if section == 'overlay_extras':
                require(action == extras[path]['disposition'], path)
            elif not path.startswith('recovery/root/'):
                require(action == 'reference', path)
            else:
                require(action in ('platform','quarantine'), path)
                if stock is not None:
                    match = platform.get(path.removeprefix('recovery/root/')) == sha
                    require((action == 'platform') == match, 'platform owner: '+path)
            if action == 'platform':
                require(record['owner'] == 'stock:PLATFORM' and path == 'recovery/root/'+str(dest)
                        and dest not in destinations, 'destination: '+path)
                destinations.add(dest)
            else:
                require(dest is None and record['owner'] is None, 'inactive owner: '+path)
            counts[action] += 1
    counts['quarantine'] += len(ledger['base_only'])
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stock', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    root = ROOT/'payload/sp02'
    errors = payload.verify_archive(root)
    if errors:
        raise SystemExit('\n'.join(errors))
    stock = inspect_vendor_boot(args.stock)
    assets = payload.load_assets(root)
    stock['comparison'] = compare_platform(stock, assets)
    stock['ownership'] = validate_ledger(json.loads((ROOT/'config/sp02/install.json').read_bytes()), assets, stock)
    os.umask(0o077)
    with args.report.open('x') as report:
        json.dump(stock, report, indent=2)
    print(json.dumps(dict(provenance=stock['provenance'], **stock['comparison'])))


if __name__ == '__main__':
    main()
