# OrangeFox X6873: manual SP02 build

### Stage 2A result: runner disconnected during Soong

[Run 52295783148](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/52295783148)
on `bb90b7c7c26e8a418dcda4cb57eaa10c5f2c8cf8` (attempt 1) passed authorization,
host checks, capacity and sync. GitHub reported lost runner communication;
compile ended with exit 143 after 16 min 13 s. Inspection, reporting and
upload were skipped (zero artifacts). No evidence reached `host-tools`,
the five target checks or `mka`. CI build acceptance remains open.

Both runs used runner 2.338.2 and image 20261129.29.1. The 33 samples in
2A first showed source, preflight, lunch and Soong at 0, 150, 240 and 360 s.
The table compares baseline → 2A by phase; memory and disk are in GiB.

| Phase | Samples | Min available RAM | Max swap used | Min free disk | Max PSI some avg10 (%) |
|---|---:|---:|---:|---:|---:|
| source | 3 → 5 | 14.431 → 14.619 | 0.001 → 0.121 | 30.327 → 30.281 | 0.32 → 0.24 |
| preflight | 3 → 3 | 14.427 → 14.493 | 0.119 → 0.120 | 30.215 → 30.167 | 0.30 → 0.18 |
| lunch | 2 → 4 | 14.496 → 14.482 | 0.113 → 0.120 | 30.139 → 30.090 | 0.15 → 0.00 |
| soong | 7 → 21 | 0.962 → 0.782 | 2.955 → 3.000 | 29.524 → 29.467 | 21.32 → 11.66 |

All 20 identifiable `soong_build` samples showed two allowed CPUs. RSS ranged
from 2.259 to 13.924 GiB. At 960 s all 3,221,221,376 swap bytes were in use.
Free inodes bottomed at 17,956,165. `oom_kill` stayed at zero. The CPU limit
was observable but memory pressure persisted; the disconnect cause is unproven.

**Stage 2B capacity:** reaching 12 GiB swap needs 9,663,680,512 more bytes.
The first post-sync heartbeat had 30.281 GiB free. Allocating there would
leave 21.281 GiB, short of the 28 GiB gate by 6.719 GiB before growth.
No independent filesystem was verified. No swap change or retry was made.

### Stage 2A: initial Soong parallelism

[Baseline run 52058753639](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/52058753639)
on `e4bbe50` emitted 15 heartbeats before contact was lost. `soong` first
appeared at 240 s and was still visible at 420 s. The last sample showed
0.962 GiB available RAM, 2.955 GiB swap used, 21.32% memory PSI `some avg10`
and 29.524 GiB free disk. `oom_kill` stayed at 0. This shows memory pressure,
but does not establish why the runner disconnected. There was no artifact
or evidence that `mka` ran.

Only the initial `ci-build` invocation of `soong_ui.bash --make-mode ... nothing`
uses the first N allowed CPUs and `-jN`, where N is the minimum of 2, `JOBS`
and the allowed CPU count. Affinity setup failure stops the launch with
`soong-affinity-setup`. Host tools and `mka` retain their normal parallelism.
Keep the runner's existing swap and capacity checks. This tests a combined
profile, not a hard RAM limit or either control in isolation.

At `build/soong@e2019ecc`, explicit `-j` controls bootstrap Ninja (otherwise
`NumCPU()+2`). `build/blueprint@cf7fdff3` starts tools with `env -i` and sets
`GOMAXPROCS` from `runtime.NumCPU()`. Go 1.21.4 at `prebuilts/go/linux-x86@278e43da`
uses Linux affinity for that count, so the launcher sets affinity before exec.

Compare the 30-second heartbeats by phase, including any graph regeneration
during `host-tools` or `mka`:

- `swap_total_bytes`: host swap capacity from `SwapTotal`.
- `soong_cpu_count`: CPUs allowed by the sampled `soong_build` process's affinity.
- `soong_rss_bytes`: that process's `VmRSS` in bytes at sampling time, not
  peak memory or total job usage.

`null` means unknown. Process measurements require one identifiable `soong_build`
under this build's output directory. Short runs can fall between samples;
missing, inaccessible or ambiguous evidence cannot verify a limit. Reaching
`host-tools` shows progress; apply the separate `PASS-CI-BUILD` and device
criteria below.

### Earlier runner disconnects

[Eighth dispatch](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/52024961907)
on `1a57437` passed authorization, host checks, capacity and sync. GitHub
reported lost runner communication. The compile step ended with a shutdown
signal (exit 143) after 10m16s, well before its 135-minute timeout. Inspection,
reporting and upload were skipped. No artifact was produced, so the last
compile phase and resource usage at shutdown are unknown.

[Ninth dispatch](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/52033895782)
on the same commit also lost runner communication during compile (11m08s,
exit 143). There were zero artifacts. Neither run establishes an OOM kill.

### Stage 1 diagnostic design

**Approaches.** Post-build sampling depends on runner survival. Instead, emit
one sanitized line at compile start and every 30 seconds directly to Actions.
Keep the current job count, swap, capacity checks and build commands for comparison.
Use only known phases and numeric measurements: available memory, swap used,
one-minute load, memory PSI, free disk and inodes, and the host OOM kill counter.
Unavailable fields are null. An increase in the host counter does not identify
the killed process. Keep build output private and preserve the build exit code.

### Earlier runs

**Previous global Soong failure.**
[Seventh dispatch](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/52019011052)
on `9317bdc` reported eight undefined-module edges before Ninja target checks.
All eight path and dependency SHA-256 pairs matched the pinned Android.bp files:

| Pinned consumer(s) | Missing dependency |
|---|---|
| CTS CVE-2023-40114 | `sts_defaults` |
| CTS car-integration-test-utils-lib, CarSecurityPermissionTest | `car-framework-aconfig-libraries` |
| tradefed-lib-core, tradefed-isolation, tradefed-lite | `tradefed_defaults` |
| gfxstream_host_common_test_support | `gfxstream_defaults` |
| neuralnetworks_utils_hal_1_1 | `neuralnetworks_utils_defaults` |

These are global graph errors. Whether any are reachable from the recovery or
host-tool targets remains unverified. The report also had one unclassified hint.

For the minimal manifest, both isolated sessions now use the pinned OrangeFox
`ALLOW_MISSING_DEPENDENCIES=true` export and verify it in the lunch receipt.
This defers global missing-module failures to the affected Ninja commands.
Before `mka`, inspect the transitive commands of `vendorbootimage`, `adbd`,
`host_init_verifier`, `checkvintf` and `assemble_vintf` separately. An unknown
target, empty command list, failed query or deferred missing dependency blocks
the build. `graph` failures report the target in `checkpoint`. Only the
`vendorbootimage` query supplies the CI staging and recovery flag evidence.

[Sixth dispatch](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/52014600055)
on `68112ec` reached `soong` and exited 1 before host tools, graph checks or
`mka`. The report had no Soong error details. Free disk was 29.77 GiB after failure.

[Fifth dispatch](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/52011369858)
on `04ad8d1` passed preflight, patch replay and the pre-Soong disk check.
The report identified `lunch` without a substage. The pinned OrangeFox setup
overrides `ALLOW_MISSING_DEPENDENCIES` to `true`; the next two runs restored
`false` before lunch, exposing the global graph failures above.

[Fourth dispatch](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/52008337850)
on `1e7e2e0` reached the `device` checkpoint after lunch. The pinned
`build/make` `get_build_var` reproduced exit 1 locally: it reads
`BUILD_VAR_CACHE_READY` after lunch unsets it. Shell nounset is now disabled
only in the three query subshells. Query failures and mismatches remain fatal.

The [earlier pilot](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/51871307373)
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

[Second dispatch](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/51946602281)
on the same runner image stopped before sync. Setup increased free space from
90,816,835,584 to 109,186,637,824 bytes, still 7,851,220,992 bytes short.

If disk alone is still short, `prepare` now selects up to four directories:
`/usr/local/.ghcup`, `/usr/share/swift`, `/opt/hostedtoolcache/CodeQL` and
`/usr/share/miniconda`. Each must exist on the workspace filesystem, with no
symlinks in its path and no mounts at or below the directory. One SHA-pinned
`endersonmenezes/free-disk-space` v4.1.1 batch removes only the selected
folders.

[Third dispatch, attempt 1](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/52003706766)
tested `fb2449355f5566543a684d8501d4f73b727e0605` on runner image
`20261129.29.1` with 4 planned build jobs. `authorize`, `host`, `cleaner`,
`capacity` and `sync` succeeded. Free space increased by 10,295,349,248 bytes
between `before-cleaner` and `before-sync`.

| Sample | Free bytes | Margin against applicable minimum |
| --- | ---: | ---: |
| `before-cleaner` | 109,185,998,848 | 7,851,859,968 bytes below 109 GiB |
| `before-sync` | 119,481,348,096 | 2,443,489,280 bytes above 109 GiB |
| `after-sync` | 32,511,033,344 | 2,446,262,272 bytes above 28 GiB |

Sync took 747 seconds. The first failure was in `compile` after 105 seconds
(`PREFLIGHT`, exit 1), before `mka` ran. `inspect` was skipped and no image
was produced. The report upload succeeded.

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
the run ID, attempt and SHA. Only `cleaner` may be skipped, and only when
`prepare` selected no folders. `CLEANUP` means the required action failed.
An unexpected cleaner outcome is `MISSING-EVIDENCE`.

In `resource_samples`, compare `before-cleaner` (after internal cleanup)
→ `before-sync` (fresh measurement even after a valid skip) → `after-sync`.
An initial gap is observational. Even if the action succeeds, `capacity` must
measure at least 109 GiB free, 1,000,000 free inodes and 12 GiB effective RAM
before sync. After sync and before Soong the limits are 28 GiB, 300,000 inodes
and 12 GiB RAM.
`BLOCKED-CAPACITY` reports shortfalls in bytes or inodes. `BUILD-GRAPH` means
required flags or the staging command could not be proved before compilation.
Check `first_failure`, `phase`, `reason` and `exit_code` before another dispatch.
For `soong` failures, `soong_errors` lists up to 12 distinct diagnostic hints
from the first 8 MiB of private output. Categories are fixed; match optional
project and line against pinned sources. `file_sha256` hashes the relative path
and `dependency_sha256` hashes the undefined module name, both without newline.
An empty list means no recognized diagnostic, not a successful build.
`MISSING-EVIDENCE` rejects incomplete or inconsistent receipts.

`PASS-CI-BUILD` requires source counts 660 projects, 32 critical, 2 external,
4 sync diffs, 1 file pin and 0 errors, plus matching build and inspection
digests. Its ceiling is `COMPILED-UNREVIEWED`, `INTERMEDIATE-NOT-FLASHABLE`.
Both `effective_image` and `hardware` remain `NOT-RUN`. Continue with the
[private build](fox-build.md), [T10 image review](image-review.md) and T11
device evidence before claiming CE or readiness.
