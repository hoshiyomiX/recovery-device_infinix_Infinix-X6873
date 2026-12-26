#!/usr/bin/env bash
set -euo pipefail
work=$1 device=$2 sha=$3
sync=$work/sync
top=$work/fox_14.1
dest=$top/device/infinix/Infinix-X6873
verify=(python3 -B "$device/tools/fox_source.py")
[[ $sha =~ ^[a-f0-9]{40}$ && ! -e $sync && ! -e $top && ! -L $top && ! -L $sync ]]
[[ $(git -C "$device" rev-parse HEAD) == "$sha" ]]
git -C "$device" merge-base --is-ancestor 38ca85b354bf68c6022922f21bfb1b3cea657b32 "$sha"
"${verify[@]}" --check-locks
git config --global user.name 'Fox CI'
git config --global user.email fox-ci@example.invalid
git clone https://gitlab.com/OrangeFox/sync.git "$sync"
git -C "$sync" checkout --detach 361607de14684e0b32f5c691d17a2b9d67e683f0
"${verify[@]}" --bootstrap --sync "$sync"
cd "$sync"
rc=0
./orangefox_sync.sh --branch 14.1 --path "$top" </dev/null || rc=$?
df -B1 --output=avail,iavail "$work" || :
if ((rc)); then exit "$rc"; fi
[[ $(git -C "$top/.repo/repo" rev-parse HEAD) == 16f1a021f00cb62b8cc8b46e60b4a62060a37dac ]]
"${verify[@]}" --align --top "$top"
[[ ! -e $dest && ! -L $dest && $(realpath -m "$dest") == "$dest" ]]
git -C "$device" worktree add --detach "$dest" "$sha"
for tree in "$device" "$dest"; do
    [[ $(git -C "$tree" rev-parse HEAD) == "$sha" ]]
    status=$(git -C "$tree" status --porcelain)
    [[ -z $status ]]
done
