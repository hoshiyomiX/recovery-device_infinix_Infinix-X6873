"""Publish only bounded, typed evidence for the current dispatch."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys

if __package__:
    from .runner import (EXTRA_TOOLS, allocation_gap, allocation_limits, budget, cleaner_ok, preallocation_gap,
                        stage2b_budget, swap, unique_object, verification_gap)
else:
    from runner import (EXTRA_TOOLS, allocation_gap, allocation_limits, budget, cleaner_ok, preallocation_gap,
                        stage2b_budget, swap, unique_object, verification_gap)

STAGES = ('prepare','cleaner','capacity','sync','compile','inspect','swap_cleanup')
CHECKPOINTS = ('session','envsetup','device-env','manifest-root','stale-receipt','lunch',
               'product','release','variant','device','arch','product-out','receipt',
               'receipt-root','receipt-device','receipt-hash','checksum','source-recheck',
               'fox-flags','dependencies','stale-output','patched-source')
TEXT_FIELDS = ('phase','reason','checkpoint')
GRAPH_TARGETS = ('vendorbootimage','adbd','host_init_verifier','checkvintf','assemble_vintf')
PHASES = ('source','preflight','patch','lunch','capacity','soong','host-tools','graph','mka','postcheck')
PREALLOCATION_FAILURE = 'swap-preallocation-failed'
SAMPLES = ('before-setup','before-cleaner','swap-plan',PREALLOCATION_FAILURE,'swap-failed','swap-active',
           'before-sync','after-sync','before-soong','after-build')
MEASUREMENTS = ('ram_bytes','free_bytes','free_inodes','swap_bytes','available_bytes','swap_free_bytes','effective_swap_bytes')
LIMITS = ('memory_max_bytes','swap_max_bytes')
OPTIONAL = ('memory_current_bytes','swap_current_bytes','ram_headroom_bytes','swap_headroom_bytes')
PLAN = ('page_bytes','file_bytes','required_workspace_bytes','gap_bytes')
PLACEMENTS = ('existing','separate','workspace')
MNT_MEASURED = ('short-inodes','short-bytes','eligible')
MNT_STATUSES = MNT_MEASURED + ('not-needed','workspace-invalid','not-mounted','unsafe-parent',
                              'unsupported-mount','identity-changed','shared','workspace-backing-unverified',
                              'mnt-backing-unverified','probe-error')
RECLAIM_STATUSES = ('skipped','unmeasured','pending','failed','removed')
GATES = {'prepare':'before-setup','capacity':'before-sync','sync':'after-sync','compile':'before-soong'}
COUNTS = dict(projects=660,critical=32,external=2,sync_diffs=4,file_pins=1,errors=0)
IMAGES = ('intermediate','fragment','ramdisk','recovery')
HASHES = IMAGES + ('source_lock','series','platform_index','install_plan')


def number(value, maximum=2**63-1):
    return value if type(value) is int and 0 <= value <= maximum else None


def matches(value, pattern):
    return isinstance(value,str) and re.fullmatch(pattern,value) is not None


def measured(sample, *, plan=False):
    if not (isinstance(sample,dict) and all(number(sample.get(k)) is not None for k in MEASUREMENTS)
            and (plan or number(sample.get('cpu')))
            and all(k in sample and (sample[k] is None or number(sample[k]) is not None) for k in OPTIONAL)
            and all(k in sample and (sample[k] in (None,'max') or number(sample[k]) is not None) for k in LIMITS)):
        return False
    limit = number(sample['swap_max_bytes'])
    ram_limit = number(sample['memory_max_bytes'])
    total = sample['swap_bytes']
    return (sample['swap_free_bytes'] <= total and (ram_limit is None or sample['ram_bytes'] <= ram_limit)
            and sample['effective_swap_bytes'] == (total if limit is None else min(total,limit)))


def valid_gate(sample: object, name: str) -> bool:
    if not measured(sample):
        return False
    expected = budget(sample,'setup') if name=='before-setup' else stage2b_budget(sample,name)
    return (expected['ok'] and sample.get('ok') is True and sample.get('gap')=={} and sample.get('reason')==[]
            and number(sample.get('jobs'),4)==expected['jobs']
            and number(sample.get('required_bytes'))==expected['required_bytes']
            and sample.get('limits')==expected['limits'])


def valid_plan(plan):
    if not (measured(plan,plan=True) and all(number(plan.get(k)) is not None for k in PLAN)
            and plan.get('cleanup_required') is False and plan['gap_bytes']==0 and not preallocation_gap(plan)
            and plan.get('placement') in PLACEMENTS):
        return False
    try:
        size = swap.extra_file_bytes(plan['swap_bytes'],plan['page_bytes'])
    except ValueError:
        return False
    required = swap.BEFORE_SYNC + (size if plan['placement']=='workspace' else 0)
    return (plan['required_workspace_bytes']==required and (size==0)==(plan['placement']=='existing')
            and plan['file_bytes']==size)


def valid_swap(audit):
    plan, active = audit.get('swap-plan'), audit.get('swap-active')
    if 'swap-failed' in audit or PREALLOCATION_FAILURE in audit:
        return False
    if not (valid_plan(plan) and measured(active) and active.get('ok') is True
            and plan['placement']==active.get('placement') and plan['file_bytes']==number(active.get('file_bytes'))
            and (active['placement']!='separate' or number(active.get('separate_free_bytes')) is not None)
            and not verification_gap(active)):
        return False
    size = plan['file_bytes']
    total = plan['swap_bytes'] + (size-plan['page_bytes'] if size else 0)
    return all(audit[name]['swap_bytes']==total for name in ('swap-active','before-sync','after-sync','before-soong'))


def failed_allocation(audit):
    plan, sample = audit.get('swap-plan'), audit.get(PREALLOCATION_FAILURE)
    if (not sample or any(k in audit for k in ('swap-active','swap-failed','before-sync')) or not valid_plan(plan)
            or not measured(sample,plan=True) or sample.get('ok') is not False
            or plan['placement'] not in ('workspace','separate') or sample.get('placement')!=plan['placement']
            or number(sample.get('file_bytes'))!=plan['file_bytes'] or sample['swap_bytes']!=plan['swap_bytes']
            or sample.get('checkpoint') not in ('before-directory','before-file')):
        return None
    limits = allocation_limits(plan['placement'],plan['file_bytes'],sample['checkpoint'],sample['swap_max_bytes'])
    if (sample.get('limits')!=limits or any(number(sample['limits'][k]) is None or number(sample.get(k)) is None
                                           for k in limits)):
        return None
    gap = allocation_gap(sample,limits)
    if not gap:
        return None
    clean = public_sample(PREALLOCATION_FAILURE,sample)
    clean.update(placement=plan['placement'],file_bytes=plan['file_bytes'],checkpoint=sample['checkpoint'],
                 limits=limits,gap=gap)
    if plan['placement']=='separate':
        clean.update(separate_free_bytes=sample['separate_free_bytes'],separate_free_inodes=sample['separate_free_inodes'])
    return clean


def _change(before,after):
    delta = after-before if before is not None and after is not None else None
    return dict(before_bytes=before,after_bytes=after,delta_bytes=delta)


def public_reclaim(raw: object) -> dict | None:
    if not isinstance(raw,dict) or not isinstance(raw.get('items'),list) or len(raw['items'])>len(EXTRA_TOOLS):
        return None
    before, after = number(raw.get('before_bytes')), number(raw.get('after_bytes'))
    if before is None or 'after_bytes' not in raw or (raw['after_bytes'] is not None and after is None):
        return None
    items, seen = [], set()
    fields = ('estimated_bytes','before_bytes','after_bytes')
    for index,item in enumerate(raw['items']):
        if not isinstance(item,dict):
            return None
        name, status = item.get('id'), item.get('status')
        if (not isinstance(name,str) or name not in EXTRA_TOOLS or name in seen or status not in RECLAIM_STATUSES
                or any(k not in item or (item[k] is not None and number(item[k]) is None) for k in fields)):
            return None
        seen.add(name)
        estimate, start, end = (item[k] for k in fields)
        terminal = index==len(raw['items'])-1
        if status in ('pending','failed','removed'):
            if not estimate or start is None or (status=='pending' and end is not None):
                return None
            if (status!='removed' or end is None) and not terminal:
                return None
            if end is None:
                # In particular, pending journals still hold the previous measurement.
                after = None
            elif terminal and end!=after:
                return None
        elif end is not None or estimate==0:
            return None
        elif status=='unmeasured' and (estimate is not None or start is not None):
            return None
        elif status=='skipped' and terminal and start is not None and start!=after:
            # No removal followed the final check; both fields use that sample.
            return None
        items.append(dict(id=name,status=status,estimated_bytes=estimate,**_change(start,end)))
    return dict(items=items,**_change(before,after))


def public_sample(name,sample):
    if not isinstance(sample,dict):
        sample = {}
    clean = {k:number(sample.get(k)) for k in MEASUREMENTS+('cpu',)+LIMITS+OPTIONAL}
    gap = sample.get('gap',{})
    clean['gap'] = {k:number(gap[k]) for k in MEASUREMENTS+LIMITS if isinstance(gap,dict) and number(gap.get(k))}
    if name in ('swap-plan','swap-active','swap-failed','before-cleaner'):
        placement = sample.get('placement')
        clean['placement'] = placement if placement in PLACEMENTS+('blocked',) else None
        fields = ('file_bytes',) if name=='swap-failed' else PLAN
        clean.update({k:number(sample.get(k)) for k in fields if k in sample})
    if name=='swap-plan':
        status = sample.get('mnt_status')
        clean['mnt_status'] = status if status in MNT_STATUSES else None
        for key in ('mnt_free_bytes','mnt_free_inodes'):
            clean[key] = number(sample.get(key)) if status in MNT_MEASURED else None
        clean['gap'] = preallocation_gap(clean) if all(clean.get(k) is not None for k in PLAN) else {}
    if name=='swap-failed' or (name=='swap-active' and clean['placement']=='separate'):
        clean['separate_free_bytes'] = number(sample.get('separate_free_bytes'))
    if name=='swap-failed':
        valid = (sample.get('ok') is False and measured(sample) and clean['placement'] in PLACEMENTS
                 and (clean['placement']!='separate' or clean['separate_free_bytes'] is not None))
        clean['gap'] = verification_gap(clean) if valid else {}
    return clean


def capacity_summary(audit,checkpoint):
    plan = public_sample('swap-plan',audit.get('swap-plan',{}))
    active = public_sample('swap-active',audit.get('swap-active',{}))
    name = 'before-sync' if checkpoint=='capacity' else 'after-sync'
    sample = public_sample(name,audit.get(name,{}))
    preallocation = checkpoint=='capacity' and PREALLOCATION_FAILURE in audit
    if preallocation:
        sample = failed_allocation(audit) or public_sample(name,{})
    elif checkpoint=='capacity' and name not in audit:
        if 'swap-failed' in audit:
            sample = public_sample('swap-failed',audit['swap-failed'])
        elif 'swap-active' in audit:
            sample = active
        elif plan['placement']=='blocked':
            sample = plan
    row = {key:sample[key] for key in MEASUREMENTS+LIMITS+OPTIONAL+('cpu',)}
    if checkpoint=='capacity':
        row.update({key:plan[key] for key in ('mnt_status','mnt_free_bytes','mnt_free_inodes')})
        row['reclaim'] = public_reclaim(audit.get('reclaim'))
    gap = sample['gap'].get('free_bytes',sample.get('gap_bytes',0))
    separate = sample.get('separate_free_bytes')
    separate_inodes = sample.get('separate_free_inodes')
    swap_gap = None
    if sample['effective_swap_bytes'] is not None:
        # Before allocation, the planned supplemental file is not a shortfall.
        swap_gap = (sample['gap'].get('swap_max_bytes',0) if preallocation
                    else max(0,swap.TARGET-sample['effective_swap_bytes']))
    return dict(row,checkpoint=checkpoint,placement=active['placement'] or plan['placement'],
                file_bytes=active.get('file_bytes',plan.get('file_bytes')),
                gap_bytes=gap if sample['free_bytes'] is not None else None,
                separate_free_bytes=separate,separate_free_inodes=separate_inodes,
                separate_inode_gap=sample['gap'].get('separate_free_inodes',0) if separate_inodes is not None else None,
                separate_gap_bytes=sample['gap'].get('separate_free_bytes',0) if separate is not None else None,
                inode_gap=sample['gap'].get('free_inodes',0) if sample['free_inodes'] is not None else None,
                ram_gap_bytes=sample['gap'].get('ram_bytes',0) if sample['ram_bytes'] is not None else None,
                swap_gap_bytes=swap_gap)


def soong_errors(raw):
    pins = Path(__file__).resolve().parents[2]/'config/fox-14.1/source-pins-all.txt'
    projects = {row.split()[0] for row in pins.read_text().splitlines() if row.strip()}
    projects.add('device/infinix/Infinix-X6873')
    categories = ('undefined module','missing dependencies','missing variant','already defined',
                  'unrecognized property','unrecognized module type','does not exist','not visible',
                  'dependency cycle','not allowed','permission denied','no space left on device',
                  'out of memory','killed','panic:','ninja: error','bootstrap failed')
    errors = []
    for entry in raw.splitlines():
        text = re.sub(r'\x1b\[[0-9;]*m','',entry[:8192].decode(errors='replace'))
        lower = text.lower()
        if 'warning:' in lower and 'error:' not in lower:
            continue
        kind = ('soong-affinity-setup' if entry == b'error: soong-affinity-setup'
                else next((k for k in categories if k in lower),None))
        if not kind and 'error:' not in lower and '***' not in text:
            continue
        item = {'kind':kind.replace(' ','-') if kind else 'other'}
        dependency = re.search(r'undefined module "([A-Za-z0-9_+@./-]{1,200})"',text)
        if dependency:
            item['dependency_sha256'] = hashlib.sha256(dependency[1].encode()).hexdigest()
        match = re.search(r'(?:^|\s)([a-zA-Z0-9_./+@-]{1,512}\.(?:bp|mk)):(\d{1,7}):',text)
        if match:
            path = Path(match[1])
            project = next((str(p) for p in path.parents if str(p) in projects),None)
            if project and '..' not in path.parts:
                item.update(project=project,line=int(match[2]),file_sha256=hashlib.sha256(match[1].encode()).hexdigest())
        if item not in errors:
            errors.append(item)
        if len(errors)==12:
            break
    return errors


def public_report(audit, run):
    sha = run.get('sha')
    report = dict(schema=1, result='MISSING-EVIDENCE', reason='MISSING-EVIDENCE', first_failure=None,
                  phase=None, exit_code=None, product='twrp_X6873', lunch='twrp_X6873-ap2a-eng',
                  image_version=None, jobs=None, resource_samples={}, stage_seconds={}, source_counts=None,
                  image_status='NOT-RUN', compile='NOT-RUN', stock_input='index', effective_image='NOT-RUN',
                  hardware='NOT-RUN', **{key+'_sha256':None for key in HASHES})
    if not (matches(sha,'[0-9a-f]{40}') and matches(run.get('run_id'),'[1-9][0-9]{0,19}') and run.get('attempt')=='1'):
        return report
    report.update(device_sha=sha,run_id=run['run_id'],attempt='1',reclaim=public_reclaim(audit.get('reclaim')))
    for name in SAMPLES:
        if name==PREALLOCATION_FAILURE:
            failed = failed_allocation(audit)
            if failed:
                report['resource_samples'][name] = failed
            continue
        sample = audit.get(name,{})
        if not isinstance(sample,dict) or not sample:
            continue
        report['resource_samples'][name] = public_sample(name,sample)
        if matches(sample.get('image_version'),r'[0-9.]{1,32}'):
            report['image_version'] = sample['image_version']
        if name in ('after-sync','before-soong') and number(sample.get('jobs'),4):
            report['jobs'] = min(report['jobs'] or 4,sample['jobs'])
    cleanup = run.get('swap_cleanup')
    report['swap_cleanup'] = cleanup if cleanup in ('success','failure','skipped','cancelled') else None
    driver_ok = True
    for stage in STAGES:
        outcome = run.get(stage)
        if stage=='cleaner':
            report['stage_seconds'][stage] = None
            observation = audit.get('before-cleaner')
            required = observation.get('cleaner_required') if isinstance(observation,dict) else None
            if cleaner_ok(required,outcome):
                continue
            # A missing handoff is secondary if a driver actually failed.
            if outcome!='failure' and any(run.get(s)=='failure' for s in STAGES):
                continue
            report.update(first_failure=stage,phase=stage)
            if required is True and outcome=='failure':
                report.update(result='FAILED',reason='CLEANUP')
            return report
        timing = audit.get(stage+'-time',{})
        if not isinstance(timing,dict):
            timing = {}
        report['stage_seconds'][stage] = number(timing.get('seconds'),86400)
        code = number(timing.get('code'),255)
        if code!=0 or report['stage_seconds'][stage] is None:
            driver_ok = False
        if outcome!='success':
            phase = audit.get('phase') if stage=='compile' else stage
            report.update(first_failure=stage,exit_code=code,phase=phase if phase in PHASES+STAGES else None)
            if outcome=='failure':
                if phase=='soong' and audit.get('soong_log'):
                    report['soong_errors'] = soong_errors(audit['soong_log'])
                if phase in ('preflight','lunch') and audit.get('checkpoint') in CHECKPOINTS:
                    report['checkpoint'] = audit['checkpoint']
                if phase=='graph' and audit.get('checkpoint') in GRAPH_TARGETS:
                    report['checkpoint'] = audit['checkpoint']
                reason = {'source':'SOURCE-DRIFT','preflight':'PREFLIGHT','patch':'PATCH',
                          'graph':'BUILD-GRAPH'}.get(report['phase'],stage.upper())
                if stage=='prepare' and audit.get('reason') in ('BLOCKED-STOCK-INPUT','MISSING-DEPENDENCY'):
                    reason = audit['reason']
                if stage=='sync' and audit.get('reason')=='AFTER-SYNC':
                    reason = 'MISSING-EVIDENCE'
                if stage=='capacity' or (stage=='compile' and phase=='capacity'):
                    reason = 'SWAP-SETUP' if stage=='capacity' and audit.get('reason')=='SWAP-SETUP' else 'MISSING-EVIDENCE'
                if stage=='capacity':
                    plan = report['resource_samples'].get('swap-plan',{})
                    if PREALLOCATION_FAILURE in audit or 'swap-failed' in audit:
                        key = PREALLOCATION_FAILURE if PREALLOCATION_FAILURE in audit else 'swap-failed'
                        failed = report['resource_samples'].get(key,{})
                        reason = 'BLOCKED-CAPACITY' if failed.get('gap') else 'MISSING-EVIDENCE'
                    elif plan.get('placement')=='blocked':
                        reason = 'BLOCKED-CAPACITY' if plan['gap'] else 'MISSING-EVIDENCE'
                if report['resource_samples'].get(GATES.get(stage),{}).get('gap'):
                    reason = 'BLOCKED-CAPACITY'
                if stage=='capacity' and audit.get('reason')=='EXTRA-CLEANUP':
                    reason = 'EXTRA-CLEANUP'
                if code==137:
                    reason = 'KILLED'
                report.update(reason=reason,result='FAILED')
            return report
    # Evidence gaps must not hide a native driver failure. Cleanup and output
    # can change disk usage, so only the four driver gates require headroom.
    if not driver_ok or not measured(audit.get('before-cleaner')) or not measured(audit.get('after-build')):
        return report
    if not all(valid_gate(audit.get(name),name) for name in GATES.values()) or not valid_swap(audit):
        return report
    source, build, inspection = (audit.get(k,{}) for k in ('source','build','inspection'))
    if not (isinstance(source.get('baseline'),dict) and source['baseline'].get('device_sha')==sha
            and all(number(source.get(k))==v for k,v in COUNTS.items())):
        return report
    report['source_counts'] = COUNTS.copy()
    if not (build.get('device_commit')==inspection.get('device_sha')==sha
            and build.get('status')=='COMPILED-UNREVIEWED' and inspection.get('result')=='PASS-CI-BUILD'
            and build.get('stock_input')==inspection.get('stock_input')=='index'
            and inspection.get('hardware')==inspection.get('effective_image')=='NOT-RUN'):
        return report
    for name in HASHES:
        key = name+'_sha256'
        value = build.get(key)
        if not matches(value,'[0-9a-f]{64}') or (name in IMAGES and inspection.get(key)!=value):
            return report
        report[key] = value
    report.update(result='PASS-CI-BUILD',reason=None,compile='COMPILED-UNREVIEWED',
                  image_status='INTERMEDIATE-NOT-FLASHABLE',exit_code=0)
    return report


def load_audit(root):
    audit = {}
    source_hash = None
    for name in SAMPLES + tuple(s+'-time' for s in STAGES) + ('source','build','inspection','reclaim') + TEXT_FIELDS:
        path = root/(name if name in TEXT_FIELDS else name+'.json')
        try:
            if path.resolve()!=path.absolute() or not path.is_file() or path.stat().st_size>2**20:
                continue
            raw = path.read_bytes()
            if name in TEXT_FIELDS:
                audit[name] = raw.decode().strip()
                continue
            strict = name in ('before-cleaner','reclaim','swap-plan')
            data = json.loads(raw,object_pairs_hook=unique_object if strict else None)
            if isinstance(data,dict):
                audit[name] = data
            if name=='source':
                source_hash = hashlib.sha256(raw).hexdigest()
        except (OSError,ValueError,RecursionError,RuntimeError):
            continue
    if audit.get('phase')=='soong':
        log = root/'soong.log'
        try:
            if log.resolve()==log.absolute() and log.is_file():
                with log.open('rb') as stream:
                    audit['soong_log'] = stream.read(8<<20)
        except (OSError,RuntimeError):
            pass
    if 'source' in audit and audit.get('build',{}).get('source_lock_sha256')!=source_hash:
        audit.pop('build',None)
    return audit


def main(env):
    run = dict(sha=env['GITHUB_SHA'],attempt=env['GITHUB_RUN_ATTEMPT'],run_id=env['GITHUB_RUN_ID'],
               prepare=env['PREPARE'],cleaner=env.get('CLEANER'),capacity=env.get('CAPACITY'),
               sync=env['SYNC_RESULT'],compile=env['COMPILE'],inspect=env['INSPECT'],
               swap_cleanup=env.get('SWAP_CLEANUP'))
    if not matches(run['run_id'],'[1-9][0-9]{0,19}') or run['attempt']!='1':
        return 1
    work = Path(env['RUNNER_TEMP'])/f"fox14-{run['run_id']}-{run['attempt']}"
    if work.resolve()!=work.absolute() or not work.is_dir():
        return 1
    report = public_report(load_audit(work/'audit'),run)
    data = json.dumps(report,indent=2,allow_nan=False)+'\n'
    public = work/'public'
    public.mkdir(mode=0o700)
    with (public/'report.json').open('x') as stream:
        stream.write(data)
    if not 0 < (public/'report.json').stat().st_size <= 2**20:
        return 1
    with open(env['GITHUB_STEP_SUMMARY'],'a') as stream:
        print('```json\n'+data+'```',file=stream)
    with open(env['GITHUB_OUTPUT'],'a') as stream:
        print('report_ready=true',file=stream)
    return int(report['result']!='PASS-CI-BUILD')


if __name__=='__main__':
    if len(sys.argv)==4 and sys.argv[1]=='--summary' and sys.argv[3] in ('capacity','after-sync'):
        print(json.dumps(capacity_summary(load_audit(Path(sys.argv[2])),sys.argv[3]),allow_nan=False))
    else:
        raise SystemExit(main(os.environ))
