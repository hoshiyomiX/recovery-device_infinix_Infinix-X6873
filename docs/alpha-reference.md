# Pinned reference mapping

This standalone X6873 `alpha` uses genuine MT6897/SP02 payloads. MT6878 is a
structural and functional reference, **not** a compatible source of binaries,
hardware parameters, stock image bases or source-version pins.

## Reference revisions

- [MT6878 Common](https://github.com/sohamxda7/device_infinix_mt6878_common/tree/58f3d8c00883e98f8c55030701186bd44c5a32c4),
  `fox_14.1@58f3d8c00883e98f8c55030701186bd44c5a32c4`.
- [X6870 H781](https://github.com/sohamxda7/device_infinix_x6870_h781/tree/3109e8e7ae38f3338fc37da5b112ccd95ebe8a2d),
  `fox_14.1@3109e8e7ae38f3338fc37da5b112ccd95ebe8a2d`.
  Its `device.conf` pins that Common revision; its `MANIFEST` records the
  inspected combined overlay, including symlink targets.

The audit inspected all 53 Common and 34 device files. The 19 Common overlay
objects and 22 X6870 objects have no overlapping paths. All 41 match the
X6870 manifest (regular hashes and link targets). Compared with X6873's 492
overlay files: 28 shared paths, 13 identical, 15 differing; 13 reference-only
paths and 464 X6873-only paths. Shared names alone do not justify replacement.

## Roles and disposition

| Reference role | X6873 standalone disposition |
| --- | --- |
| Common/device inheritance and device config | Keep local `BoardConfig.mk`, `device.mk`, `twrp.mk`, `fox.mk` and product registration. No Common inheritance or checkout. |
| Six system client libraries | Keep all six SP02 ELF files below in the device overlay. MT6878 bytes are not imported. |
| Device HALs, firmware, trustlets, DTB, modules | Preserve full X6873 SP02 payload, not the much smaller X6870 device set. |
| Init, VINTF and fstab | Preserve X6873 Trustonic/AIDL and F2FS metadata layout. Reference shadow files are not stock-compatible replacements. |
| Runtime library selection | Preserve device service-local recovery library paths. Host checks bind dependency origins to actual packaged providers, not similarly named live libraries. |
| Full overlay checks and manifest | `tools/check-alpha.py` independently pins all 490 inventoried assets and 492 overlay files; this is a source check, not MT6878's built-fragment check. |
| Source patching, sepolicy and version selection | Not ported speculatively. Existing health/haptics patches remain inherited work. A complete pinned OrangeFox source is required for further adaptation. |
| Stock comparison, repack, effective ramdisk and release checks | Not implemented by the host gate. Require a verified stock base, complete source/build records and final image inspection. No reference image bases or manifests are copied as X6873 evidence. |
| Slot-write restrictions | Active-slot-only backup/restore/image flashing for `boot`, `init_boot`, `vendor_boot` is the intended policy. Not enforced or proven by this publication; source-side guards and negative tests remain blocked on the selected recovery source. |

All six retained device-owned system libraries are under `recovery/root/system/lib64/`:

```
android.hardware.confirmationui-V1-ndk.so
android.hardware.security.keymint-V4-ndk.so
android.hardware.security.rkp-V3-ndk.so
android.hardware.security.secureclock-V1-ndk.so
android.security.aaid_aidl-cpp.so
android.system.keystore2-V5-ndk.so
```

## BootControl is an explicit unresolved difference

The reference's
[`tools/check_frag1.py` Boot HAL gate](https://github.com/sohamxda7/device_infinix_mt6878_common/blob/58f3d8c00883e98f8c55030701186bd44c5a32c4/tools/check_frag1.py#L687-L719)
forbids active Boot HAL services/declarations in its effective recovery fragment.
It combines this with RC/XML shadows and source-side slot-write patches.

SP02 instead packages `android.hardware.boot-service.mtk_recovery`, declares
AIDL BootControl and starts `vendor.boot-default` when servicemanager is ready.
The PLATFORM stock service has a different class/SELinux label. This snapshot
preserves existing device behavior; it neither adopts the reference's absent-HAL
policy nor proves the active HAL safe or compatible. Host init syntax is not a
slot-write safety test. Three dependency-origin records now correctly identify
the packaged PLATFORM BootControl libraries instead of claiming `/system` bytes.

The earlier proposed 7/483 or 6/484 Common/device splits are superseded. MT6897
Common is pending another same-chipset comparison; this publication changes
neither that repository nor its previously published six-library milestone.
