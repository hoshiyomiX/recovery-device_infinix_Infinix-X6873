import json
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from tools.ci.report import public_report, main, load_audit
from tools.ci.runner import budget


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
        self.run_info.update(cleaner='success',capacity='success')
        source = dict(projects=660,critical=32,external=2,sync_diffs=4,file_pins=1,errors=0,baseline=dict(device_sha=sha))
        hashes = {k+'_sha256':'b'*64 for k in ('intermediate','fragment','ramdisk','recovery')}
        self.audit = dict(source=source,build=dict(device_commit=sha,status='COMPILED-UNREVIEWED',stock_input='index',
            series_sha256='a'*64,source_lock_sha256='a'*64,platform_index_sha256='a'*64,install_plan_sha256='a'*64,**hashes),
            inspection=dict(device_sha=sha,result='PASS-CI-BUILD',stock_input='index',effective_image='NOT-RUN',hardware='NOT-RUN',**hashes))

        for name, phase, free, inodes, cpu in [
                ('before-setup','setup',60<<30,1000000,4),
                ('before-cleaner','build',109186637824,1000000,4),
                ('before-sync','build',109<<30,1000000,4),
                ('after-sync','post-sync',28<<30,300000,4),
                ('before-soong','post-sync',28<<30,300000,2),
                ('after-build','post-sync',1,300000,1)]:
            sample = dict(cpu=cpu,ram_bytes=12<<30,swap_bytes=3221221376,free_bytes=free,free_inodes=inodes)
            self.audit[name] = dict(sample,**budget(sample,phase))
        self.audit['before-cleaner'].update(cleaner_required=True,folders='/opt/hostedtoolcache/CodeQL PRIVATE-SENTINEL')
        for stage in ('prepare','capacity','sync','compile','inspect'):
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
        for stage in ('prepare','capacity','sync','compile','inspect'):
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
        run = dict(self.run_info,compile='failure',inspect='skipped')
        audit = dict(self.audit,phase='soong')
        audit['compile-time'] = dict(code=143,seconds=42)
        for key in ('after-build','inspect-time','before-soong','before-sync','before-cleaner'):
            del audit[key]
            with self.subTest(missing=key):
                r = public_report(audit,run)
                self.assertEqual((r['result'],r['first_failure'],r['phase'],r['exit_code']),
                                 ('FAILED','compile','soong',143))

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
                       PREPARE='success',CLEANER='success',CAPACITY='success',SYNC_RESULT='success',COMPILE='success',INSPECT='success')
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
