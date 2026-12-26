import struct
import unittest
from test_stock_image import member
from tools.stock_image import cpio_entries


def fragment(body):
    # Single literal-only LZ4 block.
    block = b'\xf0' + bytes([len(body)-15]) + body
    return bytes.fromhex('02214c18') + struct.pack('<I', len(block)) + block


def intermediate(platform=b'', types=(1,2), dtb=0):
    header = bytearray(4096)
    trailer = member(b'TRAILER!!!')
    p = fragment(platform+trailer)
    r = fragment(member(b'init',data=b'fox')+trailer)
    struct.pack_into('<8s5I',header,0,b'VNDRBOOT',4,4096,0,0,len(p+r))
    struct.pack_into('<IIQIIII',header,2096,2128,dtb,0,216,2,108,0)
    table = struct.pack('<III32s64s',len(p),0,types[0],b'',b'')
    table += struct.pack('<III32s64s',len(r),len(p),types[1],b'recovery',b'')
    return bytes(header) + (p+r).ljust(4096,b'\0') + table.ljust(4096,b'\0')


class ImageTests(unittest.TestCase):
    def test_intermediate_is_not_stock(self):
        from tools.check_image import inspect_intermediate
        self.assertEqual(inspect_intermediate(intermediate())[0]['path'],'init')
        for data in (intermediate(member(b'other')),intermediate(types=(2,1)),
                     intermediate(types=(2,2)),intermediate(dtb=1),intermediate()[:4096]):
            with self.assertRaises(ValueError):
                inspect_intermediate(data)

    def test_merge(self):
        from tools.check_image import merge_entries
        a,b = [cpio_entries(member(b'init.rc',data=d)+member(b'TRAILER!!!'))[0] for d in (b'a',b'b')]
        ledger = {'init.rc':dict(previous=a['sha256'],sha256=b['sha256'],reason='replace service')}
        self.assertEqual(merge_entries([a],[b],ledger),{'init.rc':b})
        for row in (dict(b,uid=1),dict(b,gid=1),dict(b,mode=0o100777),dict(b,sha256='0'*64),
                    dict(b,path='../init.rc'),dict(b,path='payload/sp02/bin'),
                    dict(b,type='symlink',target='../bad',mode=0o120777)):
            with self.assertRaises(ValueError):
                merge_entries([a],[row],ledger)
        for rows,review in (([b],{}),([],ledger),([b,b],ledger)):
            with self.assertRaises(ValueError):
                merge_entries([a],rows,review)

    def test_repack(self):
        from tools.repack_vendor_boot import image_extent
        self.assertEqual(image_extent(67108864-4096*3-4096*98-29206137),67108864)
        with self.assertRaises(ValueError):
            image_extent(67108864-4096*2-4096*98-29206137)

    def test_seed_never_releases(self):
        from tools.check_image import verify_manifest
        with self.assertRaises(ValueError):
            verify_manifest({'status':'SEED','entries':{}},{})
