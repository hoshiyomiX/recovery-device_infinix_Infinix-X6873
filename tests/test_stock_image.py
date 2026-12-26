import os
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def member(name, mode=0o100644, data=b''):
    fields = (1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name)+1, 0)
    header = b'070701' + b''.join(b'%08x' % i for i in fields) + name + b'\0'
    return header + bytes(-len(header)%4) + data + bytes(-len(data)%4)


class StockTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv('STOCK'), 'requires private stock input')
    def test_ownership_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp)/'report.json'
            subprocess.run([sys.executable, '-B', 'tools/stock_image.py', '--stock', os.environ['STOCK'],
                            '--report', report], check=True)
            self.assertTrue(report.is_file())
            self.assertEqual(json.loads(report.read_bytes())['ownership']['platform'], 251)

    def test_install_ledger(self):
        from tools import stock_image
        from tools.payload import load_assets
        self.assertTrue(Path('config/sp02/install.json').is_file())
        ledger = json.loads(Path('config/sp02/install.json').read_bytes())
        assets = load_assets(Path('payload/sp02'))
        self.assertEqual(stock_image.validate_ledger(ledger, assets)['platform'], 251)
        rows = ledger['assets']
        originals = [x for x in rows if x['disposition']=='platform']
        first = originals[0]['destination']
        originals[0]['destination'] = originals[1]['destination']
        with self.assertRaises(ValueError):
            stock_image.validate_ledger(ledger, assets)
        originals[0]['destination'] = first
        rows.pop()
        with self.assertRaises(ValueError):
            stock_image.validate_ledger(ledger, assets)

    def test_invalid_image(self):
        from tools.stock_image import cpio_entries, inspect_vendor_boot
        trailer = member(b'TRAILER!!!')
        self.assertEqual(cpio_entries(member(b'init')+trailer)[0]['path'], 'init')
        for body in [member(b'../bad'), member(b'/bad'), member(b'a')*2,
                     member(b'a', 0o120777, b'../bad'), member(b'a', 0o120777, b'/bin')+member(b'a/x'),
                     member(b'a')[:-1]]:
            with self.assertRaises(ValueError):
                cpio_entries(body+trailer)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/'vendor_boot.img'
            p.write_bytes(b'VNDRBOOT')
            with self.assertRaises(ValueError):
                inspect_vendor_boot(p)

    @unittest.skipUnless(os.getenv('STOCK'), 'requires private stock input')
    def test_stock_contract(self):
        from tools.stock_image import inspect_vendor_boot, compare_platform
        from tools.payload import load_assets
        stock = inspect_vendor_boot(Path(os.environ['STOCK']))
        self.assertEqual(stock['header']['version'], 4)
        self.assertEqual(stock['header']['page_size'], 4096)
        self.assertEqual([x['type'] for x in stock['fragments']], [1, 2])
        self.assertEqual(compare_platform(stock, load_assets(Path('payload/sp02'))),
                         dict(platform_matches=195, dtb_match=True, stock_modules=244, extra_modules=53))

    @unittest.skipUnless(os.getenv('STOCK'), 'requires private stock input')
    def test_same_name_not_authentic(self):
        from tools.stock_image import inspect_vendor_boot
        p = Path(os.environ['STOCK'])
        self.assertEqual(inspect_vendor_boot(p)['provenance'], 'candidate')
        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp)/'vendor_boot.img'
            clone.write_bytes(p.read_bytes())
            table = 32739328 - 4096
            with clone.open('r+b') as f:
                for pos in (0, 8, 12, 2116, table+112, table+116, table+120, table-401408,
                            32739328+256+175, 32739328+560):
                    f.seek(pos)
                    old = f.read(1)
                    f.seek(pos)
                    f.write(bytes([old[0]^1]))
                    f.flush()
                    with self.assertRaises(ValueError, msg=str(pos)):
                        inspect_vendor_boot(clone)
                    f.seek(pos)
                    f.write(old)
