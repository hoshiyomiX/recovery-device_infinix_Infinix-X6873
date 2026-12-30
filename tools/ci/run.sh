#!/usr/bin/env bash
set -euo pipefail
[[ $GITHUB_EVENT_NAME == workflow_dispatch && $GITHUB_REPOSITORY == hoshiyomiX/recovery-device_infinix_Infinix-X6873 ]]
[[ $GITHUB_REF == refs/heads/x6873/fox14-sp02 && $GITHUB_RUN_ATTEMPT == 1 ]]
[[ $OWNER_ID =~ ^[1-9][0-9]*$ && $GITHUB_ACTOR_ID == "$OWNER_ID" && -n $GITHUB_ACTOR && $TRIGGERING_ACTOR == "$GITHUB_ACTOR" ]]
[[ $GITHUB_SHA =~ ^[a-f0-9]{40}$ && $GITHUB_RUN_ID =~ ^[1-9][0-9]{0,19}$ ]]
if [[ $1 == authorize ]]; then exit 0; fi
[[ $GITHUB_RUN_ID =~ ^[0-9]+$ && $RUNNER_KIND == github-hosted && $RUNNER_ARCH == X64 && $RUNNER_OS == Linux ]]
grep -qx VERSION_CODENAME=noble /etc/os-release
umask 077
work=$RUNNER_TEMP/fox14-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT
[[ $(realpath -m "$work") == "$work" && $work != *' '* ]]
top=$work/fox_14.1
clean=(env -i HOME="$work/home" USER="$USER" LOGNAME="$USER" PATH="$work/bin:/usr/local/bin:/usr/bin:/bin" LANG=C.UTF-8 TZ=UTC REPO_REV=v2.75 USE_SSH=0 GIT_TERMINAL_PROMPT=0)
audit=$work/audit
device=$top/device/infinix/Infinix-X6873
if [[ $1 == prepare ]]; then
    [[ $(git rev-parse HEAD) == "$GITHUB_SHA" && -z $(git status --porcelain) ]]
    git merge-base --is-ancestor 38ca85b354bf68c6022922f21bfb1b3cea657b32 "$GITHUB_SHA"
    mkdir "$work" "$work"/{bin,home,audit}
fi
[[ -d $audit && ! -L $audit && $1 =~ ^(prepare|capacity|sync|compile|inspect|swap_cleanup)$ ]]
start=$(cut -d. -f1 /proc/uptime)
monitor_pid=
finish() {
    local rc=$? now
    if [[ -n $monitor_pid ]]; then
        kill "$monitor_pid" 2>/dev/null || :
        wait "$monitor_pid" 2>/dev/null || :
    fi
    if ! { now=$(cut -d. -f1 /proc/uptime) &&
        printf '{"seconds":%d,"code":%d}\n' "$((now-start))" "$rc" > "$audit/$1-time.json"; } 2>/dev/null; then
        if ((rc == 0)); then rc=1; fi
    fi
    exit "$rc"
}
trap 'finish "$1"' EXIT
if [[ $1 == capacity || $1 == sync ]]; then
    # Bash reports a signalled child after restoring command-local redirects.
    # Keep stderr private throughout, including log setup and serialization.
    exec 2>/dev/null
    exec 2>"$audit/$1.log"
    rc=0
    {
        if [[ $1 == capacity ]]; then
            checkpoint=capacity
            python3 -B tools/ci/runner.py "$work" --phase build --sample before-sync || rc=$?
        else
            checkpoint=after-sync
            "${clean[@]}" bash tools/ci/sync.sh "$work" "$GITHUB_WORKSPACE" "$GITHUB_SHA"
            python3 -B tools/ci/runner.py "$work" --phase post-sync --sample after-sync > "$audit/jobs" || {
                rc=$?
                echo AFTER-SYNC > "$audit/reason" || :
            }
        fi
    } >&2
    # Only the allowlisted serializer inherits public stdout.
    python3 -B tools/ci/report.py --summary "$audit" "$checkpoint" || {
        summary_rc=$?
        if ((rc == 0)); then rc=$summary_rc; fi
    }
    exit "$rc"
fi
if [[ $1 == compile ]]; then
    python3 -B tools/ci/heartbeat.py "$work" 2>/dev/null &
    monitor_pid=$!
fi
exec >"$audit/$1.log" 2>&1
case $1 in
    prepare)
        python3 -B tools/stage_recovery.py --check --ci-index || {
            rc=$?; echo BLOCKED-STOCK-INPUT > "$audit/reason"; exit "$rc"
        }
        bash tools/ci/prepare.sh "$work" build ;;
    swap_cleanup)
        python3 -B tools/ci/swap.py cleanup "$work" ;;
    compile)
        cd "$top"
        rc=0
        "${clean[@]}" SYNC="$work/sync" AUDIT="$audit" EXPECTED_SHA="$GITHUB_SHA" JOBS="$(<"$audit/jobs")" \
            bash "$device/tools/build-fox.sh" ci-build || rc=$?
        python3 -B "$device/tools/ci/runner.py" "$work" --phase post-sync --sample after-build || {
            if ((rc == 0)); then rc=1; fi
        }
        exit "$rc" ;;
    inspect)
        cd "$device"
        "${clean[@]}" python3 -B tools/check_image.py --intermediate --audit "$audit" \
            --built "$top/out/target/product/Infinix-X6873/vendor_boot.img" ;;
    *) exit 2 ;;
esac
