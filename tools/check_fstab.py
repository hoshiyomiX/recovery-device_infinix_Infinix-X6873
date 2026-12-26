"""X6873 source mount policy; effective checks also require merged root and DT evidence."""
import argparse
from pathlib import Path
import re
import shlex
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.stock_image import ROOT, digest, inspect_vendor_boot, require

FIRST = 'first_stage_ramdisk/fstab.mt6897'
RECOVERY = 'system/etc/recovery.fstab'
FLAGS = 'system/etc/twrp.flags'
STOCK = ROOT/'payload/sp02/docs/stock/vendor/etc/fstab.mt6897'
FIRST_SHA = 'ded82af2ebe93d361bce0b6ae45859931f47e4a434f91b22e4bc921175a02751'
SHADOW_SHA = 'd6e725da93b32186c60fd3ed396b3581401df7f4ec11491454b45c6598ae540c'
LOGICAL = {'system','vendor','product','system_ext','odm','system_dlkm','vendor_dlkm','odm_dlkm'}


def platform_files(stock):
    entries = inspect_vendor_boot(stock)['entries']['platform']
    return {e['path']:e['sha256'] for e in entries if e['type'] == 'file'}


def rows(file):
    require(file.is_file() and file.resolve() == file.absolute(), 'unsafe file '+str(file))
    for line in file.read_text().splitlines():
        line = line.partition('#')[0].strip()
        if line:
            yield shlex.split(line) if file.name == 'twrp.flags' else line.split()


def recovery_policy():
    require(digest(STOCK.read_bytes()) == FIRST_SHA, 'SP02 reference')
    expected = []
    for device, mount, fs, options, flags in rows(STOCK):
        if device in LOGICAL:
            flags = 'wait,slotselect,logical'
        elif mount in ('/metadata','/data'):
            flags = ','.join(f for f in flags.split(',') if f not in ('check','formattable','resize'))
        elif mount != '/misc':
            continue
        expected.append([device,mount,fs,options,flags])
    return expected


def startup_errors(root):
    errors = []
    sensitive = re.compile(r'/(?:data|metadata|mnt/vendor/persist)(?:/|$)')
    for file in root.rglob('*.rc'):
        if file.name.startswith('ueventd'):
            continue
        require(file.resolve() == file.absolute(), 'init symlink '+str(file))
        for line in file.read_text().replace('\\\n',' ').splitlines():
            words = line.partition('#')[0].split()
            if not words:
                continue
            cmd = words[0]
            tools = {Path(w).name.split('.')[0] for w in words}
            if (cmd == 'mount_all' or words[:2] == ['start','vold'] or '--sfs-reformat' in words
                    or tools & {'mkfs','fsck','e2fsck','make_ext4fs','format','resize2fs','resize'}
                    or (cmd == 'mount' and any(w in ('/data','/metadata') or
                        w.endswith(('/by-name/userdata','/by-name/metadata')) for w in words))
                    or (cmd in ('mkdir','chown','chmod','write','restorecon','copy','rm','rmdir','symlink')
                        and any(sensitive.match(w) for w in words[1:])
                        and not (cmd == 'mkdir' and words[1] in ('/metadata','/data','/mnt/vendor/persist')))):
                errors.append(f'{file.name}: unsafe startup: {line.strip()}')
    return errors


def check_fstabs(root: Path, platform: dict, dt_entries: list[dict], *, merged=None) -> list[str]:
    errors = []
    try:
        require(platform.get(FIRST) == FIRST_SHA and platform.get(RECOVERY) == SHADOW_SHA,
                'PLATFORM fstab owners')
        # No DT override has been reviewed, including equivalent-looking duplicates.
        require(dt_entries == [], 'unreviewed DT fstab')
        for path in root.rglob('*'):
            if (path.name in ('twrp.fstab','additional.fstab','fstab.emmc','fstab.mt6897',
                              'recovery.fstab','twrp.flags') and path.relative_to(root).as_posix() not in
                    (RECOVERY, FLAGS, FIRST)):
                errors.append('unexpected '+str(path))
        etc = root/'etc'
        if etc.is_symlink() or etc.exists():
            require(etc.is_symlink() and str(etc.readlink()) in ('system/etc','/system/etc'), '/etc alias')
        first = root/FIRST
        if merged is None:
            merged = first.exists() or first.is_symlink() or (root/'system/bin/recovery').exists()
        if merged:
            require(first.is_file() and first.resolve() == first.absolute() and
                    digest(first.read_bytes()) == FIRST_SHA, 'effective first-stage owner')
            recovery = root/'system/bin/recovery'
            require(etc.is_symlink() and recovery.is_file() and recovery.resolve() == recovery.absolute()
                    and recovery.stat().st_mode & 0o111, 'effective recovery entrypoint')
        else:
            require(not first.exists() and not first.is_symlink(), 'duplicate first-stage fstab')
        actual = list(rows(root/RECOVERY))
        if actual != recovery_policy():
            errors.append('recovery.fstab: expected ordered SP02 read-only logical mounts and safe F2FS policy')
        flags = list(rows(root/FLAGS))
        if flags != [
            ['/metadata','f2fs','/dev/block/by-name/metadata','flags=display=Metadata;backup=0'],
            ['/data','f2fs','/dev/block/by-name/userdata','flags=display=Data'],
            ['/external_sd','auto','/dev/block/mmcblk1p1','/dev/block/mmcblk0p1',
             'flags=display=Micro SD Card;storage;wipeingui;removable;backup=0']]:
            errors.append('twrp.flags: unreviewed operation, device or filesystem')
        errors.extend(startup_errors(root))
    except (OSError, ValueError, RuntimeError) as exc:
        errors.append(str(exc))
    return errors


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--stock', type=Path, required=True)
    args = parser.parse_args()
    errors = check_fstabs(args.root, platform_files(args.stock), [], merged=False)
    if errors:
        raise SystemExit('\n'.join(errors))
    print('PASS-FSTAB-SOURCE: metadata=f2fs data=f2fs; effective DT/runtime pending')
