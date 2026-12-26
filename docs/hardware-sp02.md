# X6873 SP02 hardware acceptance

**BLOCKED-HARDWARE.** No candidate is approved. Recovery CE unlock, active boot
backup, flash and restore: **NOT TESTED**. The file-backed slot matrix does not
authorize physical writes. No slot switching is required for this procedure.

Before testing, independently verify `PASS-BUILD` and `PASS-IMAGE` for the exact
firmware `X6873-16.3.0.160SP02(OP003PF001AZ)`. Confirm owner approval, known
physical slot, idle snapshot state, sufficient power, independent backup, verified
rollback hashes and a supported recovery boot method. Stop if any check is unknown
or requires changing protection state. In normal Android prepare a nonempty,
nonsensitive test file in user 0 CE storage. Keep its SHA-256 locally.

Stop on the first failure. Do not retry credentials automatically, format storage,
clear keys or change the owner's PIN. No boot partition write is part of CE testing.

| Stage | Required observation |
| --- | --- |
| S0 | Cold recovery boot on the same slot; display, touch and ADB work. CE locked, test file unavailable. |
| S1 | UFS, F2FS and required modules work. TEE nodes accessible, correct read-only persist mount, no provisioning or daemon restart loop. |
| S2 | Actual binder registration of KeyMint, keystore2, Gatekeeper and authorization. Matching SPL and versions, no linker or ABI errors. |
| S3 | F2FS metadata and mapped F2FS data, DE available, CE locked. No corrective fsck or format. |
| S4 | Owner enters the credential in recovery UI. Android authorization succeeds and user 0 CE becomes available. |
| S5 | File hash matches. A second cold boot starts locked and succeeds again. Stock Android boots and unlocks with the original credential; file still matches. |
| S6 | Display, touch, brightness, ADB reconnect, unlocked MTP, sideload transport, fastbootd enumeration/getvar/reboot, recovery reboot, unchanged slot and operation guards. |

Sideload transport is separate from installation. The Fox guards cannot control
arbitrary external binaries with block access or the bootloader. Active operations
remain blocked; use ordinary files for both-slot tests. Physical write tests require
a separate authorized lab device. Leave S6 absent if incomplete.

## Local evidence format

Keep `build.json`, `image.json` and `hardware.json` in the private audit directory.
The checker validates consistency of reviewed reports, not their authenticity.
Never promote a compilation receipt, SEED or test fixture to a passing report.

All three records share `device` (`X6873`), `firmware`, `source_lock_sha256`,
`device_commit` (40 hex), and `recovery_sha256`. Build and image require matching
`intermediate_sha256` and their respective pass statuses. Image and hardware
share the final `image_sha256`. Use lowercase hex. Hardware adds only:

- `slot`: `_a` or `_b`.
- `ce_sha256`: `reference`, `first`, `second`, `android` digests of the same test file.
- `stages`: ordered objects containing `stage` (`S0` through `S5`, optionally `S6`),
  `slot`, increasing integer `seconds` since start and `checks`. Use the exact
  boolean fields in `STAGES` in `tools/check_evidence.py`. No free text, logs,
  identifiers, credentials, tokens or personal paths.

Run `python3 -B tools/check_evidence.py --audit "$AUDIT"`. Complete S0–S5
can report `PASS-CE` while a missing or failed S6 still exits nonzero with
`BLOCKED-READY`. `READY` requires all stages. A shell, property or DE mount
alone does not demonstrate CE access.
