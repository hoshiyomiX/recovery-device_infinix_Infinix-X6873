#!/usr/bin/env bash
# Run only in the isolated shell created by build-fox.sh.
receipt=$1
root=$(pwd -P)
set +euo pipefail
# shellcheck disable=SC1091
source build/envsetup.sh >&2
rc=$?
if ((rc)); then exit "$rc"; fi
[[ ${FOX_DEVICE_ENV:-} == X6873 && ${FOX_MANIFEST_ROOT:-} == "$root" ]] || exit 1
[[ ! -e $receipt && ! -L $receipt ]] || exit 1
lunch twrp_X6873-ap2a-eng >&2
rc=$?
if ((rc)); then exit "$rc"; fi
set -euo pipefail
[[ $TARGET_PRODUCT == twrp_X6873 && $TARGET_RELEASE == ap2a && $TARGET_BUILD_VARIANT == eng ]]
target=$(get_build_var TARGET_DEVICE)
arch=$(get_build_var TARGET_ARCH)
[[ $target == Infinix-X6873 && $arch == arm64 ]]
out=$(get_build_var PRODUCT_OUT)
[[ $(realpath -m "$out") == "$root/out/target/product/Infinix-X6873" ]]
[[ -f $receipt && ! -L $receipt && -O $receipt ]]
grep -Fxq "declare -x FOX_MANIFEST_ROOT=\"$root\"" "$receipt"
grep -Fxq 'declare -x FOX_DEVICE_ENV="X6873"' "$receipt"
sha256sum "$receipt"
if [[ ${2:-preflight} == build || ${2:-} == ci-build ]]; then
    [[ $FOX_VENDOR_BOOT_RECOVERY == 1 && $FOX_USE_DMSETUP == 1 ]]
    [[ ${ALLOW_MISSING_DEPENDENCIES:-false} != true && ! -e $out/vendor_boot.img && ! -L $out/vendor_boot.img ]]
    opts=()
    if [[ $2 == ci-build ]]; then
        helper=(python3 -B device/infinix/Infinix-X6873/tools/ci/build.py)
        "${helper[@]}" preflight --patched --top "$root" --audit "$X6873_AUDIT"
        opts=(X6873_CI=1 "X6873_AUDIT=$X6873_AUDIT")
        umask 022
    fi
    set +u
    phase() { if [[ $mode == ci-build ]]; then echo "$1" > "$X6873_AUDIT/phase"; fi; }
    mode=$2
    phase soong
    build/soong/soong_ui.bash --make-mode nothing "${opts[@]}" >&2 || exit $?
    phase host-tools
    m host_init_verifier checkvintf assemble_vintf "${opts[@]}" >&2 || exit $?
    if [[ $2 == ci-build ]]; then
        phase graph
        "${helper[@]}" graph --top "$root" --audit "$X6873_AUDIT" >&2 || exit $?
    fi
    phase mka
    mka -j"${JOBS:?}" adbd vendorbootimage "${opts[@]}" >&2 || exit $?
    set -u
    [[ -s $out/vendor_boot.img && ! -L $out/vendor_boot.img ]]
fi
