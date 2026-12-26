# OrangeFox X6873: manual SP02 build

**Rollout pending.** The [earlier pilot](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/51871307373)
proved `PASS-SOURCE` only. Push and PR checks run offline host tests.

[First dispatch, attempt 1](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/51940928383)
on `19e9aeb` passed authorization and host checks. Runner `20261129.29.1`
(4 CPUs, 4 planned jobs) spent 884 seconds syncing. Free space fell from
84.38 to 3.40 GiB, 24.60 GiB short of the 28 GiB minimum. `BLOCKED-CAPACITY`
stopped compilation and inspection; no image digests were produced.

The pre-sync check now reserves 109 GiB (81 for sync plus 28 for build).
Only on the disposable hosted build VM, if disk alone falls short, setup
checks .NET, GHC and Android SDK directories in order, skipping symlinks and
mounts. It removes unused installations until sufficient space is measured.
An insufficient VM stops before sync. The post-sync check remains mandatory.

## Run from GitHub

The workflow is registered on the default branch `x6873/fox14-sp02`.
Once the target SHA has passed host checks:

1. As repository owner, open **Actions → OrangeFox X6873 → Run workflow**.
2. Select **Use workflow from `x6873/fox14-sp02`**. Verify the branch tip is the
   reviewed commit.
3. Click **Run workflow**. No inputs, private stock upload or separate server
   are needed. Confirm `workflow_dispatch`, SHA, branch, owner and attempt 1.
   For a new approved run use a fresh dispatch, not **Re-run jobs**.

`authorize` gates the reusable `host` job. `fox` uses GitHub-hosted Ubuntu 24.04,
measures capacity, syncs once, checks source locks, resolves the product before
and after patches, checks the Ninja graph, runs at most one `mka`, and inspects
the intermediate. Only `report.json` is uploaded, retained for seven days.
No image, raw logs or signing material are included.

## Read the result

Check all three jobs and the upload, then compare the summary and report with
the run ID, attempt and SHA. Missing or skipped steps cannot establish success.
`BLOCKED-CAPACITY` reports shortfalls in bytes or inodes. `BUILD-GRAPH` means
required flags or the staging command could not be proved before compilation.
Check `first_failure`, `phase`, `reason` and `exit_code` before another dispatch.
`MISSING-EVIDENCE` rejects incomplete or inconsistent receipts.

`PASS-CI-BUILD` requires source counts 660 projects, 32 critical, 2 external,
4 sync diffs, 1 file pin and 0 errors, plus matching build and inspection
digests. Its ceiling is `COMPILED-UNREVIEWED`, `INTERMEDIATE-NOT-FLASHABLE`.
Both `effective_image` and `hardware` remain `NOT-RUN`. Continue with the
[private build](fox-build.md), [T10 image review](image-review.md) and T11
device evidence before claiming CE or readiness.
