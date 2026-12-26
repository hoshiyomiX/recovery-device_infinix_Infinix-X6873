import copy
import unittest


def reports():
    identity = dict(device='X6873',firmware='X6873-16.3.0.160SP02(OP003PF001AZ)',
                    device_commit='1'*40,source_lock_sha256='2'*64,recovery_sha256='3'*64)
    build = dict(identity,status='PASS-BUILD',intermediate_sha256='4'*64)
    image = dict(build,status='PASS-IMAGE',image_sha256='5'*64)
    stages = []
    for index,checks in enumerate((
        'authorized rollback backup power snapshot_idle cold_recovery display touch adb ce_locked file_absent',
        'ufs f2fs modules tee_nodes persist_ro tee_stable',
        'keymint keystore2 gatekeeper authorization spl linker',
        'metadata_f2fs mapper data_f2fs de ce_locked no_repair',
        'owner_ui android_auth user0_ce',
        'second_cold_locked second_owner_auth android_boot android_unlock',
        'display touch brightness adb_reconnect mtp sideload_transport fastboot_enum fastboot_getvar fastboot_reboot recovery_reboot slot_guard active_operations')):
        stages.append(dict(stage='S'+str(index),seconds=index*60,slot='_a',checks=dict.fromkeys(checks.split(),True)))
    hardware = dict(identity,image_sha256='5'*64,slot='_a',stages=stages,
                    ce_sha256=dict.fromkeys(('reference','first','second','android'),'6'*64))
    return build,image,hardware


class EvidenceTests(unittest.TestCase):
    def test_ce_evidence(self):
        from tools.check_evidence import verify_evidence
        b,i,h = reports()
        self.assertEqual(verify_evidence(b,i,h),[])
        for key in ('device_commit','firmware','source_lock_sha256','recovery_sha256','image_sha256','slot'):
            self.assertIn('BLOCKED-HARDWARE',verify_evidence(b,i,dict(h,**{key:'0'*len(h[key])})))
        for row in (dict(h,stages=h['stages'][:4]),dict(h,stages=h['stages'][1:]),
                    dict(h,ce_sha256=dict(h['ce_sha256'],first='7'*64)),dict(h,extra='private'),
                    dict(h,ce_sha256={}),dict(h,stages=[])):
            self.assertIn('BLOCKED-HARDWARE',verify_evidence(b,i,row))
        for index,key in ((0,'ce_locked'),(3,'mapper'),(4,'owner_ui'),(5,'android_unlock')):
            row = copy.deepcopy(h)
            row['stages'][index]['checks'][key] = False
            self.assertIn('BLOCKED-HARDWARE',verify_evidence(b,i,row))
        self.assertTrue(verify_evidence(dict(b,status='COMPILED-UNREVIEWED'),i,h))
        self.assertTrue(verify_evidence(b,dict(i,intermediate_sha256='0'*64),h))

    def test_regression_blocks_ready(self):
        from tools.check_evidence import verify_evidence
        b,i,h = reports()
        for key in ('fastboot_getvar','slot_guard'):
            h['stages'][6]['checks'][key] = False
            self.assertEqual(verify_evidence(b,i,h),['BLOCKED-READY'])
        h['stages'].pop()
        self.assertEqual(verify_evidence(b,i,h),['BLOCKED-READY'])
