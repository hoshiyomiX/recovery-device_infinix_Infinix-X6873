"""Restricted projection of the pinned PLATFORM, for touch staging only."""
import json
from pathlib import Path
import re
import stat

from tools.stock_image import ROOT, PINS, MODULE_LISTS, digest, payload, require

ARCHIVE = ROOT/'payload/sp02'
CONFIG = ROOT/'config/sp02'
PREFIX = 'lib/modules/modules.'
HEADERS = {'alias':'# Aliases extracted from modules themselves.',
           'softdep':'# Soft dependencies extracted from modules themselves.'}
COUNTS = {'alias':1384, 'softdep':9, 'dep':244, 'load':182, 'load.recovery':237}


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(',',':'), allow_nan=False)+'\n').encode()


def header():
    identity = json.loads((CONFIG/'identity.json').read_bytes())
    return dict(schema=1, device=identity['device'], firmware=identity['firmware'],
                stock_sha256=PINS['sha256'], platform_sha256=PINS['platform'], dtb_sha256=PINS['dtb'])


def inventory():
    assets = payload.load_assets(ARCHIVE)
    paths = {p.removeprefix('recovery/root/') for p in assets if p.startswith('recovery/root/')}
    paths.update(x['source'].split(':PLATFORM:')[1] for x in assets.values() if ':PLATFORM:' in x['source'])
    paths.update(json.loads((CONFIG/'shadows.json').read_bytes()))
    paths.update(MODULE_LISTS | {'first_stage_ramdisk/fstab.mt6897'})
    paths |= {str(parent) for p in paths for parent in Path(p).parents if parent != Path('.')}
    names = sorted(Path(p).name for p,a in assets.items() if a['kind']=='module')
    require(len(set(names)) == len(names) == 297, 'module dictionary')
    tables = {key:(ARCHIVE/'recovery/root'/(PREFIX+key)).read_text().splitlines() for key in HEADERS}
    return paths, names, tables


def select(table, ids):
    require(type(ids) is list and all(type(i) is int and 0 <= i < len(table) for i in ids), 'module IDs')
    return [table[i] for i in ids]


def platform_index(stock):
    require(stock['sha256'] == PINS['sha256'] and stock['dtb'] == PINS['dtb'] and
            stock['fragments'][0]['sha256'] == PINS['platform'], 'stock identity')
    paths, names, tables = inventory()
    entries, order = [], {}
    for item in stock['entries']['platform']:
        path = item['path']
        if path not in paths:
            continue
        entries.append({k:v for k,v in item.items() if k != 'text'})
        if path not in MODULE_LISTS:
            continue
        key = path[len(PREFIX):]
        lines = item['text'].splitlines()
        if key in HEADERS:
            order[key] = [tables[key].index(line) for line in lines[1:]]
        elif key == 'dep':
            order[key] = [[names.index(token.removeprefix('/lib/modules/'))
                           for token in line.replace(':','').split()] for line in lines]
        else:
            order[key] = [names.index(line) for line in lines]
    doc = dict(header(), entries=sorted(entries,key=lambda e:e['path']), module_order=order)
    project_index(doc)
    return doc


def project_index(doc):
    expected = header()
    require(type(doc) is dict and set(doc) == set(expected)|{'entries','module_order'} and
            all(type(doc[k]) is type(v) and doc[k] == v for k,v in expected.items()), 'index header')
    paths, names, tables = inventory()
    entries, order = {}, doc['module_order']
    require(type(order) is dict and order.keys() == COUNTS.keys() and type(doc['entries']) is list, 'index schema')
    kinds = {'file':stat.S_IFREG, 'dir':stat.S_IFDIR, 'symlink':stat.S_IFLNK}
    for row in doc['entries']:
        require(type(row) is dict, 'entry')
        kind = row.get('type')
        fields = {'path','type','uid','gid','mode','size','sha256'}
        if kind == 'symlink':
            fields.add('target')
        require(set(row) == fields and row['path'] in paths and row['path'] not in entries, 'index path')
        path = row['path']
        require(all(type(row[k]) is int and 0 <= row[k] < 2**32 for k in ('mode','size','uid','gid')) and
                stat.S_IFMT(row['mode']) == kinds.get(kind) and re.fullmatch('[0-9a-f]{64}',row['sha256']), 'metadata')
        if kind == 'symlink':
            require((path,row['target']) == ('system_ext','/system/system_ext') and row['size']==18 and
                    row['sha256']==digest(row['target'].encode()), 'link')
        if kind == 'dir':
            require(row['size']==0 and row['sha256']==digest(b''), 'directory')
        entries[path] = dict(row)
    require(list(entries)==sorted(entries) and MODULE_LISTS <= entries.keys(), 'index order')
    for path in entries:
        require(all(entries.get(str(p),{}).get('type','dir')=='dir' for p in Path(path).parents), 'parent')
    modules = {p for p,e in entries.items() if p.endswith('.ko') and e['type']=='file'}
    require(len(modules)==244, 'PLATFORM modules')
    for key, count in COUNTS.items():
        ids = order[key]
        require(type(ids) is list, 'order')
        if key in HEADERS:
            lines = [HEADERS[key]] + select(tables[key], ids)
        elif key == 'dep':
            lines, owners = [], set()
            for group in ids:
                tokens = ['lib/modules/'+n for n in select(names,group)]
                require(tokens and set(tokens) <= modules, 'module dependencies')
                owners.add(tokens[0])
                lines.append('/'+tokens[0]+':'+''.join(' /'+n for n in tokens[1:]))
            require(owners == modules, 'dependency owners')
        else:
            lines = select(names,ids)
        text = '\n'.join(lines)+'\n'
        entry = entries[PREFIX+key]
        require(len(lines)==count and entry['type']=='file' and len(text)==entry['size'] and
                digest(text.encode('ascii'))==entry['sha256'], 'list '+key)
        entry['text'] = text
    return dict(dtb=doc['dtb_sha256'], entries=dict(platform=list(entries.values())))


def load_platform_index(index, lock):
    for path in (index,lock):
        require(path.resolve()==path.absolute() and path.is_file(), 'index path')
    raw = index.read_bytes()
    pins = json.loads(lock.read_bytes())
    require(pins.get('platform_index_sha256') == digest(raw) and
            all(pins.get(k)==PINS[k] for k in ('sha256','platform','dtb')), 'index pin')
    doc = json.loads(raw)
    require(canonical(doc)==raw, 'canonical index')
    return project_index(doc)
