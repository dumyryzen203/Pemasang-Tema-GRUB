# Pemasang Tema GRUB 1.2.1

Perbaikan tab **Pembaruan** yang gagal memeriksa pembaruan, plus
audit menyeluruh semua fitur.

## Perbaikan: Pembaruan tidak lagi gagal karena batas API GitHub

Di 1.1.1/1.2.0, pemeriksaan pembaruan hanya memakai API GitHub
tanpa login. API itu dibatasi 60 permintaan/jam per alamat IP;
di jaringan bersama/NAT (mis. voucher) batasnya mudah habis,
GitHub menjawab HTTP 403, dan aplikasi hanya menampilkan pesan
generik "Tidak dapat memeriksa pembaruan. Periksa koneksi
internet" padahal internet sehat dan rilis baru tersedia.

1.2.1 memeriksa lewat dua jalur:

- API GitHub dulu (memberi digest SHA-256 dan ukuran pasti).
- Bila API gagal (HTTP 403/429, error jaringan, timeout), jalur
  cadangan feed Atom publik rilis dipakai. Aset dibangun
  deterministik dari tag versi, ukuran dibaca lewat HEAD, dan
  SHA-256 **wajib** dari berkas `.sha256` pendamping — tanpa hash
  terverifikasi pembaruan tetap tidak dipasang.
- Bila kedua jalur gagal, pesan error menyebut penyebab aslinya,
  bukan pesan generik. JSON `update-check` kini memuat field
  `source` (`api`/`atom`) untuk diagnosis.

**Pengguna 1.1.1/1.2.0 perlu memasang 1.2.1 manual sekali** dari
berkas rilis ini, karena updater lamanya yang rusak. Setelah itu
pembaruan berikutnya bisa lewat tombol **Periksa pembaruan** →
**Unduh & perbarui** seperti biasa.

## Audit menyeluruh semua fitur

Atas permintaan pengguna, semua fitur diperiksa ulang dan
dibuktikan dengan tes sandbox otomatis (100 tes lulus): pasang
tema dari arsip/folder dan penolakan arsip berbahaya, cadangan
dan pemulihan termasuk `40_custom`, urutan/sembunyi/ganti nama
menu boot, entri penyelamat G/T/R, abaikan mode CD driver WiFi
USB, pembaruan dua jalur, helper/pkexec dan daftar perintah root,
semua tab GUI dan konfirmasi aksi berbahaya, CLI dengan argumen
salah, serta penulisan berkas atomik dan izin berkas. Tidak
ditemukan bug fatal lain selain updater di atas; boot sungguhan
di PC pengguna tetap perlu diuji seperti biasa.

## Catatan

- Gunakan atas risiko Anda sendiri (Apache-2.0, tanpa garansi).
  Selalu buat cadangan dan pastikan tahu cara memulihkan GRUB.
- Syarat sama seperti versi sebelumnya: Linux dengan GRUB,
  Python 3 + GTK3 sistem (`python3-gi`, `gir1.2-gtk-3.0`), FUSE
  untuk AppImage.
- Aset rilis: `Pemasang-Tema-GRUB-1.2.1-x86_64.AppImage` beserta
  berkas `.sha256`-nya.
