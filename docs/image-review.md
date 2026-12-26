# X6873 private image review

The public workflow checks source only. A local Linux x86_64 rehearsal needs a fresh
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
Compare two clean builds, account for every delta, and inspect the actual generic
ramdisk, DT overrides, effective fstab, linker namespaces, init imports, service
registration and VINTF using the matching Android tools and firmware matrices.
No reviewed `config/sp02/ramdisk.manifest` exists yet.

The repack tool only checks prerequisites and estimates space; it cannot create an
image. A matching stock digest does not authenticate the external AVB chain.
Strict verification stays blocked pending that trust decision, a reviewed final
manifest and independent verification of the signed output. Never reuse a stock
footer or treat a geometry estimate as signing space approval.
