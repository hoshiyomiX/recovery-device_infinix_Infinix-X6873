import json
import hashlib
import tempfile
from pathlib import Path
import unittest
from tools.ci.report import public_report, main, load_audit


class ReportTests(unittest.TestCase):
    def setUp(self):
        sha = 'a'*40
        self.run_info = dict(sha=sha,run_id='42',attempt='1',prepare='success',sync='success',compile='success',inspect='success')
        source = dict(projects=660,critical=32,external=2,sync_diffs=4,file_pins=1,errors=0,baseline=dict(device_sha=sha))
        hashes = {k+'_sha256':'b'*64 for k in ('intermediate','fragment','ramdisk','recovery')}
        self.audit = dict(source=source,build=dict(device_commit=sha,status='COMPILED-UNREVIEWED',stock_input='index',
            series_sha256='a'*64,source_lock_sha256='a'*64,platform_index_sha256='a'*64,install_plan_sha256='a'*64,**hashes),
            inspection=dict(device_sha=sha,result='PASS-CI-BUILD',stock_input='index',effective_image='NOT-RUN',hardware='NOT-RUN',**hashes))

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
        self.assertEqual(public_report({'compile-time':{'code':137}},failed)['reason'],'KILLED')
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
                       PREPARE='success',SYNC_RESULT='success',COMPILE='success',INSPECT='success')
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

    def test_report_redacts_by_construction(self):
        for record in self.audit.values():
            record['log']='PRIVATE-SENTINEL\n/home/user'
        self.audit['build']['series_sha256']='PRIVATE-SENTINEL'
        self.assertNotIn('PRIVATE-SENTINEL',json.dumps(public_report(self.audit,self.run_info)))
