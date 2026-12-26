import unittest


class ModuleTests(unittest.TestCase):
    def test_module_sources(self):
        from tools.module_audit import audit
        report = audit()
        self.assertEqual(report['platform'], 244)
        self.assertEqual(report['missing_providers'], ['mt6368_accdet', 'mtk_ccu'])
        self.assertEqual(report['external_crc']['mtk_ccu_rproc_ipc_send'], '0x30f71cfb')
        self.assertIn('ufs_mtk_rpmb_get_raw_dev', report['matched'])
        self.assertIn('register_scpsys_notifier', report['matched'])
        self.assertEqual(report['weak_unresolved'], ['tran_register_tp_func'])
        self.assertIn('adaptive_ts', report['dependencies']['focaltech_ft3683g'])
        self.assertIn('mtk_scpsys', report['dependencies']['mtk_dvfsrc'])
        self.assertNotIn('opsMediator', report['dependencies']['adaptive_ts'])

    def test_provider_collision(self):
        from tools.module_audit import check_edge
        for exports in [[], [('other', 42)], [('provider', 43)], [('provider', 42), ('other', 42)]]:
            with self.assertRaises(ValueError):
                check_edge('symbol', 42, 'provider', exports)
