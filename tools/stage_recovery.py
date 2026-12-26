"""Plan and rehearse the SP02 touch overlay against private stock."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import check_fstab, module_audit, payload
from tools.platform_index import canonical, platform_index, project_index, load_platform_index, CONFIG, PINS
from tools.elf_audit import inspect, trace_service
from tools.stock_image import (ROOT, MODULE_LISTS, TOUCH, compare_platform, digest,
                               inspect_vendor_boot, require, validate_ledger)

ARCHIVE = ROOT/'payload/sp02'
PREFIX = 'lib/modules/modules.'
SHADOW = {PREFIX+n for n in ('dep', 'alias', 'load.recovery')}


def audit_elf():
    assets = payload.load_assets(ARCHIVE)
    manifest = json.loads((ARCHIVE/payload.MANIFEST).read_bytes())
    links = manifest['dependencies']
    expected, actual = Counter(), Counter()
    pending, providers = Counter(), 0
    for edge in links:
        if edge.get('disposition') == 'retained-generated':
            continue
        name = edge['needed']
        expected[edge['consumer'], name] += 1
        if 'provider' in edge:
            path = edge['provider']
            require(assets[path]['kind'] == 'elf' and Path(path).name == name, 'ELF provider '+name)
            providers += 1
        else:
            require(edge['disposition'] == 'build-source-required', name)
            pending[name] += 1
    graph, services = {}, []
    paths = {(e['consumer'].removeprefix('recovery/root/'), e['needed']):
             e['provider'].removeprefix('recovery/root/') for e in links if 'provider' in e}
    for path, asset in assets.items():
        if asset['kind'] != 'elf':
            continue
        file = ARCHIVE/path
        key = path.removeprefix('recovery/root/')
        executable = '/bin/' in key
        node = graph[key] = inspect(file, executable)
        require(node['sha256'] == asset['sha256'], path)
        if executable:
            services.append(key)
        for name in node['needed']:
            actual[path, name] += 1
    require(actual == expected, 'DT_NEEDED graph')
    return dict(elf=len(graph), providers=providers, pending=pending.total(), source_required=dict(pending),
                files={p:n['sha256'] for p,n in graph.items()},
                services={s:trace_service(s, graph, paths) for s in services})


def plan_install(assets, stock, ledger):
    compare_platform(stock, assets)
    validate_ledger(ledger, assets, stock)
    entries = {x['path']:x for x in stock['entries']['platform']}
    lists = {}
    for name in MODULE_LISTS:
        entry = entries[name]
        text = entry['text']
        require(digest(text.encode()) == entry['sha256'] and text.endswith('\n'), name)
        lists[name] = text
    load = lists[PREFIX+'load.recovery'].splitlines()
    require(len(load) == 237 and len(lists[PREFIX+'load'].splitlines()) == 182, 'stock load order')
    dependencies = module_audit.audit()['dependencies']
    names = {Path(p).stem.replace('-', '_'):Path(p).name for p in entries if p.endswith('.ko')}
    require(len(names) == 244, 'platform names')
    plan = []
    for row in ledger['assets']:
        if row['disposition'] != 'install':
            continue
        dest = row['destination']
        require(dest not in entries, dest)
        data = (ARCHIVE/row['path']).read_bytes()
        require(digest(data) == row['source_sha256'], dest)
        plan.append((dest, data))
    for filename in ('adaptive-ts.ko','focaltech_ft3683g.ko'):
        key = Path(filename).stem.replace('-', '_')
        deps = [names[n] for n in dependencies[key]]
        require(set(deps) <= set(load) and filename not in load, 'touch prerequisites')
        names[key] = filename
        load.append(filename)
        lists[PREFIX+'load.recovery'] += filename+'\n'
        lists[PREFIX+'dep'] += '/lib/modules/'+filename+':' + ''.join(' /lib/modules/'+n for n in deps)+'\n'
    aliases = (ARCHIVE/("recovery/root/"+PREFIX+'alias')).read_text().splitlines()
    added = [line for line in aliases if line.endswith(' focaltech_ft3683g')]
    require(len(added) == 2 and not set(added).intersection(lists[PREFIX+'alias'].splitlines()), 'touch aliases')
    lists[PREFIX+'alias'] += '\n'.join(added)+'\n'
    plan.extend((name, lists[name].encode()) for name in sorted(SHADOW))
    return [dict(destination=name, data=data, sha256=digest(data), uid=0, gid=0, mode=0o644,
                 owner='sp02:touch', previous=entries[name]['sha256'] if name in SHADOW else None,
                 reason='Append touch entries to preserved stock prefix' if name in SHADOW else 'Touch candidate')
            for name,data in sorted(plan)]


def checked_plan(stock_path, output=None):
    return validated_plan(inspect_vendor_boot(stock_path, include_module_lists=True), output)


def indexed_plan(output=None):
    view = load_platform_index(CONFIG/'platform-index.json', CONFIG/'stock.json')
    plan = validated_plan(view,output)
    require(plan_digest(plan)==PINS.get('install_plan_sha256'), 'install plan pin')
    return plan


def validated_plan(stock, output=None):
    errors = payload.verify_archive(ARCHIVE)
    require(not errors, str(errors))
    platform = {e['path']:e['sha256'] for e in stock['entries']['platform'] if e['type'] == 'file'}
    source = ROOT/'recovery/root'
    for tree in [source] if output is None else [source, output]:
        errors = check_fstab.check_fstabs(tree, platform, [], merged=False)
        require(not errors, '; '.join(errors))
    if output is not None:
        for name in (check_fstab.RECOVERY, check_fstab.FLAGS):
            require((output/name).read_bytes() == (source/name).read_bytes(), 'output drift '+name)
    ledger = json.loads((ROOT/'config/sp02/install.json').read_bytes())
    return plan_install(payload.load_assets(ARCHIVE), stock, ledger)


def plan_digest(plan):
    rows = []
    for item in sorted(plan, key=lambda r:r['destination']):
        require(digest(item['data']) == item['sha256'], 'plan data')
        rows.append({k:v for k,v in item.items() if k != 'data'})
    return digest(canonical(dict(ledger=digest((ROOT/'config/sp02/install.json').read_bytes()), owners=rows)))


def compare_index(stock_path, index):
    stock = inspect_vendor_boot(stock_path, include_module_lists=True)
    require(index.is_file() and not index.is_symlink(), 'private index')
    raw = index.read_bytes()
    require(raw == canonical(platform_index(stock)), 'private index mismatch')
    projected = project_index(json.loads(raw))
    def rehearse(root, view):
        for name in (check_fstab.RECOVERY, check_fstab.FLAGS):
            dest = root/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((ROOT/'recovery/root'/name).read_bytes())
        plan = validated_plan(view,root)
        stage(root,plan)
        files = {p.relative_to(root):(p.lstat().st_mode, p.read_bytes() if p.is_file() else None)
                 for p in root.rglob('*')}
        return plan, files
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        plan, files = rehearse(root/'stock',stock)
        other, staged = rehearse(root/'index',projected)
        require(plan==other, 'plan mismatch')
        require(files==staged, 'staging mismatch')
    return dict(plan_diff=0, staged_diff=0, destinations=len(plan),
                platform_index_sha256=digest(raw), install_plan_sha256=plan_digest(plan))


def stage(root, plan):
    require(root.is_absolute() and root.resolve() == root and root.is_dir() and root != Path('/'), 'root')
    require(len(plan) == 6 and {x['destination'] for x in plan} == set(TOUCH)|SHADOW, 'destinations')
    for path in root.rglob('*'):
        require(path.suffix != '.ko' and path.name != 'libverbose_abort_shim.so', 'unowned '+str(path))
    for item in plan:
        dest = root/item['destination']
        require(not dest.exists() and not dest.is_symlink() and dest.resolve() == dest, 'collision '+str(dest))
        require(digest(item['data']) == item['sha256'] and item['mode'] == 0o644 and
                item['uid'] == item['gid'] == 0, 'metadata')
    for item in plan:
        dest = root/item['destination']
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('xb') as stream:
            stream.write(item['data'])
            os.fchmod(stream.fileno(), item['mode'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--check', action='store_true')
    modes.add_argument('--apply', action='store_true')
    parser.add_argument('--root', type=Path)
    parser.add_argument('--stock', type=Path, default=os.getenv('STOCK'))
    parser.add_argument('--compare-index', type=Path)
    parser.add_argument('--ci-index', action='store_true')
    args = parser.parse_args()
    if args.ci_index and (args.stock or args.compare_index or 'STOCK' in os.environ or 'X6873_STOCK' in os.environ):
        parser.error('CI index cannot use stock')
    if not (args.stock or args.ci_index) or args.apply != bool(args.root):
        parser.error('stock or CI index required; specify --root only with --apply')
    if args.compare_index:
        if not args.check:
            parser.error('--compare-index requires --check')
        print(json.dumps(compare_index(args.stock,args.compare_index)))
        return
    if args.apply:
        root = Path.cwd()/'out/target/product/Infinix-X6873/recovery/root'
        require(args.root == root and root.resolve() == root and root.is_dir(), 'product output')
        audit = Path(os.environ['AUDIT'])
        require(audit.is_dir() and audit == audit.resolve() and not audit.is_relative_to(root), 'audit path')
        receipt = audit/'owners.json'
        require(not receipt.exists() and not receipt.is_symlink(), 'stale owners')
    plan = indexed_plan(args.root) if args.ci_index else checked_plan(args.stock, args.root)
    report = dict(scope='touch-only', elf=audit_elf(), install_plan_sha256=plan_digest(plan),
                  stock_input='index' if args.ci_index else 'stock',
                  fstab_shadow=dict(destination=check_fstab.RECOVERY, owner='fox:device',
                                    previous=check_fstab.SHADOW_SHA,
                                    sha256=digest((ROOT/'recovery/root'/check_fstab.RECOVERY).read_bytes())),
                  owners=[{k:v for k,v in item.items() if k != 'data'} for item in plan])
    if args.ci_index:
        report['platform_index_sha256'] = PINS['platform_index_sha256']
    if args.apply:
        stage(root, plan)
        with receipt.open('x') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(report, stream, indent=2)
    else:
        print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
