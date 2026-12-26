"""Validate sanitized, owner-recorded SP02 results. Never log input values."""
import argparse
import hashlib
import json
from pathlib import Path
import re


STAGES = (
    'authorized rollback backup power snapshot_idle cold_recovery display touch adb ce_locked file_absent',
    'ufs f2fs modules tee_nodes persist_ro tee_stable',
    'keymint keystore2 gatekeeper authorization spl linker',
    'metadata_f2fs mapper data_f2fs de ce_locked no_repair',
    'owner_ui android_auth user0_ce',
    'second_cold_locked second_owner_auth android_boot android_unlock',
    'display touch brightness adb_reconnect mtp sideload_transport fastboot_enum fastboot_getvar '
    'fastboot_reboot recovery_reboot slot_guard active_operations',
)


def valid_hash(value, size=64):
    return (isinstance(value,str) and re.fullmatch('[0-9a-f]{%d}' % size,value)
            and value not in ('0'*size,hashlib.sha256(b'').hexdigest()))


def verify_evidence(build: dict, image: dict, hardware: dict) -> list[str]:
    blocked = ['BLOCKED-HARDWARE']
    if not all(isinstance(r,dict) for r in (build,image,hardware)):
        return blocked
    if build.get('status') != 'PASS-BUILD' or image.get('status') != 'PASS-IMAGE':
        return blocked
    identity = {'device','firmware','source_lock_sha256','device_commit','recovery_sha256'}
    if set(hardware) != identity | {'slot','stages','image_sha256','ce_sha256'}:
        return blocked
    if hardware['device'] != 'X6873' or hardware['firmware'] != 'X6873-16.3.0.160SP02(OP003PF001AZ)':
        return blocked
    if any(build.get(k) != hardware[k] or image.get(k) != hardware[k] for k in identity):
        return blocked
    if not valid_hash(hardware['device_commit'],40) or any(not valid_hash(hardware[k]) for k in
            ('source_lock_sha256','recovery_sha256','image_sha256')):
        return blocked
    if (not valid_hash(build.get('intermediate_sha256')) or build['intermediate_sha256'] != image.get('intermediate_sha256')
            or hardware['image_sha256'] != image.get('image_sha256') or hardware['image_sha256'] == build['intermediate_sha256']):
        return blocked
    hashes = hardware['ce_sha256']
    if (not isinstance(hashes,dict) or set(hashes) != {'reference','first','second','android'}
            or not valid_hash(hashes['reference']) or any(v != hashes['reference'] for v in hashes.values())):
        return blocked
    stages = hardware['stages']
    if hardware['slot'] not in ('_a','_b') or not isinstance(stages,list) or len(stages) not in (6,7):
        return blocked
    previous = -1
    for index,row in enumerate(stages):
        if (not isinstance(row,dict) or set(row) != {'stage','slot','seconds','checks'}
                or row['stage'] != f'S{index}' or row['slot'] != hardware['slot']
                or type(row['seconds']) is not int or not previous < row['seconds'] < 604800):
            return blocked
        previous = row['seconds']
        checks = row['checks']
        if (not isinstance(checks,dict) or set(checks) != set(STAGES[index].split())
                or any(type(v) is not bool for v in checks.values())):
            return blocked
        if not all(checks.values()):
            return ['BLOCKED-READY'] if index == 6 else blocked
    return [] if len(stages) == 7 else ['BLOCKED-READY']


def unique(fields):
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError('duplicate field')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--audit',required=True,type=Path)
    args = parser.parse_args()
    try:
        records = []
        for name in ('build','image','hardware'):
            path = args.audit/(name+'.json')
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1 << 20:
                raise ValueError('missing or invalid report')
            records.append(json.loads(path.read_bytes(),object_pairs_hook=unique))
        errors = verify_evidence(*records)
    except (OSError,ValueError,RecursionError):
        errors = ['BLOCKED-HARDWARE']
    if 'BLOCKED-HARDWARE' not in errors:
        print('PASS-CE')
    if errors:
        raise SystemExit(' '.join(errors))
    print('READY')
