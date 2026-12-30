import json
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from tools.ci.report import capacity_summary, public_report, main, load_audit
from tools.ci.runner import budget, stage2b_budget


class ReportTests(unittest.TestCase):
    def test_soong_affinity_marker_is_exact(self):
        failed = dict(self.run_info,compile='failure',inspect='skipped')
        audit = {**self.audit,'phase':'soong','compile-time':{'code':125}}
        for suffix, kind in [(b'', 'soong-affinity-setup'), (b' PRIVATE', 'other')]:
            audit['soong_log'] = b'error: soong-affinity-setup'+suffix+b'\n'
            report = public_report(audit,failed)
            self.assertEqual((report['phase'],report['exit_code']), ('soong',125))
            self.assertEqual(report['soong_errors'], [{'kind':kind}])

    def test_soong_diagnostics_are_bounded_and_private(self):
        failed = dict(self.run_info,compile='failure',inspect='skipped')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'phase').write_text('soong\n')
            log = root/'soong.log'
            path = 'bootable/recovery/PRIVATE/Android.bp'
            log.write_text('warning: PRIVATE does not exist\nFAILED: PRIVATE\n'+''.join(
                f'\033[31merror: {path}:{i}:1: "PRIVATE" depends on undefined module "PRIVATE".\033[0m\n'
                for i in range(1,30)))
            audit = {**self.audit,**load_audit(root)}
            report = public_report(audit,failed)
            errors = report.get('soong_errors',[])
            self.assertEqual(len(errors),12)
            self.assertEqual(errors[0],dict(kind='undefined-module',project='bootable/recovery',line=1,
                                           file_sha256=hashlib.sha256(path.encode()).hexdigest(),
                                           dependency_sha256=hashlib.sha256(b'PRIVATE').hexdigest()))
            self.assertNotIn('PRIVATE',json.dumps(report))
            self.assertNotIn('soong_errors',public_report(dict(audit,phase='lunch'),failed))
            self.assertNotIn('soong_errors',public_report(audit,self.run_info))
            log.rename(root/'private')
            log.symlink_to(root/'private')
            self.assertNotIn('soong_errors',public_report({**self.audit,**load_audit(root)},failed))

    def setUp(self):
        sha = 'a'*40
        self.run_info = dict(sha=sha,run_id='42',attempt='1',prepare='success',sync='success',compile='success',inspect='success')
        self.run_info.update(cleaner='success',capacity='success',swap_cleanup='success')
        source = dict(projects=660,critical=32,external=2,sync_diffs=4,file_pins=1,errors=0,baseline=dict(device_sha=sha))
        hashes = {k+'_sha256':'b'*64 for k in ('intermediate','fragment','ramdisk','recovery')}
        self.audit = dict(source=source,build=dict(device_commit=sha,status='COMPILED-UNREVIEWED',stock_input='index',
            series_sha256='a'*64,source_lock_sha256='a'*64,platform_index_sha256='a'*64,install_plan_sha256='a'*64,**hashes),
            inspection=dict(device_sha=sha,result='PASS-CI-BUILD',stock_input='index',effective_image='NOT-RUN',hardware='NOT-RUN',**hashes))

        memory = dict(ram_bytes=12<<30, available_bytes=4<<30, memory_max_bytes='max',
                      memory_current_bytes=None, ram_headroom_bytes=4<<30, swap_bytes=12<<30,
                      effective_swap_bytes=12<<30, swap_free_bytes=10<<30, swap_max_bytes='max',
                      swap_current_bytes=None, swap_headroom_bytes=10<<30)
        self.audit['swap-plan'] = dict(memory,placement='existing',file_bytes=0,page_bytes=4096,
            free_bytes=111<<30,free_inodes=2000000,required_workspace_bytes=110<<30,gap_bytes=0,cleanup_required=False)
        self.audit['swap-active'] = dict(memory,placement='existing',file_bytes=0,ok=True,
                                         free_bytes=111<<30,free_inodes=1999999,cpu=4)
        for name, phase, free, inodes, cpu in [
                ('before-setup','setup',60<<30,1000000,4),
                ('before-cleaner','build',109186637824,1000000,4),
                ('before-sync','build',110<<30,1000000,4),
                ('after-sync','post-sync',29<<30,300000,4),
                ('before-soong','post-sync',28<<30,300000,2),
                ('after-build','post-sync',1,300000,1)]:
            sample = dict(memory,cpu=cpu,free_bytes=free,free_inodes=inodes)
            result = (stage2b_budget(sample,name) if name in ('before-sync','after-sync','before-soong')
                      else budget(sample,phase))
            self.audit[name] = dict(sample,**result)
        self.audit['before-cleaner'].update(cleaner_required=True,folders='/opt/hostedtoolcache/CodeQL PRIVATE-SENTINEL')
        for stage in ('prepare','capacity','sync','compile','inspect','swap_cleanup'):
            self.audit[stage+'-time'] = dict(code=0,seconds=1)

    def test_success_requires_post_sync_evidence(self):
        for name in ('after-sync','before-soong'):
            for change in [None, dict(free_bytes=1), dict(ok=False), dict(gap={'free_bytes':1}),
                           dict(jobs=None), dict(cpu=True), dict(jobs=5), dict(jobs=1),
                           dict(reason=['free_bytes']), dict(ok=1), dict(swap_bytes=-1)]:
                with self.subTest(name=name,change=change):
                    audit = self.audit.copy()
                    sample = audit.pop(name)
                    if change is not None:
                        audit[name] = dict(sample,**change)
                    self.assertEqual(public_report(audit,self.run_info)['result'],'MISSING-EVIDENCE')

    def test_success_requires_complete_measurements(self):
        for name, key in [('before-setup','ram_bytes'), ('before-cleaner','free_bytes'),
                          ('before-sync','swap_bytes'), ('after-sync','ok'), ('before-soong','gap'),
                          ('before-sync','reason'), ('after-build','free_inodes'), ('after-build',None)]:
            with self.subTest(name=name,key=key):
                audit = self.audit.copy()
                sample = audit.pop(name).copy()
                if key:
                    del sample[key]
                    audit[name] = sample
                self.assertEqual(public_report(audit,self.run_info)['result'],'MISSING-EVIDENCE')

    def test_success_requires_observed_exit(self):
        for stage in ('prepare','capacity','sync','compile','inspect','swap_cleanup'):
            for timing in [None, dict(seconds=1), dict(code=0), dict(code=False,seconds=1),
                           dict(code=0,seconds=True), dict(code=0,seconds=-1),
                           dict(code=0,seconds=86401), dict(code=1,seconds=1)]:
                with self.subTest(stage=stage,timing=timing):
                    audit = {**self.audit,stage+'-time':timing}
                    self.assertEqual(public_report(audit,self.run_info)['result'],'MISSING-EVIDENCE')

    def test_compiler_jobs_use_lower_post_sync_budget_only(self):
        self.audit['prepare-time']['seconds'] = 0
        self.audit['compile-time']['seconds'] = 86400
        for first, second in [(3,2),(2,3)]:
            with self.subTest(first=first,second=second):
                self.audit['after-sync'].update(cpu=first,jobs=first)
                self.audit['before-soong'].update(cpu=second,jobs=second)
                report = public_report(self.audit,self.run_info)
                self.assertEqual((report['result'],report['jobs']),('PASS-CI-BUILD',2))

    def test_first_failure_survives_missing_later_samples(self):
        run = dict(self.run_info,compile='failure',inspect='skipped',swap_cleanup='failure')
        audit = dict(self.audit,phase='soong')
        audit['compile-time'] = dict(code=143,seconds=42)
        for key in ('after-build','inspect-time','before-soong','before-sync','before-cleaner',
                    'swap-plan','swap-active','swap_cleanup-time'):
            del audit[key]
            with self.subTest(missing=key):
                r = public_report(audit,run)
                self.assertEqual((r['result'],r['first_failure'],r['phase'],r['exit_code'],r['reason']),
                                 ('FAILED','compile','soong',143,'COMPILE'))

    def test_cleaner_outcomes(self):
        passed = ('PASS-CI-BUILD', None, None)
        missing = ('MISSING-EVIDENCE', 'cleaner', 'MISSING-EVIDENCE')
        blocked = ('FAILED', 'capacity', 'BLOCKED-CAPACITY')
        for required, outcome, expected in [
                (True,'success',passed), (False,'skipped',passed),
                (True,'failure',('FAILED','cleaner','CLEANUP')), (True,'skipped',missing),
                (False,'success',missing), (True,'',missing), (1,'success',missing),
                (True,'success',blocked), (False,'skipped',blocked)]:
            with self.subTest(required=required,outcome=outcome,expected=expected):
                run = dict(self.run_info,cleaner=outcome)
                audit = self.audit.copy()
                audit['before-cleaner'] = dict(audit['before-cleaner'],cleaner_required=required)
                if expected != passed:
                    run.update(sync='skipped',compile='skipped',inspect='skipped',capacity='skipped')
                if expected == blocked:
                    run.update(capacity='failure')
                    audit['before-sync'] = dict(audit['before-sync'],free_bytes=109186637824,gap={'free_bytes':7851220992})
                r = public_report(audit,run)
                self.assertEqual((r['result'], r['first_failure'], r['reason']), expected)
                self.assertIsNone(r['stage_seconds']['cleaner'])
                self.assertNotIn('/opt/hostedtoolcache', json.dumps(r))
                self.assertNotIn('PRIVATE-SENTINEL', json.dumps(r))

    def test_duplicate_cleaner_handoff_cannot_certify_success(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        audit = self.audit.copy()
        sample = audit.pop('before-cleaner')
        for required, outcome in ((True,'success'), (False,'skipped')):
            with self.subTest(outcome=outcome):
                run = dict(self.run_info,cleaner=outcome)
                valid = json.dumps(dict(sample,cleaner_required=required))
                path = root/'before-cleaner.json'
                path.write_text(valid)
                self.assertEqual(public_report({**audit,**load_audit(root)},run)['result'],'PASS-CI-BUILD')
                path.write_text('{"cleaner_required":'+json.dumps(not required)+','+valid[1:])
                report = public_report({**audit,**load_audit(root)},run)
                self.assertEqual((report['result'],report['first_failure']),('MISSING-EVIDENCE','cleaner'))

    def test_old_gap_does_not_mask_failure(self):
        for stage, expected in [('compile',('FAILED','compile','BUILD-GRAPH')),
                                ('prepare',('FAILED','prepare','MISSING-DEPENDENCY'))]:
            run = dict(self.run_info,inspect='skipped',compile='failure')
            if stage == 'prepare':
                run.update(prepare='failure',cleaner='skipped',capacity='skipped',sync='skipped',compile='skipped')
            r = public_report(dict(self.audit,phase='graph',reason='MISSING-DEPENDENCY'),run)
            self.assertEqual((r['result'], r['first_failure'], r['reason']), expected)

    def test_success_requires_final_measurement(self):
        final = self.audit.pop('before-sync')
        self.assertEqual(public_report(self.audit,self.run_info)['result'],'MISSING-EVIDENCE')
        for sample in [[], {}, dict(final,cpu=True), dict(final,free_bytes='117037858816'),
                       dict(final,swap_bytes=False),dict(final,reason=['free_bytes']),
                       dict(final,free_bytes=(109<<30)-1,ok=True),dict(final,free_inodes=999999),
                       dict(final,ram_bytes=(12<<30)-1),dict(final,gap={'free_bytes':1})]:
            r = public_report({**self.audit,'before-sync':sample},self.run_info)
            self.assertEqual(r['result'], 'MISSING-EVIDENCE')

    def test_preflight_checkpoint_is_bounded(self):
        failed = dict(self.run_info,compile='failure',inspect='skipped')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for value,expected in [('lunch','lunch'),('lunch\nPRIVATE',None)]:
                (root/'checkpoint').write_text(value+'\n')
                audit = dict(self.audit,phase='preflight',**load_audit(root))
                report = public_report(audit,failed)
                self.assertEqual(report.get('checkpoint'),expected)
                self.assertEqual(report['reason'],'PREFLIGHT')
                self.assertEqual(public_report(dict(audit,phase='lunch'),failed).get('checkpoint'),expected)
                self.assertNotIn('PRIVATE',json.dumps(report))
                self.assertNotIn('checkpoint',public_report(dict(audit,phase='graph'),failed))

    def test_graph_checkpoint_is_target_only(self):
        failed = dict(self.run_info,compile='failure',inspect='skipped')
        for name,expected in [('adbd','adbd'),('lunch',None),('adbd PRIVATE',None)]:
            report = public_report(dict(self.audit,phase='graph',checkpoint=name),failed)
            self.assertEqual(report.get('checkpoint'),expected)
            self.assertEqual(report['reason'],'BUILD-GRAPH')

    def test_missing_evidence(self):
        self.assertEqual(public_report(self.audit,self.run_info)['result'],'PASS-CI-BUILD')
        for name in ('source','build','inspection'):
            self.assertEqual(public_report({**self.audit,name:{}},self.run_info)['result'],'MISSING-EVIDENCE')
        self.audit['inspection']['fragment_sha256']='0'*64
        self.assertEqual(public_report(self.audit,self.run_info)['result'],'MISSING-EVIDENCE')

    def test_failed_stage_wins(self):
        report = public_report(self.audit,dict(self.run_info,compile='failure',inspect='skipped'))
        self.assertEqual(report['first_failure'],'compile')
        self.assertNotEqual(report['result'],'PASS-CI-BUILD')
        failed = dict(self.run_info,compile='failure',inspect='skipped')
        self.assertEqual(public_report(dict(self.audit,phase='graph'),failed)['reason'],'BUILD-GRAPH')
        self.assertEqual(public_report({**self.audit,'compile-time':{'code':137}},failed)['reason'],'KILLED')
        for changes in [dict(attempt='2'),dict(sha='b'*40),dict(sync='skipped'),dict(inspect='')]:
            self.assertEqual(public_report(self.audit,dict(self.run_info,**changes))['result'],'MISSING-EVIDENCE')

    def test_upload_exact_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            work = base/'fox14-42-1'
            audit = work/'audit'
            audit.mkdir(parents=True)
            env = dict(GITHUB_SHA='a'*40,GITHUB_RUN_ID='42',GITHUB_RUN_ATTEMPT='1',RUNNER_TEMP=str(base),
                       GITHUB_STEP_SUMMARY=base/'summary',GITHUB_OUTPUT=base/'output',
                       PREPARE='success',CLEANER='success',CAPACITY='success',SYNC_RESULT='success',COMPILE='success',INSPECT='success',SWAP_CLEANUP='success')
            self.audit['build']['source_lock_sha256']=hashlib.sha256(json.dumps(self.audit['source']).encode()).hexdigest()
            for name,record in self.audit.items():
                (audit/(name+'.json')).write_text(json.dumps(record))
            self.assertEqual(main(env),0)
            self.assertEqual(list((work/'public').iterdir()),[work/'public/report.json'])
            self.assertEqual((base/'output').read_text(),'report_ready=true\n')
            (audit/'build.json').write_text('{')
            self.assertNotIn('build',load_audit(audit))
            (audit/'inspection.json').unlink()
            (audit/'inspection.json').symlink_to(work/'public/report.json')
            self.assertNotIn('inspection',load_audit(audit))
            env.update(CLEANER='failure',CAPACITY='skipped',SYNC_RESULT='skipped',COMPILE='skipped',INSPECT='skipped')
            (work/'public').rename(work/'previous')
            result = subprocess.run([sys.executable,'-B','tools/ci/report.py'],env={**os.environ,**env})
            self.assertEqual(result.returncode,1)
            self.assertEqual(json.loads((work/'public/report.json').read_bytes())['reason'],'CLEANUP')
            self.assertEqual((base/'output').read_text(),'report_ready=true\n'*2)

    def test_report_redacts_by_construction(self):
        for record in self.audit.values():
            record['log']='PRIVATE-SENTINEL\n/home/user'
        self.audit['build']['series_sha256']='PRIVATE-SENTINEL'
        self.assertNotIn('PRIVATE-SENTINEL',json.dumps(public_report(self.audit,self.run_info)))

    def test_stage2b_report_contract(self):
        for name in ('swap-plan','swap-active','swap_cleanup-time'):
            audit = self.audit.copy()
            del audit[name]
            self.assertEqual(public_report(audit,self.run_info)['result'],'MISSING-EVIDENCE',name)
        for name, changes in [('swap-plan',dict(placement='workspace')), ('swap-plan',dict(file_bytes=True)),
                              ('swap-active',dict(placement='/PRIVATE')), ('swap-active',dict(ok=1)),
                              ('swap-active',dict(effective_swap_bytes=(12<<30)-1)),
                              ('swap-active',dict(swap_max_bytes=1)), ('swap-active',dict(file_bytes=4096)),
                              ('before-sync',dict(free_bytes=109<<30)),('after-sync',dict(free_bytes=28<<30)),
                              ('before-soong',dict(swap_free_bytes='PRIVATE')),('after-sync',dict(swap_bytes=13<<30)),
                              ('before-sync',dict(effective_swap_bytes=1)),('after-sync',dict(effective_swap_bytes=True)),
                              ('before-soong',dict(swap_max_bytes=0)), ('before-soong',dict(effective_swap_bytes=1))]:
            with self.subTest(name=name,changes=changes):
                audit = {**self.audit,name:dict(self.audit[name],**changes)}
                report = public_report(audit,self.run_info)
                self.assertEqual(report['result'],'MISSING-EVIDENCE')
                self.assertNotIn('PRIVATE',json.dumps(report))
        for outcome in ('failure','skipped',None,'unknown'):
            r = public_report(self.audit,dict(self.run_info,swap_cleanup=outcome))
            self.assertEqual(r['first_failure'],'swap_cleanup')
            self.assertEqual(r['result'],'FAILED' if outcome=='failure' else 'MISSING-EVIDENCE')

    def supplemental_swap(self,placement):
        self.audit['swap-plan'].update(placement=placement,swap_bytes=3221221376,effective_swap_bytes=3221221376,
            swap_free_bytes=0,swap_headroom_bytes=0,file_bytes=9663684608,
            free_bytes=(120 if placement=='workspace' else 110)<<30,
            required_workspace_bytes=(110<<30)+(9663684608 if placement=='workspace' else 0))
        self.audit['swap-active'].update(placement=placement,file_bytes=9663684608)

    def test_extra_public_evidence(self):
        self.supplemental_swap('separate')
        self.audit['swap-active'].update(separate_free_bytes=1<<30,mnt_status='PRIVATE-SENTINEL')
        before = 119482998784
        self.audit['reclaim'] = dict(before_bytes=before,after_bytes=before+12,delta_bytes=999,
            path='PRIVATE-SENTINEL',items=[dict(id='az-modules',status='removed',estimated_bytes=9<<30,
            before_bytes=before+15,after_bytes=before+12,delta_bytes=999,log={'PRIVATE-SENTINEL':1})])
        expected = dict(before_bytes=before,after_bytes=before+12,delta_bytes=12,items=[
            dict(id='az-modules',status='removed',estimated_bytes=9<<30,before_bytes=before+15,
                 after_bytes=before+12,delta_bytes=-3)])
        for blocked in (True,False):
            with self.subTest(blocked=blocked):
                run, audit = self.run_info.copy(), self.audit.copy()
                evidence = dict(mnt_status='short-inodes' if blocked else 'eligible',
                                mnt_free_bytes=11<<30,mnt_free_inodes=0 if blocked else 2)
                audit['swap-plan'] = dict(audit['swap-plan'],**evidence)
                if blocked:
                    run.update(capacity='failure',sync='skipped',compile='skipped',inspect='skipped')
                    del audit['swap-active'],audit['before-sync']
                    audit['capacity-time'] = dict(code=1,seconds=1)
                    audit['swap-plan'].update(placement='blocked',free_bytes=before+12,
                        required_workspace_bytes=127775285248,gap_bytes=8292286452,cleanup_required=True)
                report = public_report(audit,run)
                row = capacity_summary(audit,'capacity')
                self.assertEqual(report['reason'],'BLOCKED-CAPACITY' if blocked else None)
                self.assertEqual(row['gap_bytes'],8292286452 if blocked else 0)
                self.assertNotIn('PRIVATE-SENTINEL',json.dumps([report,row]))
                self.assertNotIn('reclaim',report['resource_samples'])
                for obj in (report['resource_samples']['swap-plan'],row):
                    self.assertEqual({k:obj.get(k) for k in evidence},evidence)
                for obj in (report,row):
                    self.assertEqual(obj.get('reclaim'),expected)

    def test_extra_mnt_only_verified_numbers(self):
        for status in ('not-needed','workspace-invalid','not-mounted','unsafe-parent','unsupported-mount',
                       'identity-changed','shared','workspace-backing-unverified','mnt-backing-unverified',
                       'probe-error','PRIVATE-SENTINEL',{'PRIVATE-SENTINEL':1},['eligible']):
            with self.subTest(status=status):
                self.audit['swap-plan'].update(mnt_status=status,mnt_free_bytes=999,mnt_free_inodes=3)
                plan = public_report(self.audit,self.run_info)['resource_samples']['swap-plan']
                row = capacity_summary(self.audit,'capacity')
                for obj in (plan,row):
                    self.assertEqual(obj.get('mnt_status'),status if isinstance(status,str) and status!='PRIVATE-SENTINEL' else None)
                    self.assertIsNone(obj.get('mnt_free_bytes'))
                    self.assertIsNone(obj.get('mnt_free_inodes'))
        for value in (True,-1,1<<63,'123','PRIVATE-SENTINEL',{'PRIVATE-SENTINEL':1}):
            self.audit['swap-plan'].update(mnt_status='short-bytes',mnt_free_bytes=value,mnt_free_inodes=value)
            row = capacity_summary(self.audit,'capacity')
            self.assertEqual(row.get('mnt_status'),'short-bytes')
            self.assertIsNone(row.get('mnt_free_bytes'))
            self.assertIsNone(row.get('mnt_free_inodes'))

    def test_extra_bad_receipts_cannot_hide_compile_failure(self):
        item = dict(id='julia',status='removed',estimated_bytes=100,before_bytes=4,after_bytes=5)
        receipt = dict(before_bytes=4,after_bytes=5,items=[item])
        run = dict(self.run_info,compile='failure',inspect='skipped',swap_cleanup='failure')
        self.audit.update(phase='soong',reason='EXTRA-CLEANUP')
        self.audit['compile-time']['code'] = 143
        cases = [None,[],{},dict(receipt,items={}),dict(receipt,items=[item,item]),
                 dict(receipt,items=[item]*15),dict(receipt,items=[['PRIVATE-SENTINEL']]),
                 dict(receipt,before_bytes=True),dict(receipt,after_bytes='PRIVATE-SENTINEL')]
        for field,value in [('id','PRIVATE-SENTINEL'),('id',{}),('status','deleted'),('status',[]),
                            ('estimated_bytes',True),('before_bytes',-1),('after_bytes',1<<63),
                            ('before_bytes','4'),('after_bytes',{'PRIVATE-SENTINEL':1})]:
            cases.append(dict(receipt,items=[dict(item,**{field:value})]))
        for bad in cases:
            with self.subTest(bad=bad):
                audit = dict(self.audit,reclaim=bad)
                report = public_report(audit,run)
                row = capacity_summary(audit,'capacity')
                self.assertEqual((report['first_failure'],report['reason'],report['exit_code']),('compile','COMPILE',143))
                self.assertIsNone(report.get('reclaim'))
                self.assertIsNone(row.get('reclaim'))
                self.assertNotIn('PRIVATE-SENTINEL',json.dumps([report,row]))

    def test_extra_partial_measurements(self):
        skipped = dict(id='az-modules',status='skipped',estimated_bytes=None,before_bytes=None,after_bytes=None)
        unmeasured = dict(skipped,id='julia',status='unmeasured')
        failed = dict(id='azure',status='failed',estimated_bytes=100,before_bytes=4,after_bytes=5)
        self.audit['reclaim'] = dict(before_bytes=6,after_bytes=5,items=[skipped,unmeasured,failed])
        row = capacity_summary(self.audit,'capacity')
        self.assertIsInstance(row.get('reclaim'),dict)
        self.assertEqual(row['reclaim']['delta_bytes'],-1)
        self.assertEqual([i['delta_bytes'] for i in row['reclaim']['items']],[None,None,1])

    def test_extra_terminal_measurement_must_match_receipt(self):
        for status in ('failed','removed'):
            item = dict(id='azure',status=status,estimated_bytes=9,before_bytes=10,after_bytes=5)
            self.audit['reclaim'] = dict(before_bytes=10,after_bytes=100,items=[item])
            with self.subTest(status=status,output='report'):
                self.assertIsNone(public_report(self.audit,self.run_info)['reclaim'])
            with self.subTest(status=status,output='capacity'):
                self.assertIsNone(capacity_summary(self.audit,'capacity')['reclaim'])

    def test_extra_terminal_measured_skip_must_match_receipt(self):
        skipped = dict(id='julia',status='skipped',estimated_bytes=9,before_bytes=5,after_bytes=None)
        self.audit['reclaim'] = dict(before_bytes=10,after_bytes=100,items=[skipped])
        with self.subTest(output='report'):
            self.assertIsNone(public_report(self.audit,self.run_info)['reclaim'])
        with self.subTest(output='capacity'):
            self.assertIsNone(capacity_summary(self.audit,'capacity')['reclaim'])

    def test_extra_skipped_samples_only_constrain_the_final_measurement(self):
        first = dict(id='julia',status='skipped',estimated_bytes=9,before_bytes=5,after_bytes=None)
        for last in (dict(first,id='azure',before_bytes=7),
                     dict(first,id='azure',estimated_bytes=None,before_bytes=None)):
            with self.subTest(last=last):
                self.audit['reclaim'] = dict(before_bytes=10,after_bytes=7,items=[first,last])
                for output in (public_report(self.audit,self.run_info),capacity_summary(self.audit,'capacity')):
                    self.assertEqual(output['reclaim']['delta_bytes'],-3)
                    self.assertEqual([item['delta_bytes'] for item in output['reclaim']['items']],[None,None])

    def test_extra_nonterminal_measurement_can_differ(self):
        first = dict(id='julia',status='removed',estimated_bytes=9,before_bytes=10,after_bytes=12)
        last = dict(id='azure',status='failed',estimated_bytes=9,before_bytes=11,after_bytes=5)
        self.audit['reclaim'] = dict(before_bytes=10,after_bytes=5,items=[first,last])
        for output in (public_report(self.audit,self.run_info),capacity_summary(self.audit,'capacity')):
            self.assertEqual(output['reclaim']['delta_bytes'],-5)
            self.assertEqual([item['delta_bytes'] for item in output['reclaim']['items']],[2,-6])

    def test_extra_contradictory_receipt_is_ignored(self):
        from tools.ci.report import public_reclaim
        removed = dict(id='azure',status='removed',estimated_bytes=9,before_bytes=10,after_bytes=12)
        pending = dict(removed,id='julia',status='pending',after_bytes=None)
        for items in ([pending,removed],[dict(pending,status='failed'),removed],
                      [dict(pending,status='unmeasured',estimated_bytes=None)],
                      [dict(pending,status='skipped',estimated_bytes=0)]):
            with self.subTest(items=items):
                self.assertIsNone(public_reclaim(dict(before_bytes=10,after_bytes=12,items=items)))

    def test_extra_duplicate_keys_do_not_erase_failure_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'swap-failed.json').write_text('{"ok":false,"ok":false}')
            (root/'reclaim.json').write_text('{"items":[],"before_bytes":1,"after_bytes":2,"after_bytes":3}')
            audit = dict(self.audit,**load_audit(root))
            report = public_report(audit,self.run_info)
            self.assertEqual(report['result'],'MISSING-EVIDENCE')
            self.assertIsNone(report.get('reclaim'))

    def test_extra_failure_without_final_sample(self):
        run = dict(self.run_info,capacity='failure',sync='skipped',compile='skipped',inspect='skipped')
        del self.audit['swap-plan'],self.audit['swap-active'],self.audit['before-sync']
        for status,code,reason in [('pending',137,'KILLED'),('failed',1,'EXTRA-CLEANUP'),
                                   ('removed',1,'MISSING-EVIDENCE')]:
            with self.subTest(status=status):
                item = dict(id='azure',status=status,estimated_bytes=20,before_bytes=30,after_bytes=None,
                            error='PRIVATE-SENTINEL')
                self.audit.update(reason='MISSING-EVIDENCE' if status=='removed' else 'EXTRA-CLEANUP',
                                  reclaim=dict(before_bytes=10,after_bytes=10 if status=='pending' else None,items=[item]))
                self.audit['capacity-time']['code'] = code
                report = public_report(self.audit,run)
                self.assertEqual((report['first_failure'],report['exit_code'],report['reason']),('capacity',code,reason))
                for obj in (report,capacity_summary(self.audit,'capacity')):
                    self.assertIsInstance(obj.get('reclaim'),dict)
                    receipt = obj['reclaim']
                    self.assertEqual(receipt['items'][0]['status'],status)
                    self.assertIsNone(receipt['items'][0]['delta_bytes'])
                    self.assertIsNone(receipt['delta_bytes'])
                    self.assertNotIn('PRIVATE-SENTINEL',json.dumps(obj))

    def test_extra_corrupt_json_preserves_cleanup_reason(self):
        run = dict(self.run_info,capacity='failure',sync='skipped',compile='skipped',inspect='skipped')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'reason').write_text('EXTRA-CLEANUP\n')
            (root/'capacity-time.json').write_text('{"code":1,"seconds":1}')
            (root/'swap-plan.json').write_text('{"mnt_status":"PRIVATE-SENTINEL"')
            for raw in (b'{"PRIVATE-SENTINEL":',b'["PRIVATE-SENTINEL"]',b'['*2000+b']'*2000,
                        b'{"items":[],"before_bytes":1,"after_bytes":2,"after_bytes":3}',
                        b'{"items":[],"before_bytes":1,"after_bytes":2}'+b' '*(1<<20)):
                (root/'reclaim.json').write_bytes(raw)
                audit = load_audit(root)
                self.assertNotIn('reclaim',audit)
                report = public_report(audit,run)
                self.assertEqual((report['reason'],report['exit_code']),('EXTRA-CLEANUP',1))
                self.assertNotIn('PRIVATE-SENTINEL',json.dumps([report,capacity_summary(audit,'capacity')]))

    def test_extra_evidence_cannot_replace_gates(self):
        self.audit['swap-plan'].update(mnt_status='not-needed')
        self.audit['reclaim'] = dict(before_bytes=0,after_bytes=9<<30,items=[])
        for name in ('before-setup','before-sync','after-sync','before-soong','swap-plan','swap-active'):
            audit = self.audit.copy()
            del audit[name]
            self.assertEqual(public_report(audit,self.run_info)['result'],'MISSING-EVIDENCE',name)

    def test_activation_reserve_by_placement(self):
        for placement in ('existing','workspace','separate'):
            with self.subTest(placement=placement):
                if placement!='existing':
                    self.supplemental_swap(placement)
                if placement=='separate':
                    self.audit['swap-active']['separate_free_bytes'] = 1<<30
                r = public_report(self.audit,self.run_info)
                self.assertEqual(r['result'],'PASS-CI-BUILD')
                active = r['resource_samples']['swap-active']
                self.assertEqual(active['placement'],placement)
                if placement=='separate':
                    self.assertEqual(active.get('separate_free_bytes'),1<<30)
                self.audit['swap-plan']['required_workspace_bytes'] += 1
                self.assertEqual(public_report(self.audit,self.run_info)['result'],'MISSING-EVIDENCE')

    def test_separate_activation_requires_measured_reserve(self):
        self.supplemental_swap('separate')
        invalid = (None,True,False,-1,1<<63,'PRIVATE',float(1<<30))
        cases = [({},None)]+[(dict(separate_free_bytes=v),None) for v in invalid]
        cases.append((dict(separate_free_bytes=(1<<30)-41),(1<<30)-41))
        for fields,expected in cases:
            with self.subTest(fields=fields):
                audit = {**self.audit,'swap-active':dict(self.audit['swap-active'],**fields)}
                r = public_report(audit,self.run_info)
                self.assertEqual(r['result'],'MISSING-EVIDENCE')
                value = r['resource_samples']['swap-active'].get('separate_free_bytes')
                self.assertEqual(value,expected)
                self.assertNotIn('PRIVATE',json.dumps(r))

    def test_missing_separate_measurement_preserves_native_failure(self):
        self.supplemental_swap('separate')
        self.audit['phase'] = 'soong'
        self.audit['compile-time']['code'] = 143
        run = dict(self.run_info,compile='failure',inspect='skipped',swap_cleanup='failure')
        r = public_report(self.audit,run)
        self.assertEqual((r['result'],r['first_failure'],r['reason'],r['exit_code']),('FAILED','compile','COMPILE',143))

    def test_capacity_failures(self):
        run = dict(self.run_info,capacity='failure',sync='skipped',compile='skipped',inspect='skipped',swap_cleanup='failure')
        del self.audit['before-sync'], self.audit['swap-active']
        self.audit['capacity-time']['code'] = 143
        self.audit['reason'] = 'SWAP-SETUP'
        r = public_report(self.audit,run)
        self.assertEqual((r['reason'],r['exit_code']),('SWAP-SETUP',143))
        self.audit['swap-plan'].update(placement='blocked',free_bytes=(110<<30)-19,gap_bytes=19,cleanup_required=True)
        r = public_report(self.audit,run)
        self.assertEqual(r['reason'],'BLOCKED-CAPACITY')
        self.assertEqual(r['resource_samples']['swap-plan']['gap'],{'free_bytes':19})
        del self.audit['swap-plan'],self.audit['reason']
        self.assertEqual(public_report(self.audit,run)['reason'],'MISSING-EVIDENCE')
        run = dict(self.run_info,compile='failure',inspect='skipped')
        self.audit['phase'] = 'capacity'
        self.audit['before-soong'].update(gap={'effective_swap_bytes':1},effective_swap_bytes=(12<<30)-1)
        r = public_report(self.audit,run)
        self.assertEqual((r['reason'],r['phase']),('BLOCKED-CAPACITY','capacity'))

    def test_missing_probe_is_not_an_operation_failure(self):
        run = dict(self.run_info,capacity='failure',sync='skipped',compile='skipped',inspect='skipped')
        del self.audit['before-sync'],self.audit['swap-active']
        self.audit['swap-plan'].update(placement='blocked',free_bytes=None,free_inodes=None)
        self.audit['reason'] = 'SWAP-SETUP'
        self.assertEqual(public_report(self.audit,run)['reason'],'MISSING-EVIDENCE')

    def test_missing_cleanup_outcome_does_not_hide_first_failure(self):
        run = dict(self.run_info,compile='failure',inspect='skipped',cleaner=None,swap_cleanup=None)
        self.audit['phase'] = 'soong'
        self.audit['compile-time']['code'] = 143
        r = public_report(self.audit,run)
        self.assertEqual((r['reason'],r['exit_code']),('COMPILE',143))

    def test_failure_only_evidence_never_certifies_activation(self):
        from tools.ci.report import capacity_summary
        failed = dict(self.audit['swap-active'],ok=False,free_bytes=(110<<30)-4096,
                      gap={'PRIVATE':123},path='/PRIVATE',pid=93939)
        audit = {**self.audit,'swap-failed':failed}
        self.assertEqual(public_report(audit,self.run_info)['result'],'MISSING-EVIDENCE')
        del audit['swap-active'],audit['before-sync']
        run = dict(self.run_info,capacity='failure',swap_cleanup='failure')
        r = public_report(audit,run)
        row = capacity_summary(audit,'capacity')
        self.assertEqual(r['reason'],'BLOCKED-CAPACITY')
        self.assertEqual(row['gap_bytes'],4096)
        for key in ('PRIVATE','93939'):
            self.assertNotIn(key,json.dumps([r,row]))
        failed.update(free_bytes=True,gap={'free_bytes':4096})
        self.assertEqual(public_report(audit,run)['reason'],'MISSING-EVIDENCE')
        self.assertIsNone(capacity_summary(audit,'capacity')['gap_bytes'])

    def test_preallocation_failure_must_match_the_plan(self):
        from tools.ci.report import capacity_summary
        self.supplemental_swap('separate')
        name = 'swap-preallocation-failed'
        limits = dict(free_bytes=110<<30,free_inodes=1000001,ram_bytes=12<<30,
                      separate_free_bytes=(1<<30)+9663684608,separate_free_inodes=1)
        failed = dict(self.audit['swap-plan'],ok=False,checkpoint='before-file',limits=limits,separate_free_inodes=1,
                      separate_free_bytes=(1<<30)+9663684608-41,path='/PRIVATE',gap={'PRIVATE':12})
        self.audit['swap-active']['separate_free_bytes'] = 1<<30
        audit = {**self.audit,name:failed}
        with self.subTest(contradictory=True):
            self.assertEqual(public_report(audit,self.run_info)['result'],'MISSING-EVIDENCE')
        del audit['swap-active'],audit['before-sync']
        run = dict(self.run_info,capacity='failure',swap_cleanup='failure')
        with self.subTest(valid=True):
            r = public_report(audit,run)
            self.assertEqual(r['reason'],'BLOCKED-CAPACITY')
            self.assertEqual(r['resource_samples'][name]['gap'],{'separate_free_bytes':41})
            self.assertNotIn('PRIVATE',json.dumps(r))
        with self.subTest(missing=True):
            without = audit.copy()
            del without[name]
            self.assertIsNone(capacity_summary(without,'capacity')['gap_bytes'])
        for change in [dict(placement='workspace'),dict(file_bytes=4096),dict(checkpoint='PRIVATE'),
                       dict(limits=None),dict(limits=dict(limits,separate_free_inodes=True)),
                       dict(limits=dict(limits,free_bytes=1)),dict(checkpoint='before-directory'),
                       dict(separate_free_bytes=True),dict(separate_free_inodes=None),dict(ok=True),
                       dict(free_bytes=-1),dict(swap_bytes=0),dict(separate_free_bytes=1<<40)]:
            with self.subTest(change=change):
                audit[name] = dict(failed,**change)
                report = public_report(audit,run)
                row = capacity_summary(audit,'capacity')
                self.assertEqual(report['reason'],'MISSING-EVIDENCE')
                self.assertIsNone(row['gap_bytes'])
                self.assertIsNone(row['separate_gap_bytes'])
                self.assertNotIn('PRIVATE',json.dumps([report,row]))
        audit[name] = failed
        del audit['swap-plan']
        self.assertEqual(public_report(audit,run)['reason'],'MISSING-EVIDENCE')
        self.assertIsNone(capacity_summary(audit,'capacity')['separate_gap_bytes'])
