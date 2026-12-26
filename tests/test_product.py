import subprocess
import tempfile
import unittest
from pathlib import Path


class ProductTests(unittest.TestCase):
    def test_build_requires_matching_preflight(self):
        from tools.fox_source import check_preflight, digest
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'source.json'
            receipt = root/'preflight.sha256'
            source.write_bytes(b'first checkout')
            with self.assertRaises(ValueError):
                check_preflight(source,receipt)
            receipt.write_text(digest(source.read_bytes())+'\n')
            check_preflight(source,receipt)
            source.write_bytes(b'different product')
            with self.assertRaises(ValueError):
                check_preflight(source,receipt)

    def test_build_stops_on_error(self):
        driver = Path('tools/fox-lunch.sh').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'build/soong').mkdir(parents=True)
            (root/'build/envsetup.sh').write_text('''
                export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD
                export ALLOW_MISSING_DEPENDENCIES=true
                lunch() {
                    export TARGET_PRODUCT=twrp_X6873 TARGET_RELEASE=ap2a TARGET_BUILD_VARIANT=eng
                    export FOX_VENDOR_BOOT_RECOVERY=1 FOX_USE_DMSETUP=1
                    export > "$receipt"
                }
                get_build_var() {
                    case $1 in
                        TARGET_DEVICE) echo Infinix-X6873 ;;
                        TARGET_ARCH) echo arm64 ;;
                        PRODUCT_OUT) echo out/target/product/Infinix-X6873 ;;
                    esac
                }
                m() { return 17; }
                mka() { touch built; }
            ''')
            soong = root/'build/soong/soong_ui.bash'
            soong.write_text('#!/usr/bin/env bash\nexit 0\n')
            soong.chmod(0o755)
            result = subprocess.run(['bash',driver,root/'receipt','build'],cwd=root,capture_output=True)
            self.assertEqual(result.returncode,17,result.stderr)
            self.assertFalse((root/'built').exists())
    def test_lunch_driver(self):
        driver = Path('tools/fox-lunch.sh').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'build').mkdir()
            receipt = root/'fox_env.sh'
            (root/'build/envsetup.sh').write_text('''
                [[ $CASE != setup ]] || return 3
                export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD
                export ALLOW_MISSING_DEPENDENCIES=true
                lunch() {
                    [[ $CASE != lunch ]] || return 4
                    export TARGET_PRODUCT=twrp_X6873 TARGET_RELEASE=ap2a TARGET_BUILD_VARIANT=eng
                    if [[ $CASE == foreign ]]; then export FOX_MANIFEST_ROOT=/other; fi
                    export > "$receipt"
                }
                get_build_var() {
                    case $1 in
                        TARGET_DEVICE) echo Infinix-X6873; if [[ $CASE == status ]]; then return 5; fi ;;
                        TARGET_ARCH) echo arm64 ;;
                        PRODUCT_OUT) echo out/target/product/Infinix-X6873 ;;
                    esac
                }
            ''')
            import os
            for case in ('ok','setup','lunch','foreign','status','stale'):
                receipt.unlink(missing_ok=True)
                if case == 'stale':
                    receipt.touch()
                result = subprocess.run(['bash',driver,receipt],cwd=root,capture_output=True,
                                        env={'PATH':os.environ['PATH'],'CASE':case})
                self.assertEqual(result.returncode == 0, case == 'ok', case)

    def test_fox_product_resolves(self):
        self.assertIn('twrp_X6873-ap2a-eng', Path('AndroidProducts.mk').read_text())
        self.assertIn('ifeq ($(TARGET_DEVICE), Infinix-X6873)', Path('Android.mk').read_text())
        self.assertNotIn('gsi_keys.mk', Path('device.mk').read_text())

    def test_identity(self):
        for p in ['BoardConfig.mk','device.mk','system.prop','vendorsetup.sh','init/init_X6873.cpp']:
            self.assertNotRegex(Path(p).read_text(), r'2099-|99\.87\.36|keymaster_ver=|TW_FORCE_KEYMASTER_VER|OF_DEFAULT_KEYMASTER_VERSION|OF_WIPE_METADATA_AFTER_DATAFORMAT|OF_SKIP_FBE_DECRYPTION')

    def test_vendorsetup_is_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            for device in ('', 'other', 'X6873'):
                script = '''git() { touch called; }
                FOX_BUILD_DEVICE=$1
                source "$2"
                source "$2"
                echo "${FOX_DEVICE_ENV-}:${FOX_VENDOR_BOOT_RECOVERY-}:${FOX_USE_DMSETUP-}:${USE_CCACHE-}:${FOX_USE_SPECIFIC_MAGISK_ZIP-}"'''
                output = subprocess.check_output(['bash','-c',script,'test',device,Path('vendorsetup.sh').resolve()],cwd=tmp,text=True)
                self.assertEqual(output.strip(), 'X6873:1:1::' if device=='X6873' else '::::')
                self.assertEqual(list(Path(tmp).iterdir()), [])
