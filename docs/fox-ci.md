# OrangeFox X6873: manual SP02 build

**Rollout pending.** The [earlier pilot](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/51871307373)
proved `PASS-SOURCE` only. Push and PR checks run offline host tests. No full
build result has been recorded yet.

## Run from GitHub

Once a maintainer has registered `.github/workflows/fox14-build.yml` on the
default branch and the feature SHA has passed host checks:

1. As repository owner, open **Actions → OrangeFox X6873 → Run workflow**.
2. Select **Use workflow from `x6873/fox14-sp02`**. Verify the branch tip is the
   reviewed commit. The registration stub on the default branch only fails with
   `BOOTSTRAP-ONLY`.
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
