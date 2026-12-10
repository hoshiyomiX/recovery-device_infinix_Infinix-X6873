#!/usr/bin/env python3
"""Static checks for the recovery overlay, not a replacement for Android init.

Property simulation evaluates direct start actions only. It does not emulate
the init event queue, class starts, SELinux, linker namespaces or service health.
"""
import argparse
import json
from pathlib import Path
import re
import shlex


def logical_lines(text):
    pending, start = '', 0
    for number, raw in enumerate(text.splitlines(), 1):
        if not pending: start = number
        if raw.rstrip().endswith('\\'):
            pending += raw.rstrip()[:-1] + ' '
            continue
        yield start, pending + raw
        pending = ''
    if pending: raise ValueError(f'line {start}: unterminated continuation')


def parse_init(text, filename):
    result = {'services': {}, 'actions': [], 'imports': [], 'errors': []}
    section = None
    try:
        for number, line in logical_lines(text):
            try: words = shlex.split(line, comments=True)
            except ValueError as e:
                result['errors'].append(f'{filename}:{number}: {e}')
                continue
            if not words: continue
            location = f'{filename}:{number}'
            if words[0] == 'import':
                if len(words) != 2: result['errors'].append(location + ': invalid import')
                else: result['imports'].append({'path': words[1], 'location': location})
                section = None
            elif words[0] == 'service':
                if len(words) < 3:
                    result['errors'].append(location + ': invalid service')
                    section = None
                    continue
                name = words[1]
                if name in result['services']: result['errors'].append(location + ': duplicate service ' + name)
                section = {'name': name, 'argv': words[2:], 'disabled': False, 'options': [], 'location': location}
                result['services'][name] = section
            elif words[0] == 'on':
                section = {'trigger': words[1:], 'commands': [], 'location': location}
                result['actions'].append(section)
            elif section is None:
                result['errors'].append(location + ': directive outside section: ' + words[0])
            elif 'argv' in section:
                section['options'].append(words)
                if words[0] == 'disabled': section['disabled'] = True
                if words[0] == 'interface':
                    aidl = len(words) == 3 and words[1] == 'aidl' and re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+/[\w.-]+', words[2])
                    hidl = len(words) == 3 and re.fullmatch(r'[\w.]+@\d+\.\d+::I\w+', words[1])
                    if not (aidl or hidl): result['errors'].append(location + ': invalid interface declaration')
            else:
                section['commands'].append(words)
                if words[0] == 'chmod' and (len(words) != 3 or not re.fullmatch(r'0?[0-7]{3,4}', words[1])):
                    result['errors'].append(location + ': chmod requires a numeric octal mode')
    except ValueError as e: result['errors'].append(filename + ': ' + str(e))
    return result


def analyze(files, external_services):
    result = {'files': sorted(files), 'services': {}, 'actions': [], 'imports': [], 'errors': [],
              'external_services': sorted(external_services)}
    for filename, text in sorted(files.items()):
        parsed = parse_init(text, filename)
        result['errors'] += parsed['errors']
        result['actions'] += parsed['actions']
        result['imports'] += parsed['imports']
        for name, service in parsed['services'].items():
            if name in result['services']:
                result['errors'].append(service['location'] + ': duplicate service ' + name)
            result['services'][name] = service
    for action in result['actions']:
        for words in action['commands']:
            if words[0] in ('start', 'stop', 'restart', 'exec_start') and len(words) == 2:
                if words[1] not in result['services'] and words[1] not in external_services:
                    result['errors'].append(action['location'] + ': undefined service ' + words[1])
    return result


def starts_for(report, properties):
    starts = []
    for action in report['actions']:
        terms = [w for w in action['trigger'] if w != '&&']
        if not terms or any(not w.startswith('property:') for w in terms): continue
        matches = True
        for term in terms:
            name, sep, value = term.removeprefix('property:').partition('=')
            if not sep or name not in properties or (value != '*' and properties[name] != value): matches = False
        if matches: starts += [words[1] for words in action['commands'] if words[0] in ('start', 'exec_start') and len(words) == 2]
    return starts


def validate_tree(repo):
    root = repo / 'recovery/root'
    files = {str(p.relative_to(root)): p.read_text() for p in root.rglob('*.rc') if p.name != 'ueventd.rc'}
    report = analyze(files, {'adbd', 'fastbootd', 'vold', 'servicemanager', 'hwservicemanager'})
    report['ueventd_files'] = []
    report['build_inputs'] = ['Android init imports init.recovery.${ro.hardware}.rc and init.recovery.usb.rc',
        'adbd, fastbootd, vold and binder service managers are provided by the selected recovery source',
        'Run host_init_verifier and inspect the generated ramdisk; this static subset cannot prove boot or decryption']
    for imp in report['imports']:
        if '${' not in imp['path'] and not (root / imp['path'].lstrip('/')).exists():
            report['errors'].append(imp['location'] + ': missing overlay import ' + imp['path'])
    for p in sorted(root.rglob('ueventd.rc')):
        report['ueventd_files'].append(str(p.relative_to(root)))
        for number, line in logical_lines(p.read_text()):
            words = shlex.split(line, comments=True)
            if not words or words[0] == 'import': continue
            if words[0] in ('firmware_directories', 'uevent_socket_rcvbuf_size', 'subsystem', 'devname', 'dirname'): continue
            mode = 2 if words[0].startswith('/sys/') else 1
            if len(words) <= mode or not re.fullmatch(r'0?[0-7]{3,4}', words[mode]):
                report['errors'].append(f'{p.relative_to(root)}:{number}: invalid ueventd rule')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = validate_tree(args.repo)
    if args.output: args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + '\n')
    print(json.dumps({'init_files': report['files'], 'ueventd_files': report['ueventd_files'],
                      'services': sorted(report['services']), 'errors': report['errors']}, indent=2))
    raise SystemExit(bool(report['errors']))


if __name__ == '__main__': main()
