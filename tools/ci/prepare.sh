#!/usr/bin/env bash
set -euo pipefail
work=$1
python3 -B tools/ci/runner.py "$work"
packages=()
for pkg in git git-lfs gnupg ca-certificates curl patch; do
    if ! status=$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null) || [[ $status != 'install ok installed' ]]; then
        packages+=("$pkg")
    fi
done
if ((${#packages[@]})); then
    sudo apt-get update -qq
    sudo apt-get install -y --no-install-recommends "${packages[@]}"
fi
curl -fsSL --max-time 60 --retry 1 'https://gerrit.googlesource.com/git-repo/+/16f1a021f00cb62b8cc8b46e60b4a62060a37dac/repo?format=TEXT' | base64 -d > "$work/bin/repo"
grep '  repo$' tools/ci/tools.sha256 | (cd "$work/bin" && sha256sum -c -)
chmod 700 "$work/bin/repo"
python3 -B tools/ci/runner.py "$work"
