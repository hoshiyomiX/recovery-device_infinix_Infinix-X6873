# Alpha source contract and limits

**Source-complete SP02 snapshot; not a recovery release.** No successful Android
build, recovery boot or credential-to-CE test is claimed by host checks.

## Immutable inputs

- Upstream: `porting@3c1877f9bdc128b930646381fa098de841b55f63`.
  Its 454-file tree equals the original archive baseline.
- SP02 source: local `021f13129f52e693db21f93824295782b24c3388`, tree
  `34af968112eef0a31667c3a844a08c5ea8442ce0`. Its three commits are replayed
  onto upstream as `92fa9dd`, `39dd342`, `1429fd5`, with the same final tree.
  Source checkout's staged `module_runtime_loaded: nomount` addition is not
  included; runtime metadata here remains the committed evidence.
- Firmware: `X6873-16.3.0.160SP02(OP003PF001AZ)`, kernel 6.1.157.
- [Reference revisions and mapping](alpha-reference.md).

## Complete payload

490 inventoried entries, 116,247,913 bytes: 297 modules, 93 ELF files, 44
trustlets, 24 configs, 19 firmware files, 12 VINTF XML and one DTB. Of these,
464 are overlay files; 25 are stock documentation references and one is
`prebuilt/dtb.img`.

`recovery/root/` has 492 regular files, 116,494,043 bytes: 464 inventoried
plus 28 additional files. The latter include the retained generated shim,
init/fstab/flags/XML and supporting files. All original payload bytes and Git
executable bits are preserved. No blobs are omitted merely because their
deployment compatibility is unresolved.

All 490 records match the committed SP02 input, which is not 490 independent
live-phone confirmations. Prior unprivileged comparison matched 82 readable
paths; 207 were permission-limited and 201 were fragment-derived/generated.
Only three `dependencies[].source` fields differ from the original manifest;
all `assets` and runtime evidence remain unchanged.

## Read-only host gate

```sh
python3 -B tools/check-alpha.py
git diff --check
```

The gate rejects missing/duplicate/unsafe paths, symlinks, special files,
hash/size and executable-bit changes, dependency-origin contradictions and
unexpected/missing overlay files. It runs the existing blob verifier, static
init checker and unit suite. It does not extract, request root, access the
network, load modules, execute target ELF, build, repack or flash.

Independent SHA-256 pins in `tools/check-alpha.py`:

| Input | SHA-256 |
| --- | --- |
| Original 490 asset metadata | `ef8d473ea7679419619efadaf28b5ff27a146e17b319fa2fa6ce886a3a8db976` |
| Original 492 overlay records | `21d715a7431abc675bfc47c0a5f8e81faf429235bc028798b395a0fd4f00dda1` |
| Reviewed manifest after three provenance corrections | `dad00c431d097eb909ea12798506fc0b2e9be2a1204245d0f331de08c0e1522a` |
| Original committed manifest (audit only) | `c8ad5f41512f22b456a7121544eaa5f50641970e927e75824870a5620dfd9f83` |

Asset serialization: sort by path, then `mode:04o TAB size TAB sha256 TAB path
TAB source LF`. Overlay serialization: sort by full repo-relative path, then
`Git-mode:06o SP sha256 SP size SP path LF`. Both use UTF-8. Overlay pins were
derived independently from original Git objects, not the current manifest.
Git distinguishes executable/non-executable, not full Unix read/write modes;
the final ramdisk's installed permissions still require inspection. A legitimate
firmware update must be re-audited and pins reviewed, not silently regenerated.

## CI and manual builds

`.github/workflows/host-checks.yml` runs only host checks, with read-only
repository permissions and no persisted checkout credentials, on `alpha`
pushes and pull requests. Green host CI does not authorize an image release.

The inherited manual `.github/workflows/orfox_X6873.yml` now defaults to
`DEVICE_TREE_BRANCH=alpha`, has no Common input and runs the gate immediately
after device checkout. Its defaults (`MANIFEST_BRANCH=12.1`, release qualifier
`ap2a`, product `fox_X6873`, target `vendorbootimage`) are **not** a validated
combination. Confirm lunch syntax and actual platform/source compatibility in a
pinned workspace first. That workflow still performs broad runner cleanup and
uploads a release after a successful build; this publication does not dispatch
it or endorse its image-selection/release logic. Review those steps before use.

## Release blockers / next evidence

1. Complete pinned Android/OrangeFox source; verify recovery client interfaces,
   symbols/linker namespaces, generated modules, sepolicy, service registration
   and `host_init_verifier` output. Correct inherited inconsistent API/source
   comments and source flags based on that actual source, not version labels.
2. Source provenance for `libverbose_abort_shim.so` remains unresolved; no
   inventoried ELF has a `DT_NEEDED` edge to it. Presence is not deployment
   approval. Resolve its source/necessity before releasing an image.
3. Verify stock SP02 `vendor_boot`, fragment/header layout, DTB and kernel
   KMI/modversions; compare the effective final ramdisk and all installed modes.
   No verified stock-image base is bound to this source publication.
4. Decide active/absent Boot HAL policy and implement/test active-slot-only
   operations, rejecting other-slot, both-slot and ambiguous targets. Merely
   retaining `bootctl` or checking RC syntax does not implement this policy.
5. Evaluate inherited SPL/version spoofing (`2099-12-31` / `99.87.36`), AVB
   test-key settings, missing-dependency allowances and legacy keymaster flags
   against the selected source before any deployment. Unchanged is not approved.
6. Build and inspect an image, then authorized hardware tests: boot, display,
   touch, USB modes, storage/metadata, TEE readiness and credential-to-CE
   interoperability. An already-unlocked Android session is not recovery proof.

See [SP02 compatibility audit](decryption-sp02.md) and
[earlier final review](final-review.md) for additional limitations. This branch
does not claim full functional parity with the MT6878 reference's build,
repack or release machinery.
