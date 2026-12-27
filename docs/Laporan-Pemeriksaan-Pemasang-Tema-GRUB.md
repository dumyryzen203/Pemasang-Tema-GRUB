# Laporan Pemeriksaan — Pemasang Tema GRUB 1.0.0 (AppImage)

Berkas asli yang diperiksa: `grub-theme-installer.py` (1.337 baris).
Hasil akhir: `Pemasang-Tema-GRUB-1.0.0-x86_64.AppImage` (951 KB) berisi
versi yang sudah diperbaiki, ikon, dan desktop entry. Semua fitur asli
dipertahankan: pasang tema dari arsip/folder, hapus/nonaktifkan tema,
urutan & penyembunyian entri menu boot, cadangan/pemulihan/reset,
hook apt, mode GUI dan terminal.

Kesimpulan singkat: fondasi aslinya sudah cukup baik (nama tema dan
resolusi divalidasi, subprocess tanpa shell, verifikasi ulang hasil
parse `grub.cfg`, `grub-script-check`). Tidak ditemukan jalur eskalasi
hak akses tanpa kata sandi admin. Tetapi ada beberapa bug dan celah
yang nyata, terutama untuk pemakaian sebagai AppImage dan arsip tema
dari internet. Semuanya diperbaiki di versi ini, kecuali risiko sisa
yang dicatat di bawah.

## Temuan dan perbaikan

### Tinggi

1. **Aksi admin AppImage kemungkinan gagal total.**
   GUI asli menjalankan `pkexec python3 <path skrip>`. Di dalam AppImage
   path itu berada di mount FUSE sementara milik pengguna biasa, yang
   sering tidak bisa dibaca proses root.
   Perbaikan: aksi admin pertama memasang helper milik root di
   `/usr/local/lib/grub-theme-installer/gti.py` + kebijakan polkit
   sendiri (`auth_admin`, tanpa cache autentikasi pkexec generik).
   Aksi berikutnya menjalankan helper itu. Bila helper belum ada,
   AppImage menjalankan berkas AppImage-nya sendiri lewat pkexec,
   bukan berkas di mount.

2. **Arsip tema diekstrak sebagai root tanpa batas ukuran.**
   Arsip jahat bisa menjadi arsip-bom yang mengisi disk, dan parser
   arsip berjalan sebagai root.
   Perbaikan: di GUI dan mode terminal, arsip diekstrak dan divalidasi
   sebagai pengguna biasa dulu; proses admin hanya menyalin folder
   hasil ekstrak. Ekstraksi manual hanya menulis berkas biasa/folder
   dengan izin 644/755 — symlink, hardlink, device, FIFO, dan bit
   setuid dari arsip tidak pernah dibuat. Path keluar folder ditolak.
   Batas: maks. 10.000 berkas, 256 MB total, 128 MB per berkas.

3. **Kegagalan di tengah jalan bisa meninggalkan GRUB tidak konsisten.**
   Aslinya folder tema lama dihapus sebelum salinan baru utuh; pemulihan
   cadangan rusak bisa menghapus seluruh folder tema lalu melaporkan
   sukses; reset menghapus pengaturan & hook sebelum update berhasil.
   Perbaikan: salin lewat folder staging lalu tukar nama (rename),
   validasi cadangan sebelum mengubah apa pun, `grub.cfg` dibuat ke
   berkas sementara + diperiksa + dipasang atomik, dan setiap operasi
   mengembalikan keadaan sebelumnya bila gagal.

4. **Symlink sistem bisa hancur.**
   `os.replace` pada `/etc/default/grub`/`grub.cfg` yang berupa symlink
   (umum di Fedora) mengganti symlink-nya, bukan targetnya. Juga tidak
   ada fsync, jadi listrik mati di tengah tulis bisa merusak berkas.
   Perbaikan: penulisan atomik mengikuti symlink ke target, izin dan
   pemilik lama dipertahankan, fsync berkas dan folder.

5. **Cadangan bisa dibaca semua pengguna.**
   Folder cadangan 755 dan isinya sebagian 644, padahal bisa memuat
   `grub.cfg` berisi hash kata sandi GRUB.
   Perbaikan: folder cadangan 700, isi 600, manifest divalidasi.

6. **`GTI_ROOT` dari environment mengarahkan semua path sistem.**
   Bukan eksploitasi langsung (pkexec/sudo membersihkan environment),
   tetapi membingungkan: GUI bisa menampilkan data palsu sementara aksi
   admin bekerja di sistem asli.
   Perbaikan: dihapus dari versi produksi. Uji otomatis memakai
   monkeypatch konstanta modul.

### Sedang

7. **Hook apt diam-diam basi dan gagal tanpa jejak.** Sekarang hook
   memakai helper yang sama (selalu diperbarui saat aksi admin),
   penulisan atomik, dan kegagalan penerapan ulang dicatat ke
   `/var/log/grub-theme-installer.log`. Ada tombol/perintah
   `uninstall-helper` untuk menghapus helper, kebijakan polkit, dan hook.
8. **Kunci entri submenu bisa salah.** ID entri anak di dalam submenu
   ikut terbaca sebagai kunci submenu. Sekarang ID hanya diambil dari
   baris judul entri itu sendiri. Entri di dalam blok `case...esac`
   tidak lagi dipindah/disembunyikan.
9. **PATH dan environment pengguna diwarisi proses root.** Sekarang
   hanya folder sistem tetap (`/usr/sbin:/usr/bin:/sbin:/bin`) dan
   environment minimal yang dipakai; `pkexec`/`sudo` dipanggil dengan
   path absolut.
10. **Pratinjau GUI membaca berkas sembarang tanpa batas.**
    `desktop-image: "../../..."` kini ditolak, hanya berkas di dalam
    tema, maks. 16 MB, dekode gambar dibatasi ukurannya, dan pratinjau
    berjalan di thread terpisah.
11. **Tema bisa terpasang tidak lengkap tapi dilaporkan sukses.**
    `theme.txt` berupa symlink kini ditolak, berkas yang dirujuk
    `theme.txt` diperiksa keberadaannya, ruang kosong folder tema
    diperiksa sebelum menyalin, arsip berisi beberapa tema sejajar
    ditolak dengan penjelasan (pilih variannya), dan `Theme.txt`
    kapital dinormalkan menjadi `theme.txt`.
12. **Deteksi tema aktif rapuh dan nama ber-spasi tidak bisa dihapus.**
    Deteksi kini memakai path nyata; penghapusan menerima nama persis
    dari daftar (termasuk spasi) tetapi menolak path traversal. Tema
    aktif dinonaktifkan + GRUB diperbarui dulu, baru foldernya dihapus.
13. **GUI meminta kata sandi berulang untuk daftar entri.** Sekarang
    prompt admin hanya muncul saat pengguna mengklik Muat ulang;
    daftar lama tetap ditampilkan bila pembacaan biasa gagal. Jendela
    tidak bisa ditutup di tengah operasi admin, dialog konfirmasi
    default-nya Batal, log dibatasi, dan daftar tema dimuat async
    dengan tema aktif terpilih.

### Rendah

- Baris `export GRUB_THEME=` kini dikenali; nilai berkomentar/kutipan
  dibaca benar; byte non-UTF8 di `/etc/default/grub` dipertahankan.
- Berkas sementara memakai nama acak `mkstemp`, bukan nama tetap yang
  bisa ditebak/ditanami symlink.
- Isi `boot-order.json` dan manifest cadangan divalidasi tipenya.
- Peringatan bila `GRUB_TIMEOUT_STYLE=hidden`/`GRUB_TIMEOUT=0` membuat
  tema tidak terlihat, dan bila `GRUB_DEFAULT` menunjuk entri yang
  disembunyikan.
- `--version`, singkatan opsi tidak diterima (`allow_abbrev=False`),
  keluaran non-UTF8 dari `grub-mkconfig` tidak menggantung GUI,
  operasi admin punya batas waktu 15 menit.

## Risiko sisa (tidak bisa dihilangkan sepenuhnya)

- **Berkas AppImage bisa ditulis pengguna.** Aksi admin pertama
  menjalankan AppImage itu sebagai root setelah kata sandi dimasukkan.
  Simpan AppImage di folder yang hanya bisa ditulis akun Anda, dan
  jangan menjalankan AppImage dari sumber yang tidak tepercaya.
  Sesudah helper terpasang, aksi admin memakai helper milik root.
- **Tema GRUB adalah input parser pra-OS.** Tema jahat secara teori bisa
  mengeksploitasi parser GRUB/font/gambar saat boot. Ini melekat pada
  fitur memasang tema; pasang hanya tema dari sumber tepercaya.
- **Entri menu tanpa ID** dikenali dari judulnya. Bila judul berubah
  (misalnya versi kernel), pengaturan urutan/sembunyi entri itu bisa
  lepas. Entri utama Linux Mint/Ubuntu/Windows umumnya punya ID.
- **Dependensi sistem:** AppImage memakai Python 3 + GTK3
  (`python3-gi`, `gir1.2-gtk-3.0`) dari sistem, tidak dibundel, agar
  ukurannya kecil. Di Linux Mint biasanya sudah terpasang; bila belum,
  aplikasi menampilkan pesan cara memasangnya. AppImage juga butuh
  FUSE seperti AppImage lain, dengan jalan keluar
  `--appimage-extract-and-run`.

## Pengujian yang dilakukan

- **38 uji otomatis lulus** (`tests/test_grub_theme_installer.py`),
  berjalan di folder sandbox dengan `grub-mkconfig` palsu, tanpa
  menyentuh GRUB sungguhan. Mencakup: arsip traversal/symlink/hardlink/
  device/setuid/arsip-bom, salin tema gagal di tengah jalan, pratinjau
  traversal & ukuran, parse/urutan/sembunyi entri (submenu, blok if,
  blok case), penulisan atomik + symlink + izin, izin cadangan dan
  pemangkasan, pasang/hapus/nonaktifkan tema, rollback saat update
  gagal, urutan menu + hook + helper + kebijakan polkit, pemulihan
  cadangan rusak, reset, hapus helper, log kegagalan reapply, perintah
  admin AppImage/helper, ekstrak-sebelum-elevasi, dan konstruksi GUI +
  alur pasang dari arsip dengan GTK stub.
- **AppImage hasil build diuji langsung:** `--version`, `list`,
  `backups`, `entries` berjalan; mode GUI tanpa GTK menampilkan pesan
  pemasangan yang jelas dan keluar dengan kode 1; isi AppImage
  diekstrak dan diverifikasi (skrip sama persis dengan versi yang
  diuji, ikon, desktop entry, AppRun bisa dieksekusi).

## Yang belum teruji di sini

- GUI GTK sungguhan dan prompt pkexec di Linux Mint Anda (lingkungan
  pengujian tidak punya GTK3), termasuk kebijakan polkit helper.
- Boot sungguhan dengan tema terpasang dan urutan menu baru.
- FUSE di komputer Anda (AppImage lain sebelumnya bisa jalan, jadi
  kemungkinan besar aman).

Saran uji pertama di Mint: buka AppImage → tab Cadangan →
**Cadangkan sekarang** → pasang satu tema → restart dan lihat hasilnya.
Bila ada yang aneh, pulihkan dari tab Cadangan atau **Kembalikan ke
bawaan**.
