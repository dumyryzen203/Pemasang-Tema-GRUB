# Pemasang Tema GRUB 1.2.2

Perbaikan crash tab **Pembaruan** di 1.2.1.

## Perbaikan: tab Pembaruan crash `UnboundLocalError`

Di 1.2.1, menekan **Periksa pembaruan** selalu gagal dengan pesan:

```text
UnboundLocalError: cannot access local variable 'timeout' where it
is not associated with a value
```

Penyebabnya bug di fungsi GUI `run_json()`: cabang root menugaskan
variabel bernama sama dengan parameter `timeout`, sehingga Python
menganggapnya variabel lokal dan jalur non-root (yang dipakai
pemeriksaan pembaruan, status penyelamat, daftar cadangan, dan
daftar tema) crash sebelum subproses dijalankan. Jalur root dan CLI
`update-check` tidak kena, dan audit 1.2.1 melewatkannya karena tes
GUI saat itu tidak mengeksekusi thread-nya sungguhan. Maaf — ini
lolos dua kali berturut-turut di fitur yang sama.

1.2.2 memperbaikinya dan menambah tes regresi yang benar-benar
mengeksekusi jalur tersebut (gagal di kode 1.2.1, lulus di 1.2.2).
Seluruh berkas juga diperiksa untuk pola serupa; tidak ditemukan
kasus lain. Total 101 tes sandbox lulus.

**Pengguna 1.2.1 perlu memasang 1.2.2 manual sekali** dari berkas
rilis ini, karena tombol pembaruannya yang rusak. Setelah itu
**Periksa pembaruan** bekerja dan pembaruan berikutnya bisa lewat
tombol seperti biasa. Pengguna 1.1.1/1.2.0 juga langsung ke 1.2.2.

## Catatan

- Gunakan atas risiko Anda sendiri (Apache-2.0, tanpa garansi).
  Selalu buat cadangan dan pastikan tahu cara memulihkan GRUB.
- Syarat sama seperti versi sebelumnya: Linux dengan GRUB,
  Python 3 + GTK3 sistem (`python3-gi`, `gir1.2-gtk-3.0`), FUSE
  untuk AppImage.
- Aset rilis: `Pemasang-Tema-GRUB-1.2.2-x86_64.AppImage` beserta
  berkas `.sha256`-nya.
