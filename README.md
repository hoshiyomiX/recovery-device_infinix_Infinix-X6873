# Infinix GT 30 Pro (X6873) recovery tree

Work in progress for MT6897, UFS, virtual A/B and a 1224×2720 display. Public prebuilts now come from the rooted device running `X6873-16.3.0.160SP02(OP003PF001AZ)`, with security patch `2026-10-05` and kernel 6.1.157. The source tree was obtained as an HTTP archive of porting commit `3c1877f`; no git clone was used.

The SP02 refresh replaces invalid HTML blobs, updates DTB/modules/static trustlets and completes the selected ELF dependency closure. Recovery configuration now uses F2FS for `/metadata`, AIDL Gatekeeper/KeyMint declarations, explicit TEE imports, service-local vendor library paths and the observed UFS/USB controllers. USB mode triggers and Boot HAL consistency were also corrected.

These changes have static and tool-test coverage. **Boot, touch, USB and credential decryption have not been verified in this recovery.** The source phone was running Android with CE storage already unlocked; that is reference evidence, not a TWRP decryption test.

- [Blob inventory and extraction commands](BLOB_MANIFEST.md)
- [Decryption flow, every init file and remaining checks](docs/decryption-sp02.md)
- [Machine-readable inventory](BLOB_MANIFEST.json)
- [Implementation scope](docs/sp02-plan.md)

Offline checks:

```sh
python -m unittest discover -s tests -v
python tools/extract-device-blobs.py verify
python tools/validate-init.py --output docs/init-validation.json
git diff --check
```

The init checker covers a documented subset of init syntax and direct property actions. Use the selected Android source's `host_init_verifier` and inspect the final ramdisk before device testing.

The tree registers `twrp_X6873` and `fox_X6873`. Place it at `device/infinix/X6873` in a compatible recovery source. For source branches using two-part lunch names:

```sh
lunch twrp_X6873-eng
mka vendorbootimage
```

OrangeFox uses `fox_X6873-eng`. Newer source branches may require a release component in the lunch name; use that branch's documented target. The existing workflow defaults do not establish a compatible crypto implementation. No Android source workspace was available for a full build during this audit.

The recovery client must support AIDL Gatekeeper and synthetic-password v3, including forwarding HardwareAuthToken to keystore authorization and checking its result. Stock HAL binaries alone do not implement that recovery-side path. System helper blobs also require matching platform ABI; see the audit before choosing a source branch or applying crypto patches.

`vendorsetup.sh` still applies the existing health/haptics patches at lunch. Its legacy failure handling can skip an incompatible patch; inspect the build output. Version spoofing and the legacy `keymaster_ver`/`TW_FORCE_KEYMASTER_VER` settings remain pending evaluation against the chosen crypto source.

Credits: [X6728 template](https://github.com/Andrikurn/twrp_device_infinix_X6728), [LH8n reference](https://github.com/naden01/tecno_LH8n-TWRP), and the [earlier X6873 firmware dump](https://gitlab.com/rama-firmware-dumps/infinix/Infinix-X6873). Current exported assets use the live SP02 device rather than that older dump.
