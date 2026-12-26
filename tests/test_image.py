import hashlib
import os
from pathlib import Path
import struct
import unittest
import tempfile
from test_stock_image import member
from tools.stock_image import cpio_entries


def fragment(body):
    # Single literal-only LZ4 block.
    block = b'\xf0' + bytes([len(body)-15]) + body
    return bytes.fromhex('02214c18') + struct.pack('<I', len(block)) + block


def intermediate(platform=b'', types=(1,2), dtb=0, recovery=None):
    header = bytearray(4096)
    trailer = member(b'TRAILER!!!')
    p = fragment(platform+trailer)
    r = fragment((recovery or member(b'init',data=b'fox'))+trailer)
    struct.pack_into('<8s5I',header,0,b'VNDRBOOT',4,4096,0,0,len(p+r))
    struct.pack_into('<IIQIIII',header,2096,2128,dtb,0,216,2,108,0)
    table = struct.pack('<III32s64s',len(p),0,types[0],b'',b'')
    table += struct.pack('<III32s64s',len(r),len(p),types[1],b'recovery',b'')
    return bytes(header) + (p+r).ljust(4096,b'\0') + table.ljust(4096,b'\0')


class ImageTests(unittest.TestCase):
    def test_intermediate_binding(self):
        from tools.check_image import verify_intermediate
        from tools.stock_image import digest
        raw = member(b'system/bin/recovery',0o100755,b'fox')
        data = intermediate(recovery=raw)
        cpio = raw+member(b'TRAILER!!!')
        record = dict(intermediate_sha256=digest(data),ramdisk_sha256=digest(cpio),
                      fragment_sha256=digest(fragment(cpio)),recovery_sha256=digest(b'fox'))
        with tempfile.TemporaryDirectory() as tmp:
            built = Path(tmp)/'vendor_boot.img'
            built.write_bytes(data)
            self.assertEqual(verify_intermediate(built,record),[])
            for key in record:
                self.assertTrue(verify_intermediate(built,{**record,key:'0'*64}))
            other = built.rename(built.with_name('wrong.img'))
            built.symlink_to(other)
            self.assertTrue(verify_intermediate(built,record))
            self.assertTrue(verify_intermediate(other,record))

    def test_owners_must_match_cpio(self):
        from tools.check_image import check_owners
        from tools.stage_recovery import indexed_plan
        plan = indexed_plan()
        owners = [{k:v for k,v in row.items() if k!='data'} for row in plan]
        entries = {r['destination']:dict(type='file',mode=0o100644,uid=0,gid=0,sha256=r['sha256']) for r in plan}
        check_owners(entries,owners,plan)
        for bad in [owners[:-1], [dict(owners[0],owner='foreign')]+owners[1:]]:
            with self.assertRaises(ValueError):
                check_owners(entries,bad,plan)
        name = owners[0]['destination']
        for change in [dict(uid=1),dict(mode=0o100755),dict(sha256='0'*64)]:
            with self.assertRaises(ValueError):
                check_owners({**entries,name:dict(entries[name],**change)},owners,plan)
        with self.assertRaises(ValueError):
            check_owners({**entries,'lib/modules/extra.ko':{}},owners,plan)

    def test_effective_service_and_link_checks(self):
        from tools.check_image import effective_errors
        def check(service, target=b'system/etc'):
            raw = (member(b'system/etc/init/hw/init.rc',data=service) +
                   member(b'etc',0o120777,target) + member(b'TRAILER!!!'))
            return effective_errors({e['path']:e for e in cpio_entries(raw)},(raw,),{},[])
        service = b'service test /system/bin/unavailable\n'
        self.assertIn('missing executable /system/bin/unavailable',check(service))
        self.assertIn('duplicate service test',check(service*2))
        with self.assertRaisesRegex(ValueError,'alias'):
            check(service,b'/unreviewed')

    @unittest.skipUnless(os.getenv('STOCK'), 'requires private stock input')
    def test_stock_dt_evidence(self):
        from tools.check_image import stock_dt_entries
        dtb = Path(os.environ['STOCK']).read_bytes()[32333824:32734984]
        self.assertEqual(stock_dt_entries(dtb),[])
        with self.assertRaises(ValueError):
            stock_dt_entries(dtb[:-6]+b'fstab\0')

    def test_relocated_layout(self):
        from tools.repack_vendor_boot import compare_layout
        from tools.stock_image import digest
        # Synthetic layout with zero-filled regions. It is not an Android boot image.
        def layout(fragment, end):
            data = bytearray(67108864)
            struct.pack_into('<I',data,24,29206137+len(fragment))
            data[4096+29206137:4096+29206137+len(fragment)] = fragment
            struct.pack_into('<I',data,end-4096+108,len(fragment))
            struct.pack_into('>4sIIQQI',data,end,b'AVB0',1,0,0,256,0)
            struct.pack_into('>QQ',data,end+96,0,208)
            struct.pack_into('>QQQ32s4I',data,end+256,2,192,end,b'sha256',11,32,32,0)
            data[end+388:end+399] = b'vendor_boot'
            h = hashlib.sha256(bytes(32))
            h.update(memoryview(data)[:end])
            data[end+431:end+463] = h.digest()
            struct.pack_into('>4sIIQQQ28x',data,len(data)-64,b'AVBf',1,0,end,end,512)
            return data
        before = layout(bytes(3121048),32739328)
        after = layout(bytes(3125144),32743424)
        compare_layout(before,after,bytes(3125144))
        after[-64:] = before[-64:]
        with self.assertRaisesRegex(ValueError,'footer'):
            compare_layout(before,after,bytes(3125144))
    def test_intermediate_avb(self):
        from tools.check_image import inspect_intermediate
        body = intermediate()
        vb = bytearray(512)
        struct.pack_into('>4sIIQQI',vb,0,b'AVB0',1,0,0,256,0)
        struct.pack_into('>QQ',vb,96,0,208)
        struct.pack_into('>QQQ32s4I',vb,256,2,192,len(body),b'sha256',11,32,32,0)
        vb[388:399] = b'vendor_boot'
        vb[431:463] = hashlib.sha256(bytes(32)+body).digest()
        footer = struct.pack('>4sIIQQQ28x',b'AVBf',1,0,len(body),len(body),len(vb))
        image = body + bytes(vb) + footer
        self.assertEqual(inspect_intermediate(image)[0]['path'],'init')
        for offset in (28,len(body)+431,-64,-1):
            damaged = bytearray(image)
            damaged[offset] ^= 1
            with self.assertRaises(ValueError):
                inspect_intermediate(bytes(damaged))
    def test_unaccounted_intermediate_bytes(self):
        from tools.check_image import inspect_intermediate
        for offset in (2128,8192+216,8192+44,8192+108+44):
            data = bytearray(intermediate())
            data[offset] = 1
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                inspect_intermediate(bytes(data))
        with self.assertRaises(ValueError):
            inspect_intermediate(intermediate()+b'unreviewed trailer')

    def test_review_binds_removed_files_and_build(self):
        from tools.check_image import verify_manifest
        seed = dict(status='SEED',entries={'init':{'uid':0}},stock_sha256='a'*64,
                    built_sha256='b'*64,recovery_sha256='c'*64,
                    recovery_changes={'old.rc':{'before':{'uid':0},'after':None}})
        final = dict(seed,status='FINAL',reasons={'init':'entrypoint','old.rc':'obsolete service'})
        verify_manifest(final,seed)
        for change in (dict(status='SEED'),dict(reasons={'init':'ok'}),dict(built_sha256='d'*64),
                       dict(reasons={'*':'everything'}),dict(recovery_changes={}),dict(entries={})):
            with self.assertRaises(ValueError):
                verify_manifest(dict(final,**change),seed)

    @unittest.skipUnless(os.getenv('STOCK'), 'requires private stock input')
    def test_stock_layout_corruption(self):
        from tools.repack_vendor_boot import compare_layout, verify_repack
        from tools.stock_image import inspect_vendor_boot
        path = Path(os.environ['STOCK'])
        inspect_vendor_boot(path)
        base = path.read_bytes()
        data = bytearray(base)
        recovery = base[4096+29206137:4096+32327185]
        compare_layout(base,data,recovery)
        with self.assertRaisesRegex(ValueError,'unchanged'):
            verify_repack(base,data,recovery)
        for offset,field in ((28,'header'),(2124,'header'),(4096,'PLATFORM'),
                             (4096+29206137,'RECOVERY'),(32333824,'DTB'),
                             (32735232+44,'table'),(32735232+108+44,'table'),
                             (32735232+216,'table'),(32739328+256+175,'digest'),
                             (32739328+120,'vbmeta'),(-64,'footer'),(-1,'footer')):
            data[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError,field):
                compare_layout(base,data,recovery)
            data[offset] ^= 1
        with self.assertRaisesRegex(ValueError,'stock'):
            verify_repack(intermediate(),data,recovery)
        with self.assertRaisesRegex(ValueError,'size'):
            compare_layout(base,memoryview(data)[:-1],recovery)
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
