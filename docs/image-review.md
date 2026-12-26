# X6873 private image review

The [manual workflow](fox-ci.md) checks an indexed intermediate only. Its
`recovery_sha256` identifies the executable, `fragment_sha256` the compressed
fragment and `ramdisk_sha256` the uncompressed CPIO. In a private SEED,
`recovery_sha256` identifies the compressed fragment. CI cannot approve the
merged root, AVB trust or hardware acceptance.

A local Linux x86_64 rehearsal needs a fresh
locked checkout, private `STOCK`, `SYNC`, `JOBS`, and a new private `AUDIT` directory
outside the checkout. First run [product preflight](fox-build.md) on Linux. Set
`PREFLIGHT` to that successful audit directory and use a separate fresh checkout
and `AUDIT` for compilation. The source receipt must match exactly. From the Android root:

```bash
D=$PWD/device/infinix/Infinix-X6873
bash "$D/tools/build-fox.sh" build
python3 -B "$D/tools/check_image.py" --review --stock "$STOCK" \
  --built "$PWD/out/target/product/Infinix-X6873/vendor_boot.img" --audit "$AUDIT"
```

Build mode applies the locked patches in place to a disposable workspace. It checks
the postimages again after compilation. `COMPILED-UNREVIEWED` is the ceiling until
the Ninja graph, flags, missing dependencies, ramdisk ownership receipt, kernel
module ABI and actual provider closure have been reviewed. The result is
**INTERMEDIATE-NOT-FLASHABLE**. Keep the logs and images local.

Review compares CPIO metadata in memory. It requires empty PLATFORM and a single
RECOVERY, and checks the six reviewed file replacements against stock. Unknown
collisions stop review. A `ramdisk.seed.json` is an inventory, never an approval.
Check `effective_errors` even when inventory creation succeeds. Review projects
regular files and the approved `/etc` alias into a private temporary directory.
It checks the pinned stock DTB, fstab ownership, init services, ueventd rules,
VINTF and ELF dependencies. Other symlinks are not recreated; projected files
retain executable intent only. Strict checks and repack reject reported errors.
Compare two clean builds, account for every delta, and inspect the actual generic
ramdisk, DT overrides, effective fstab, linker namespaces, init imports, service
registration and VINTF using the matching Android tools and firmware matrices.
No reviewed `config/sp02/ramdisk.manifest` exists yet.

The repack CLI checks prerequisites and estimates space; it cannot create an
image. `check_image.py --strict --stock "$STOCK" --built "$BUILT" --final "$FINAL" --audit "$AUDIT"`
compares an existing candidate against the pinned base and exact compressed
RECOVERY. It checks header, PLATFORM, padding, DTB, fragment table, footer,
descriptor digest and normalized vbmeta. The manifest must bind both image inputs,
the recovery fragment, merged entries and reasons for changes including removals.
A matching stock digest does not authenticate the external AVB chain.
Strict verification stays blocked pending that trust decision, a reviewed final
manifest and independent verification of the signed output. Never reuse a stock
footer or treat a geometry estimate as signing space approval.
