#!/usr/bin/env bash
set -euo pipefail
[[ $GITHUB_EVENT_NAME == push && $GITHUB_REPOSITORY == hoshiyomiX/recovery-device_infinix_Infinix-X6873 ]]
[[ $GITHUB_REF == refs/heads/x6873/fox14-sp02 && $GITHUB_RUN_ATTEMPT == 1 ]]
[[ $GITHUB_ACTOR_ID == "$OWNER_ID" && $PILOT_TRIGGER == "$GITHUB_ACTOR" ]]
[[ $REQUESTED == true && $MODE == source ]]
if [[ $1 == authorize ]]; then exit 0; fi
[[ $GITHUB_RUN_ID =~ ^[0-9]+$ && $RUNNER_KIND == github-hosted && $RUNNER_ARCH == X64 && $RUNNER_OS == Linux ]]
grep -qx VERSION_CODENAME=noble /etc/os-release
umask 077
work=$RUNNER_TEMP/fox14-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT
[[ $(realpath -m "$work") == "$work" && $work != *' '* ]]
top=$work/fox_14.1
clean=(env -i HOME="$work/home" USER="$USER" LOGNAME="$USER" PATH="$work/bin:/usr/local/bin:/usr/bin:/bin" LANG=C.UTF-8 TZ=UTC REPO_REV=v2.75 USE_SSH=0 GIT_TERMINAL_PROMPT=0)
case $1 in
    prepare)
        mkdir "$work" "$work"/{bin,home,audit}
        bash tools/ci/prepare.sh "$work" ;;
    sync)
        "${clean[@]}" bash tools/ci/sync.sh "$work" "$GITHUB_WORKSPACE" "$GITHUB_SHA" ;;
    verify-source)
        cd "$top/device/infinix/Infinix-X6873"
        "${clean[@]}" python3 -B tools/fox_source.py --top "$top" --sync "$work/sync" --report "$work/audit/source.json" ;;
    *) exit 2 ;;
esac
