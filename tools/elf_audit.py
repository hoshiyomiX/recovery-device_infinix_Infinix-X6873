"""Static ELF evidence. Provider paths are explicit, never inferred from a global symbol pool."""
from collections import deque
import argparse
import json
import os
from pathlib import Path
import re
import struct
import subprocess

from tools.stock_image import digest, require


def inspect(file, executable):
    data = file.read_bytes()
    require(data[:6] == b'\x7fELF\x02\x01' and data[16:20] == b'\x03\0\xb7\0',
            'expected AArch64 ELF64 DYN: '+str(file))
    text = subprocess.check_output(['readelf', '-W', '-S', '-l', '-d', '--dyn-syms', '-V', file],
                                   text=True, env=dict(os.environ, LC_ALL='C'))
    needed = re.findall(r'\(NEEDED\).*?\[(.*?)\]', text)
    sonames = re.findall(r'\(SONAME\).*?\[(.*?)\]', text)
    require(not sonames or sonames == [file.name], 'SONAME '+str(file))
    interp = re.findall(r'Requesting program interpreter: ([^\]]+)', text)
    if executable:
        require(file.stat().st_mode & 0o111 and interp in (['/system/bin/linker64'],
                ['/system/bin/bootstrap/linker64']), 'interpreter/mode '+str(file))
    imports, weak, exports, versions = [], [], [], {}
    # libc and libdl both use LIBC. Bind by .dynsym index through .gnu.version.
    section = re.search(r'\]\s+\.gnu\.version\s+\S+\s+\w+\s+(\w+)\s+(\w+)', text)
    indices, needs = {}, {}
    provider = None
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 8 and fields[0].endswith(':') and fields[0][:-1].isdigit():
            bind, visibility, index, name = fields[4:8]
            if bind not in ('GLOBAL', 'WEAK'):
                continue
            if index == 'UND':
                (weak if bind == 'WEAK' else imports).append(name)
                if '@' in name:
                    offset = 2 * int(fields[0][:-1])
                    require(section and offset+2 <= int(section[2],16), 'versym '+name)
                    indices[name] = struct.unpack_from('<H', data, int(section[1],16)+offset)[0] & 0x7fff
            elif visibility in ('DEFAULT', 'PROTECTED'):
                exports.append(name)
        if 'File:' in fields:
            provider = fields[fields.index('File:')+1]
        if provider and 'Name:' in fields and 'Version:' in fields:
            version = fields[fields.index('Name:')+1]
            key = int(fields[fields.index('Version:')+1])
            require(provider in needed and key not in needs, 'version provider '+version)
            needs[key] = (version, provider)
    for name, key in indices.items():
        require(key in needs and needs[key][0] == name.partition('@')[2], 'version '+name)
        versions[name] = needs[key][1]
    require(imports or exports or weak, 'no dynamic symbols '+str(file))
    return dict(sha256=digest(data), needed=needed, soname=sonames[0] if sonames else None,
                interpreter=interp[0] if interp else None, imports=imports, weak=weak,
                exports=exports, versions=versions)


def trace_service(service, graph, paths):
    queue = deque([service])
    seen, missing, exports = set(), set(), {}
    while queue:
        path = queue.popleft()
        if path in seen:
            continue
        seen.add(path)
        for name in graph[path]['needed']:
            target = paths.get((path, name))
            if target is None:
                missing.add(name)
            else:
                queue.append(target)
        for symbol in graph[path]['exports']:
            exports.setdefault(symbol.replace('@@', '@'), []).append(path)
            if '@@' in symbol:
                exports.setdefault(symbol.split('@')[0], []).append(path)

    def resolve(path, symbol):
        candidates = exports.get(symbol, [])
        if '@' in symbol:
            provider = paths.get((path, graph[path]['versions'].get(symbol)))
            return provider if provider in candidates else None
        return candidates[0] if candidates else None

    result = dict(interpreter=graph[service]['interpreter'], missing=sorted(missing),
                  closure=sorted(seen), dependencies={}, dlopen=[])
    for path in sorted(seen):
        node = graph[path]
        matches = {s:resolve(path, s) for s in node['imports']}
        unresolved = sorted(s for s,p in matches.items() if not p)
        weak = sorted(s for s in node['weak'] if not resolve(path, s))
        if any(s.partition('@')[0] in ('dlopen','android_dlopen_ext','dlsym')
               for s in node['imports'] + node['weak']):
            result['dlopen'].append(path)
        if path == service:
            result.update(resolved={s:p for s,p in matches.items() if p},
                          unresolved=unresolved, weak=weak)
        else:
            result['dependencies'][path] = dict(unresolved=unresolved, weak=weak)
    return result


def check_service(root, service, directories):
    """Check one reviewed search scope on an extracted, merged recovery root."""
    require(root.is_dir() and root == root.resolve() and root != Path('/'), 'root')

    def local(relative):
        path = Path(relative)
        require(not path.is_absolute() and '..' not in path.parts, 'relative path')
        target = root
        for part in path.parts:
            target = target/part
            require(not target.is_symlink(), 'symlink '+relative)
        return target

    binary = inspect(local(service), True)
    linker = binary['interpreter'].lstrip('/')
    # Only the reviewed bootstrap alias may redirect to the normal linker.
    if linker == 'system/bin/bootstrap/linker64':
        alias = local('system/bin/bootstrap')/'linker64'
        if alias.is_symlink():
            require(str(alias.readlink()) in ('../linker64','/system/bin/linker64'), 'bootstrap alias')
            linker = 'system/bin/linker64'
    interpreter = local(linker)
    require(interpreter.is_file() and interpreter.stat().st_mode & 0o111, 'linker mode')
    loader = inspect(interpreter, False)
    graph, paths = {service:binary}, {}
    queue = deque([service])
    while queue:
        path = queue.popleft()
        for name in graph[path]['needed']:
            require(name == Path(name).name and name.endswith('.so'), 'needed '+name)
            candidates = [d+'/'+name for d in directories if local(d+'/'+name).is_file()]
            require(candidates, 'missing '+name+' for '+path)
            require(len(candidates) == 1, 'ambiguous '+name)
            target = paths[path,name] = candidates[0]
            if target not in graph:
                node = inspect(local(target), False)
                require(node['soname'] == name, 'provider SONAME '+target)
                graph[target] = node
                queue.append(target)
    report = trace_service(service, graph, paths)
    for path, evidence in [(service,report), *report['dependencies'].items()]:
        require(not evidence['unresolved'], 'unresolved '+path+': '+', '.join(evidence['unresolved']))
    report['files'] = {p:n['sha256'] for p,n in graph.items()}
    report['files'][linker] = loader['sha256']
    report['scope'] = directories
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--service', required=True)
    parser.add_argument('--lib-dir', action='append', required=True)
    args = parser.parse_args()
    print(json.dumps(check_service(args.root, args.service, args.lib_dir), indent=2))
