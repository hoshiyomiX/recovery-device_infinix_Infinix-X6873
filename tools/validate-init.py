"""Check X6873 recovery init ownership without executing any init commands."""
import argparse
import hashlib
from collections import Counter
import json
from pathlib import Path
import shlex
import sys
import xml.etree.ElementTree as ET

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
from tools.elf_audit import check_service


FOX = {'servicemanager','hwservicemanager','keystore2','adbd','recovery','fastbootd'}
CHECK = 'tee_mount_check'
READY = 'vendor.recovery.persist_ready'
PERSIST = '/mnt/vendor/persist'
USB = '/config/usb_gadget/g1'


def lines(file):
    if not file.is_file() or file.resolve() != file.absolute():
        raise ValueError('missing or redirected '+str(file))
    for line in file.read_text().replace('\\\n',' ').splitlines():
        words = shlex.split(line, comments=True)
        if words:
            yield words


def check_usb(actions, errors):
    counts = Counter()
    expected = {'none':[], 'adb':['adb'], 'mtp,adb':['mtp','adb'], 'fastboot':['fastboot']}
    seen = Counter()
    for trigger, commands in actions:
        for cmd in commands:
            if cmd[:2] == ['mount','functionfs']:
                counts[cmd[2]] += 1
                if cmd[3] != '/dev/usb-ffs/'+cmd[2]:
                    errors.append('wrong FFS endpoint')
        mode = next((p.split('=',1)[1] for p in trigger if p.startswith('property:sys.usb.config=')),None)
        if mode not in expected or not any(c[:2] == ['write',USB+'/UDC'] for c in commands):
            continue
        seen[mode] += 1
        links = {}
        cleared = set()
        for c in commands:
            if c[0] == 'rm':
                cleared.add(c[1])
                links.pop(c[1],None)
            if c[0] == 'symlink':
                if c[2] in links:
                    errors.append('duplicate USB gadget link')
                links[c[2]] = c[1]
            if c[:2] == ['write',USB+'/UDC']:
                prefix = USB+'/configs/b.1/f'
                wanted = {prefix+str(i):USB+'/functions/ffs.'+name for i,name in enumerate(expected[mode],1)}
                if mode != 'none' and (links != wanted or 'property:sys.usb.ffs.ready=1' not in trigger
                                       or c[2] != '${sys.usb.controller}'):
                    errors.append('invalid USB bind '+mode)
                if mode == 'none' and c[2] != 'none':
                    errors.append('USB not detached')
        if not {USB+'/configs/b.1/f1',USB+'/configs/b.1/f2'} <= cleared:
            errors.append('stale USB link '+mode)
        if ['setprop','sys.usb.state','${sys.usb.config}'] not in commands:
            errors.append('missing USB state '+mode)
    if counts != Counter(['adb','mtp','fastboot']) or seen != Counter(expected.keys()):
        errors.append('missing or duplicate FFS mount/transition')


def check_gate(actions, services, errors):
    commands = [c for _,cmds in actions for c in cmds]
    fs = [c for trigger,cmds in actions if trigger == ['fs'] for c in cmds]
    mount = ['mount','ext4','/dev/block/by-name/persist',PERSIST,'ro','nosuid','nodev','noatime','noload']
    required = [['setprop',READY,'0'], ['mkdir',PERSIST,'0755','root','root'],
                ['wait',mount[2],'5'], mount, ['start',CHECK]]
    if any(c not in fs or commands.count(c) != 1 for c in required) or sorted(required,key=fs.index) != required:
        errors.append('unsafe persist mount/verification order')
    for c in commands:
        if (c[:2] == ['setprop','ro.vendor.trustonic.ready'] or '--sfs-reformat' in c
                or c[:2] == ['setprop','ctl.start'] or c[:2] == ['chmod','0777']
                or any(Path(w).name == 'mcDriverDaemon' for w in c)):
            errors.append('unsafe Trustonic override')
        if ((c[:2] == ['setprop',READY] or any(PERSIST in w or mount[2] in w for w in c))
                and c not in required):
            errors.append('unreviewed persist action')
    binary, options = services.get(CHECK, ([],[]))
    if binary != ['/system/bin/'+CHECK] or ['oneshot'] not in options or ['disabled'] not in options:
        errors.append('invalid persist helper')
    controllers = [c[2:] for c in commands if c[:2] == ['setprop','sys.usb.controller']]
    if controllers != [['11201000.usb0']]:
        errors.append('UDC ownership')


def check_hal(root, services, effective, errors):
    donor = BASE/'payload/sp02/recovery/root'
    expected = {
        'android.hardware.gatekeeper': ('IGatekeeper', '1', 'vendor.gatekeeper-default'),
        'android.hardware.security.keymint': ('IKeyMintDevice', '3', 'vendor.keymint-trustonic'),
        'android.hardware.security.secureclock': ('ISecureClock', '1', 'vendor.keymint-trustonic'),
        'android.hardware.security.sharedsecret': ('ISharedSecret', '1', 'vendor.keymint-trustonic'),
    }
    candidate = list(lines(BASE/'config/sp02/trustonic.rc.in'))
    binaries = {c[1]:c[2] for c in candidate if c[0]=='service'}
    for name, exe in binaries.items():
        if not (donor/exe[1:]).is_file():
            errors.append('missing candidate '+exe)
        if effective and services.get(name, ([''],))[0][0] != exe:
            errors.append('missing SP02 service '+name)
    seen = set()
    for partition,kind in [('system','framework'),('vendor','device')]:
        directory = root/partition/'etc/vintf'
        files = [directory/'manifest.xml', *sorted((directory/'manifest').glob('*.xml'))]
        if not effective and partition == 'vendor':
            files.extend(sorted((donor/'vendor/etc/vintf/manifest').glob('*trustonic.xml')))
        for path in files:
            doc = ET.parse(path).getroot()
            if doc.tag != 'manifest' or doc.get('type') != kind:
                errors.append('manifest type '+path.name)
            for hal in doc.findall('hal'):
                package = hal.findtext('name')
                if not effective and not path.is_relative_to(donor):
                    errors.append('uninstalled provider '+str(package))
                if package not in expected or kind != 'device' or hal.get('format') != 'aidl':
                    errors.append('unreviewed HAL '+str(package))
                    continue
                interface, version, service = expected[package]
                fq = hal.findtext('fqname')
                if package.endswith('.keymint') and fq == 'IRemotelyProvisionedComponent/default':
                    interface = 'IRemotelyProvisionedComponent'
                if (fq != interface+'/default' or fq in seen or len(hal.findall('fqname')) != 1
                        or hal.findall('interface') or hal.findtext('version','1') != version
                        or service not in binaries):
                    errors.append('invalid or duplicate HAL '+package)
                seen.add(fq)
    for interface,_,_ in expected.values():
        if interface+'/default' not in seen:
            errors.append('missing AIDL '+interface)


def analyze_root(root: Path, hardware: str, *, effective=False) -> dict:
    errors, imports, actions = [], [], []
    services, providers = {}, {}
    visited = set()

    def parse(path):
        if path in visited:
            errors.append('duplicate init owner '+str(path))
            return
        visited.add(path)
        block = None
        for c in lines(path):
            if c[0] == 'import':
                name = c[1].replace('${ro.hardware}',hardware)
                if not name.startswith('/') or '..' in Path(name).parts or '$' in name:
                    raise ValueError('unresolved import '+name)
                imports.append(name)
                parse(root/name.lstrip('/'))
                block = None
            elif c[0] == 'service':
                name, exe = c[1:3]
                if name in services or (not effective and (name in FOX or Path(exe).name in FOX)):
                    errors.append('duplicate service '+name)
                if name != CHECK and not effective:
                    errors.append('unreviewed device service '+name)
                if effective:
                    file = root/exe.lstrip('/')
                    if not exe.startswith('/') or '..' in Path(exe).parts or not file.is_file() or file.resolve() != file.absolute() or not file.stat().st_mode & 0o111:
                        errors.append('missing executable '+exe)
                block = []
                services[name] = (c[2:], block)
            elif c[0] == 'on':
                block = []
                actions.append((c[1:],block))
            elif block is not None:
                block.append(c)
            else:
                errors.append('orphan init command '+c[0])

    try:
        for relative, record in json.loads((BASE/'config/sp02/shadows.json').read_text()).items():
            if not (root/relative).is_file() or hashlib.sha256((root/relative).read_bytes()).hexdigest() != record['sha256']:
                errors.append('changed PLATFORM shadow '+relative)
        if effective:
            parse(root/'system/etc/init/hw/init.rc')
        else:
            parse(root/f'init.recovery.{hardware}.rc')
            parse(root/'init.recovery.usb.rc')
        for partition in ('system','system_ext','vendor','odm','product'):
            for file in sorted((root/partition/'etc/init').glob('*.rc')):
                parse(file)
        available = set(services) | (set() if effective else FOX)
        for _,commands in actions:
            for c in commands:
                if c[0] in ('start','stop','restart','exec_start') and c[1] not in available:
                    errors.append('unknown service '+c[1])
        for name, (_,options) in services.items():
            for c in options:
                if c[0] == 'interface':
                    interface = ' '.join(c[1:])
                    if interface in providers:
                        errors.append('duplicate interface '+interface)
                    providers[interface] = name
        check_gate(actions,services,errors)
        check_usb(actions,errors)
        rules = list(lines(root/'system/etc/ueventd.rc'))
        if [r for r in rules if r[0]=='import'] != [['import','/vendor/etc/ueventd.rc']]:
            errors.append('ueventd import chain')
        rules.extend(lines(root/'vendor/etc/ueventd.rc'))
        for node in ('/dev/input/*','/dev/mobicore','/dev/mobicore-user','/dev/rpmb0','/dev/teeperf'):
            matches = [r for r in rules if r[0] == node]
            if len(matches) != 1 or int(matches[0][1],8) & 0o007:
                errors.append('node ownership '+node)
        check_hal(root, services, effective, errors)
        if effective:
            for name in sorted(FOX-set(services)):
                errors.append('missing Fox service '+name)
            for binary,_ in services.values():
                check_service(root.resolve(), binary[0].lstrip('/'), ['system/lib64','vendor/lib64','vendor/lib64/hw'])
    except (ValueError, OSError, IndexError, ET.ParseError) as exc:
        errors.append(str(exc))
    return dict(imports=imports, services=services, providers=providers, actions=actions, errors=errors)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--profile',choices=['fox14-source','fox14-effective'],required=True)
    args = parser.parse_args()
    report = analyze_root(args.root,'mt6897',effective=args.profile=='fox14-effective')
    print(json.dumps(dict(profile=args.profile, services=sorted(report['services']),
                          actions=len(report['actions']), errors=report['errors'])))
    sys_exit = 1 if report['errors'] else 0
    raise SystemExit(sys_exit)
