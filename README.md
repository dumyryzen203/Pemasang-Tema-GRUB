# Pemasang Tema GRUB 1.2.2

> **Peringatan — gunakan atas risiko Anda sendiri.**
> Aplikasi ini mengubah konfigurasi boot (`/etc/default/grub`,
> `grub.cfg`, folder tema GRUB). Perangkat lunak ini disediakan
> **"SEBAGAIMANA ADANYA" (AS IS), tanpa garansi apa pun**, baik tersurat
> maupun tersirat. Penulis dan kontributor **tidak bertanggung jawab**
> atas kerusakan apa pun yang timbul dari pemakaian aplikasi ini,
> termasuk komputer yang gagal boot, kehilangan data, atau kerusakan
> lain, sejauh diizinkan hukum yang berlaku. Dengan memakai aplikasi
> ini Anda menyetujui ketentuan lisensi Apache-2.0, terutama pasal 7
> (Penolakan Garansi) dan pasal 8 (Batas Tanggung Jawab) di berkas
> [LICENSE](LICENSE). Selalu buat cadangan dan pastikan Anda tahu cara
> memulihkan GRUB sebelum mengubah tema atau urutan menu boot.

Memasang tema GRUB dari arsip (`.tar`, `.tar.gz`, `.tar.xz`, `.zip`) atau
folder, mengatur urutan, penyembunyian, dan ganti nama entri menu boot,
memasang **entri penyelamat hotkey** untuk boot bermasalah, dan memperbarui
aplikasi sendiri dari GitHub Releases — dengan cadangan otomatis
sebelum setiap perubahan konfigurasi boot.

## Cara pakai (AppImage)

1. Beri izin eksekusi: klik kanan berkas AppImage → Properti → Izin →
   centang "Izinkan menjalankan berkas sebagai program"
   (atau `chmod +x Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage`).
2. Klik dua kali. Pilih arsip/folder tema, lalu **Pasang tema**.
3. Kata sandi admin diminta saat perubahan diterapkan. Restart untuk
   melihat tema baru.

Syarat di komputer:

- Linux dengan GRUB (`/etc/default/grub` dan `grub-mkconfig`/`update-grub`).
- Python 3 + GTK3 dari sistem: paket `python3-gi` dan `gir1.2-gtk-3.0`.
  Di Linux Mint/Ubuntu biasanya sudah terpasang. Bila belum, aplikasi
  menampilkan pesan cara memasangnya.
- FUSE untuk menjalankan AppImage (sama seperti AppImage lain). Bila
  AppImage tidak bisa jalan karena FUSE, jalankan dari terminal dengan
  `./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage --appimage-extract-and-run`.

Simpan AppImage di folder yang hanya bisa ditulis akun Anda sendiri
(misalnya folder Rumah/Downloads milik Anda), bukan folder bersama,
karena berkas ini dijalankan sebagai admin setelah Anda memasukkan
kata sandi.

## Urutan, sembunyi & ganti nama entri (tab Urutan menu boot)

Tab **Urutan menu boot** mengatur entri menu GRUB tanpa menghapus
apa pun — semua perubahan reversibel:

- **Urutan**: tombol Naik/Turun/Jadikan utama. Entri paling atas
  menjadi default boot bila `GRUB_DEFAULT=0`.
- **Sembunyikan**: hilangkan centang **Tampil**, lalu **Terapkan ke
  GRUB**. Entri (termasuk submenu seperti **Advanced options for
  Ubuntu**) tidak muncul lagi saat booting ulang, tetapi **tidak
  dihapus** — entri tetap terdaftar di tab ini, centang lagi dan
  terapkan untuk menampilkannya kembali utuh beserta isinya.
- **Ganti nama**: klik dua kali nama entri, ketik nama baru, lalu
  **Terapkan ke GRUB**. Tombol **Kembalikan nama asli** mengembalikan
  nama entri terpilih ke nama bawaannya. Nama harus 1-120 karakter
  tanpa tanda kutip, `$`, `` ` ``, `\`, atau baris baru.
- Pengaturan bertahan setelah update kernel/GRUB (hook apt
  menerapkannya ulang pada `grub.cfg` hasil regenerasi), cadangan
  dibuat otomatis sebelum perubahan, dan **Reset urutan**
  mengembalikan urutan bawaan, menampilkan semua entri, dan
  mengembalikan semua nama ke nama asli.
- Entri penyelamat hotkey tidak bisa disembunyikan atau diganti nama
  (judulnya memuat petunjuk hotkey). Minimal satu entri harus tampil.
- Dari terminal: `entries` (JSON: judul tampil, `original_title`,
  `renamed`, tersembunyi/tidak), `set-order --data JSON` dengan
  `{"order": [...], "hidden": [...], "renames": {key: nama}}`
  (`renames` boleh absen untuk mempertahankan ganti nama lama),
  `reset-order`, dan `reapply`.

## Entri Penyelamat hotkey (tab Penyelamat)

Supaya tidak perlu menghafal perintah penyelamat GRUB, aplikasi dapat
menambah tiga entri menu dengan hotkey (default **G/T/R**, bisa diganti
satu huruf/angka lain kecuali `e`/`c` yang dipakai GRUB sendiri):

- **G** — boot normal sampai desktop dengan tampilan polos tanpa tema
  (`gfxpayload=text`). Berguna bila tampilan tema bermasalah/blank:
  tekan G secara buta saat hitung mundur dan sistem tetap boot normal.
- **T** — boot mode teks TTY anti-blank (`nomodeset` +
  `systemd.unit=multi-user.target`, tanpa `quiet splash`), untuk
  diagnosis saat boot grafis tertahan/blank.
- **R** — muat ulang menu GRUB (`configfile` dicari lewat UUID
  filesystem boot, bukan nomor disk yang bisa berubah).

Tekan tombolnya **saat menu/hitung mundur GRUB tampil** — termasuk saat
menu disembunyikan (`GRUB_TIMEOUT_STYLE=hidden`/`countdown`), hotkey
langsung memboot entri tersebut. Batasan penting: bila boot sudah jatuh
ke prompt `grub>` (menu gagal dimuat sama sekali), tidak ada entri yang
bisa ditekan; tetap perlu perintah manual atau mencabut perangkat USB
yang mengganggu (misalnya adapter WiFi USB yang muncul sebagai CD
driver/storage — tab Penyelamat memperingatkan bila perangkat seperti
itu terdeteksi; cabut sebelum boot, colok lagi setelah masuk desktop).

Cara kerja & keamanan:

- Entri ditulis sebagai blok berpenanda jelas di
  `/etc/grub.d/40_custom`. Header standar dan entri custom pengguna lain
  dipertahankan persis; bila `40_custom` adalah skrip shell buatan
  sendiri (bukan pola standar), aplikasi menolak menyentuhnya.
- Deteksi otomatis dan generik dari sistem yang berjalan: nama/ID
  distro (`/etc/os-release`), UUID root dan filesystem boot
  (`/etc/fstab`, fallback `grub.cfg`/`blkid`), filesystem dan mount
  `/` + `/boot` (`/proc/mounts`), kernel/initrd (symlink `/vmlinuz` +
  `/initrd.img` diutamakan agar tidak basi setelah update kernel;
  `/boot` terpisah dan subvolume btrfs ditangani), `insmod` disalin
  dari entri Linux pertama `grub.cfg`, parameter boot G disalin dari
  `/etc/default/grub` setelah disanitasi ketat.
- Konfigurasi yang tidak bisa dipastikan aman **ditolak tanpa mengubah
  apa pun**, bukan ditebak: misalnya root LUKS tanpa `/boot` terpisah
  yang jelas, UUID tidak ditemukan, atau kernel/initrd tidak
  berpasangan. Bila symlink kernel tidak ada, kernel eksplisit terbaru
  dipakai dengan peringatan bisa basi, dan hook apt memperbaruinya.
- Transaksi aman seperti fitur lain: cadangan dulu, tulis atomik,
  `grub.cfg` dibuat ke berkas sementara dan diverifikasi memuat ketiga
  entri penyelamat sebelum dipasang; bila gagal, keadaan sebelumnya
  dikembalikan persis. Aplikasi tidak pernah menjalankan
  `grub-install` dan tidak mengubah fstab/UUID/EFI/Secure Boot.
- Entri penyelamat tidak bisa disembunyikan/diganti nama dari tab
  Urutan menu boot,
  dan hook apt menjaganya tetap ada/tampil setelah update kernel/GRUB.
  Cadangan ikut memuat `40_custom`; "Kembalikan ke bawaan" juga
  menghapus entri penyelamat (entri custom lain dipertahankan).

Uji setelah memasang: restart, tekan **G** saat hitung mundur (harus
boot normal tampilan polos), restart lagi tekan **T** (harus berhenti
di login teks TTY), restart lagi tekan **R** (menu dimuat ulang), lalu
restart normal tanpa menekan apa pun.

## Abaikan mode CD driver WiFi USB (tab Penyelamat)

Adapter WiFi USB Realtek tertentu muncul dulu sebagai CD berisi driver
Windows (ID mode CD `0bda:1a2b` atau `0bda:a192`), dan mode CD itu bisa
membuat boot tertahan lama atau layar blank sebelum login. Tombol
**Abaikan mode CD driver WiFi USB** di tab Penyelamat menambahkan
parameter boot berikut ke `GRUB_CMDLINE_LINUX_DEFAULT` di
`/etc/default/grub`:

```text
usb-storage.quirks=0bda:1a2b:i,0bda:a192:i
```

- Yang diabaikan hanya mode CD/storage-nya (`:i` = driver
  `usb-storage` tidak mengambil perangkat itu). Adapter tetap beralih
  ke mode WiFi lewat `usb_modeswitch`, dan flashdisk lain tidak
  terpengaruh.
- Token digabung dengan `usb-storage.quirks` lain yang sudah ada
  (tanpa duplikat); mematikannya hanya menghapus dua entri di atas.
  Bila nilai `GRUB_CMDLINE_LINUX*` mengandung karakter yang tidak
  aman ditulis ulang (mis. `$` atau tanda kutip di dalam nilai),
  aplikasi menolak tanpa mengubah apa pun.
- Transaksi aman seperti fitur lain: cadangan otomatis dulu, tulis
  atomik, `grub.cfg` hasil diverifikasi memuat (atau tidak lagi
  memuat) parameter itu, dan blok entri penyelamat diregenerasi dalam
  transaksi yang sama agar entri G/T ikut membawanya. Bila gagal,
  keadaan sebelumnya dikembalikan persis.
- Perlu **restart** agar terasa. Uji dengan adapter tercolok: login
  seharusnya tidak tertahan/blank dan WiFi muncul setelah beralih
  mode. Bila WiFi tidak muncul, matikan lagi dari tombol yang sama
  (labelnya berubah menjadi **Matikan abaikan mode CD driver**).
- "Kembalikan ke bawaan" tidak ikut mematikannya, karena ini
  perbaikan boot, bukan tema.
- Dari terminal: `usb-cd-ignore` untuk mengaktifkan,
  `usb-cd-ignore --off` untuk mematikan; statusnya ikut terbaca di
  `rescue-status` (field `usb_cd_ignore`).

## Pembaruan aplikasi (tab Pembaruan)

Bila ada perbaikan, aplikasi bisa diperbarui dari dalam aplikasi:

- Tab **Pembaruan** → **Periksa pembaruan** memeriksa rilis terbaru di
  GitHub Releases repo ini lewat dua jalur: API GitHub dulu, lalu feed
  Atom publik rilis sebagai cadangan. Jalur cadangan ini penting
  karena API tanpa login dibatasi 60 permintaan/jam per alamat IP —
  di jaringan bersama/NAT (mis. voucher) batas itu mudah habis dan
  GitHub menjawab HTTP 403 padahal internet sehat; feed Atom tidak
  kena batas tersebut. **Tidak ada cek otomatis** saat aplikasi
  dibuka (hemat data, tanpa kejutan); pemeriksaan hanya berjalan saat
  tombol ditekan. Bila kedua jalur gagal, pesan error menyebut
  penyebab aslinya.
- Pengguna **1.1.1/1.2.0/1.2.1**: updater versi itu bisa gagal
  memeriksa pembaruan (1.1.1/1.2.0 hanya memakai API; 1.2.1 crash
  `UnboundLocalError` di tab Pembaruan). Pasang **1.2.2 manual
  sekali** dari berkas rilis; pembaruan berikutnya bisa lewat tombol
  seperti biasa.
- Bila versi lebih baru tersedia, ukuran unduhan dan catatan rilis
  ditampilkan, lalu **Unduh & perbarui** mengunduh AppImage utuh
  (sekitar 1 MB, bukan delta), memverifikasi **SHA-256**-nya terhadap
  digest aset GitHub dan/atau berkas `.sha256` di rilis yang sama —
  tanpa SHA-256 yang bisa diverifikasi, pembaruan tidak dipasang —
  menyimpan cadangan versi lama di samping AppImage
  (`….AppImage.bak-<versi-lama>`), lalu mengganti berkas AppImage
  secara atomik. Setelah sukses ada tombol **Mulai ulang dengan versi
  baru**. Bila gagal di tengah jalan, versi lama tetap utuh.
- Pembaruan berjalan sebagai **pengguna biasa** (menolak root, tidak
  lewat pkexec): yang diganti hanya berkas AppImage milik Anda. Helper
  admin root diperbarui pada aksi admin berikutnya dengan autentikasi
  seperti biasa. Bila aplikasi dijalankan bukan sebagai AppImage
  (misalnya dari berkas `.py`), AppImage baru diunduh ke folder
  Downloads dan berkas `.py` tidak ditimpa.

## Cara kerja keamanan

- Arsip tema diekstrak dan divalidasi **sebagai pengguna biasa** dulu;
  proses admin hanya menyalin folder hasil ekstrak yang sudah bersih.
  Symlink, hardlink, device, FIFO, dan bit setuid dari arsip tidak pernah
  dibuat, path keluar folder ditolak, dan ukuran/jumlah berkas dibatasi
  (anti arsip-bom).
- Pada aksi admin pertama, aplikasi memasang **helper milik root** di
  `/usr/local/lib/grub-theme-installer/gti.py` beserta kebijakan polkit
  sendiri. Aksi admin berikutnya menjalankan helper itu lewat `pkexec`
  dengan autentikasi admin setiap kali (tanpa cache autentikasi pkexec
  generik), dan tidak bergantung pada mount sementara AppImage.
- Cadangan dibuat sebelum setiap perubahan di
  `/var/backups/grub-theme-installer` (privat, hanya root; maks. 20
  cadangan otomatis terbaru, cadangan Awal dan Manual tidak dihapus
  otomatis). Isinya `/etc/default/grub`, `grub.cfg`, folder tema,
  pengaturan urutan menu, dan `/etc/grub.d/40_custom`.
- `grub.cfg` dibuat ulang ke berkas sementara, diperiksa dengan
  `grub-script-check` bila tersedia, lalu dipasang secara atomik. Bila
  gagal di tengah jalan, `grub.cfg` lama tetap utuh dan keadaan
  sebelumnya dikembalikan.
- Bila urutan menu diubah atau entri penyelamat terpasang, hook apt
  dipasang agar pengaturan diterapkan ulang setelah update kernel/GRUB.
  Kegagalan penerapan ulang dicatat di
  `/var/log/grub-theme-installer.log`.
- Pasang hanya tema dari sumber tepercaya: tema dibaca GRUB sebelum
  sistem operasi berjalan.

## Menghapus helper & hook

Tab **Cadangan** → **Hapus helper admin & hook apt**, atau dari terminal:

```sh
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage uninstall-helper
```

Tema, cadangan, pengaturan urutan menu, dan entri penyelamat tidak
dihapus, tetapi urutan menu dan penyelamat tidak lagi dijaga otomatis
setelah update kernel. Aksi admin berikutnya akan memasang helper lagi.
Untuk mengembalikan GRUB ke tampilan bawaan, gunakan tab Cadangan →
**Kembalikan ke bawaan** (ini juga menghapus entri penyelamat).

## Mode terminal

```sh
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage --help
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage install tema.tar.gz
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage list
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage entries
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage set-order --data '{"order":[],"hidden":[],"renames":{}}'
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage reset-order
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage backup
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage restore ID-CADANGAN
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage reset
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage rescue-status
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage rescue-install [--hotkey-g g] [--hotkey-t t] [--hotkey-r r]
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage rescue-remove
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage usb-cd-ignore [--off]
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage update-check
./Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage update [--yes]
```

Perintah yang mengubah konfigurasi boot meminta hak admin sendiri
(sudo di terminal, pkexec di luar terminal). `rescue-status` dan
`update-check` hanya membaca (JSON). `update` berjalan sebagai
pengguna biasa dan menolak root.

## Membangun ulang dari sumber

```sh
./build-appimage.sh        # butuh appimagetool
TMPDIR=$PWD/.tmp python3 -m unittest discover -s tests -v
```

Uji otomatis berjalan di folder sandbox dengan `grub-mkconfig` palsu
dan jaringan pembaruan dimock; tidak menyentuh GRUB sungguhan dan tidak
mengakses internet.

## Pemeliharaan rilis (untuk pengembang)

Fitur pembaruan memeriksa **GitHub Releases**, jadi mengunggah kode ke
repo saja tidak cukup. Setiap versi baru wajib diterbitkan sebagai
rilis GitHub:

1. Naikkan `VERSION` di `grub-theme-installer.py`, `README.md`, dan
   `build-appimage.sh`, jalankan seluruh tes, lalu bangun AppImage.
2. Buat berkas checksum di samping AppImage:
   `sha256sum Pemasang-Tema-GRUB-X.Y.Z-x86_64.AppImage > Pemasang-Tema-GRUB-X.Y.Z-x86_64.AppImage.sha256`
3. Buat rilis dengan tag `vX.Y.Z` dan unggah **kedua** berkas
   (AppImage + `.sha256`) sebagai aset rilis, dengan catatan rilis
   yang ringkas. Nama aset harus persis
   `Pemasang-Tema-GRUB-X.Y.Z-x86_64.AppImage`; aplikasi hanya menerima
   aset itu dari repo ini dan hanya memasangnya bila SHA-256 cocok.

## Lisensi

Apache License 2.0 — lihat [LICENSE](LICENSE) dan [NOTICE](NOTICE).
Anda boleh memakai, menyalin, mengubah, dan menyebarkan aplikasi ini,
termasuk untuk keperluan komersial, selama menyertakan lisensinya.
Tidak ada garansi dan tidak ada tanggung jawab penulis atas kerusakan
yang timbul dari pemakaiannya.
