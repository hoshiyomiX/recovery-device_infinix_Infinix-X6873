"""Private receipt checks shared by the two clean CI lunch sessions."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools import fox_source as fox
from tools.stock_image import digest, require, ROOT, PINS, legacy_lz4
from tools.stage_recovery import indexed_plan
from tools.check_image import parse_intermediate

PRODUCT = Path('out/target/product/Infinix-X6873')
SERIES = ROOT/'patches/fox-14.1/series.json'
COUNTS = dict(projects=660,critical=32,external=2,sync_diffs=4,file_pins=1,errors=0)


def read(path):
    require(path.is_file() and path.resolve()==path.absolute() and path.stat().st_size, 'missing evidence')
    return path.read_bytes()


def save(path, value):
    with path.open('x') as stream:
        json.dump(value,stream,sort_keys=True)


def check_source_receipt(audit, sha):
    record = json.loads(read(audit/'source.json'))
    require(record['baseline']['device_sha']==sha and all(record[k]==v for k,v in COUNTS.items()) and
            record['locks']=={p.name:digest(read(p)) for p in fox.LOCKS.iterdir()}, 'source evidence')
    indexed_plan()
    return record


def retire_output(top):
    out, old = top/'out', top.parent/'preflight-out'
    require(not out.is_symlink() and not old.is_symlink() and not old.exists(), 'old output')
    if out.exists():
        require(out.is_dir() and not out.is_mount() and not any(out.rglob('*.img')), 'preflight output')
        out.rename(old)


def check_product(top, audit, *, patched):
    source = audit/'source.json'
    baseline = json.loads(read(source))['baseline']
    diffs = fox.load_locks(fox.LOCKS)[2]
    receipt = audit/'ci-preflight/source.sha256'
    if patched:
        fox.check_preflight(source,receipt)
        diffs.update(json.loads(read(audit/'postimages.json')))
    require(not fox.check_after_lunch(top,baseline,diffs),'SOURCE-DRIFT')
    if not patched:
        with receipt.open('x') as stream:
            stream.write(digest(read(source))+'\n')
        fox.check_preflight(source,receipt)
        retire_output(top)


def checked_commands(lines):
    seen = False
    for line in lines:
        require('missing dependencies' not in line.lower() and 'undefined module' not in line.lower(),
                'missing dependencies')
        seen |= bool(line.strip())
        yield line
    require(seen,'empty Ninja target')


def validate_commands(lines, root, audit):
    hooks, flags = [], set()
    for line in checked_commands(lines):
        if 'stage_recovery.py' in line:
            hooks.append(line.replace('"','').replace("'",''))
        for flag in ('TW_INCLUDE_FBE_METADATA_DECRYPT','TW_SKIP_ADDITIONAL_FSTAB','TW_LOAD_VENDOR_MODULES'):
            if '-D'+flag in line:
                flags.add(flag)
    require(len(hooks)==1 and len(flags)==3, 'BUILD-GRAPH')
    cmd = hooks[0]
    require(f'AUDIT={audit} ' in cmd and f'stage_recovery.py --apply --ci-index --root {root} ' in cmd
            and '--stock' not in cmd and 'sum' in cmd.split('--ci-index',1)[1], 'prepare graph')
    return dict(command_sha256=digest(cmd.encode()),flags=sorted(flags))


def check_graph(top,audit,*,private=False):
    ninja = top/'prebuilts/build-tools/linux-x86/bin/ninja'
    graph = top/'out/combined-twrp_X6873.ninja'
    targets = ('vendorbootimage','adbd','host_init_verifier','checkvintf','assemble_vintf')
    result = dict(targets=targets)
    for target in targets:
        (audit/'checkpoint').write_text(target+'\n')
        with subprocess.Popen([ninja,'-f',graph,'-t','commands',target],cwd=top,
                              stdout=subprocess.PIPE,text=True) as proc:
            try:
                if target=='vendorbootimage' and not private:
                    result.update(validate_commands(proc.stdout,top/PRODUCT/'recovery/root',audit))
                else:
                    for _ in checked_commands(proc.stdout):
                        pass
            finally:
                # Drain after early validation errors so SIGPIPE cannot mask Ninja's status.
                for _ in proc.stdout:
                    pass
                rc = proc.wait()
                if rc:
                    raise SystemExit(rc if rc>0 else 128-rc)
    save(audit/'graph.json', result)
    return result


def write_build_record(top,audit):
    check_product(top,audit,patched=True)
    out = top/PRODUCT
    image = read(out/'vendor_boot.img')
    _, fragment = parse_intermediate(image)
    source = read(audit/'source.json')
    owners = read(audit/'owners.json')
    require(json.loads(owners)['stock_input']=='index','prepare receipt')
    diffs = fox.load_locks(fox.LOCKS)[2]
    diffs.update(json.loads(read(audit/'verified.json')))
    save(audit/'build.json',dict(status='COMPILED-UNREVIEWED',device='X6873',stock_input='index',
        device_commit=json.loads(source)['baseline']['device_sha'], source_lock_sha256=digest(source),
        series_sha256=digest(read(SERIES)), postimages=diffs, lunch_sha256=read(audit/'lunch.sha256').decode().split()[0],
        platform_index_sha256=PINS['platform_index_sha256'],install_plan_sha256=PINS['install_plan_sha256'],
        owners_sha256=digest(owners),graph_sha256=digest(read(audit/'graph.json')),
        recovery_sha256=digest(read(out/'recovery/root/system/bin/recovery')), intermediate_sha256=digest(image),
        ramdisk_sha256=digest(legacy_lz4(fragment)), fragment_sha256=digest(fragment)))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('stage',choices=['source','preflight','graph','dependencies','record'])
    parser.add_argument('--top',type=Path,required=True)
    parser.add_argument('--audit',type=Path,required=True)
    parser.add_argument('--sha')
    parser.add_argument('--patched',action='store_true')
    args = parser.parse_args()
    if args.stage=='source':
        check_source_receipt(args.audit,args.sha)
    elif args.stage=='preflight':
        check_product(args.top,args.audit,patched=args.patched)
    elif args.stage in ('graph','dependencies'):
        check_graph(args.top,args.audit,private=args.stage=='dependencies')
    else:
        write_build_record(args.top,args.audit)
