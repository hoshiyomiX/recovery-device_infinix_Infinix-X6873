import os
from pathlib import Path
import subprocess
import shutil
import tempfile
import unittest


class BuildTests(unittest.TestCase):
    def test_fox_setup_cannot_enable_missing_dependencies(self):
        driver = Path('tools/fox-lunch.sh').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'build').mkdir()
            (root/'build/envsetup.sh').write_text('''
export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD
export ALLOW_MISSING_DEPENDENCIES=true
lunch() {
    [[ $ALLOW_MISSING_DEPENDENCIES == false ]] || return 18
    export TARGET_PRODUCT=twrp_X6873 TARGET_RELEASE=ap2a TARGET_BUILD_VARIANT=eng
    export FOX_VENDOR_BOOT_RECOVERY=1 FOX_USE_DMSETUP=1
    export ALLOW_MISSING_DEPENDENCIES=$AFTER_LUNCH
    export > "$PWD/receipt"
}
get_build_var() {
    case $1 in
        TARGET_DEVICE) echo Infinix-X6873 ;;
        TARGET_ARCH) echo arm64 ;;
        PRODUCT_OUT) echo out/target/product/Infinix-X6873 ;;
    esac
}
''')
            receipt = root/'receipt'
            for mode,value,expected in [('preflight','false',0),('ci-build','true',1)]:
                receipt.unlink(missing_ok=True)
                proc = subprocess.run(['bash',driver,receipt,mode],cwd=root,capture_output=True,
                                      env=dict(PATH=os.environ['PATH'],ALLOW_MISSING_DEPENDENCIES='false',
                                               AFTER_LUNCH=value,X6873_AUDIT=str(root)))
                self.assertEqual(proc.returncode,expected,proc.stderr)
                self.assertIn(f'declare -x ALLOW_MISSING_DEPENDENCIES="{value}"',receipt.read_text())
                if value == 'true':
                    self.assertEqual((root/'checkpoint').read_text().strip(),'dependencies')

    def test_lunch_queries_after_android_destroys_cache(self):
        driver = Path('tools/fox-lunch.sh').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'build').mkdir()
            (root/'build/envsetup.sh').write_text('''
export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD
lunch() {
    export TARGET_PRODUCT=twrp_X6873 TARGET_RELEASE=ap2a TARGET_BUILD_VARIANT=eng
    export > "$PWD/receipt"
    unset BUILD_VAR_CACHE_READY
}
get_build_var() {
    if [ "$BUILD_VAR_CACHE_READY" = true ]; then return 2; fi
    case $1 in
        TARGET_DEVICE) echo "$DEVICE"; return "$QUERY_RC" ;;
        TARGET_ARCH) echo arm64 ;;
        PRODUCT_OUT) echo out/target/product/Infinix-X6873 ;;
    esac
}
''')
            receipt = root/'receipt'
            for device,rc,expected in [('Infinix-X6873',0,0),('other',0,1),('Infinix-X6873',9,9)]:
                receipt.unlink(missing_ok=True)
                proc = subprocess.run(['bash',driver,receipt,'preflight'],cwd=root,capture_output=True,
                                      env=dict(PATH=os.environ['PATH'],DEVICE=device,QUERY_RC=str(rc)))
                self.assertEqual(proc.returncode,expected,proc.stderr)

    def test_preflight_checkpoint(self):
        driver = Path('tools/fox-lunch.sh').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'build').mkdir()
            for script,expected,code in [
                ('return 13','envsetup',13),
                ('true','device-env',1),
                ('export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD\nreadonly ALLOW_MISSING_DEPENDENCIES=true\nlunch() { return 19; }','dependencies',1),
                ('export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD\nlunch() { echo PRIVATE; return 17; }','lunch',17),
                ('export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD\nlunch() { export TARGET_PRODUCT=wrong; }','product',1)]:
                (root/'build/envsetup.sh').write_text(script)
                proc = subprocess.run(['bash',driver,root/'receipt','preflight'],cwd=root,capture_output=True,
                                      env=dict(PATH=os.environ['PATH'],X6873_AUDIT=str(root)))
                self.assertEqual(proc.returncode,code)
                self.assertEqual(proc.stdout,b'')
                self.assertEqual((root/'checkpoint').read_text().strip() if (root/'checkpoint').exists() else None, expected)

    def test_ci_rejects_private_inputs(self):
        driver = Path('tools/build-fox.sh').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp)/'fox_14.1'
            device = top/'device/infinix/Infinix-X6873/tools'
            device.mkdir(parents=True)
            audit = top.parent/'audit'
            audit.mkdir()
            shutil.copy(driver,device/driver.name)
            (device/'fox_source.py').write_text("from pathlib import Path; Path('entered').touch(); raise SystemExit(3)")
            script = 'uname() { echo Linux x86_64; }; git() { echo "$EXPECTED_SHA"; }; source "$0"'
            def run(mode,**extra):
                return subprocess.run(['bash','-c',script,device/driver.name,mode],cwd=top,capture_output=True,
                    env=dict(PATH=os.environ['PATH'],EXPECTED_SHA='a'*40,JOBS='3',SYNC='/sync',AUDIT=str(audit),**extra))
            for key in ['STOCK','PREFLIGHT','X6873_STOCK','X6873_INDEX']:
                self.assertNotEqual(run('ci-build',**{key:'/foreign'}).returncode,0)
            for mode in ('preflight','build'):
                self.assertNotEqual(run(mode).returncode,0)
            self.assertFalse((top/'entered').exists())
            self.assertEqual(run('ci-build').returncode,3)

    def test_ci_call_order(self):
        driver = Path('tools/fox-lunch.sh').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'build/soong').mkdir(parents=True)
            (root/'build/envsetup.sh').write_text('''
export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD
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
step() { echo "$1" >> trace; if [[ $FAIL == "$1" ]]; then return 17; fi; }
python3() { step "$3"; }
m() { step tools; }
mka() {
    step mka || return $?
    [[ $* == "-j3 adbd vendorbootimage X6873_CI=1 X6873_AUDIT=$PWD" ]] || return 18
    mkdir -p "$out"
    echo result > "$out/vendor_boot.img"
}
''')
            soong = root/'build/soong/soong_ui.bash'
            soong.write_text('#!'+shutil.which('bash')+'\necho soong >> trace\nif [[ $FAIL == soong ]]; then exit 17; fi\n')
            soong.chmod(0o755)
            steps = ['preflight','soong','tools','graph','mka']
            for fail in steps+['']:
                for name in ['trace','receipt']:
                    (root/name).unlink(missing_ok=True)
                proc = subprocess.run(['bash',driver,root/'receipt','ci-build'],cwd=root,capture_output=True,
                                      env=dict(PATH=os.environ['PATH'],FAIL=fail,JOBS='3',X6873_AUDIT=str(root)))
                self.assertEqual(proc.returncode,17 if fail else 0,proc.stderr)
                self.assertEqual((root/'trace').read_text().splitlines(),steps[:steps.index(fail)+1] if fail else steps)

    def test_graph_requires_prepare(self):
        from tools.ci.build import validate_commands
        command = 'stage_recovery.py --apply --ci-index --root /top/root && sha256sum file'
        lines = ['-DTW_INCLUDE_FBE_METADATA_DECRYPT -DTW_SKIP_ADDITIONAL_FSTAB -DTW_LOAD_VENDOR_MODULES',
                 'AUDIT="/audit" '+command]
        self.assertTrue(validate_commands(lines,Path('/top/root'),Path('/audit')))
        for bad in [lines[:1], lines*2, lines[1:], lines+['echo missing dependencies']]:
            with self.assertRaises(ValueError):
                validate_commands(bad,Path('/top/root'),Path('/audit'))

    def test_fresh_output_only(self):
        from tools.ci.build import retire_output
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp)/'fox_14.1'
            top.mkdir()
            out = top/'out'
            out.symlink_to(top/'foreign')
            with self.assertRaises(ValueError):
                retire_output(top)
            out.unlink()
            out.mkdir()
            retire_output(top)
            self.assertFalse(out.exists())
            self.assertTrue((top.parent/'preflight-out').is_dir())
