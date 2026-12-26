"""Summarize this attempt without copying raw logs or environment values."""
import json
import os
from pathlib import Path


def public_report(audit, run):
    result = {k:run[k] for k in ('sha', 'attempt', 'run_id')}
    for stage in ('prepare', 'sync', 'verify'):
        if run.get(stage, 'success') != 'success':
            return dict(result, result='FAILED', first_failure=stage)
    expected = dict(projects=660, critical=32, external=2, sync_diffs=4, file_pins=1, errors=0)
    if (audit.get('baseline', {}).get('device_sha') != run['sha']
            or any(audit.get(k) != v for k,v in expected.items())):
        return dict(result, result='MISSING-EVIDENCE')
    return dict(result, result='PASS-SOURCE', marker='valid', compile='NOT-RUN', **expected)


if __name__ == '__main__':
    env = os.environ
    run = dict(sha=env['GITHUB_SHA'], attempt=env['GITHUB_RUN_ATTEMPT'], run_id=env['GITHUB_RUN_ID'],
               prepare=env['PREPARE'], sync=env['SYNC_RESULT'], verify=env['VERIFY'])
    work = Path(env['RUNNER_TEMP']) / f"fox14-{run['run_id']}-{run['attempt']}"
    path = work/'audit/source.json'
    report = public_report(json.loads(path.read_bytes()) if path.is_file() else {}, run)
    with open(env['GITHUB_STEP_SUMMARY'], 'a') as output:
        print('```json', json.dumps(report, indent=2), '```', sep='\n', file=output)
    if report['result'] != 'PASS-SOURCE':
        raise SystemExit(1)
