# X6873 OrangeFox 14.1 source preflight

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
