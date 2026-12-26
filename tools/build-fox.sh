#!/usr/bin/env bash
set -euo pipefail
[[ $# == 1 && $1 == preflight && $(uname -sm) == 'Linux x86_64' ]]
top=$(pwd -P)
device=$top/device/infinix/Infinix-X6873
[[ $(realpath "$0") == "$device/tools/build-fox.sh" ]]
[[ ${JOBS:?} =~ ^[1-9][0-9]*$ && ${SYNC:?} == /* && ${AUDIT:?} == /* && ${STOCK:?} == /* ]]
[[ -d $AUDIT && -f $STOCK && ! -L $STOCK ]]
umask 077
[[ $(sha256sum < "$STOCK") == '74c0fded4c145a93502c8c4562d0e25ae537d8184e32a60ec02ff0e451505cf7  -' ]]
python3 -B "$device/tools/fox_source.py" --top "$top" --sync "$SYNC" --report "$AUDIT/source.json"

# printconfig writes here unconditionally. Reserve a new private directory;
# never reuse or remove an existing lunch environment.
mkdir -m 700 /tmp/X6873
receipt=/tmp/X6873/fox_env.sh
trap 'rm -f -- "$receipt"; rmdir /tmp/X6873' EXIT
env -i HOME="$HOME" USER="$USER" PATH="$PATH" LANG=C.UTF-8 TZ=UTC FOX_BUILD_DEVICE=X6873 \
    bash --noprofile --norc "$device/tools/fox-lunch.sh" "$receipt" > "$AUDIT/lunch.sha256"
python3 -B - "$device/tools" "$AUDIT/source.json" <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import fox_source as fox
baseline = json.loads(Path(sys.argv[2]).read_bytes())['baseline']
errors = fox.check_after_lunch(Path.cwd(), baseline, fox.load_locks(fox.LOCKS)[2])
if errors:
    raise SystemExit('\n'.join(errors))
PY
sha256sum --check --status "$AUDIT/lunch.sha256"
echo PASS-PREFLIGHT
