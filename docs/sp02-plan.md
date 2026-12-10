# X6873 SP02 blob refresh and decryption validation

Goal: refresh public recovery assets from X6873-16.3.0.160SP02 and make recovery init agree with its AIDL Trustonic services and FBE configuration.

Source baseline: GitHub porting 3c1877f9bdc128b930646381fa098de841b55f63, obtained as an HTTP archive without git clone. The local baseline commit records that archive, not upstream history.

Constraints: read device assets only; write only this workspace. No flashing, reboot, mounting, credential verification, key extraction, provisioning export, or service changes. Never export /data, /metadata, persist contents, RPMB contents or device identifiers. Static /vendor/app/mcRegistry assets are firmware, not persist provisioning.

Architecture: Python standard-library extractor reads public partition assets through su, validates before replacing files, and records SHA256/source provenance. ELF dependency analysis keeps vendor and system clients separate. Kernel modules come from the current vendor_boot and mounted DLKM set; dependency metadata is generated from ELF modinfo. Init validation checks every overlay RC, service/import references and AIDL declarations, while documenting build-provided inputs and runtime limits.

- [x] Task 1: tools/extract-device-blobs.py, tests/test_device_blobs.py. Implement bounded ELF/CPIO/vendor_boot parsing, content checks, atomic writes, module dependency ordering, public-only extraction and manifest verification. Prove malformed/truncated inputs and dependency failures are rejected.
- [x] Task 2: refresh DTB, modules, firmware, static trustlets, bin/lib candidates and missing dependency providers. Account for removed fake legacy blobs and generated shim separately. Verify manifest hashes, module closure and asset sources.
- [x] Task 3: tools/validate-init.py and behavioral tests. Audit every init/ueventd file; align metadata F2FS, AIDL interfaces, Trustonic startup/imports, permissions and loader isolation. Fix confirmed USB/Boot HAL inconsistencies separately. Static report passes; actual Android build parser is unavailable and remains an integration requirement.
- [x] Task 4: document decryption stages, remaining source compatibility checks, validation commands and runtime limitations. Full suite: 24 tests; manifest: 490 assets / 297 modules; init subset checker: zero errors. Independent review completed; Important refresh bug reproduced and fixed, two Minor inventory issues documented in docs/final-review.md. No complete Android source workspace is available, so build and recovery CE validation remain pending.

Review focus: partial exports must not corrupt existing files; stock missing assets must not become stale files silently; vendor/system same-SONAME providers must stay distinct; module dependencies must precede consumers; import auto-loading differs between Android init/recovery versions.
