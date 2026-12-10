# Audit dekripsi X6873 SP02

Audit dilakukan melalui `su` pada Android yang sedang berjalan. CE user 0 sudah terbuka, Gatekeeper/KeyMint/keystore aktif, dan SELinux enforcing. Tidak ada pengujian PIN/pola, reboot, flash, mount, restart service, atau perubahan pada partisi perangkat. Log recovery yang ditemukan berasal dari Itel-S666LN dan dikeluarkan dari bukti X6873.

## Bukti perangkat dan perubahan

| Lapisan | Bukti Android SP02 | Perubahan tree / batas verifikasi |
|---|---|---|
| Filesystem | `/metadata` F2FS; `/data` F2FS di mapper userdata, inlinecrypt | Ketiga fstab diperbaiki dari metadata ext4 ke F2FS; opsi data legacy footprint/footer dibuang |
| FBE | Policy v2, AES-256-XTS/AES-256-CTS, PAD16 dan IV_INO_LBLK_64 | Opsi inti stock dipertahankan; tidak ada bukti wrapped-key dari flag policy ini |
| Synthetic password | Format v3, LSKF protector; Gatekeeper/ secdiscardable, tanpa Weaver yang terdaftar | Fokus client AIDL Gatekeeper → HAT → keystore → CE, bukan menambahkan Weaver tanpa bukti |
| HAL | Gatekeeper AIDL V1; KeyMint V3 dengan RKP, SecureClock, SharedSecret | Sintaks interface init dan fragment VINTF diselaraskan dengan stock |
| Library | Vendor Gatekeeper memakai vendor KeyMint V3; client system memakai V4 | Kedua chain tersedia; global LD_LIBRARY_PATH dibuang, vendor/VNDK dipilih per service |
| TEE | mcDrvModule-ffa, ffa_v10, tnek, tranlog, RPMB aktif; mobicore memakai UID system | Modul dan 44 aset statis diperbarui; node aktual mobicore/t-base-tui/teeperf diselaraskan |
| Boot | Vendor boot v4: PLATFORM dan RECOVERY, keduanya LZ4 legacy | DTB diperbarui tanpa membuang header DT table; pembagian ramdisk hasil build masih perlu diperiksa |
| Hardware | UFS `112b0000.ufshci`; UDC `11201000.usb0`; layar 1224×2720 | Path UFS lama, controller USB dan ukuran UI diperbaiki |

Hanya prefix format publik file synthetic-password dan policy ioctl yang dianalisis. Tidak ada isi kunci, salt, credential, secdiscardable atau database keystore yang disalin. `/vendor/app/mcRegistry` merupakan aset firmware statis; isinya berbeda dari provisioning privat pada persist.

## Alur yang harus berhasil di recovery

1. Init efektif mengimpor overlay, memuat modul yang cocok dengan boot kernel, dan membuat node TEE/RPMB dengan izin benar. Parser build harus memastikan tidak ada service ganda dari ramdisk PLATFORM maupun recovery source.
2. `init.tee.rc` menyiapkan persist dan direktori TEE pada post-fs. `vendor.recovery.tee_fs_configured=1` hanya berarti urutan perintah dijalankan; kegagalan mount tidak menghentikan action init. Periksa `/proc/mounts` sebelum menganggap persist siap.
3. Setelah kedua service manager siap dan setup filesystem selesai, init memulai mobicore. Setelah daemon menerbitkan `ro.vendor.trustonic.ready=true`, init memulai Gatekeeper, KeyMint, TEE dan keystore2. `disabled` menghindari start melalui class normal; permintaan lazy interface dan perilaku init sebenarnya tetap perlu diuji. `start` bukan bukti binder HAL sudah terdaftar.
4. TWRP melakukan MetadataDecrypt: mount metadata F2FS, membuka kunci metadata, membuat mapper dm-default-key dan me-mount data F2FS. Tree tidak lagi menjalankan mount_all late-fs Android secara paralel. Membuka metadata dapat membutuhkan KeyMint; urutan ini bukan alasan menunggu `/data` sebelum memulai TEE.
5. Recovery memasang DE keys, membaca struktur synthetic-password, lalu memverifikasi credential melalui **AIDL Gatekeeper**. HardwareAuthToken harus diteruskan utuh ke authorization keystore; status binder, respons verify dan addAuthToken wajib diperiksa.
6. Keystore/KeyMint membuka protector synthetic-password, recovery memasang CE key, lalu memverifikasi policy dan keterbacaan internal storage. TEE/HAL tidak dihentikan saat `twrp.decrypt.done` karena operasi kunci berikutnya masih memerlukannya.

Langkah 1–3 baru divalidasi pada konfigurasi statis. Langkah 4–6 belum diuji dalam TWRP X6873. Salah filesystem metadata adalah cacat konfigurasi yang pasti; belum ada recovery.log X6873 yang membuktikan satu penyebab tunggal untuk kegagalan credential.

## Semua file init dan ueventd

| File overlay | Hasil audit |
|---|---|
| `init.recovery.mt6897.rc` | Pemilik start crypto, interface AIDL benar, tanpa export loader global; plpath hanya satu exec_start; tidak ada start Boot HAL yang tidak dideklarasikan |
| `init.tee.rc` | Pemilik setup persist dan deklarasi mobicore; preload hanya driver publik yang tersedia; tidak memakai ulang TA 031c firmware lama |
| `init.recovery.tee-services.rc` | Deklarasi TEE diimpor eksplisit di luar direktori auto-load untuk menghindari registrasi ganda |
| `init.recovery.boot-control.rc` | Service stock recovery AIDL BootControl dengan executable dan dependency yang tersedia |
| `init.recovery.usb.rc` | Trigger sideload/fastboot sesuai mode; numeric chmod; MTP menunggu FunctionFS siap; controller sesuai perangkat |
| `init.cgroup.rc` | Sintaks diperiksa; cpuset tasks ada di Android sumber. Belum diuji pada layout cgroup recovery yang berbeda |
| `ueventd.rc` | Izin aktual mobicore/user, t-base-tui, teeperf konsisten dengan stock |
| `vendor/etc/ueventd.rc` | Aturan TEE aktual tersedia jika parser memakai konfigurasi vendor |
| `system/etc/ueventd.rc` | Import vendor/odm dan aturan yang valid dipertahankan |

Laporan lengkap: [init-validation.json](init-validation.json). Checker lokal memeriksa subset grammar, import overlay, service duplikat/tidak dikenal, interface dan trigger langsung. Ia tidak mengemulasi event queue, SELinux, linker namespace, class_start, atau kesehatan service. Service bawaan seperti vold/adbd/binder managers diasumsikan disediakan source.

Hasil review independen, perbaikan refresh ulang, dua catatan minor dan batas pemeriksaan dicatat di [final-review.md](final-review.md).

## Yang masih harus dipastikan dari source/build

- Pilih dan pin manifest recovery yang benar-benar tersedia, lalu periksa implementasi crypto yang dibuild. Workflow default `twrp-16.0` mengembalikan HTTP 404 pada API branch manifest saat audit. Branch [`twrp-14.1`](https://github.com/minimal-manifest-twrp/platform_manifest_twrp_aosp/tree/cb31ddec08f495d3f70631b22140642d0045ba0d) tersedia, tetapi bukan pengganti otomatis yang sudah mendukung Android 16.
- Manifest 14.1 tersebut menunjuk TeamWin `android_system_vold` `android-14.1`. Pada [Decrypt.cpp yang diperiksa](https://github.com/TeamWin/android_system_vold/blob/8e2fb2556d9d4d0b2ad5fea2e301d7c445a1ddb5/Decrypt.cpp#L793), jalur secdiscardable masih meminta HIDL Gatekeeper. Itu tidak membuktikan source build pengguna sama. Jika source terpilih demikian, jalur AIDL dan pemeriksaan HAT perlu diadaptasi di source tersebut. Patch auth-token X6885 menargetkan implementasi yang sudah berbeda; jangan menerapkannya buta. Mengganti branch workflow saja belum menyelesaikan perbedaan client ini atau ABI helper system Android 16.
- Pastikan flag TW/OF terbaca saat evaluasi build. Telusuri `TW_FORCE_KEYMASTER_VER` dan `keymaster_ver=4.1` pada source aktual sebelum memilih jalur client. Spoof versi/security patch 2099 tetap warisan tree dan belum terbukti sebagai penyebab.
- Pastikan source-built generic system libs memenuhi simbol yang dibutuhkan helper Android 16. Dependency filename lengkap belum menjamin ABI. Vendor namespace harus dapat mengakses provider `vendor/lib64/recovery`; per-service LD_LIBRARY_PATH tidak mengubah izin namespace.
- Jalankan `host_init_verifier`, pemeriksaan VINTF dan ELF pada ramdisk final. Periksa semua import, executable, UID/node, duplikasi service stock dan lokasi fstab. Health HAL dibuild dari source; cocokkan versinya dengan manifest. `libverbose_abort_shim.so` belum memiliki provenance source.
- Cocokkan KMI/modversions semua modul dengan boot kernel, periksa enam pengecualian dependency dalam manifest dan urutan tambahan yang tidak tertulis di modinfo. Jangan memaksakan modul firmware SP02 pada kernel firmware lain.
- Bandingkan ukuran, fragment PLATFORM/RECOVERY, DT table dan LZ4 hasil vendorbootimage dengan stock. Tree ini belum mengimplementasikan ulang seluruh bootstrap stock. Tidak ada source Android lengkap di workspace audit sehingga build dan pemeriksaan image belum dijalankan.

## Validasi runtime berikutnya

Setelah image dibuild dan prosedur boot disetujui, kumpulkan recovery.log, logcat dan dmesg sebelum dan sesudah satu percobaan credential yang dilakukan pemilik perangkat. Simpan log dengan akses terbatas dan redaksi sebelum membagikannya. Jangan menulis credential ke skrip/log atau mencoba berulang untuk menghindari throttle.

Tentukan tahap gagal pertama: metadata mount → mapper userdata → data F2FS → DE keys → TEE/binder HAL → Gatekeeper verify → HAT diterima → keystore unwrap → CE key terpasang → media terbaca. Periksa `/proc/<pid>/maps` untuk provider vendor/system yang benar serta error linker, RPMB, trustlet UUID, SELinux dan kode keystore. Jangan memakai format data sebagai perbaikan dekripsi.

Perubahan USB, produk TWRP, Boot HAL, resolusi dan alias tranfs turut menutup cacat source yang dikonfirmasi. AB OTA list, patch-helper failure handling, cleanup plpath dan konfigurasi lain di luar alur ini tetap perlu audit terpisah; belum dinyatakan selesai.
