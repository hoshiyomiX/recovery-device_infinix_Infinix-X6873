"""Offline SP02 module-to-module evidence, not a kernel ABI or staging approval."""
from collections import Counter, defaultdict
import hashlib
import json
import struct

from .payload import load_assets
from .stock_image import ROOT, require, validate_ledger


def cstring(data, offset):
    return data[offset:data.index(b'\0', offset)].decode()


def module(data):
    # Only pinned little-endian AArch64 ET_REL files, with CONFIG_MODVERSIONS.
    require(data[:6] == b'\x7fELF\x02\x01' and struct.unpack_from('<HH', data, 16) == (1, 183), 'module ABI')
    start, = struct.unpack_from('<Q', data, 40)
    stride, count, strings = struct.unpack_from('<HHH', data, 58)
    require(stride == 64 and start+count*stride <= len(data), 'section table')
    headers = [struct.unpack_from('<IIQQQQIIQQ', data, start+i*stride) for i in range(count)]

    def section(i):
        offset, size = headers[i][4:6]
        require(offset+size <= len(data), 'section bounds')
        return data[offset:offset+size]

    names = section(strings)
    labels = [cstring(names, h[0]) for h in headers]
    info = dict(pair.split('=', 1) for pair in section(labels.index('.modinfo')).decode().split('\0') if '=' in pair)
    versions = {cstring(name, 0):crc for crc, name in struct.iter_unpack('<Q56s', section(labels.index('__versions')))}
    table = labels.index('.symtab')
    symbols = section(headers[table][6])
    exports, imports, crcs = set(), {}, {}
    for pos, flags, _, index, offset, _ in struct.iter_unpack('<IBBHQQ', section(table)):
        if not pos:
            continue
        name = cstring(symbols, pos)
        if not index and flags >> 4 in (1, 2):
            imports[name] = 'weak' if flags >> 4 == 2 else 'strong'
        elif name.startswith('__crc_') and labels[index].startswith('__kcrctab'):
            crcs[name[6:]], = struct.unpack_from('<I', section(index), offset)
        elif name.startswith('__ksymtab_') and labels[index].startswith('__ksymtab'):
            exports.add(name[10:])
    return info, versions, imports, {sym:crcs[sym] for sym in exports}


def check_edge(symbol, expected, provider, exports):
    require(expected is not None and exports == [(provider, expected)], 'provider or CRC: '+symbol)


def archive_edges(modules, providers, selected):
    versions_seen, vermagic = {}, Counter()
    dependencies = defaultdict(set)
    matched = {}
    for consumer, (info, versions, imports) in modules.items():
        vermagic[info['vermagic']] += 1
        require('module_layout' in versions, 'module_layout '+consumer)
        for symbol, crc in versions.items():
            require(versions_seen.setdefault(symbol, crc) == crc, 'inconsistent CRC '+symbol)
        for symbol in imports:
            if not providers.get(symbol):
                continue  # Kernel and external imports need independent evidence.
            provider = providers[symbol][0][0]
            check_edge(symbol, versions.get(symbol), provider, providers[symbol])
            require(consumer not in selected or provider in selected,
                    'quarantine dependency '+consumer+' -> '+provider)
            dependencies[consumer].add(provider)
            matched[consumer, symbol] = provider
    return matched, dependencies, dict(archive_edges=len(matched), vermagic=dict(vermagic),
                                       versioned_symbols=len(versions_seen))


def audit():
    root = ROOT/'payload/sp02'
    assets = load_assets(root)
    ledger = json.loads((ROOT/'config/sp02/install.json').read_bytes())
    validate_ledger(ledger, assets)
    evidence = json.loads((ROOT/'config/sp02/module-evidence.json').read_bytes())
    modules, providers = {}, defaultdict(list)
    selected = set()
    platform = 0
    for row in ledger['assets']:
        path = row['path']
        if assets[path]['kind'] != 'module':
            continue
        data = (root/path).read_bytes()
        require(hashlib.sha256(data).hexdigest() == row['source_sha256'], path)
        info, versions, imports, exports = module(data)
        name = info['name']
        require(name not in modules, 'duplicate '+name)
        modules[name] = info, versions, imports
        if row['disposition'] in ('platform','install'):
            selected.add(name)
        platform += row['disposition'] == 'platform'
        for symbol, crc in exports.items():
            providers[symbol].append((name, crc))
    require(platform == 244 and len(modules) == 297, 'module counts')
    gaps = {(name, dep) for name, (info, _, _) in modules.items()
            for dep in info.get('depends', '').split(',') if dep and dep.replace('-', '_') not in modules}
    edges = evidence['observations']
    require(len(edges) == 6 and gaps == {(e['consumer'], e['declared']) for e in edges}, 'observed gaps')
    missing, weak, external_consumers = set(), [], set()
    external_crc = {}
    matches, dependencies, summary = archive_edges(modules, providers, selected)
    for edge in edges:
        consumer, provider = edge['consumer'], edge['provider']
        _, versions, imports = modules[consumer]
        require(edge['symbols'], 'empty observation')
        for symbol in edge['symbols']:
            if provider is None:
                require(imports.get(symbol) == 'weak' and not providers[symbol], 'weak import: '+symbol)
                weak.append(symbol)
            elif provider not in modules:
                require(consumer not in selected, 'external provider for '+consumer)
                external_consumers.add(consumer)
                require(provider in evidence['external'] and imports.get(symbol) == 'strong'
                        and not providers[symbol], 'external import: '+symbol)
                observed = evidence['external_crc'][provider][symbol]
                check_edge(symbol, versions.get(symbol), provider, [(provider, int(observed, 16))])
                external_crc[symbol] = observed
                missing.add(provider)
            else:
                require(imports.get(symbol) == 'strong', symbol)
                check_edge(symbol, versions.get(symbol), provider, providers[symbol])
    observed = {e['consumer'] for e in edges} | {'focaltech_ft3683g'}
    matched = {symbol:p for (consumer,symbol),p in matches.items() if consumer in observed}
    return dict(platform=platform, missing_providers=sorted(missing), weak_unresolved=weak,
                quarantined_external_consumers=sorted(external_consumers), **summary,
                matched=matched, external_crc=external_crc,
                dependencies={k:sorted(v) for k,v in dependencies.items()})


if __name__ == '__main__':
    print(json.dumps(audit(), indent=2, sort_keys=True))
