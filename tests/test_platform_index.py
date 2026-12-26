import copy
import json
import os
from pathlib import Path
import tempfile
import unittest

from tools.stock_image import inspect_vendor_boot, MODULE_LISTS, PINS, digest


class PlatformIndexTests(unittest.TestCase):
    def test_order(self):
        from tools.platform_index import select
        self.assertEqual(select(['a','b'], [1,0,1]), ['b','a','b'])
        for bad in (-1, 2, True, '0'):
            with self.assertRaises(ValueError):
                select(['a','b'], [bad])

    @unittest.skipUnless(os.getenv('STOCK'), 'private stock required')
    def test_round_trip_private(self):
        from tools.platform_index import platform_index, canonical, project_index
        stock = inspect_vendor_boot(Path(os.environ['STOCK']), include_module_lists=True)
        doc = platform_index(stock)
        self.assertEqual(canonical(doc), canonical(platform_index(stock)))
        self.assertNotIn(b'"text"', canonical(doc))
        def lists(view):
            return {e['path']:e['text'] for e in view['entries']['platform'] if e['path'] in MODULE_LISTS}
        self.assertEqual(len(lists(stock)), 5)
        self.assertEqual(lists(project_index(doc)), lists(stock))
        check_bad(self, doc)


def check_bad(test, doc):
    from tools.platform_index import project_index, load_platform_index, canonical
    for field, value in [('path','/tmp/x'), ('path','../x'), ('body','private'), ('text','x'),
                         ('data','x'), ('mode',0), ('target','../x'), ('sha256','invalid')]:
        changed = copy.deepcopy(doc)
        changed['entries'][0][field] = value
        with test.assertRaises(ValueError, msg=field):
            project_index(changed)
    for changed in [dict(doc, schema=2), dict(doc, entries=doc['entries']*2),
                    dict(doc, module_order=dict(doc['module_order'], load=doc['module_order']['load'][:-1]))]:
        with test.assertRaises(ValueError):
            project_index(changed)
    with tempfile.TemporaryDirectory() as tmp:
        index, lock = Path(tmp)/'index', Path(tmp)/'lock'
        raw = canonical(doc)
        for data in [raw.rstrip(), b'{"schema":1,'+raw[1:], raw]:
            index.write_bytes(data)
            lock.write_text(json.dumps(dict(PINS, platform_index_sha256=digest(data) if data != raw else '0'*64)))
            with test.assertRaises(ValueError):
                load_platform_index(index, lock)
