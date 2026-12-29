#!/usr/bin/env bash
# Run only in the isolated shell created by build-fox.sh.
receipt=$1
root=$(pwd -P)
fox_checkpoint() {
    if [[ -n ${X6873_AUDIT:-} ]]; then
        printf '%s\n' "$1" > "$X6873_AUDIT/checkpoint" || exit 1
    fi
}
fox_checkpoint envsetup
set +euo pipefail
# shellcheck disable=SC1091
source build/envsetup.sh >&2
rc=$?
if ((rc)); then exit "$rc"; fi
fox_checkpoint device-env
[[ ${FOX_DEVICE_ENV:-} == X6873 ]] || exit 1
fox_checkpoint manifest-root
[[ ${FOX_MANIFEST_ROOT:-} == "$root" ]] || exit 1
fox_checkpoint stale-receipt
[[ ! -e $receipt && ! -L $receipt ]] || exit 1
fox_checkpoint dependencies
# Only the pinned OrangeFox setup supplies the minimal-manifest default.
[[ ${ALLOW_MISSING_DEPENDENCIES:-} == true ]] || exit 1
fox_checkpoint lunch
lunch twrp_X6873-ap2a-eng >&2
rc=$?
if ((rc)); then exit "$rc"; fi
set -euo pipefail
fox_checkpoint product
[[ $TARGET_PRODUCT == twrp_X6873 ]]
fox_checkpoint release
[[ $TARGET_RELEASE == ap2a ]]
fox_checkpoint variant
[[ $TARGET_BUILD_VARIANT == eng ]]
# Android reads BUILD_VAR_CACHE_READY after lunch unsets it. Limit the
# nounset exception to the envsetup function in each command substitution.
fox_build_var() {
    set +u
    get_build_var "$1"
}
fox_checkpoint device
target=$(fox_build_var TARGET_DEVICE)
[[ $target == Infinix-X6873 ]]
fox_checkpoint arch
arch=$(fox_build_var TARGET_ARCH)
[[ $arch == arm64 ]]
fox_checkpoint product-out
out=$(fox_build_var PRODUCT_OUT)
[[ $(realpath -m "$out") == "$root/out/target/product/Infinix-X6873" ]]
fox_checkpoint receipt
[[ -f $receipt && ! -L $receipt && -O $receipt ]]
fox_checkpoint receipt-root
grep -Fxq "declare -x FOX_MANIFEST_ROOT=\"$root\"" "$receipt"
fox_checkpoint receipt-device
grep -Fxq 'declare -x FOX_DEVICE_ENV="X6873"' "$receipt"
fox_checkpoint dependencies
[[ $ALLOW_MISSING_DEPENDENCIES == true ]]
grep -Fxq 'declare -x ALLOW_MISSING_DEPENDENCIES="true"' "$receipt"
fox_checkpoint receipt-hash
sha256sum "$receipt"
if [[ ${2:-preflight} == build || ${2:-} == ci-build ]]; then
    fox_checkpoint fox-flags
    [[ $FOX_VENDOR_BOOT_RECOVERY == 1 && $FOX_USE_DMSETUP == 1 ]]
    fox_checkpoint stale-output
    [[ ! -e $out/vendor_boot.img && ! -L $out/vendor_boot.img ]]
    opts=()
    mode=$2
    phase() { if [[ $mode == ci-build ]]; then echo "$1" > "$X6873_AUDIT/phase"; fi; }
    if [[ $2 == ci-build ]]; then
        helper=(python3 -B device/infinix/Infinix-X6873/tools/ci/build.py)
        fox_checkpoint patched-source
        "${helper[@]}" preflight --patched --top "$root" --audit "$X6873_AUDIT" >&2
        phase capacity
        jobs=$(python3 -B device/infinix/Infinix-X6873/tools/ci/runner.py "${root%/*}" --phase post-sync --sample before-soong)
        [[ $jobs =~ ^[1-4]$ ]]
        if [[ $JOBS =~ ^[1-4]$ ]] && ((jobs < JOBS)); then JOBS=$jobs; fi
        opts=(X6873_CI=1 "X6873_AUDIT=$X6873_AUDIT")
        umask 022
    fi
    set +u
    phase soong
    if [[ $mode == ci-build ]]; then
        python3 -B device/infinix/Infinix-X6873/tools/ci/soong.py "$JOBS" "${opts[@]}" > "$X6873_AUDIT/soong.log" 2>&1 || exit $?
    else
        build/soong/soong_ui.bash --make-mode nothing >&2 || exit $?
    fi
    phase host-tools
    m host_init_verifier checkvintf assemble_vintf "${opts[@]}" >&2 || exit $?
    phase graph
    if [[ $2 == ci-build ]]; then
        "${helper[@]}" graph --top "$root" --audit "$X6873_AUDIT" >&2 || exit $?
    else
        python3 -B device/infinix/Infinix-X6873/tools/ci/build.py dependencies --top "$root" --audit "$X6873_AUDIT" >&2 || exit $?
    fi
    phase mka
    mka -j"${JOBS:?}" adbd vendorbootimage "${opts[@]}" >&2 || exit $?
    set -u
    [[ -s $out/vendor_boot.img && ! -L $out/vendor_boot.img ]]
fi
