# X6873 SP02 public firmware assets

The authoritative inventory is [BLOB_MANIFEST.json](BLOB_MANIFEST.json). It records source paths, SHA256, sizes, modes, removals, dependency providers and the firmware identity. Assets were read through `su` from the running X6873, not downloaded from the older firmware dump.

Source: `X6873-16.3.0.160SP02(OP003PF001AZ)`, Android 16, security patch `2026-10-05`, active slot `_a`, kernel `6.1.157-android14-11-ga8b0b542991e-ab15601211`. The vendor interface baseline is SDK/VNDK 34.

| Kind | Files | Source |
|---|---:|---|
| Kernel modules | 297 | Active vendor_boot PLATFORM fragment and mounted vendor/odm/system DLKM dependency closure |
| Executables/libraries | 93 | Public system/vendor/system_ext, vendor_boot and VNDK 34 providers |
| Static Trustonic assets | 44 | `/vendor/app/mcRegistry` |
| Firmware/config binaries | 19 | `/vendor/firmware`, `/odm/firmware` |
| DTB container | 1 | Active vendor_boot header v4 |
| Init/fstab references and generated module metadata | 24 | `docs/stock` and generated `.modinfo` metadata |
| VINTF manifests and their reference copies | 12 | Six stock Boot/Gatekeeper/KeyMint/SecureClock/SharedSecret/Paytrigger fragments |
| **Total inventoried assets** | **490** | Each content checked and hashed |

The existing recovery-only `libverbose_abort_shim.so` is listed separately under `generated_assets`. Its source provenance is unresolved; it is not presented as a stock blob, and no exported ELF has a DT_NEEDED reference to it.

Five HTML placeholders masquerading as legacy HIDL Gatekeeper/Keymaster libraries were removed. The sixth HTML file, `vendor/lib64/libion.so`, was replaced with the real VNDK 34 provider. The old static `031c…` driver/trustlet pair is absent from current public firmware and was removed with its init preload. Private provisioning was not used to fill that gap.

Generic system ABI libraries such as binder and HIDL runtime must come from the recovery source. Vendor processes have their own copied vendor/VNDK providers in `vendor/lib64` and `vendor/lib64/recovery`, selected through service-local search paths. Core runtime/linker libraries are never copied. This checks dependency names and providers; the final image still needs symbol/namespace verification.

System clients really require KeyMint V4 libraries while the vendor HAL implements V3. Both coexist in working Android. A V3 filename cannot satisfy a V4 DT_NEEDED entry. Separate system and vendor Gatekeeper libraries are preserved for their different dependency chains.

All original 267 module names have current providers; the dependency closure adds 30. Five module metadata files were regenerated. Six stale dependency labels were omitted only after observing the consumer loaded without that named provider on the source device; the exact evidence is retained in `module_dependency_waivers`. These exceptions do not certify compatibility with a different boot kernel. Both generated load lists currently contain the 297-module closure; recovery load failures and ordering beyond declared dependencies still need boot validation.

On the rooted source device with Termux Python and liblz4 installed:

```sh
python tools/extract-device-blobs.py inventory
python tools/extract-device-blobs.py sync
python tools/extract-device-blobs.py verify
```

`inventory` reads and validates without replacing repository files. `sync` validates the complete export first, then replaces each destination atomically and writes the manifest. A failure during replacement is not a transaction across the whole tree; rerun verification before using it. `verify` is offline. The last sync's `disposition` describes that sync, not a diff against the upstream baseline.

No credentials, vold keys, keystore databases, persist provisioning, keyboxes, RPMB contents or device identifiers are exported. The tool reads only selected public firmware and runtime module/provider metadata. See [the decryption audit](docs/decryption-sp02.md) for remaining build and recovery tests.
