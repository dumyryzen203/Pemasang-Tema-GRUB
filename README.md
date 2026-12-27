# Pemasang Tema GRUB 1.0.1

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
folder, mengatur urutan dan penyembunyian entri menu boot, dengan cadangan
otomatis sebelum setiap perubahan.

## Cara pakai (AppImage)

1. Beri izin eksekusi: klik kanan berkas AppImage → Properti → Izin →
   centang "Izinkan menjalankan berkas sebagai program"
   (atau `chmod +x Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage`).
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
  `./Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage --appimage-extract-and-run`.

Simpan AppImage di folder yang hanya bisa ditulis akun Anda sendiri
(misalnya folder Rumah/Downloads milik Anda), bukan folder bersama,
karena berkas ini dijalankan sebagai admin setelah Anda memasukkan
kata sandi.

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
  otomatis). Isinya `/etc/default/grub`, `grub.cfg`, folder tema, dan
  pengaturan urutan menu.
- `grub.cfg` dibuat ulang ke berkas sementara, diperiksa dengan
  `grub-script-check` bila tersedia, lalu dipasang secara atomik. Bila
  gagal di tengah jalan, `grub.cfg` lama tetap utuh dan keadaan
  sebelumnya dikembalikan.
- Bila urutan menu diubah, hook apt dipasang agar pengaturan diterapkan
  ulang setelah update kernel/GRUB. Kegagalan penerapan ulang dicatat di
  `/var/log/grub-theme-installer.log`.
- Pasang hanya tema dari sumber tepercaya: tema dibaca GRUB sebelum
  sistem operasi berjalan.

## Menghapus helper & hook

Tab **Cadangan** → **Hapus helper admin & hook apt**, atau dari terminal:

```sh
./Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage uninstall-helper
```

Tema, cadangan, dan pengaturan urutan menu tidak dihapus, tetapi urutan
menu tidak lagi diterapkan ulang otomatis setelah update kernel. Aksi
admin berikutnya akan memasang helper lagi. Untuk mengembalikan GRUB ke
tampilan bawaan, gunakan tab Cadangan → **Kembalikan ke bawaan**.

## Mode terminal

```sh
./Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage --help
./Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage install tema.tar.gz
./Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage list
./Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage entries
./Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage backup
./Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage restore ID-CADANGAN
./Pemasang-Tema-GRUB-1.0.1-x86_64.AppImage reset
```

Perintah yang mengubah sistem meminta hak admin sendiri (sudo di
terminal, pkexec di luar terminal).

## Membangun ulang dari sumber

```sh
./build-appimage.sh        # butuh appimagetool
TMPDIR=$PWD/.tmp python3 -m unittest discover -s tests -v
```

Uji otomatis berjalan di folder sandbox dengan `grub-mkconfig` palsu dan
tidak menyentuh GRUB sungguhan.

## Lisensi

Apache License 2.0 — lihat [LICENSE](LICENSE) dan [NOTICE](NOTICE).
Anda boleh memakai, menyalin, mengubah, dan menyebarkan aplikasi ini,
termasuk untuk keperluan komersial, selama menyertakan lisensinya.
Tidak ada garansi dan tidak ada tanggung jawab penulis atas kerusakan
yang timbul dari pemakaiannya.
