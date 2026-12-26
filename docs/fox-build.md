# X6873 OrangeFox 14.1 source preflight

For owner dispatch see [GitHub Actions](fox-ci.md). CI uses a pinned PLATFORM
metadata index. Its ordered references let the donor archive reconstruct five
stock module lists, including repeats. The index contains no stock image or
module bodies. To verify parity privately, export a new index outside the repo
and compare both staging paths before reviewing any pin changes:

```bash
python3 -B tools/stock_image.py --stock "$STOCK" --report "$AUDIT/stock.json" --export-index "$AUDIT/index.json"
python3 -B tools/stage_recovery.py --check --stock "$STOCK" --compare-index "$AUDIT/index.json"
```

Require `plan_diff=0`, `staged_diff=0`, six destinations and matching pins in
`config/sp02/stock.json`. Keep both exports private. The CI preflight receipt
does not replace the stock-backed local preflight below.

The two `config/fox-14.1/source-pins*.txt` inventories are unmodified from
[sohamxda7/device_infinix_mt6878_common](https://github.com/sohamxda7/device_infinix_mt6878_common/tree/bdc27ec47b20eee154bd88ef40b8c3ff7fe80a98).
They describe Android build sources only. Device assets must come from X6873 SP02.

Use a fresh Linux workspace. Check out OrangeFox/sync at
`361607de14684e0b32f5c691d17a2b9d67e683f0` in `$SYNC`. Verify the script and
four `patches/` files against `config/fox-14.1/sync.sha256` before running
`./orangefox_sync.sh --branch 14.1 --path "$A"` from `$SYNC`.
The `manifests/` checksums refer to original Git blobs under `$A/.repo`.
Before sync the clone must be clean, including ignored files. Afterwards the
only allowed extra file is the regular `fox_14.1_manifest.sav` at its root,
containing exactly `#`, `MANIFEST_DIR=<canonical absolute A>`, `#` with LF
after each line. This receipt alone does not prove the clones succeeded.
Pin fresh OrangeFox clones to the revisions in `source-pins.txt` on local
`fox_14.1` branches (`main` for `vendor/recovery`). Never reset a user tree.

From `$A/device/infinix/Infinix-X6873`, before applying device patches:

```sh
python3 -B tools/fox_source.py --top "$A" --sync "$SYNC" --report "$AUDIT/source.json"
```

Use an empty audit directory. A failed check blocks the build. The offline
tests (`python3 -B -m unittest discover -s tests`) do not validate a live checkout.

## Local product preflight

On a dedicated Linux x86_64 host with a fresh Android tree, run from `$A`:

```sh
SYNC="$SYNC" STOCK="$STOCK" AUDIT="$AUDIT" JOBS=4 bash device/infinix/Infinix-X6873/tools/build-fox.sh preflight
```

Use absolute paths, an empty private audit directory, a clean home, and the
reviewed SP02 stock candidate. The driver runs source verification itself,
reserves `/tmp/X6873` exclusively, and checks the checkout again after lunch.
`PASS-PREFLIGHT` covers product resolution only. `config/sp02/identity.json`
describes the target firmware, not properties to inject into the build.

## SP02 inventory and stock checks

From the device checkout, with Python 3.11+, liblz4 and a private audit directory:

```sh
python3 -B tools/payload.py verify --root payload/sp02
python3 -B tools/stock_image.py --stock "$STOCK" --report "$AUDIT/stock.json"
STOCK="$STOCK" python3 -B tools/check_fox.py host
```

The report path must be new. Keep both stock image and report outside Git.
Without `STOCK`, host checks skip the private image cases. The archive preserves
the original alpha inventory; `config/sp02/install.json` records existing PLATFORM
owners, references and quarantined files. It does not authorize installing the
other assets or overwriting PLATFORM. The embedded unsigned AVB descriptor checks
local integrity only. Independent firmware provenance and device acceptance remain open.

Run `python3 -B -m tools.module_audit` from the checkout to inspect the six
SP02 dependency gaps and the FocalTech consumer. `matched` compares imported
symbol versions with archived module exports. `external_crc` compares against
recorded Android provider observations only; those providers are absent from
the archive. Kernel exports, firmware requests and recovery loading need
separate evidence. The weak import does not establish an opsMediator provider.

`archive_edges` counts 2,003 consumer/import pairs with an archived export
across 297 modules. The 3,694 distinct version records agree across consumers.
`matched` remains the smaller set for the six exceptions and FocalTech.
Staging rejects any selected module that needs an archived, quarantined
provider. The two consumers relying on external observations (`imgsensor` and
`tran_audio_typec`) must remain outside the selected set. Only the quarantined
`zsmalloc.ko` has the `ga8b0b542991e-ab15601211` vermagic; the other 296
have `g96f885be21ae`. CRC agreement within the archive cannot establish
compatibility with the target kernel.

### T5 local touch staging

`python3 -B tools/stage_recovery.py --check --stock "$STOCK"` needs GNU or
LLVM readelf. It plans two recovery-only touch modules, candidate firmware and
three metadata overrides derived from the pinned PLATFORM. Normal boot order
and soft dependencies stay stock. The ELF inventory compares DT_NEEDED with
the donor; the 14 source library names still require actual Fox providers.

The local `BOARD_RECOVERY_IMAGE_PREPARE` hook requires explicit absolute Make
variables `X6873_STOCK` and `X6873_AUDIT`, fresh product output and private
audit directory. It accepts only the canonical X6873 recovery root under the
Android top. `owners.json` records intended CPIO uid/gid; verify those in the
built image. Discard partial outputs before retrying. No public runner input
or complete recovery build is enabled by this hook.

### Static ELF checks

The `--check` report includes hashes for all 93 donor ELFs. Each of the six
executables has its own manifest-based dependency graph, interpreter, direct
symbol matches, unresolved imports, weak imports and dynamic lookup sites.
Versioned imports use the symbol's version index and required provider:
`LIBC` occurs in both `libc.so` and `libdl.so`. Donor matches are provisional
because adding Fox libraries can change lookup order. Base and SP02
`vendor/lib64/libMcClient.so` export the same names but have different hashes;
this alone does not authorize replacement.

After extracting the combined root, check each selected service, `recovery`,
`keystore2` and `fastbootd` individually. Example for a reviewed system-only
scope (paths relative to the absolute merged root):

```sh
python3 -B -m tools.elf_audit --root "$MERGED" --service system/bin/recovery \
    --lib-dir system/lib64
```

Repeat `--lib-dir` only for directories visible to that process. Duplicate
providers, missing strong symbols, unreviewed symlinks and mismatched SONAMEs
fail the check. The only supported interpreter alias is bootstrap/linker64
pointing to the normal system linker. Review weak imports, actual namespace
configuration, `dlopen` targets and runtime behavior separately. A passing
static check does not prove the service starts.

### T6 mount policy

Run `python3 -B tools/check_fstab.py --stock "$STOCK" --root recovery/root`.
The pinned SP02 first-stage fstab is byte-identical to the archived vendor
reference. PLATFORM supplies it. Recovery intentionally shadows PLATFORM's
`system/etc/recovery.fstab` with the device file; the prepare hook checks both
that file and `twrp.flags` against the packaged copies before writing anything.
It records the old and new recovery fstab hashes in `owners.json`.

The source check compares parsed rows in order, including EROFS before ext4,
and removes `check`, `formattable` and `resize` from the SP02 F2FS policy.
Fox owns metadata and userdata. Optional `tranfs` is not a decryption prerequisite.
No second late mount, legacy TEE provisioning, or raw image actions are enabled
by the device overlay. The three boot entries are comments until T9. The old
USB storage fallback included the whole UFS `/dev/block/sda`; reintroducing
USB storage needs a verified removable-device path.

Read-only X6873 build 301600013 slot `_a` observations: `blockdev --getsize64`
reported 12967088128 bytes for super. `lpdump --slot=0` reported metadata 10.2,
three metadata slots, `virtual_ab_device`, and maximum 12964990976 bytes for
`main_a`. COW entries were present. An empty `/metadata/ota/state` alone cannot
establish idle merge status; `bootctl get-snapshot-merge-status` could not
obtain the HAL. Do not infer flash readiness from the source check.

T10 must call `check_fstabs(root, platform_hashes, dt_entries, merged=True)`
on the combined tree with actual DT evidence, not a placeholder empty list.
All DT fstab overrides currently require review. The source check cannot prove
the compiled parser's choices, mapper creation, mount failure behavior or CE.
T7 must supply a verified persist mount and gated Trustonic startup.
## T7 init source check

`python3 -B tools/validate-init.py --root recovery/root --profile fox14-source`
checks the overlay and the offline SP02 interface candidates separately.
Only `tee_mount_check` is installed by this change. Its readiness flag requires
an ext4 read-only persist mount, the by-name block identity, the real registry
directory and three character devices. No registry contents are read.
The observed Android UDC is `11201000.usb0`; recovery transitions, SELinux,
property access and read-only daemon compatibility still require device checks.

`config/sp02/trustonic.rc.in` is deliberately outside the ramdisk until the
effective ELF search scope, provider selection and registration are verified.
Stock lists 31 drivers; 23 are absent. Alpha adds 0715, 0717 and 0805 and
omits stock 050d. Of the eight shared by stock and archive, the draft selects
only stock-labelled utils (020f). Fingerprint (0507, 050d), DRM (0609, 4018,
5020) and unconfirmed 0512…01 and 0721 are excluded. Do not infer the role
of 0512…01 from the missing 0512…00. The four donor VINTF fragments remain
uninstalled. `fox14-effective` requires real providers; a passing source check
does not mean that recovery can decrypt data.
