#!/usr/bin/env bash
set -euo pipefail
[[ $# == 1 && ( $1 == preflight || $1 == build || $1 == ci-build ) && $(uname -sm) == 'Linux x86_64' ]]
top=$(pwd -P)
device=$top/device/infinix/Infinix-X6873
[[ $(realpath "$0") == "$device/tools/build-fox.sh" ]]
[[ ${JOBS:?} =~ ^[1-9][0-9]*$ && ${SYNC:?} == /* && ${AUDIT:?} == /* && -d $AUDIT ]]
umask 077
if [[ $1 == ci-build ]]; then
    [[ ! -v STOCK && ! -v X6873_STOCK && ! -v PREFLIGHT && ! -v X6873_INDEX && $JOBS -le 4 ]]
    [[ $AUDIT == "${top%/*}/audit" && $(realpath "$AUDIT") == "$AUDIT" && ! -e out && ! -L out ]]
    [[ ${EXPECTED_SHA:?} =~ ^[a-f0-9]{40}$ && $(git -C "$device" rev-parse HEAD) == "$EXPECTED_SHA" ]]
    for name in build.json owners.json inspection.json graph.json postimages.json verified.json lunch.sha256; do
        [[ ! -e $AUDIT/$name && ! -L $AUDIT/$name ]]
    done
    echo source > "$AUDIT/phase"
else
    [[ ${STOCK:?} == /* && -f $STOCK && ! -L $STOCK ]]
    [[ $(sha256sum < "$STOCK") == '74c0fded4c145a93502c8c4562d0e25ae537d8184e32a60ec02ff0e451505cf7  -' ]]
fi
python3 -B "$device/tools/fox_source.py" --top "$top" --sync "$SYNC" --report "$AUDIT/source.json"
series=$device/patches/fox-14.1/series.json
patches() {
    python3 -B "$device/tools/fox_patches.py" "$1" --top "$top" --series "$series"
}
if [[ $1 == ci-build ]]; then
    ci() { python3 -B "$device/tools/ci/build.py" "$@" --top "$top" --audit "$AUDIT"; }
    session() (
        echo session > "$AUDIT/checkpoint"
        mkdir -m 700 /tmp/X6873
        trap 'rm -f /tmp/X6873/fox_env.sh; rmdir /tmp/X6873' EXIT
        env -i HOME="$HOME" USER="$USER" PATH="$PATH" LANG=C.UTF-8 TZ=UTC FOX_BUILD_DEVICE=X6873 \
            JOBS="$JOBS" X6873_AUDIT="$AUDIT" ALLOW_MISSING_DEPENDENCIES=false \
            bash --noprofile --norc "$device/tools/fox-lunch.sh" /tmp/X6873/fox_env.sh "$1" > "$2/lunch.sha256" 2> "$2/lunch.log"
        echo checksum > "$AUDIT/checkpoint"
        sha256sum --check --status "$2/lunch.sha256"
    )
    ci source --sha "$EXPECTED_SHA"
    echo preflight > "$AUDIT/phase"
    mkdir "$AUDIT/ci-preflight"
    session preflight "$AUDIT/ci-preflight"
    echo source-recheck > "$AUDIT/checkpoint"
    ci preflight
    echo patch > "$AUDIT/phase"
    patches check > "$AUDIT/postimages.json"
    patches apply
    patches verify > "$AUDIT/applied.json"
    cmp "$AUDIT/postimages.json" "$AUDIT/applied.json"
    jobs=$(python3 -B "$device/tools/ci/runner.py" "${top%/*}" --phase post-sync --sample before-soong)
    if ((jobs < JOBS)); then JOBS=$jobs; fi
    echo lunch > "$AUDIT/phase"
    session ci-build "$AUDIT"
    echo postcheck > "$AUDIT/phase"
    patches verify > "$AUDIT/verified.json"
    cmp "$AUDIT/postimages.json" "$AUDIT/verified.json"
    ci record
    exit 0
fi
if [[ $1 == build ]]; then
    [[ ! -e $AUDIT/build.json && ! -e $top/out ]]
    python3 -B - "$device/tools" "$AUDIT/source.json" "${PREFLIGHT:?}/preflight.sha256" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from fox_source import check_preflight
check_preflight(Path(sys.argv[2]),Path(sys.argv[3]))
PY
    (cd "$device" && STOCK="$STOCK" python3 -B tools/check_fox.py host) > "$AUDIT/host.log" 2>&1
    patches check > "$AUDIT/postimages.json"
    patches apply
    patches verify
fi

# printconfig writes here unconditionally. Reserve a new private directory;
# never reuse or remove an existing lunch environment.
mkdir -m 700 /tmp/X6873
receipt=/tmp/X6873/fox_env.sh
trap 'rm -f -- "$receipt"; rmdir /tmp/X6873' EXIT
env -i HOME="$HOME" USER="$USER" PATH="$PATH" LANG=C.UTF-8 TZ=UTC FOX_BUILD_DEVICE=X6873 \
    JOBS="$JOBS" X6873_STOCK="$STOCK" X6873_AUDIT="$AUDIT" ALLOW_MISSING_DEPENDENCIES=false \
    bash --noprofile --norc "$device/tools/fox-lunch.sh" "$receipt" "$1" > "$AUDIT/lunch.sha256" 2> "$AUDIT/$1.log"
if [[ $1 == build ]]; then
    patches verify > "$AUDIT/verified.json"
    cmp "$AUDIT/postimages.json" "$AUDIT/verified.json"
fi
sha256sum --check --status "$AUDIT/lunch.sha256"
python3 -B - "$device/tools" "$AUDIT/source.json" "$1" <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import fox_source as fox
baseline = json.loads(Path(sys.argv[2]).read_bytes())['baseline']
audit = Path(sys.argv[2]).parent
diffs = fox.load_locks(fox.LOCKS)[2]
if sys.argv[3] == 'build':
    diffs.update(json.loads((audit/'verified.json').read_bytes()))
errors = fox.check_after_lunch(Path.cwd(), baseline, diffs)
if errors:
    raise SystemExit('\n'.join(errors))
if sys.argv[3] == 'build':
    device = Path(sys.argv[1]).parent
    out = Path('out/target/product/Infinix-X6873')
    def sha(path):
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise SystemExit('missing build evidence '+str(path))
        return fox.digest(path.read_bytes())
    result = dict(status='COMPILED-UNREVIEWED',device='X6873',device_commit=baseline['device_sha'],
                  source_lock_sha256=sha(audit/'source.json'),series_sha256=sha(device/'patches/fox-14.1/series.json'),
                  recovery_sha256=sha(out/'recovery/root/system/bin/recovery'),
                  intermediate_sha256=sha(out/'vendor_boot.img'),postimages=diffs,
                  lunch_sha256=(audit/'lunch.sha256').read_text().split()[0])
    with (audit/'build.json').open('x') as handle:
        json.dump(result,handle,sort_keys=True,indent=2)
    print('COMPILED-UNREVIEWED: INTERMEDIATE-NOT-FLASHABLE')
else:
    with (audit/'preflight.sha256').open('x') as handle:
        handle.write(fox.digest((audit/'source.json').read_bytes())+'\n')
    print('PASS-PREFLIGHT')
PY
