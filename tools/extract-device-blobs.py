#!/usr/bin/env python3
"""Refresh public X6873 firmware assets through su; never read credential stores.

Python 3.11+ and liblz4 are required on the rooted Android source device.
Only sync writes the local tree. inventory reads the device; verify is offline.
"""
import argparse
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET

ROOT = 'recovery/root/'
CORE = {'libc.so', 'libm.so', 'libdl.so', 'ld-android.so', 'libdl_android.so'}
# These belong to the selected recovery source. Do not shadow its platform ABI.
SOURCE_LIBS = CORE | {'libc++.so', 'libbase.so', 'liblog.so', 'libbinder.so',
    'libbinder_ndk.so', 'libcutils.so', 'libutils.so', 'libhidlbase.so',
    'libhidlmemory.so', 'libcrypto.so', 'libssl.so', 'libz.so', 'libselinux.so',
    'libhardware.so', 'libprocessgroup.so', 'libvndksupport.so', 'libunwindstack.so',
    'liblzma.so', 'liblz4.so', 'libdl_android.so'}
FAKE_LEGACY = {'android.hardware.gatekeeper@1.0-impl.trustonic.so',
    'android.hardware.keymaster@4.0-impl.trustonic.so',
    'android.hardware.keymaster@4.1-impl.trustonic.so', 'libkeymaster4.so', 'libkeymaster41.so'}
STOCK_VINTF = ['android.hardware.boot-service.mtk.xml',
    'android.hardware.gatekeeper-service.trustonic.xml',
    'android.hardware.security.keymint-service.trustonic.xml',
    'android.hardware.security.secureclock-service.trustonic.xml',
    'android.hardware.security.sharedsecret-service.trustonic.xml',
    'vendor.transsion.hardware.security.paytrigger@1.0-service.xml']


def relative_path(value):
    p = PurePosixPath(value)
    if p.is_absolute() or '..' in p.parts or not p.parts:
        raise ValueError(f'unsafe export path: {value}')
    return str(p)


def public_elf_path(value):
    value = relative_path(value)
    if not value.startswith(('vendor/bin/', 'vendor/lib64/', 'system/bin/', 'system/lib64/',
                             'system_ext/lib64/', 'odm/bin/', 'odm/lib64/')):
        raise ValueError('not a public ELF source: ' + value)
    return '/' + value


def elf_info(b):
    if len(b) < 64 or b[:7] != b'\x7fELF\x02\x01\x01':
        raise ValueError('not a complete little-endian ELF64')
    if struct.unpack_from('<H', b, 18)[0] != 183:
        raise ValueError('ELF is not AArch64')
    shoff = struct.unpack_from('<Q', b, 40)[0]
    entsz, count, strindex = struct.unpack_from('<HHH', b, 58)
    if not count or entsz != 64 or shoff + count * entsz > len(b) or strindex >= count:
        raise ValueError('truncated or unsupported ELF section table')
    sections = []
    for i in range(count):
        fields = struct.unpack_from('<IIQQQQIIQQ', b, shoff + i * entsz)
        name, typ, _, _, off, size, link, _, _, entry = fields
        if typ != 8 and off + size > len(b):
            raise ValueError('truncated ELF section')
        sections.append((name, typ, off, size, link, entry))

    def string(off, end):
        stop = b.find(b'\0', off, end)
        if off < 0 or stop < 0:
            raise ValueError('unterminated ELF string')
        return b[off:stop].decode('utf-8', errors='strict')

    namebase, namesize = sections[strindex][2:4]
    info = {'needed': [], 'depends': [], 'aliases': [], 'vermagic': '', 'softdep': []}
    for name, typ, off, size, link, entry in sections:
        if name >= namesize and name:
            raise ValueError('invalid ELF section name')
        secname = string(namebase + name, namebase + namesize) if namesize else ''
        if secname == '.modinfo':
            for item in b[off:off + size].split(b'\0'):
                key, _, val = item.partition(b'=')
                val = val.decode(errors='replace')
                if key == b'depends': info['depends'] = [x for x in val.split(',') if x]
                elif key == b'vermagic': info['vermagic'] = val
                elif key == b'alias': info['aliases'].append(val)
                elif key == b'softdep': info['softdep'].append(val)
        if typ == 6:
            if link >= count or size % 16:
                raise ValueError('invalid ELF dynamic table')
            sb, sn = sections[link][2:4]
            for pos in range(off, off + size, 16):
                tag, value = struct.unpack_from('<QQ', b, pos)
                if tag == 1:
                    if value >= sn: raise ValueError('invalid DT_NEEDED string')
                    info['needed'].append(string(sb + value, sb + sn))
    return info


def validate_asset(data, kind):
    if data.lstrip()[:32].lower().startswith((b'<!doctype html', b'<html')):
        raise ValueError('HTML response is not a firmware asset')
    if kind in ('elf', 'module'): elf_info(data)
    if kind == 'vintf':
        try:
            if ET.fromstring(data).tag != 'manifest': raise ValueError('expected VINTF manifest')
        except ET.ParseError as e: raise ValueError('invalid VINTF XML') from e
    if kind == 'dtb':
        if len(data) < 40: raise ValueError('truncated DTB')
        if data[:4] == bytes.fromhex('d7b7ab1e'):
            _, total, header, entry, count, off, _, version = struct.unpack_from('>8I', data)
            if total > len(data) or header != 32 or entry != 32 or version != 0 or off + count * entry > total:
                raise ValueError('invalid Android DT table')
            for i in range(count):
                size, start = struct.unpack_from('>II', data, off + i * entry)
                if start + size > total or size < 40 or data[start:start + 4] != bytes.fromhex('d00dfeed'):
                    raise ValueError('invalid Android DT table entry')
        elif data[:4] != bytes.fromhex('d00dfeed') or struct.unpack_from('>I', data, 4)[0] > len(data):
            raise ValueError('invalid DTB')
    if kind == 'trustlet' and not data: raise ValueError('empty trustlet')


def write_asset(path, data, kind, mode):
    validate_asset(data, kind)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Replace the directory entry; never follow an existing destination symlink.
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def effective_dependencies(mods, loaded):
    """Reconcile stale modinfo labels only with an already loaded consumer.

    The kernel has resolved that consumer's symbols without the named provider.
    Keep this exception explicit; an unloaded module needs separate investigation.
    """
    normalize = lambda n: n.removesuffix('.ko').replace('-', '_')
    available = {normalize(n) for n in mods}
    loaded = {normalize(n) for n in loaded}
    result, notes = {}, []
    for name, info in mods.items():
        deps = []
        for dep in info['depends']:
            if normalize(dep) in available:
                deps.append(dep)
            elif normalize(name) in loaded and normalize(dep) not in loaded:
                notes.append({'module': name, 'dependency': dep,
                              'evidence': 'consumer Live in /proc/modules; provider absent from public set and /proc/modules'})
            else:
                raise ValueError(f'missing dependency {dep} for {name}; no loaded-consumer evidence')
        result[name] = dict(info, depends=deps)
    return result, notes


def module_order(mods, seeds):
    normalize = lambda n: n.removesuffix('.ko').replace('-', '_')
    names = {normalize(n): n for n in mods}
    if len(names) != len(mods): raise ValueError('duplicate kernel module name')
    active, done, result = set(), set(), []

    def visit(name):
        if name in done: return
        if name in active: raise ValueError(f'module dependency cycle: {name}')
        if name not in mods: raise ValueError(f'missing module: {name}')
        active.add(name)
        for dep in mods[name]['depends']:
            provider = names.get(normalize(dep))
            if not provider: raise ValueError(f'missing dependency {dep} for {name}')
            visit(provider)
        active.remove(name)
        done.add(name)
        result.append(name)

    for name in seeds: visit(name)
    return result


def lz4_legacy(data):
    if data[:4] != bytes.fromhex('02214c18'): raise ValueError('expected legacy LZ4 ramdisk')
    lib = Path(sys.executable).resolve().parents[1] / 'lib/liblz4.so'
    lz = ctypes.CDLL(str(lib))
    lz.LZ4_decompress_safe.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    out, pos = [], 4
    while pos < len(data):
        if pos + 4 > len(data): raise ValueError('truncated LZ4 length')
        size = struct.unpack_from('<I', data, pos)[0]
        pos += 4
        if size == 0:
            if pos != len(data): raise ValueError('trailing LZ4 data')
            break
        if size > 9 * 1024 * 1024 or pos + size > len(data): raise ValueError('truncated LZ4 block')
        dest = ctypes.create_string_buffer(8 * 1024 * 1024)
        n = lz.LZ4_decompress_safe(data[pos:pos + size], dest, size, len(dest))
        if n < 0: raise ValueError('invalid LZ4 block')
        out.append(dest.raw[:n])
        pos += size
    return b''.join(out)


def cpio_files(data):
    pos, result = 0, {}
    while pos + 110 <= len(data):
        if data[pos:pos + 6] not in (b'070701', b'070702'): raise ValueError('invalid CPIO header')
        try: fields = [int(data[pos + 6 + j * 8:pos + 14 + j * 8], 16) for j in range(13)]
        except ValueError as e: raise ValueError('invalid CPIO fields') from e
        mode, size, ns = fields[1], fields[6], fields[11]
        if ns < 1 or pos + 110 + ns > len(data): raise ValueError('truncated CPIO name')
        name = data[pos + 110:pos + 110 + ns - 1].decode()
        pos = (pos + 110 + ns + 3) & ~3
        if pos + size > len(data): raise ValueError('truncated CPIO member')
        content = data[pos:pos + size]
        pos = (pos + size + 3) & ~3
        if name == 'TRAILER!!!': return result
        if name in ('.', './'): continue
        name = relative_path(name)
        if name in result: raise ValueError('duplicate CPIO member')
        result[name] = (mode, content)
    raise ValueError('missing CPIO trailer')


def vendor_boot(path):
    with open(path, 'rb') as f:
        h = f.read(4096)
        if h[:8] != b'VNDRBOOT' or struct.unpack_from('<I', h, 8)[0] != 4:
            raise ValueError('expected vendor_boot v4')
        page = struct.unpack_from('<I', h, 12)[0]
        if page != 4096: raise ValueError('unexpected vendor_boot page size')
        size = struct.unpack_from('<I', h, 24)[0]
        hs, ds = struct.unpack_from('<II', h, 2096)
        ts, count, es = struct.unpack_from('<III', h, 2112)
        if not 108 <= es <= 4096 or ts != count * es or size > 128 * 1024 * 1024:
            raise ValueError('invalid vendor_boot table')
        align = lambda n: (n + page - 1) // page * page
        start = align(hs)
        f.seek(start); ramdisk = f.read(size)
        f.seek(start + align(size)); dtb = f.read(ds)
        f.seek(start + align(size) + align(ds)); table = f.read(ts)
        if len(ramdisk) != size or len(dtb) != ds or len(table) != ts:
            raise ValueError('truncated vendor_boot')
    fragments = []
    for i in range(count):
        n, off, typ = struct.unpack_from('<III', table, i * es)
        name = table[i * es + 12:i * es + 44].split(b'\0')[0].decode()
        if off + n > size: raise ValueError('invalid vendor ramdisk extent')
        fragments.append({'name': name, 'type': typ, 'size': n,
                          'files': cpio_files(lz4_legacy(ramdisk[off:off + n]))})
    return dtb, fragments


def enqueue_elf(queue, selected, dest, source, payload, vendor):
    """Select a destination once; never discard a different candidate silently."""
    if dest in selected:
        _, previous, context = selected[dest]
        if previous != payload or context != vendor:
            raise ValueError('conflicting ELF provider: ' + dest)
        return
    selected[dest] = (source, payload, vendor)
    queue.append((dest, source, payload, vendor))


def bind_dependency_sources(links, assets):
    result = []
    for link in links:
        item = dict(link)
        if 'provider' in item:
            provider = assets.get(item['provider'])
            if provider is None:
                raise ValueError('missing selected provider: ' + item['provider'])
            item['source'] = provider['source']
        result.append(item)
    return result


def collect_device(request):
    """Runs as root. Every source is a public firmware path, never caller supplied."""
    prop = lambda key: subprocess.check_output(['/system/bin/getprop', key], text=True).strip()
    if prop('ro.product.device') not in ('Infinix-X6873', 'X6873'):
        raise ValueError('source device is not X6873')
    slot = prop('ro.boot.slot_suffix')
    if slot not in ('_a', '_b'): raise ValueError('invalid active slot')
    image = '/dev/block/by-name/vendor_boot' + slot
    dtb, fragments = vendor_boot(image)
    assets, removed, links, platform = {}, [], [], {}
    meta = {'firmware': prop('ro.build.display.id'), 'security_patch': prop('ro.build.version.security_patch'),
            'vendor_sdk': prop('ro.vendor.build.version.sdk'), 'kernel': os.uname().release,
            'slot': slot, 'image': image, 'fragments': [{k: v for k, v in f.items() if k != 'files'} for f in fragments]}

    def add(dest, source, data, kind, mode=0o644):
        relative_path(dest)
        validate_asset(data, kind)
        if dest in assets and assets[dest][0] != data: raise ValueError('conflicting destination: ' + dest)
        assets[dest] = (data, {'path': dest, 'source': source, 'kind': kind, 'mode': mode,
            'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})

    add('prebuilt/dtb.img', image + ':dtb', dtb, 'dtb')
    modules = {}
    for frag in fragments:
        label = image + ':' + (frag['name'] or 'PLATFORM') + ':'
        for p, (mode, b) in frag['files'].items():
            if p.endswith('.ko'):
                name = PurePosixPath(p).name
                if name in modules and modules[name][1] != b: raise ValueError('conflicting ramdisk module')
                modules[name] = (label + p, b)
            if frag['type'] == 1 and stat.S_ISREG(mode): platform[p] = (label + p, b)
    for directory in ['/vendor_dlkm/lib/modules', '/odm_dlkm/lib/modules', '/system_dlkm/lib/modules']:
        for p in sorted(Path(directory).glob('*.ko')):
            b = p.read_bytes()
            if p.name in modules and modules[p.name][1] != b: raise ValueError('module differs across partitions: ' + p.name)
            modules[p.name] = (str(p), b)
    infos = {n: elf_info(b) for n, (_, b) in modules.items()}
    old_names = request['modules']
    seeds = [n for n in old_names if n in modules]
    seeds += [PurePosixPath(p).name for frag in fragments for p in frag['files'] if p.endswith('.ko')]
    normalized = {n.removesuffix('.ko').replace('-', '_'): n for n in infos}
    reachable, pending = {}, list(seeds)
    while pending:
        name = pending.pop()
        if name in reachable: continue
        reachable[name] = infos[name]
        pending += [normalized[d.replace('-', '_')] for d in infos[name]['depends']
                    if d.replace('-', '_') in normalized]
    loaded = {line.split()[0] for line in Path('/proc/modules').read_text().splitlines() if ' Live ' in line}
    infos, waivers = effective_dependencies(reachable, loaded)
    meta['module_runtime_loaded'] = sorted(loaded)
    meta['module_dependency_waivers'] = waivers
    order = module_order(infos, list(dict.fromkeys(seeds)))
    for n in old_names:
        if n not in modules: removed.append({'path': ROOT + 'lib/modules/' + n, 'reason': 'not present in current public module set'})
    selected = {n: infos[n] for n in order}
    norm = lambda n: n.removesuffix('.ko').replace('-', '_')
    names = {norm(n): n for n in order}
    dep, aliases, soft = [], [], []
    for n in order:
        source, b = modules[n]
        add(ROOT + 'lib/modules/' + n, source, b, 'module')
        dep.append((n + ': ' + ' '.join(names[norm(d)] for d in infos[n]['depends'])).rstrip())
        aliases += ['alias ' + a + ' ' + norm(n) for a in infos[n]['aliases']]
        soft += ['softdep ' + norm(n) + ' ' + s for s in infos[n]['softdep']]
    for name, lines in [('modules.dep', dep), ('modules.alias', aliases), ('modules.softdep', soft),
                        ('modules.load', order), ('modules.load.recovery', order)]:
        b = ('\n'.join(lines) + ('\n' if lines else '')).encode()
        add(ROOT + 'lib/modules/' + name, 'generated:ELF.modinfo dependency closure', b, 'config')
    for name in request['firmware']:
        if '/' in name: raise ValueError('invalid firmware basename')
        src = next((Path(d) / name for d in ['/vendor/firmware', '/odm/firmware'] if (Path(d) / name).is_file()), None)
        if not src: raise ValueError('missing stock firmware: ' + name)
        add(ROOT + 'vendor/firmware/' + name, str(src), src.read_bytes(), 'firmware')
    registry = Path('/vendor/app/mcRegistry')
    public_registry = {p.name for p in registry.iterdir() if p.is_file()}
    for p in sorted(registry.iterdir()):
        if p.is_file(): add(ROOT + 'vendor/app/mcRegistry/' + p.name, str(p), p.read_bytes(), 'trustlet')
    for name in request['trustlets']:
        if name not in public_registry:
            removed.append({'path': ROOT + 'vendor/app/mcRegistry/' + name,
                            'reason': 'absent from current static registry; private provisioning not exported'})
    # Use the providers actually mapped by running vendor services when possible.
    mapped = {}
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit(): continue
        try:
            cmd = (proc / 'cmdline').read_bytes().split(b'\0')[0].decode()
            if cmd not in ['/vendor/bin/mcDriverDaemon', '/vendor/bin/hw/android.hardware.gatekeeper-service.trustonic',
                '/vendor/bin/hw/android.hardware.security.keymint@3.0-service.trustonic', '/vendor/bin/hw/vendor.trustonic.tee@1.1-service']: continue
            for line in (proc / 'maps').read_text().splitlines():
                fields = line.split()
                if len(fields) < 6: continue
                path = fields[-1]
                if path.startswith(('/vendor/', '/apex/', '/system/')) and path.endswith('.so'):
                    mapped[Path(path).name] = Path(path)
        except (OSError, UnicodeError): continue
    vendor_dir = ROOT + 'vendor/lib64/'
    queue, seen, selected_elf = [], set(), {}
    for dest in request['elf']:
        rel = dest.removeprefix(ROOT)
        if not dest.startswith(ROOT) or '..' in PurePosixPath(rel).parts: raise ValueError('invalid blob destination')
        public_elf_path(rel)
        if (rel.startswith('system/lib64/') and Path(rel).name in SOURCE_LIBS) or Path(rel).name in CORE:
            removed.append({'path': dest, 'reason': 'platform ABI/runtime library must be built with the recovery source'})
            links.append({'path': dest, 'needed': Path(rel).name, 'disposition': 'build-source-required'})
            continue
        if Path(rel).name in FAKE_LEGACY:
            removed.append({'path': dest, 'reason': 'HTML placeholder; legacy HAL absent from source firmware'})
            continue
        if Path(rel).name == 'libverbose_abort_shim.so':
            links.append({'path': dest, 'disposition': 'retained-generated', 'reason': 'recovery shim, not a stock blob'})
            continue
        if rel in platform:
            source, b = platform[rel]
            enqueue_elf(queue, selected_elf, dest, source, b, rel.startswith('vendor/'))
            continue
        source = Path(public_elf_path(rel))
        if rel.startswith('vendor/lib64/recovery/'):
            name = Path(rel).name
            source = mapped.get(name) or next((Path(d) / name for d in
                ['/apex/com.android.vndk.v34/lib64', '/system/lib64'] if (Path(d) / name).is_file()), source)
        if not source.is_file() and rel == 'system/lib64/android.hardware.security.keymint-V3-ndk.so':
            source = Path('/vendor/lib64/android.hardware.security.keymint-V3-ndk.so')
        if rel == 'vendor/lib64/libion.so': source = Path('/apex/com.android.vndk.v34/lib64/libion.so')
        if not source.is_file(): raise ValueError('missing live ELF provider: ' + str(source))
        enqueue_elf(queue, selected_elf, dest, str(source), source.read_bytes(), rel.startswith('vendor/'))
    # Stock AIDL boot-control executable exists in the public PLATFORM fragment.
    boot = 'system/bin/hw/android.hardware.boot-service.mtk_recovery'
    if boot not in platform: raise ValueError('missing stock recovery boot HAL')
    source, b = platform[boot]
    enqueue_elf(queue, selected_elf, ROOT + boot, source, b, False)
    enqueue_elf(queue, selected_elf, vendor_dir + 'android.hardware.gatekeeper-V1-ndk.so', '/vendor/lib64/android.hardware.gatekeeper-V1-ndk.so',
                Path('/vendor/lib64/android.hardware.gatekeeper-V1-ndk.so').read_bytes(), True)
    while queue:
        dest, source, b, vendor = queue.pop(0)
        if dest in seen: continue
        seen.add(dest)
        add(dest, source, b, 'elf', 0o755 if '/bin/' in dest else 0o644)
        for needed in elf_info(b)['needed']:
            if needed in CORE:
                links.append({'consumer': dest, 'needed': needed, 'disposition': 'build-source-required'})
                continue
            if not vendor and needed in SOURCE_LIBS:
                links.append({'consumer': dest, 'needed': needed, 'disposition': 'build-source-required'})
                continue
            target = ROOT + 'system/lib64/' + needed
            if not vendor and target in selected_elf:
                origin, _, _ = selected_elf[target]
                links.append({'consumer': dest, 'needed': needed, 'provider': target, 'source': origin})
                continue
            dirs = ['/vendor/lib64', '/vendor/lib64/hw', '/apex/com.android.vndk.v34/lib64', '/system/lib64'] if vendor else ['/system/lib64', '/system_ext/lib64']
            provider = mapped.get(needed) if vendor else None
            if provider is None: provider = next((Path(d) / needed for d in dirs if (Path(d) / needed).is_file()), None)
            if provider is None and not vendor and 'system/lib64/' + needed in platform:
                source, payload = platform['system/lib64/' + needed]
                target = ROOT + 'system/lib64/' + needed
                links.append({'consumer': dest, 'needed': needed, 'provider': target, 'source': source})
                enqueue_elf(queue, selected_elf, target, source, payload, False)
                continue
            if provider is None: raise ValueError(f'no public provider for {needed} needed by {source}')
            if vendor:
                target = vendor_dir + needed if str(provider).startswith('/vendor/') else vendor_dir + 'recovery/' + needed
            else: target = ROOT + 'system/lib64/' + needed
            links.append({'consumer': dest, 'needed': needed, 'provider': target, 'source': str(provider)})
            enqueue_elf(queue, selected_elf, target, str(provider), provider.read_bytes(), vendor)
    references = ['/vendor/etc/fstab.mt6897', '/vendor/etc/ueventd.rc', '/odm/etc/ueventd.rc',
        '/vendor/etc/init/trustonic.rc', '/vendor/etc/init/tee.rc',
        '/vendor/etc/init/android.hardware.gatekeeper-service.trustonic.rc',
        '/vendor/etc/init/android.hardware.security.keymint@3.0-service.trustonic.rc',
        '/vendor/etc/init/vendor.trustonic.tee@1.1-service.rc', '/vendor/etc/init/android.hardware.boot-service.mtk.rc',
        '/system/etc/init/keystore2.rc', '/system/etc/init/vold.rc']
    for path in references:
        p = Path(path)
        if p.is_file(): add('docs/stock/' + path.lstrip('/'), path, p.read_bytes(), 'config')
    for name in STOCK_VINTF:
        path = 'vendor/etc/vintf/manifest/' + name
        payload = Path('/' + path).read_bytes()
        add(ROOT + path, '/' + path, payload, 'vintf')
        add('docs/stock/' + path, '/' + path, payload, 'vintf')
    for p, (source, b) in platform.items():
        if p.endswith('.rc') or p == 'system/etc/ld.config.txt':
            add('docs/stock/vendor_boot/' + p, source, b, 'config')
    meta.update({'assets': [v[1] for _, v in sorted(assets.items())], 'removed': removed,
                 'dependencies': bind_dependency_sources(links, {p: item for p, (_, item) in assets.items()}), 'module_count': len(selected),
                 'module_vermagic': sorted({v['vermagic'] for v in selected.values()})})
    return assets, meta


def worker():
    request = json.load(sys.stdin)
    assets, meta = collect_device(request)
    with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as tar:
        for path, (b, item) in sorted(assets.items()):
            t = tarfile.TarInfo(path); t.size = len(b); t.mode = item['mode']
            tar.addfile(t, io.BytesIO(b))
        b = json.dumps(meta, indent=2, sort_keys=True).encode() + b'\n'
        t = tarfile.TarInfo('BLOB_MANIFEST.json'); t.size = len(b)
        tar.addfile(t, io.BytesIO(b))


def verify(repo):
    meta = json.loads((repo / 'BLOB_MANIFEST.json').read_text())
    failures = []
    for item in meta['assets'] + meta.get('generated_assets', []):
        path = repo / relative_path(item['path'])
        try:
            b = path.read_bytes(); validate_asset(b, item['kind'])
            if len(b) != item['size'] or hashlib.sha256(b).hexdigest() != item['sha256']:
                failures.append(item['path'] + ': hash/size mismatch')
        except (OSError, ValueError) as e: failures.append(item['path'] + ': ' + str(e))
    for item in meta['removed']:
        if (repo / relative_path(item['path'])).exists(): failures.append(item['path'] + ': stale removed asset')
    selected_assets = {item['path']: item for item in meta['assets']}
    for link in meta['dependencies']:
        if 'provider' not in link: continue
        provider = selected_assets.get(link['provider'])
        if provider is None or not (repo / relative_path(link['provider'])).is_file():
            failures.append('missing selected provider: ' + link['provider'])
        elif link.get('source') != provider['source']:
            failures.append('provider source mismatch: ' + link['provider'])
    modules = {p.name: elf_info(p.read_bytes()) for p in (repo / ROOT / 'lib/modules').glob('*.ko')}
    try:
        modules, waivers = effective_dependencies(modules, set(meta.get('module_runtime_loaded', [])))
        waiver_key = lambda item: (item['module'], item['dependency'])
        if sorted(waivers, key=waiver_key) != sorted(meta.get('module_dependency_waivers', []), key=waiver_key):
            raise ValueError('module runtime exceptions differ from manifest')
        order = module_order(modules, list(modules))
        for name in ['modules.load', 'modules.load.recovery']:
            actual = (repo / ROOT / 'lib/modules' / name).read_text().splitlines()
            if len(actual) != len(set(actual)) or set(actual) != set(order): raise ValueError(name + ': invalid module list')
            loaded = set()
            normalized = lambda n: n.removesuffix('.ko').replace('-', '_')
            for n in actual:
                if not {normalized(d) for d in modules[n]['depends']} <= loaded:
                    raise ValueError(name + ': dependency loaded too late for ' + n)
                loaded.add(normalized(n))
    except ValueError as e: failures.append(str(e))
    print(json.dumps({'firmware': meta['firmware'], 'assets': len(meta['assets']),
                      'modules': len(modules), 'failures': failures}, indent=2))
    return not failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['inventory', 'sync', 'verify', '_worker'])
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if args.action == '_worker': worker(); return
    repo = args.repo.resolve()
    if args.action == 'verify': sys.exit(0 if verify(repo) else 1)
    overlay = repo / ROOT
    request = {'elf': sorted(str(p.relative_to(repo)) for p in overlay.rglob('*') if p.is_file() and (p.suffix == '.so' or '/bin/' in str(p.relative_to(overlay)))),
               'modules': sorted(p.name for p in (overlay / 'lib/modules').glob('*.ko')),
               'firmware': sorted(p.name for p in (overlay / 'vendor/firmware').iterdir() if p.is_file()),
               'trustlets': sorted(p.name for p in (overlay / 'vendor/app/mcRegistry').iterdir() if p.is_file())}
    command = shlex.join([sys.executable, str(Path(__file__).resolve()), '_worker'])
    with tempfile.TemporaryFile() as export:
        result = subprocess.run(['su', '-c', command], input=json.dumps(request).encode(), stdout=export)
        if result.returncode: raise SystemExit('device inventory failed; no assets replaced')
        export.seek(0)
        with tarfile.open(fileobj=export) as tar:
            meta = json.load(tar.extractfile('BLOB_MANIFEST.json'))
            previous_path = repo / 'BLOB_MANIFEST.json'
            previous = json.loads(previous_path.read_text()) if previous_path.exists() else {}
            shim = ROOT + 'vendor/lib64/libverbose_abort_shim.so'
            if (repo / shim).is_file():
                payload = (repo / shim).read_bytes()
                validate_asset(payload, 'elf')
                meta['generated_assets'] = [{'path': shim, 'source': 'retained recovery shim; source provenance unresolved',
                    'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest(), 'kind': 'elf'}]
            expected = {a['path']: a for a in meta['assets']}
            active = {relative_path(a['path']) for a in meta['assets'] + meta.get('generated_assets', [])}
            current_removed = {relative_path(a['path']): a for a in meta['removed']}
            if active & current_removed.keys():
                raise ValueError('asset/removal overlap: ' + ', '.join(sorted(active & current_removed.keys())))
            # A public asset may return in a later firmware. Retire its historical
            # tombstone before any writes; current contradictory exports are errors.
            removed = {relative_path(a['path']): a for a in previous.get('removed', [])
                       if relative_path(a['path']) not in active}
            removed.update(current_removed)
            meta['removed'] = sorted(removed.values(), key=lambda a: a['path'])
            members = {relative_path(m.name): m for m in tar if m.isfile()}
            if set(members) != set(expected) | {'BLOB_MANIFEST.json'}: raise ValueError('unexpected export members')
            # Validate the entire inventory before touching the workspace.
            for path, item in expected.items():
                b = tar.extractfile(members[path]).read()
                validate_asset(b, item['kind'])
                if hashlib.sha256(b).hexdigest() != item['sha256']: raise ValueError('export hash mismatch')
            if args.action == 'inventory':
                print(json.dumps({k: v for k, v in meta.items() if k not in ('assets', 'dependencies')}, indent=2))
                print('public assets:', len(expected)); return
            for path, item in expected.items():
                b = tar.extractfile(members[path]).read()
                destination = repo / path
                unchanged = destination.is_file() and destination.read_bytes() == b
                item['disposition'] = 'unchanged' if unchanged else 'copied'
                write_asset(destination, b, item['kind'], item['mode'])
            for item in meta['removed']:
                path = repo / relative_path(item['path'])
                if path.exists(): path.unlink()
            write_asset(repo / 'BLOB_MANIFEST.json', (json.dumps(meta, indent=2, sort_keys=True) + '\n').encode(), 'config', 0o644)
    if not verify(repo): raise SystemExit(1)


if __name__ == '__main__': main()
