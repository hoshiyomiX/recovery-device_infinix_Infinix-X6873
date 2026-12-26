"""Replay a hash-locked patch series against disposable OrangeFox checkouts."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.fox_source import LOCKS, check_tracked, digest, git, load_locks


def checked(repo, head, expected):
    error = check_tracked(repo, head, expected)
    if error or git(repo, 'ls-files', '--others'):
        raise ValueError(f'{repo}: {error or "untracked files"}')


def replay(repo, patch, row):
    checked(repo, row['base_head'], row['before_diff'])
    result = subprocess.run(['git','-C',repo,'apply','--check','--verbose','--whitespace=nowarn','-'],
                            input=patch, capture_output=True, env={**os.environ,'LC_ALL':'C'})
    if result.returncode or b'offset' in result.stderr or b'fuzz' in result.stderr:
        raise ValueError('patch context: '+row['file'])
    subprocess.run(['git','-C',repo,'apply','--whitespace=nowarn','-'], input=patch, check=True)
    checked(repo, row['base_head'], row['after_diff'])


def run(mode, top, series, baseline):
    rows = json.loads(series.read_text())['patches']
    if not rows or mode not in ('check','apply','verify'):
        raise ValueError('empty or invalid series')
    final, patches = {}, {}
    for row in rows:
        project, name = row['project'], row['file']
        path = series.parent/name
        if (project not in baseline or (top/project).resolve() != top/project
                or not path.resolve().is_relative_to(series.parent.resolve())
                or path.resolve() != path.absolute() or name in patches or not row['purpose']):
            raise ValueError('invalid patch path or project')
        head, before = baseline[project]
        patch = path.read_bytes()
        if (head != row['base_head'] or final.get(project,before) != row['before_diff']
                or row['before_diff'] == row['after_diff'] or digest(patch) != row['sha256']
                or patch in patches.values()):
            raise ValueError('invalid patch state '+name)
        final[project] = row['after_diff']
        patches[name] = patch
    for project, after in final.items():
        head, before = baseline[project]
        checked(top/project, head, after if mode == 'verify' else before)
    if mode == 'verify':
        return final
    # Rehearse the full series before touching any source project.
    with tempfile.TemporaryDirectory() as tmp:
        for project in final:
            repo, copy = top/project, Path(tmp)/project
            git(top,'clone','--quiet','--shared','--no-checkout',str(repo),str(copy))
            git(copy,'checkout','--detach',baseline[project][0])
            delta = git(repo,'diff','HEAD','--binary','--no-ext-diff','--no-textconv')
            if delta:
                subprocess.run(['git','-C',copy,'apply','--whitespace=nowarn','-'],input=delta,check=True)
        for row in rows:
            replay(Path(tmp)/row['project'],patches[row['file']],row)
    if mode == 'apply':
        for row in rows:
            replay(top/row['project'],patches[row['file']],row)
    return final


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['check','apply','verify'])
    parser.add_argument('--top',required=True,type=Path)
    parser.add_argument('--series',required=True,type=Path)
    args = parser.parse_args()
    _, pins, dirty, _ = load_locks(LOCKS)
    baseline = {p:(head,dirty.get(p,digest(b''))) for p,head in pins.items()}
    print(json.dumps(run(args.mode,args.top.resolve(),args.series,baseline),sort_keys=True))
