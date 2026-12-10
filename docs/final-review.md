# SP02 refresh review

The independent read-only review compared archive baseline `4aea99d` with implementation `f1bd5ff`. It found no Critical issues, one Important refresh bug and two Minor inventory issues. The author reproduced and fixed the Important issue in one follow-up pass.

## Fixed

A removal recorded by an earlier sync must not delete a public asset that returns in a later firmware. Sync now retires historical removals for current assets and rejects a contradictory current asset/removal list before writing anything. `test_refresh_restores_asset_after_previous_removal` exercises present → absent → present through the actual local sync path; `test_conflicting_current_removal_is_rejected_before_writes` verifies that an invalid export preserves both the original file and manifest. Only the root-export subprocess is substituted with an in-memory TAR fixture. Both tests failed before the change and pass afterward; the full suite has 24 passing tests.

## Deferred Minor issues

- An optional `docs/stock` reference that disappears on a later source device can remain on disk after dropping out of the inventory. This concerns reference copies; required overlay VINTF reads fail if missing. Previously inventoried reference files should be reconciled explicitly on future syncs.
- Three Boot dependency entries name a mounted system provider while the exported asset records its PLATFORM-fragment source. The manifest's asset SHA256/source identifies the actual bytes. Dependency provenance should be derived from a single destination selection, with conflicting payloads rejected before destination deduplication. Current provider filenames/hashes pass verification; this does not establish ABI compatibility.

## Verification and limits

Offline manifest verification passes for 490 assets and 297 modules. The local init checker reports no errors across six init and three ueventd files. It is a subset checker, not Android's build parser. The review's isolated make check found that the inspected TeamWin 14.1 importer preserves the TW/OF variables into BoardConfig; its bootstrap supplies both manager-readiness properties. Its libmodprobe honors the `clkbuf` soft pre-dependency despite the generated load-list ordering.

`git diff --check` on new edits passes. Against the archive baseline it reports 190 whitespace warnings, all in byte-preserved `docs/stock` reference files. These references remain identical to their inventoried source bytes; they were not reformatted to suppress warnings.

No complete Android source workspace or X6873 recovery failure log was available. There is no build, flash or CE-unlock success claim. Final ramdisk imports/service duplication, ELF symbols/linker namespaces, kernel KMI/modversions and credential-to-CE behavior require the selected build and recovery runtime. Source compatibility findings are recorded in [decryption-sp02.md](decryption-sp02.md).

## Decisions and their risks

| Decision | Reason | Remaining cost if wrong |
|---|---|---|
| Use an archive-backed local branch | No existing checkout; no git clone requested | Local baseline lacks upstream history |
| Persist the previously approved plan during execution | Earlier Plan mode blocked writes | Conversation remains the original specification |
| Record six missing module labels as explicit runtime exceptions | Consumers are Live without the named providers on the source kernel | Another kernel can fail; KMI/runtime checks remain required |
| Source generic system ABI libraries from recovery; isolate vendor/VNDK providers per service | Preserve platform ABI and the working vendor provider chain | Incompatible source or namespace rules can still prevent linking |
| Import TEE/Boot declarations explicitly outside auto-load directories | Avoid duplicate imports across init variants | Final image must preserve these paths and avoid stock duplicates |
| Leave final ramdisk integration pending | No generated recovery image is available | Imports or services can still fail after packaging |
| Leave symbol and namespace compatibility pending | Filename closure does not prove ABI | Processes can still fail to start in recovery |
| Leave KMI/modversions compatibility pending | Stock Android loading proves only the current source kernel | Recovery with another boot kernel can reject modules |
| Leave credential/CE success pending | Live Android is already unlocked; no TWRP attempt was made | Decryption can still fail at the client/HAT/keystore stage |
