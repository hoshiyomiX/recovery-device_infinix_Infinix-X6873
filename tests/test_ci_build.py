import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest


class BuildTests(unittest.TestCase):
    def test_minimal_manifest_uses_fox_default_and_rejects_lunch_drift(self):
        driver = Path('tools/fox-lunch.sh').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'build').mkdir()
            (root/'build/envsetup.sh').write_text('''
export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD
export ALLOW_MISSING_DEPENDENCIES=true
lunch() {
    [[ $ALLOW_MISSING_DEPENDENCIES == true ]] || return 18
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
            for mode,value,expected in [('preflight','true',0),('ci-build','false',1)]:
                receipt.unlink(missing_ok=True)
                proc = subprocess.run(['bash',driver,receipt,mode],cwd=root,capture_output=True,
                                      env=dict(PATH=os.environ['PATH'],ALLOW_MISSING_DEPENDENCIES='false',
                                               AFTER_LUNCH=value,X6873_AUDIT=str(root)))
                self.assertEqual(proc.returncode,expected,proc.stderr)
                self.assertIn(f'declare -x ALLOW_MISSING_DEPENDENCIES="{value}"',receipt.read_text())
                if value == 'false':
                    self.assertEqual((root/'checkpoint').read_text().strip(),'dependencies')

    def test_lunch_queries_after_android_destroys_cache(self):
        driver = Path('tools/fox-lunch.sh').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'build').mkdir()
            (root/'build/envsetup.sh').write_text('''
export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD
export ALLOW_MISSING_DEPENDENCIES=true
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
                ('export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD\nlunch() { return 19; }','dependencies',1),
                ('export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD ALLOW_MISSING_DEPENDENCIES=true\nlunch() { echo PRIVATE; return 17; }','lunch',17),
                ('export FOX_DEVICE_ENV=X6873 FOX_MANIFEST_ROOT=$PWD ALLOW_MISSING_DEPENDENCIES=true\nlunch() { export TARGET_PRODUCT=wrong; }','product',1)]:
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
export ALLOW_MISSING_DEPENDENCIES=true
lunch() {
    step lunch || return $?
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
python3() {
    case $2 in
        */ci/build.py)
            if [[ $3 == preflight ]]; then [[ $4 == --patched ]] || return 19; fi
            step "$3" ;;
        */ci/runner.py)
            [[ $3 == "${PWD%/*}" && $4 == --phase && $5 == post-sync && $6 == --sample && $7 == before-soong ]] || return 20
            step before-soong || return $?
            echo "$LIMIT" ;;
        *) command python3 "$@" ;;
    esac
}
mask() { command python3 -c 'import os; print(sorted(os.sched_getaffinity(0)))' >> masks; }
m() { mask; step tools; }
mka() {
    mask
    step mka || return $?
    local expected="-j$EXPECTED adbd vendorbootimage"
    if [[ $FAIL != private ]]; then expected+=" X6873_CI=1 X6873_AUDIT=$PWD"; fi
    [[ $* == "$expected" ]] || return 18
    mkdir -p "$out"
    echo result > "$out/vendor_boot.img"
}
''')
            soong = root/'build/soong/soong_ui.bash'
            launcher = root/'device/infinix/Infinix-X6873/tools/ci/soong.py'
            launcher.parent.mkdir(parents=True)
            launcher.symlink_to(Path('tools/ci/soong.py').resolve())
            soong.write_text(f'#!{sys.executable}\n'+'''
import json, os, signal, sys
assert os.environ['ALLOW_MISSING_DEPENDENCIES'] == 'true'
with open('trace', 'a') as trace:
    print('soong', file=trace)
with open('argv', 'w') as args:
    json.dump(sys.argv[1:], args)
print('private stdout', flush=True)
print('private stderr', file=sys.stderr)
if os.environ['FAIL'] == 'soong': sys.exit(17)
if os.environ['FAIL'] == 'term': os.kill(os.getpid(), signal.SIGTERM)
''')
            soong.chmod(0o755)
            steps = ['lunch','preflight','before-soong','soong','tools','graph','mka']
            parent = sorted(os.sched_getaffinity(0))
            cases = [(step,17,steps[:i+1]) for i,step in enumerate(steps) if step != 'lunch']
            cases += [('setup',125,steps[:3]), ('term',143,steps[:4]), ('',0,steps), ('lower',0,steps),
                      ('private',0,['lunch','soong','tools','dependencies','mka'])]
            for fail, code, expected in cases:
                private = fail == 'private'
                for name in ['trace','receipt','argv','masks','phase','soong.log','out/target/product/Infinix-X6873/vendor_boot.img']:
                    (root/name).unlink(missing_ok=True)
                jobs = 'bad' if fail == 'setup' else '3'
                limit = '1' if fail == 'lower' else '4'
                final = 1 if fail == 'lower' else 3
                proc = subprocess.run(['bash',driver,root/'receipt','build' if private else 'ci-build'],cwd=root,capture_output=True,
                                      env=dict(PATH=os.environ['PATH'],FAIL=fail,JOBS=jobs,LIMIT=limit,
                                               EXPECTED=str(final),X6873_AUDIT=str(root)))
                self.assertEqual(proc.returncode,code,proc.stderr)
                self.assertEqual((root/'trace').read_text().splitlines(),expected)
                digest = hashlib.sha256((root/'receipt').read_bytes()).hexdigest()
                self.assertEqual(proc.stdout, f'{digest}  {root}/receipt\n'.encode())
                if fail == 'before-soong':
                    self.assertEqual((root/'phase').read_text(), 'capacity\n')
                if fail in ('setup','term','soong'):
                    self.assertEqual((root/'phase').read_text(), 'soong\n')
                if fail == 'setup':
                    self.assertEqual((root/'soong.log').read_text(),'error: soong-affinity-setup\n')
                    self.assertNotIn(b'soong-affinity-setup',proc.stderr)
                if 'soong' in expected:
                    args = ['--make-mode','nothing'] if private else [
                        '--make-mode',f'-j{min(2,final,len(parent))}','nothing','X6873_CI=1',f'X6873_AUDIT={root}']
                    self.assertEqual(json.loads((root/'argv').read_text()),args)
                    if not private:
                        # Bash may append a localized signal diagnostic on SIGTERM.
                        self.assertEqual((root/'soong.log').read_text().splitlines()[:2],
                                         ['private stdout','private stderr'])
                        self.assertNotIn(b'private',proc.stderr)
                if not proc.returncode:
                    self.assertEqual((root/'masks').read_text().splitlines(),[str(parent)]*2)

    def test_graph_rejects_deferred_errors_in_each_requested_target(self):
        from tools.ci.build import check_graph, PRODUCT
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp).resolve()
            ninja = top/'prebuilts/build-tools/linux-x86/bin/ninja'
            ninja.parent.mkdir(parents=True)
            ninja.write_text('#!'+shutil.which('bash')+'''\n
for target in "${@:5}"; do
    if [[ $(cat broken) == query ]]; then exit 23; fi
    echo "compile $target"
    if [[ $target == vendorbootimage ]]; then
        echo '-DTW_INCLUDE_FBE_METADATA_DECRYPT -DTW_SKIP_ADDITIONAL_FSTAB -DTW_LOAD_VENDOR_MODULES'
        echo 'AUDIT='''+str(top)+' stage_recovery.py --apply --ci-index --root '+str(top/PRODUCT/'recovery/root')+''' && sha256sum file'
    fi
    if [[ $target == "$(cat broken)" ]]; then echo 'echo module foo missing dependencies: bar && false'; fi
done
''')
            ninja.chmod(0o755)
            for target in ['adbd','host_init_verifier','assemble_vintf','checkvintf','vendorbootimage']:
                (top/'broken').write_text(target)
                with self.assertRaisesRegex(ValueError,'missing dependencies'):
                    check_graph(top,top)
                self.assertFalse((top/'graph.json').exists())
                self.assertEqual((top/'checkpoint').read_text().strip(),target)
            (top/'broken').write_text('query')
            with self.assertRaises(SystemExit) as failure:
                check_graph(top,top)
            self.assertEqual(failure.exception.code,23)
            self.assertFalse((top/'graph.json').exists())
            (top/'broken').write_text('unrelated-test')
            self.assertTrue(check_graph(top,top))

    def test_graph_requires_prepare(self):
        from tools.ci.build import validate_commands
        command = 'stage_recovery.py --apply --ci-index --root /top/root && sha256sum file'
        lines = ['-DTW_INCLUDE_FBE_METADATA_DECRYPT -DTW_SKIP_ADDITIONAL_FSTAB -DTW_LOAD_VENDOR_MODULES',
                 'AUDIT="/audit" '+command]
        self.assertTrue(validate_commands(lines,Path('/top/root'),Path('/audit')))
        for bad in [[],lines[:1], lines*2, lines[1:], lines+['echo missing dependencies'],lines+['echo undefined module']]:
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
