#!/usr/bin/env bash
set -euo pipefail
work=$1
[[ ${RUNNER_KIND:-} == github-hosted && ${RUNNER_OS:-} == Linux && ${RUNNER_ARCH:-} == X64 ]] || {
    echo INVALID-RUNNER >&2; exit 1
}
grep -qx VERSION_CODENAME=noble /etc/os-release
[[ $(realpath "$work") == "$work" && -O $work && $(stat -c %a "$work") == 700 ]]
phase=${2:-source}
required=(git git-lfs gnupg ca-certificates curl patch)
if [[ $phase == build ]]; then
    required+=(python3 rsync file gperf build-essential gcc-multilib g++-multilib flex bison bc zip unzip
               lz4 cpio libxml2-utils xsltproc zlib1g-dev lib32z1-dev libncurses-dev libssl-dev liblz4-dev libelf-dev kmod)
fi
python3 -B tools/ci/runner.py "$work" --phase "${phase/build/setup}" --sample before-setup
trap 'echo MISSING-DEPENDENCY > "$work/audit/reason"' EXIT
packages=()
for pkg in "${required[@]}"; do
    if ! status=$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null) || [[ $status != 'install ok installed' ]]; then
        packages+=("$pkg")
    fi
done
if ((${#packages[@]})); then
    sudo apt-get update -qq
    apt-get -s install --no-install-recommends "${packages[@]}" || { echo MISSING-DEPENDENCY >&2; exit 1; }
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${packages[@]}"
fi
if [[ $phase == build ]]; then
    for tool in python3 git git-lfs make readelf lz4 cpio bc; do
        command -v "$tool" >/dev/null || { echo "MISSING-DEPENDENCY $tool" >&2; exit 1; }
    done
    python3 -B -c 'import ctypes; ctypes.CDLL("liblz4.so.1")' || { echo MISSING-DEPENDENCY liblz4 >&2; exit 1; }
fi
trap - EXIT
curl -fsSL --max-time 60 --retry 1 'https://gerrit.googlesource.com/git-repo/+/16f1a021f00cb62b8cc8b46e60b4a62060a37dac/repo?format=TEXT' | base64 -d > "$work/bin/repo"
grep '  repo$' tools/ci/tools.sha256 | (cd "$work/bin" && sha256sum -c -)
chmod 700 "$work/bin/repo"
if [[ $phase == build ]]; then
    python3 -B tools/ci/runner.py "$work" --phase build --sample before-cleaner
else
    python3 -B tools/ci/runner.py "$work" --phase "$phase" --sample before-sync
fi
