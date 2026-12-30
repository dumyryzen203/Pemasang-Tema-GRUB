# Pemasang Tema GRUB 1.1.1

## Baru: Entri Penyelamat hotkey (tab Penyelamat)

Tiga entri menu GRUB dengan tombol hotkey, supaya tidak perlu menghafal
perintah saat boot bermasalah:

- **G** — boot normal sampai desktop, tampilan polos tanpa tema
  (`gfxpayload=text`).
- **T** — mode teks TTY anti-blank (`nomodeset` +
  `systemd.unit=multi-user.target`).
- **R** — muat ulang menu GRUB (dicari lewat UUID, bukan nomor disk).

Hotkey bisa diganti (satu huruf/angka, kecuali `e`/`c`). Tekan saat
menu/hitung mundur GRUB tampil, termasuk menu tersembunyi yang sedang
hitung mundur. Bila sudah di prompt `grub>`, hotkey tidak bekerja:
cabut USB yang mengganggu (mis. adapter WiFi mode CD driver — aplikasi
memperingatkan bila terdeteksi) atau ketik perintah manual.

Deteksi otomatis dan generik (distro, UUID root/boot, `/boot` terpisah,
subvolume btrfs, symlink kernel, parameter boot yang disanitasi).
Konfigurasi yang tidak bisa dipastikan aman ditolak tanpa mengubah apa
pun. Entri ditulis sebagai blok berpenanda di `/etc/grub.d/40_custom`
(entri custom lain dipertahankan), dengan cadangan otomatis, verifikasi
`grub.cfg` hasil, rollback bila gagal, tidak bisa disembunyikan, dan
dijaga hook apt setelah update kernel. Cadangan kini ikut memuat
`40_custom`; "Kembalikan ke bawaan" juga menghapus entri penyelamat.

CLI baru: `rescue-status`, `rescue-install [--hotkey-g …] [--hotkey-t …]
[--hotkey-r …]`, `rescue-remove`.

## Baru di 1.1.1: Abaikan mode CD driver WiFi USB (tab Penyelamat)

Adapter WiFi USB Realtek tertentu muncul dulu sebagai CD berisi driver
Windows (ID mode CD `0bda:1a2b` / `0bda:a192`) dan bisa membuat boot
tertahan lama/blank sebelum login. Tombol **Abaikan mode CD driver
WiFi USB** menambahkan parameter
`usb-storage.quirks=0bda:1a2b:i,0bda:a192:i` ke konfigurasi boot,
sehingga Linux mengabaikan mode CD-nya saja; adapter tetap beralih ke
mode WiFi dan flashdisk lain tidak terpengaruh. Cadangan otomatis,
verifikasi `grub.cfg` hasil, blok penyelamat diregenerasi agar entri
G/T ikut membawanya, dan tombol yang sama mematikannya lagi. Perlu
restart untuk menguji dengan adapter tercolok. CLI:
`usb-cd-ignore [--off]`; status terbaca di `rescue-status`.
"Kembalikan ke bawaan" tidak ikut mematikannya.

## Baru: Pembaruan aplikasi (tab Pembaruan)

- **Periksa pembaruan** memeriksa GitHub Releases hanya saat tombol
  ditekan (tidak ada cek otomatis, hemat data).
- Bila ada versi lebih baru: **Unduh & perbarui** mengunduh AppImage
  utuh (sekitar 1 MB), memverifikasi SHA-256 terhadap rilis resmi,
  menyimpan cadangan versi lama di samping AppImage, lalu mengganti
  berkas secara atomik. Tanpa SHA-256 terverifikasi, pembaruan tidak
  dipasang. Berjalan sebagai pengguna biasa, tanpa kata sandi admin.
- CLI baru: `update-check` (JSON) dan `update [--yes]`.

## Catatan

- Gunakan atas risiko Anda sendiri (Apache-2.0, tanpa garansi). Selalu
  buat cadangan dan pastikan tahu cara memulihkan GRUB.
- Syarat sama seperti versi sebelumnya: Linux dengan GRUB, Python 3 +
  GTK3 sistem (`python3-gi`, `gir1.2-gtk-3.0`), FUSE untuk AppImage.
- Aset rilis: `Pemasang-Tema-GRUB-1.1.1-x86_64.AppImage` beserta berkas
  `.sha256`-nya. Periksa checksum sebelum menjalankan bila mengunduh
  manual.
