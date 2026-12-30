#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 dumyryzen203
#
# Perangkat lunak ini disediakan "SEBAGAIMANA ADANYA" (AS IS), tanpa
# garansi apa pun. Pengguna menanggung sendiri seluruh risiko pemakaian,
# termasuk kerusakan sistem/boot. Lihat berkas LICENSE (Apache-2.0,
# pasal 7 dan 8) untuk penolakan garansi dan batas tanggung jawab.
# -*- coding: utf-8 -*-
"""
Pemasang Tema GRUB
==================
Memasang tema GRUB dari arsip (.tar, .tar.gz, .tar.xz, .zip) atau folder.

  Mode GUI      :  python3 grub-theme-installer.py
  Mode terminal :  python3 grub-theme-installer.py install tema.tar [--name NAMA] [--gfxmode 1920x1080]
                   python3 grub-theme-installer.py list
                   python3 grub-theme-installer.py remove NAMA
                   python3 grub-theme-installer.py disable

Yang dilakukan saat install:
  1. Mengekstrak arsip dengan aman (menolak path berbahaya & symlink).
  2. Mencari theme.txt, lalu menyalin tema ke /boot/grub/themes/<nama>
     (atau /boot/grub2/themes pada Fedora/openSUSE).
  3. Mencadangkan /etc/default/grub, lalu mengatur GRUB_THEME
     (dan menonaktifkan GRUB_TERMINAL=console bila ada, karena itu mematikan tema).
  4. Menjalankan update-grub / grub-mkconfig / grub2-mkconfig.

Fitur tambahan:
  * Urutan, penyembunyian & ganti nama entri menu boot (seperti Grub
    Customizer); semua reversibel tanpa menghapus entri.
  * Entri Penyelamat hotkey di menu GRUB (blok berpenanda di
    /etc/grub.d/40_custom): G = boot normal tampilan polos
    (gfxpayload=text), T = mode teks TTY anti-blank
    (nomodeset + multi-user.target), R = muat ulang menu GRUB.
    Hotkey hanya bekerja saat menu/hitung mundur GRUB tampil; di prompt
    grub> tetap perlu perintah manual / mencabut USB yang mengganggu.
  * Cadangan otomatis sebelum setiap perubahan (/var/backups/grub-theme-installer),
    pemulihan cadangan, dan reset ke tampilan bawaan.

  python3 grub-theme-installer.py entries | set-order --data JSON | reset-order | reapply
  python3 grub-theme-installer.py backup | backups | restore ID | delete-backup ID | reset
  python3 grub-theme-installer.py rescue-status | rescue-install [--hotkey-g G]
                   [--hotkey-t T] [--hotkey-r R] | rescue-remove
  python3 grub-theme-installer.py usb-cd-ignore [--off]

Versi AppImage menjalankan perintah admin dengan memanggil berkas AppImage
itu sendiri lewat pkexec (bukan berkas di mount FUSE sementara), karena mount
AppImage milik pengguna biasa dan belum tentu bisa dibaca proses root.
"""
import argparse
import hashlib
import html
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET

APP = "Pemasang Tema GRUB"
VERSION = "1.2.2"
# Awalan path sistem. Sengaja TIDAK diambil dari environment: proses root tidak
# boleh diarahkan ke folder lain oleh variabel lingkungan. Uji otomatis
# mengganti konstanta ini langsung di modul (monkeypatch), bukan lewat env.
ROOT = ""
DEFAULT_GRUB = ROOT + "/etc/default/grub"
ARCHIVE_EXTS = (".tar.gz", ".tar.xz", ".tar.bz2", ".tgz", ".tar", ".zip")
BACKUP_DIR = ROOT + "/var/backups/grub-theme-installer"
STATE_FILE = ROOT + "/etc/grub-theme-installer/boot-order.json"
LIB_DIR = ROOT + "/usr/local/lib/grub-theme-installer"
HELPER = LIB_DIR + "/gti.py"
POLICY_FILE = ROOT + "/usr/share/polkit-1/actions/com.github.dumyryzen203.grub-theme-installer.policy"
POLICY_ACTION = "com.github.dumyryzen203.grub-theme-installer"
LOG_FILE = ROOT + "/var/log/grub-theme-installer.log"
APT_HOOK = ROOT + "/etc/apt/apt.conf.d/99-grub-theme-installer"
CUSTOM_40 = ROOT + "/etc/grub.d/40_custom"
# Entri Penyelamat: id stabil agar urutan/sembunyi/hook bisa mengenalinya.
RESCUE_IDS = ("gti-penyelamat-g", "gti-penyelamat-t", "gti-penyelamat-r")
RESCUE_BEGIN = "# >>> Pemasang Tema GRUB: entri penyelamat (jangan edit blok ini) >>>"
RESCUE_END = "# <<< Pemasang Tema GRUB: akhir entri penyelamat <<<"
# Abaikan mode CD driver adapter WiFi USB Realtek (0bda:1a2b / 0bda:a192):
# quirk :i membuat usb-storage tidak mengambil mode CD/storage-nya,
# sehingga boot tidak tertahan dan usb_modeswitch bisa beralih ke WiFi.
# Mode WiFi dan flashdisk lain tidak terpengaruh.
USB_CD_QUIRKS = ("0bda:1a2b:i", "0bda:a192:i")
USB_CD_PARAM = "usb-storage.quirks=" + ",".join(USB_CD_QUIRKS)
MAX_AUTO_BACKUPS = 20
# Batas anti arsip-bom / pengisian disk. Tema GRUB wajar jauh di bawah ini.
MAX_ARCHIVE_FILES = 10000
MAX_ARCHIVE_TOTAL = 256 * 1024 * 1024
MAX_ARCHIVE_FILE = 128 * 1024 * 1024
MAX_THEME_TOTAL = 256 * 1024 * 1024
MAX_PREVIEW_BYTES = 16 * 1024 * 1024
MAX_THEME_TXT = 1024 * 1024
MAX_BACKUP_THEMES = 2 * 1024 * 1024 * 1024
SAFE_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
BID_RE = re.compile(r"^\d{8}-\d{6}(-\d+)?$")
GFX_RE = re.compile(
    r"^(\d{3,5}x\d{3,5}(x\d{1,2})?|auto)(,(\d{3,5}x\d{3,5}(x\d{1,2})?|auto))*$"
)


class Fail(Exception):
    pass


def out(msg=""):
    print(msg, flush=True)


# ----------------------------------------------------------------- utilitas
def safe_name(s):
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", str(s)).strip("-.")
    s = s[:64].strip("-.")
    return s or "tema-grub"


def _fsync_dir(d):
    try:
        fd = os.open(d or ".", os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write(path, data, mode=0o644, preserve=False):
    """Tulis berkas secara atomik: berkas sementara di folder yang sama,
    fsync, lalu rename. Symlink diikuti ke targetnya (symlink-nya sendiri
    tidak diganti), dan izin/pemilik lama dipertahankan bila preserve=True.
    Ini mencegah berkas sistem kosong/rusak bila listrik mati di tengah tulis
    dan mencegah penulisan mengikuti symlink jebakan di path tujuan."""
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogateescape")
    target = os.path.realpath(path) if os.path.islink(path) else path
    d = os.path.dirname(target) or "."
    old = None
    if preserve:
        try:
            old = os.stat(target)
        except OSError:
            old = None
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".gti-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            try:
                os.fchmod(f.fileno(), stat.S_IMODE(old.st_mode) if old else mode)
            except OSError:
                pass  # sistem berkas tanpa izin POSIX (mis. FAT di partisi EFI)
            if old and os.geteuid() == 0:
                try:
                    os.fchown(f.fileno(), old.st_uid, old.st_gid)
                except OSError:
                    pass
        os.replace(tmp, target)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(d)
    return target


def _ensure_dir(path, mode=0o755, secure=False):
    """Pastikan folder ada dan bukan symlink.

    secure=True untuk folder milik aplikasi yang isinya dijalankan/dibaca
    root (helper, cadangan, pengaturan): bila proses root dan folder sudah
    ada tetapi bukan milik root, berhenti — folder seperti itu bisa dipakai
    pengguna biasa untuk mengganti berkas yang nanti dijalankan root.
    Izin folder secure dirapikan ke mode yang diminta."""
    if os.path.islink(path):
        raise Fail("Folder %s adalah symlink; demi keamanan tidak diikuti." % path)
    os.makedirs(path, mode=mode, exist_ok=True)
    if not os.path.isdir(path) or os.path.islink(path):
        raise Fail("Folder %s tidak dapat dipakai." % path)
    if secure and os.geteuid() == 0:
        st = os.stat(path)
        if st.st_uid != 0:
            raise Fail("Folder %s bukan milik root; demi keamanan berhenti. "
                       "Periksa folder itu, lalu coba lagi." % path)
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    elif mode == 0o700:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def _remove_tree(path):
    """Hapus folder tanpa mengikuti symlink di path itu sendiri."""
    if os.path.islink(path) or not os.path.isdir(path):
        raise Fail("%s bukan folder biasa; tidak dihapus." % path)
    shutil.rmtree(path)


def _copy_stream(src_f, dst_f, limit):
    """Salin sambil menghitung byte; gagal bila melewati limit."""
    total = 0
    while True:
        chunk = src_f.read(1024 * 256)
        if not chunk:
            return total
        total += len(chunk)
        if total > limit:
            raise Fail("Berkas terlalu besar (melewati batas %d MB)."
                       % (limit // (1024 * 1024)))
        dst_f.write(chunk)


def _open_regular(path):
    """Buka berkas biasa tanpa mengikuti symlink terakhir (anti tukar-berkas
    di tengah proses). Mengembalikan file object biner."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Fail("Bukan berkas biasa: %s" % path)
        os.set_blocking(fd, True)
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, "rb")


def name_from_path(p):
    base = os.path.basename(p.rstrip("/"))
    for e in ARCHIVE_EXTS:
        if base.lower().endswith(e):
            base = base[: -len(e)]
            break
    return safe_name(base)


def themes_dir():
    if os.path.isdir(ROOT + "/boot/grub2") and not os.path.isdir(ROOT + "/boot/grub"):
        return ROOT + "/boot/grub2/themes"
    return ROOT + "/boot/grub/themes"


def real_path(p):
    return p[len(ROOT):] if ROOT and p.startswith(ROOT) else p


def need_root():
    if os.geteuid() != 0:
        raise Fail("Perlu hak akses root.")


_SKIP_DIRS = {".git", "__MACOSX", ".svn", ".hg"}


def find_theme_roots(base):
    """Semua folder terdangkal yang berisi theme.txt berkas biasa
    (bukan symlink), terurut agar hasilnya pasti."""
    best_depth, roots = None, []
    for dp, dns, fns in os.walk(base):
        depth = 0 if dp == base else os.path.relpath(dp, base).count(os.sep)
        if depth >= 6:  # jangan memindai seluruh filesystem bila salah pilih folder
            dns[:] = []
        else:
            dns[:] = sorted(d for d in dns
                            if d not in _SKIP_DIRS
                            and not os.path.islink(os.path.join(dp, d)))
        for fn in fns:
            if fn.lower() == "theme.txt":
                txt = os.path.join(dp, fn)
                if os.path.isfile(txt) and not os.path.islink(txt):
                    if best_depth is None or depth < best_depth:
                        best_depth, roots = depth, [dp]
                    elif depth == best_depth and dp not in roots:
                        roots.append(dp)
                break
    return sorted(roots)


def theme_txt_path(root):
    """Path theme.txt di folder tema (menerima kapitalisasi Theme.txt)."""
    for name in ("theme.txt", "Theme.txt", "THEME.TXT"):
        p = os.path.join(root, name)
        if os.path.isfile(p) and not os.path.islink(p):
            return p
    try:
        for fn in sorted(os.listdir(root)):
            if fn.lower() == "theme.txt":
                p = os.path.join(root, fn)
                if os.path.isfile(p) and not os.path.islink(p):
                    return p
    except OSError:
        pass
    return None


def find_theme_root(base):
    roots = find_theme_roots(base)
    return roots[0] if roots else None


def desktop_image(theme_txt):
    m = re.search(r"""^\s*desktop-image\s*:\s*(?:"([^"]+)"|'([^']+)'|([^\s#]+))""",
                  theme_txt, re.M)
    if not m:
        return None
    return m.group(1) or m.group(2) or m.group(3)


# --------------------------------------------------------- ekstrak & salin
def _archive_target(dest, name):
    """Path tujuan anggota arsip, atau Fail bila keluar dari folder tujuan.
    Nama absolut, '..', dan NUL ditolak; backslash diperlakukan sebagai
    karakter biasa (Linux), bukan pemisah folder."""
    if not name or "\x00" in name:
        raise Fail("Arsip tidak aman (nama berkas): %r" % name)
    name = name.lstrip("/")  # arsip bertipe path absolut tetap di dalam dest
    if not name:
        raise Fail("Arsip tidak aman (nama berkas kosong).")
    target = os.path.normpath(os.path.join(dest, name))
    if target != dest and not target.startswith(dest + os.sep):
        raise Fail("Arsip tidak aman (path keluar folder): %s" % name)
    return target


def _write_extracted(target, src_f, limit):
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.isdir(target) and not os.path.islink(target):
        raise Fail("Arsip rusak: %s bentrok dengan folder." % os.path.basename(target))
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                 | getattr(os, "O_NOFOLLOW", 0), 0o644)
    with os.fdopen(fd, "wb") as f:
        n = _copy_stream(src_f, f, limit)
        f.flush()
        try:
            os.fchmod(f.fileno(), 0o644)
        except OSError:
            pass
    return n


def extract_archive(path, dest, max_total=MAX_ARCHIVE_TOTAL,
                    max_files=MAX_ARCHIVE_FILES, max_file=MAX_ARCHIVE_FILE):
    """Ekstrak arsip secara manual dan terbatas.

    Hanya berkas biasa dan folder yang ditulis, selalu dengan izin 644/755.
    Symlink, hardlink, device, FIFO, dan bit setuid dari arsip tidak pernah
    dibuat (proses ini berjalan sebagai root, jadi arsip tema jahat tidak
    boleh meninggalkan berkas setuid-root atau tautan ke berkas sistem).
    Jumlah berkas dan total ukuran dibatasi agar arsip-bom tidak mengisi disk.
    Mengembalikan jumlah anggota yang dilewati.
    """
    dest = os.path.realpath(dest)
    _ensure_dir(dest)
    skipped = 0
    total = 0
    count = 0

    def account(size):
        nonlocal total, count
        count += 1
        if count > max_files:
            raise Fail("Arsip berisi terlalu banyak berkas (maks. %d)." % max_files)
        if size is not None and size > max_file:
            raise Fail("Satu berkas di arsip terlalu besar (maks. %d MB)."
                       % (max_file // (1024 * 1024)))
        total += size or 0
        if total > max_total:
            raise Fail("Arsip terlalu besar setelah diekstrak (maks. %d MB)."
                       % (max_total // (1024 * 1024)))

    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                name = info.filename
                if name.endswith("/"):
                    target = _archive_target(dest, name.rstrip("/"))
                    if target != dest:
                        os.makedirs(target, exist_ok=True)
                    continue
                # Entri symlink Unix di zip dilewati, bukan dibuat.
                mode = (info.external_attr >> 16) & 0xFFFF
                if mode and stat.S_ISLNK(mode):
                    skipped += 1
                    continue
                target = _archive_target(dest, name)
                account(info.file_size)
                with z.open(info) as src_f:
                    _write_extracted(target, src_f, max_file)
    elif tarfile.is_tarfile(path):
        with tarfile.open(path) as t:
            for m in t:
                if m.isdir():
                    target = _archive_target(dest, m.name)
                    if target != dest:
                        os.makedirs(target, exist_ok=True)
                    continue
                if not m.isfile():  # symlink, hardlink, device, FIFO: lewati
                    skipped += 1
                    continue
                target = _archive_target(dest, m.name)
                account(m.size)
                src_f = t.extractfile(m)
                if src_f is None:
                    raise Fail("Arsip rusak: %s tidak dapat dibaca." % m.name)
                with src_f:
                    _write_extracted(target, src_f, max_file)
    else:
        raise Fail("Format arsip tidak dikenali (pakai .tar, .tar.gz, .tar.xz, atau .zip).")
    return skipped


def _scan_theme(src):
    """Daftar (path sumber, path relatif, ukuran) berkas biasa di src.
    Symlink dan berkas khusus dilewati dan dihitung."""
    files, skipped, total = [], 0, 0
    for dp, dns, fns in os.walk(src):
        dns[:] = sorted(d for d in dns if d not in _SKIP_DIRS)
        keep = []
        for d in dns:
            if os.path.islink(os.path.join(dp, d)):
                skipped += 1
            else:
                keep.append(d)
        dns[:] = keep
        for fn in sorted(fns):
            s = os.path.join(dp, fn)
            try:
                st = os.lstat(s)
            except OSError:
                skipped += 1
                continue
            if not stat.S_ISREG(st.st_mode):  # symlink/FIFO/device/socket
                skipped += 1
                continue
            total += st.st_size
            files.append((s, os.path.relpath(s, src), st.st_size))
            if len(files) > MAX_ARCHIVE_FILES:
                raise Fail("Tema berisi terlalu banyak berkas (maks. %d)."
                           % MAX_ARCHIVE_FILES)
            if total > MAX_THEME_TOTAL:
                raise Fail("Tema terlalu besar (maks. %d MB)."
                           % (MAX_THEME_TOTAL // (1024 * 1024)))
    return files, skipped, total


def copy_theme(src, dst, require_theme=False, keep_old=False):
    """Salin tema ke dst lewat folder staging lalu tukar nama (rename).

    Tema lama tidak dihapus sebelum salinan baru utuh, jadi kegagalan di
    tengah jalan tidak meninggalkan folder tema setengah jadi. Berkas dibaca
    tanpa mengikuti symlink (O_NOFOLLOW) dan ditulis 644/755.
    Mengembalikan (jumlah berkas, jumlah dilewati, path tema lama atau None).
    Bila keep_old=True, tema lama disimpan di path ketiga agar pemanggil bisa
    mengembalikannya bila langkah berikutnya gagal; pemanggil wajib menghapus
    atau mengembalikannya.
    """
    if not os.path.isdir(src):
        raise Fail("Folder tema tidak ditemukan: %s" % src)
    if os.path.islink(dst):
        raise Fail("%s adalah symlink; demi keamanan tidak ditimpa." % dst)
    files, skipped, total = _scan_theme(src)
    if require_theme and not any(rel.lower() == "theme.txt" for _s, rel, _z in files):
        raise Fail("theme.txt tidak ditemukan. Ini bukan tema GRUB yang valid.")
    parent = os.path.dirname(dst) or "."
    _ensure_dir(parent)
    try:
        free = shutil.disk_usage(parent).free
    except OSError:
        free = None
    if free is not None and free < total + 8 * 1024 * 1024:
        raise Fail("Ruang kosong di %s tidak cukup untuk tema ini "
                   "(perlu sekitar %d MB)." % (parent, total // (1024 * 1024) + 8))
    staging = tempfile.mkdtemp(prefix=".gti-tema-", dir=parent)
    old = None
    try:
        os.chmod(staging, 0o755)
        copied = 0
        for s, rel, _size in files:
            if rel.lower() == "theme.txt":
                rel = "theme.txt"  # GRUB mencari nama persis ini
            target = os.path.join(staging, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with _open_regular(s) as src_f:
                copied += _write_extracted(target, src_f, MAX_ARCHIVE_FILE)
            if copied > MAX_THEME_TOTAL:
                raise Fail("Tema terlalu besar (maks. %d MB)."
                           % (MAX_THEME_TOTAL // (1024 * 1024)))
        for dp, dns, _fns in os.walk(staging):
            os.chmod(dp, 0o755)
        if os.path.lexists(dst):
            if not os.path.isdir(dst):
                raise Fail("%s sudah ada dan bukan folder." % dst)
            old = tempfile.mkdtemp(prefix=".gti-lama-", dir=parent)
            os.rmdir(old)
            os.rename(dst, old)
        try:
            os.rename(staging, dst)
        except BaseException:
            if old and not os.path.lexists(dst):
                os.rename(old, dst)
                old = None
            raise
        staging = None
        if old and not keep_old:
            shutil.rmtree(old, ignore_errors=True)
            old = None
        return len(files), skipped, old
    finally:
        if staging and os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)


def _restore_old_theme(dst, old):
    """Kembalikan folder lama yang disimpan copy_theme(keep_old=True)."""
    if not old:
        return
    if os.path.lexists(dst) and not os.path.islink(dst):
        shutil.rmtree(dst, ignore_errors=True)
    if os.path.isdir(old) and not os.path.lexists(dst):
        os.rename(old, dst)


# ------------------------------------------------------- /etc/default/grub
def read_default():
    if not os.path.isfile(DEFAULT_GRUB):
        raise Fail("%s tidak ditemukan. Apakah sistem ini memakai GRUB?" % real_path(DEFAULT_GRUB))
    with open(DEFAULT_GRUB, encoding="utf-8", errors="surrogateescape") as f:
        return f.readlines()


def write_default(lines):
    # Atomik + fsync, izin/pemilik lama dipertahankan, symlink diikuti.
    _atomic_write(DEFAULT_GRUB, "".join(lines), preserve=True)


def _var_pat(key):
    return re.compile(r"^\s*(?:export\s+)?%s=" % re.escape(key))


def set_var(lines, key, value):
    # Nilai yang ditulis selalu berasal dari path/nama yang sudah disaring
    # (safe_name / GFX_RE), tidak pernah teks bebas dari pengguna/arsip.
    if '"' in value or "\n" in value or "$" in value or "`" in value:
        raise Fail("Nilai %s tidak aman." % key)
    pat = _var_pat(key)
    done, res = False, []
    for l in lines:
        if pat.match(l):
            if not done:
                res.append('%s="%s"\n' % (key, value))
                done = True
            else:
                res.append("#" + l)  # duplikat aktif dimatikan
        else:
            res.append(l)
    if not done:
        if res and not res[-1].endswith("\n"):
            res[-1] += "\n"
        res.append('%s="%s"\n' % (key, value))
    return res


def unset_var(lines, key):
    pat = _var_pat(key)
    return [("#" + l) if pat.match(l) else l for l in lines]


def disable_console_terminal(lines):
    pat = re.compile(r'^\s*(?:export\s+)?GRUB_TERMINAL(_OUTPUT)?=\s*["\']?(console|text)\b')
    res = []
    for l in lines:
        if pat.match(l):
            out("Menonaktifkan (dikomentari): %s" % l.strip())
            res.append("#" + l)
        else:
            res.append(l)
    return res


def _var_value(lines, key):
    """Nilai terakhir variabel KEY=... (kutipan dan komentar ditangani)."""
    val = None
    pat = re.compile(r'^\s*(?:export\s+)?%s=(?:"([^"]*)"|\'([^\']*)\'|([^\s#]*))'
                     % re.escape(key))
    for l in lines:
        m = pat.match(l)
        if m:
            val = m.group(1) if m.group(1) is not None else (
                m.group(2) if m.group(2) is not None else m.group(3))
    return val


def active_theme_path():
    return _var_value(read_default(), "GRUB_THEME") or None


def cfg_path():
    d = "/boot/grub" if os.path.isdir(ROOT + "/boot/grub") else "/boot/grub2"
    return ROOT + d + "/grub.cfg"


def sha(text):
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def read_text(path):
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        return f.read()


def check_default_warning():
    lines = read_default()
    val = _var_value(lines, "GRUB_DEFAULT")
    if val and val.isdigit() and val != "0":
        out("PERINGATAN: GRUB_DEFAULT=%s memakai nomor urut. Setelah urutan diubah, entri "
            "yang di-boot otomatis bisa berbeda. Pakai GRUB_DEFAULT=0 agar entri teratas "
            "menjadi default." % val)


def check_theme_visibility_warning():
    """Peringatkan pengaturan yang membuat menu/tema tidak terlihat."""
    try:
        lines = read_default()
    except Fail:
        return
    if (_var_value(lines, "GRUB_TIMEOUT_STYLE") or "").lower() == "hidden":
        out("PERINGATAN: GRUB_TIMEOUT_STYLE=hidden menyembunyikan menu boot, "
            "jadi tema mungkin tidak terlihat.")
    if (_var_value(lines, "GRUB_TIMEOUT") or "") == "0":
        out("PERINGATAN: GRUB_TIMEOUT=0 membuat menu boot tidak ditampilkan, "
            "jadi tema mungkin tidak terlihat.")


# ------------------------------------------------- cadangan & pemulihan
def _backup_meta(bid):
    if not BID_RE.match(bid or ""):
        return None
    d = os.path.join(BACKUP_DIR, bid)
    if os.path.islink(d) or not os.path.isdir(d):
        return None
    try:
        with open(os.path.join(d, "manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(m, dict):
        return None
    # Hanya field yang dikenal dan bertipe benar yang diteruskan ke GUI.
    meta = {"id": bid,
            "time": str(m.get("time", ""))[:40],
            "kind": m.get("kind") if m.get("kind") in ("auto", "manual", "original") else "auto",
            "reason": str(m.get("reason", ""))[:200],
            "has_themes": bool(m.get("has_themes")),
            # Cadangan lama (sebelum 1.1.0) tidak punya penanda 40_custom:
            # None berarti "tidak diketahui", restore tidak menyentuhnya.
            "has_custom40": (bool(m["has_custom40"])
                             if isinstance(m.get("has_custom40"), bool) else None),
            "custom40_mode": (m["custom40_mode"]
                              if isinstance(m.get("custom40_mode"), int)
                              and 0 <= m["custom40_mode"] <= 0o7777 else None)}
    return meta


def list_backups():
    if os.path.islink(BACKUP_DIR) or not os.path.isdir(BACKUP_DIR):
        return []
    try:
        names = os.listdir(BACKUP_DIR)
    except OSError:
        return []
    metas = [_backup_meta(n) for n in names if BID_RE.match(n)]
    return sorted((m for m in metas if m), key=lambda m: m["id"], reverse=True)


def _backup_copy(src, dst):
    """Salin berkas sistem ke cadangan dengan izin 600 (cadangan bisa memuat
    grub.cfg yang berisi hash kata sandi GRUB). Symlink sumber diikuti karena
    isinya memang berkas konfigurasi yang ditunjuk."""
    fd = os.open(src, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        os.set_blocking(fd, True)
        with os.fdopen(fd, "rb") as src_f:
            fd = None
            out_fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(out_fd, "wb") as dst_f:
                _copy_stream(src_f, dst_f, MAX_BACKUP_THEMES)
                dst_f.flush()
                os.fsync(dst_f.fileno())
        return True
    finally:
        if fd is not None:
            os.close(fd)


def _themes_total(td):
    total = 0
    for dp, dns, fns in os.walk(td):
        dns[:] = [d for d in dns if not os.path.islink(os.path.join(dp, d))]
        for fn in fns:
            try:
                st = os.lstat(os.path.join(dp, fn))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
                if total > MAX_BACKUP_THEMES:
                    return total
    return total


def make_backup(reason, kind="auto", keep=()):
    """Snapshot: /etc/default/grub, grub.cfg, pengaturan menu, dan folder tema.
    Folder cadangan privat (700) dan isinya 600."""
    _ensure_dir(os.path.dirname(BACKUP_DIR) or ".")
    _ensure_dir(BACKUP_DIR, mode=0o700, secure=True)
    if kind == "auto" and not any(b.get("kind") == "original" for b in list_backups()):
        kind = "original"  # snapshot pertama sebelum aplikasi ini mengubah apa pun
    if os.path.lexists(CUSTOM_40) and not os.path.isfile(CUSTOM_40):
        raise Fail("%s ada tetapi bukan berkas biasa; cadangan tidak dapat "
                   "dibuat dengan aman. Perubahan dibatalkan."
                   % real_path(CUSTOM_40))
    has_custom40 = os.path.isfile(CUSTOM_40)
    custom40_mode = (stat.S_IMODE(os.stat(CUSTOM_40).st_mode)
                     if has_custom40 else None)
    td = themes_dir()
    has_themes = os.path.isdir(td) and not os.path.islink(td)
    themes_size = _themes_total(td) if has_themes else 0
    if themes_size > MAX_BACKUP_THEMES:
        raise Fail("Folder tema terlalu besar untuk dicadangkan (maks. %d MB). "
                   "Perubahan dibatalkan agar tetap ada jalan pulang."
                   % (MAX_BACKUP_THEMES // (1024 * 1024)))
    try:
        free = shutil.disk_usage(BACKUP_DIR).free
    except OSError:
        free = None
    if free is not None and free < themes_size + 16 * 1024 * 1024:
        raise Fail("Ruang kosong tidak cukup untuk membuat cadangan. "
                   "Perubahan dibatalkan.")
    reason = str(reason)[:200]
    base = time.strftime("%Y%m%d-%H%M%S")
    bid, n = base, 1
    while os.path.lexists(os.path.join(BACKUP_DIR, bid)):
        n += 1
        bid = "%s-%d" % (base, n)
    d = os.path.join(BACKUP_DIR, bid)
    os.makedirs(d, mode=0o700)
    try:
        os.chmod(d, 0o700)
        for src, name in ((DEFAULT_GRUB, "default-grub"), (cfg_path(), "grub.cfg"),
                          (STATE_FILE, "boot-order.json"),
                          (CUSTOM_40, "40_custom")):
            if os.path.isfile(src):
                if not _backup_copy(src, os.path.join(d, name)):
                    raise Fail("Gagal mencadangkan %s. Perubahan dibatalkan."
                               % real_path(src))

        def _tar_filter(info):
            # Hanya folder & berkas biasa; symlink/device/FIFO tidak dicadangkan
            # (dan tidak akan dipulihkan), izin dinormalkan.
            if info.isdir():
                info.mode = 0o755
            elif info.isfile():
                info.mode = 0o644
            else:
                return None
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            return info

        if has_themes:
            tar_path = os.path.join(d, "themes.tar.gz")
            fd = os.open(tar_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as raw:
                with tarfile.open(fileobj=raw, mode="w:gz") as t:
                    t.add(td, arcname="themes", filter=_tar_filter)
                raw.flush()
                os.fsync(raw.fileno())
        meta = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind,
                "reason": reason, "has_themes": has_themes, "version": VERSION,
                "has_custom40": has_custom40, "custom40_mode": custom40_mode}
        _atomic_write(os.path.join(d, "manifest.json"), json.dumps(meta), mode=0o600)
        _fsync_dir(d)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    out("Cadangan dibuat: %s (%s)" % (bid, reason))
    autos = [b for b in list_backups() if b.get("kind") == "auto"]
    for old in autos[MAX_AUTO_BACKUPS:]:
        if old["id"] not in keep:
            p = os.path.join(BACKUP_DIR, old["id"])
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p, ignore_errors=True)
    return bid


def get_backup(bid):
    if not BID_RE.match(bid or ""):
        raise Fail("ID cadangan tidak valid.")
    meta = _backup_meta(bid)
    if not meta:
        raise Fail("Cadangan '%s' tidak ditemukan." % bid)
    return os.path.join(BACKUP_DIR, bid), meta


# --------------------------- urutan, sembunyi & ganti nama entri menu
def _valid_new_name(name):
    """Nama baru entri menu yang aman ditulis ke grub.cfg, atau None.

    1-120 karakter setelah strip, tanpa karakter kontrol/newline dan
    tanpa ' " $ ` \\ — nama ditulis dalam kutip tunggal di baris
    menuentry/submenu, jadi karakter itu bisa merusak sintaks GRUB."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    if not 1 <= len(name) <= 120:
        return None
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        return None
    if any(c in "'\"$`\\" for c in name):
        return None
    return name


def _clean_state(d):
    """Validasi isi pengaturan urutan menu dari berkas JSON mana pun."""
    st = {"order": [], "hidden": [], "titles": {}, "renames": {},
          "types": {}, "cfg_sha": ""}
    if not isinstance(d, dict):
        return st
    for k in ("order", "hidden"):
        v = d.get(k)
        if isinstance(v, list):
            st[k] = list(dict.fromkeys(
                x for x in v if isinstance(x, str) and 0 < len(x) <= 300))[:500]
    titles = d.get("titles")
    if isinstance(titles, dict):
        st["titles"] = {k: v[:300] for k, v in titles.items()
                        if isinstance(k, str) and isinstance(v, str)
                        and 0 < len(k) <= 300}
    renames = d.get("renames")
    if isinstance(renames, dict):
        # Entri penyelamat tidak pernah diganti nama (judulnya memuat
        # petunjuk hotkey [G]/[T]/[R]); nama tidak valid dibuang.
        st["renames"] = {k: _valid_new_name(v)
                         for k, v in list(renames.items())[:500]
                         if isinstance(k, str) and 0 < len(k) <= 300
                         and k not in RESCUE_IDS
                         and _valid_new_name(v) is not None}
    types = d.get("types")
    if isinstance(types, dict):
        st["types"] = {k: v for k, v in types.items()
                       if isinstance(k, str) and 0 < len(k) <= 300
                       and v in ("entry", "submenu")}
    if isinstance(d.get("cfg_sha"), str):
        st["cfg_sha"] = d["cfg_sha"][:128]
    return st


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return _clean_state(json.load(f))
    except (OSError, ValueError):
        return _clean_state(None)


def save_state(st):
    _ensure_dir(os.path.dirname(STATE_FILE), secure=True)
    _atomic_write(STATE_FILE,
                  json.dumps(_clean_state(st), indent=1, ensure_ascii=True),
                  mode=0o644)


def clear_state():
    try:
        os.remove(STATE_FILE)
    except FileNotFoundError:
        pass


def is_custom(st):
    return bool(st["order"] or st["hidden"] or st.get("renames"))


_HDR = re.compile(r"^[ \t]*(menuentry|submenu)\s+(?:'([^']*)'|\"([^\"]*)\"|([^\s{]+))", re.M)
_ID = re.compile(r"(?:\$menuentry_id_option|--id)\s+['\"]?([^'\"\s{]+)")


def _braces(line, st):
    """Hitung '{' dan '}' di luar kutipan/komentar; status kutipan dibawa antar baris."""
    o = c = 0
    q = st["q"]
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if q:
            if ch == "\\" and q == '"':
                i += 1
            elif ch == q:
                q = None
        elif ch == "\\":
            i += 1
        elif ch in "'\"":
            q = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        elif ch == "{":
            o += 1
        elif ch == "}":
            c += 1
        i += 1
    st["q"] = q
    return o, c


def _unit_info(text, is_if):
    heads = list(_HDR.finditer(text))
    titles = [(m.group(2) or m.group(3) or m.group(4) or "")
              .encode("utf-8", "replace").decode("utf-8") for m in heads]
    # Judul tampil = judul menuentry/submenu pertama (yang diganti nama
    # bila pengguna menggantinya). Kunci fallback tanpa --id tetap
    # memakai gabungan dua judul pertama agar stabil untuk blok if.
    title = titles[0]
    key_title = " / ".join(titles[:2]) if is_if else titles[0]
    typ = "submenu" if (not is_if and heads[0].group(1) == "submenu") else "entry"
    # ID hanya dari baris judul entri ini sendiri (sebelum '{' pembuka), bukan
    # dari entri anak di dalam submenu — kalau tidak, kunci submenu berubah
    # setiap update kernel dan urutan/sembunyi menempel ke entri yang salah.
    head = text.split("{", 1)[0]
    if is_if:
        # Blok if: judul entri pertama di dalamnya; ID-nya di baris yang sama.
        first = heads[0]
        line_end = text.find("\n", first.start())
        head = text[first.start():line_end if line_end >= 0 else len(text)]
    m = _ID.search(head)
    return {"title": title, "type": typ, "text": text,
            "key": m.group(1) if m else "t:" + key_title}


def parse_cfg(text):
    """Pecah grub.cfg jadi [("text", str) | ("entry", info)].
    Entri = menuentry/submenu level atas, atau blok if...fi level atas yang memuatnya."""
    segs, buf = [], []
    st = {"q": None}
    depth = 0
    cur = None
    seen = {}

    def finish():
        nonlocal cur
        txt = "".join(cur["lines"])
        if cur["kind"] != "case" and _HDR.search(txt):
            if buf:
                segs.append(("text", "".join(buf)))
                buf.clear()
            info = _unit_info(txt, cur["kind"] == "if")
            seen[info["key"]] = seen.get(info["key"], 0) + 1
            if seen[info["key"]] > 1:
                info["key"] += "#%d" % seen[info["key"]]
            segs.append(("entry", info))
        else:
            buf.extend(cur["lines"])
        cur = None

    for line in text.splitlines(keepends=True):
        before, inq = depth, st["q"] is not None
        o, c = _braces(line, st)
        depth += o - c
        if depth < 0:
            raise Fail("grub.cfg tidak dapat diurai (kurung kurawal berlebih).")
        s = line.strip()
        top = before == 0 and not inq
        if cur is None:
            if top and re.match(r"case\b", s):
                # Entri di dalam case...esac bergantung pada kondisinya;
                # jangan dipindah/disembunyikan, perlakukan sebagai teks tetap.
                cur = {"kind": "case", "lines": [line], "cased": 1}
                if re.search(r"[;\s]esac\s*$", s):
                    cur["cased"] = 0
                    finish()
            elif top and re.match(r"(menuentry|submenu)\b", s):
                cur = {"kind": "entry", "lines": [line], "opened": o > 0}
                if cur["opened"] and depth <= 0:
                    finish()
            elif top and re.match(r"if\b", s):
                one = 1 if re.search(r"[;\s]fi\s*$", s) else 0
                cur = {"kind": "if", "lines": [line], "ifd": 1 - one}
                if cur["ifd"] <= 0 and depth <= 0:
                    finish()
            else:
                buf.append(line)
        else:
            cur["lines"].append(line)
            if cur["kind"] == "case":
                if top:
                    if re.match(r"case\b", s):
                        cur["cased"] += 1
                    elif re.match(r"esac\b", s):
                        cur["cased"] -= 1
                if cur["cased"] <= 0 and depth <= 0:
                    finish()
            elif cur["kind"] == "entry":
                cur["opened"] = cur["opened"] or o > 0
                if cur["opened"] and depth <= 0:
                    finish()
            else:
                if top:
                    if re.match(r"if\b", s):
                        cur["ifd"] += 1
                        if re.search(r"[;\s]fi\s*$", s):
                            cur["ifd"] -= 1
                    elif re.match(r"fi\b", s):
                        cur["ifd"] -= 1
                if cur["ifd"] <= 0 and depth <= 0:
                    finish()
    if cur is not None:
        raise Fail("grub.cfg tidak dapat diurai (blok menu tidak tertutup).")
    if buf:
        segs.append(("text", "".join(buf)))
    return segs


def _renamed_text(entry, new_name):
    """Teks entri dengan judul header pertamanya diganti new_name.

    Hanya rentang judul (beserta kutipnya) yang berubah; isi blok lain
    persis byte-per-byte. Untuk blok if...fi yang diganti adalah
    menuentry pertama di dalamnya, untuk submenu judul submenunya
    (anak-anaknya tidak disentuh)."""
    text = entry["text"]
    m = _HDR.search(text)
    if not m:
        raise Fail("Judul entri tidak ditemukan; grub.cfg tidak diubah.")
    for g in (2, 3):  # judul berkutip tunggal / ganda
        if m.group(g) is not None:
            start, end = m.start(g) - 1, m.end(g) + 1
            break
    else:  # judul tanpa kutip
        start, end = m.span(4)
    return text[:start] + "'" + new_name + "'" + text[end:]


def apply_state(text, st):
    """Kembalikan teks grub.cfg dengan urutan, penyembunyian & ganti
    nama sesuai st. Entri tersembunyi dibuang dari hasil (tetapi
    kunci + judul aslinya disimpan di st agar bisa ditampilkan lagi
    utuh); entri tampil yang diganti nama hanya berubah judulnya."""
    segs = parse_cfg(text)
    ents = [v for k, v in segs if k == "entry"]
    if not ents:
        raise Fail("Tidak ada entri menu di grub.cfg.")
    by = {e["key"]: e for e in ents}
    in_order = set(st["order"])
    # Entri Penyelamat tidak pernah disembunyikan/diganti nama, walau
    # pengaturan lama (atau suntingan manual) memuat id-nya.
    hidden = set(st["hidden"]) - set(RESCUE_IDS)
    renames = {k: v for k, v in (st.get("renames") or {}).items()
               if k not in RESCUE_IDS and _valid_new_name(v) == v}
    ordered = [by[k] for k in dict.fromkeys(st["order"]) if k in by]
    ordered += [e for e in ents if e["key"] not in in_order]
    vis = [e for e in ordered if e["key"] not in hidden]
    if not vis:
        raise Fail("Semua entri disembunyikan. Minimal satu entri harus tampil.")
    expected = {}
    for e in vis:
        expected[e["key"]] = (_renamed_text(e, renames[e["key"]])
                              if e["key"] in renames else e["text"])
    it = iter(vis)
    parts = []
    for kind, val in segs:  # entri mengisi "slot" aslinya sesuai urutan baru
        if kind == "text":
            parts.append(val)
        else:
            nxt = next(it, None)
            parts.append(expected[nxt["key"]] if nxt else "")
    new = "".join(parts)
    # Verifikasi: jumlah entri tampil sama, kunci sama (entri tanpa
    # --id kuncinya berasal dari judul, jadi ikut berubah nama),
    # judul sesuai rename, dan teks tiap entri identik dengan aslinya
    # kecuali rentang judul.
    again = [v for k, v in parse_cfg(new) if k == "entry"]
    exp_keys = sorted("t:" + renames[e["key"]]
                      if e["key"] in renames
                      and e["key"] == "t:" + e["title"] else e["key"]
                      for e in vis)
    if len(again) != len(vis) \
            or sorted(e["key"] for e in again) != exp_keys \
            or sorted(e["text"] for e in again) \
            != sorted(expected.values()):
        raise Fail("Verifikasi hasil gagal; grub.cfg tidak diubah.")
    keep = {e["key"] for e in ents} | hidden | set(renames)
    st["titles"] = {k: v for k, v in st["titles"].items() if k in keep}
    for e in ents:
        # Judul ASLI disimpan untuk entri tersembunyi/diganti nama.
        # Bila cfg yang dibaca sudah hasil rename (reapply manual),
        # judul di cfg adalah nama baru — jangan timpa judul asli.
        if e["key"] in renames and e["title"] == renames[e["key"]] \
                and e["key"] in st["titles"]:
            continue
        st["titles"][e["key"]] = e["title"]
    st["types"] = {k: v for k, v in (st.get("types") or {}).items()
                   if k in keep}
    st["types"].update({e["key"]: e["type"] for e in ents})
    return new


def _install_cfg(text, cfg):
    """Pasang grub.cfg baru secara atomik setelah lolos grub-script-check.
    Symlink grub.cfg (umum di Fedora) diikuti ke targetnya, bukan diganti."""
    target = os.path.realpath(cfg) if os.path.islink(cfg) else cfg
    d = os.path.dirname(target) or "."
    if not os.path.isdir(d):
        raise Fail("Folder GRUB %s tidak ditemukan." % d)
    old = None
    try:
        old = os.stat(target)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".gti-cfg-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8", "surrogateescape"))
            f.flush()
            os.fsync(f.fileno())
            try:
                os.fchmod(f.fileno(),
                          stat.S_IMODE(old.st_mode) if old else 0o644)
            except OSError:
                pass
            if old and os.geteuid() == 0:
                try:
                    os.fchown(f.fileno(), old.st_uid, old.st_gid)
                except OSError:
                    pass
        chk = _find_tool("grub-script-check", "grub2-script-check")
        if chk:
            r = subprocess.run([chk, tmp], capture_output=True, text=True,
                               errors="replace", timeout=60, env=_safe_env())
            if r.returncode != 0:
                raise Fail("grub.cfg hasil tidak valid, tidak dipasang:\n"
                           + (r.stderr or r.stdout)[:2000])
        else:
            out("Catatan: grub-script-check tidak ditemukan; "
                "grub.cfg dipasang tanpa pemeriksaan sintaks.")
        os.replace(tmp, target)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)
    _fsync_dir(d)


def _log(msg):
    """Catat ke log sistem (dipakai hook apt yang berjalan tanpa terminal)."""
    try:
        _ensure_dir(os.path.dirname(LOG_FILE))
        if os.path.isfile(LOG_FILE) and os.path.getsize(LOG_FILE) > 1024 * 1024:
            _atomic_write(LOG_FILE, "", mode=0o600)
        fd = os.open(LOG_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "a", encoding="utf-8", errors="replace") as f:
            f.write("%s [v%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                        VERSION, msg))
    except (OSError, Fail):
        pass


def _policy_xml():
    return """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE policyconfig PUBLIC
 "-//freedesktop//DTD PolicyKit Policy Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/PolicyKit/1/policyconfig.dtd">
<policyconfig>
  <vendor>Pemasang Tema GRUB</vendor>
  <action id="%s">
    <description>Mengubah tema dan menu boot GRUB</description>
    <message>Autentikasi diperlukan untuk mengubah tema/menu boot GRUB</message>
    <defaults>
      <allow_any>no</allow_any>
      <allow_inactive>no</allow_inactive>
      <allow_active>auth_admin</allow_active>
    </defaults>
    <annotate key="org.freedesktop.policykit.exec.path">%s</annotate>
  </action>
</policyconfig>
""" % (POLICY_ACTION, real_path(HELPER))


def install_helper():
    """Pasang salinan aplikasi sebagai helper admin milik root + kebijakan
    polkit-nya.

    Sesudah ini, aksi admin dari GUI menjalankan helper root-owned ini lewat
    pkexec dengan autentikasi admin setiap kali (auth_admin, tanpa cache
    seperti pkexec generik), dan tidak lagi bergantung pada mount FUSE
    AppImage yang mungkin tidak bisa dibaca proses root. Hook apt memakai
    berkas yang sama.
    """
    _ensure_dir(os.path.dirname(LIB_DIR))
    _ensure_dir(LIB_DIR, secure=True)
    src = os.path.realpath(__file__)
    if src != os.path.realpath(HELPER):
        with _open_regular(src) as f:
            data = f.read(4 * 1024 * 1024)
        if b"Pemasang Tema GRUB" not in data[:4096]:
            raise Fail("Berkas aplikasi tidak dikenali; helper tidak dipasang.")
        _atomic_write(HELPER, data, mode=0o755)
    else:
        try:
            os.chmod(HELPER, 0o755)
        except OSError:
            pass
    pol_dir = os.path.dirname(POLICY_FILE)
    if os.path.isdir(pol_dir):
        _atomic_write(POLICY_FILE, _policy_xml(), mode=0o644)
    else:
        out("Catatan: folder kebijakan polkit tidak ditemukan; "
            "autentikasi memakai aturan pkexec bawaan.")


def helper_is_current():
    """True bila helper root-owned terpasang dan versinya sama dengan ini."""
    try:
        if os.path.islink(HELPER) or not os.path.isfile(HELPER):
            return False
        st = os.stat(HELPER)
        if st.st_uid != 0 or st.st_mode & 0o022:
            return False
        with open(HELPER, encoding="utf-8", errors="ignore") as f:
            head = f.read(8192)
        if ('VERSION = "%s"' % VERSION) not in head:
            return False
        with open(POLICY_FILE, encoding="utf-8", errors="ignore") as f:
            return POLICY_ACTION in f.read()
    except OSError:
        return False


def _hook_needed():
    """Hook apt perlu bila urutan menu custom ATAU entri penyelamat
    terpasang (agar penyelamat dipastikan tetap ada/tampil dan kernel
    eksplisitnya diperbarui setelah update kernel/GRUB)."""
    return is_custom(load_state()) or rescue_installed()


def sync_hook():
    """Pasang/hapus hook apt agar pengaturan menu & entri penyelamat
    diterapkan ulang setelah update kernel/GRUB. Kegagalan penerapan
    ulang dicatat ke log sistem."""
    apt = os.path.dirname(APT_HOOK)
    if _hook_needed():
        if not os.path.isdir(apt):
            out("Catatan: distro ini bukan berbasis apt. Setelah menjalankan "
                "update-grub/grub-mkconfig sendiri, jalankan: "
                "sudo %s reapply" % real_path(HELPER))
            return
        install_helper()
        rdst = real_path(HELPER)
        if not re.match(r"^/[A-Za-z0-9/._-]+$", rdst):
            raise Fail("Path helper tidak aman untuk hook apt: %s" % rdst)
        _atomic_write(
            APT_HOOK,
            'DPkg::Post-Invoke { "[ -f %s ] && /usr/bin/python3 %s reapply '
            '--if-changed || true"; };\n' % (rdst, rdst),
            mode=0o644)
    else:
        if os.path.lexists(APT_HOOK):
            os.remove(APT_HOOK)


# ------------------------------------------------------------- update grub
def _find_tool(*names):
    # Hanya folder sistem tetap; PATH pengguna tidak pernah dipakai proses
    # root (biner palsu di ~/bin tidak boleh dijalankan sebagai root).
    for n in names:
        p = shutil.which(n, path=SAFE_PATH)
        if p:
            return p
    return None


def _safe_env():
    env = {"PATH": SAFE_PATH, "TERM": "dumb"}
    lang = os.environ.get("LANG", "")
    if re.match(r"^[A-Za-z0-9_.@-]+$", lang):
        env["LANG"] = lang
    else:
        env["LANG"] = "C.UTF-8"
    env["HOME"] = "/root" if os.geteuid() == 0 else os.environ.get("HOME", "/tmp")
    return env


def _run(cmd, timeout=900):
    out("Menjalankan: %s" % " ".join(cmd))
    p = subprocess.Popen(cmd, env=_safe_env(), stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, errors="replace")
    import threading
    timer = threading.Timer(timeout, p.kill)
    timer.daemon = True
    timer.start()
    try:
        for line in p.stdout:
            out("  " + line.rstrip()[:2000])
        rc = p.wait()
    finally:
        timer.cancel()
        if p.stdout:
            p.stdout.close()
    if rc != 0:
        raise Fail("Pembaruan GRUB gagal (kode %d)." % rc)


def update_tool():
    return _find_tool("grub-mkconfig", "grub2-mkconfig", "update-grub")


def run_update():
    """Regenerasi grub.cfg ke berkas sementara, terapkan urutan/sembunyi
    menu bila ada, periksa sintaks, baru pasang secara atomik. Bila gagal di
    tengah jalan, grub.cfg lama tetap utuh."""
    st = load_state()
    # Blok penyelamat di 40_custom wajib muncul di grub.cfg hasil; bila
    # tidak (mis. 40_custom tidak executable), gagal SEBELUM memasang cfg
    # baru agar grub.cfg lama yang masih memuat penyelamat tetap utuh.
    rescue_keys = _rescue_block_hotkeys_strict()
    mk = _find_tool("grub-mkconfig", "grub2-mkconfig")
    cfg = cfg_path()
    cfg_dir = os.path.dirname(os.path.realpath(cfg)) if os.path.islink(cfg) \
        else os.path.dirname(cfg)
    if not mk:
        tool = _find_tool("update-grub")
        if not tool:
            raise Fail("Perintah update-grub / grub-mkconfig tidak ditemukan.")
        if is_custom(st) or rescue_keys:
            raise Fail("Pengaturan urutan menu / entri penyelamat butuh "
                       "grub-mkconfig, tetapi perintah itu tidak ditemukan.")
        _run([tool])
        return
    if not os.path.isdir(cfg_dir):
        raise Fail("Folder GRUB %s tidak ditemukan. Apakah sistem ini "
                   "memakai GRUB?" % cfg_dir)
    fd, gen = tempfile.mkstemp(dir=cfg_dir, prefix=".gti-gen-")
    os.close(fd)
    try:
        _run([mk, "-o", gen])
        result = read_text(gen)
        if not _HDR.search(result):
            raise Fail("grub.cfg hasil tidak memuat entri menu; "
                       "grub.cfg lama tidak diubah.")
        if rescue_keys:
            _verify_rescue_in_cfg(result, rescue_keys)
        if is_custom(st):
            out("Menerapkan urutan, penyembunyian & ganti nama menu...")
            result = apply_state(result, st)
            if rescue_keys:
                _verify_rescue_in_cfg(result, rescue_keys)
        _install_cfg(result, cfg)
    finally:
        if os.path.exists(gen):
            os.remove(gen)
    if is_custom(st) or rescue_keys:
        st["cfg_sha"] = sha(result)
        try:
            save_state(st)
        except (OSError, Fail) as e:
            out("PERINGATAN: grub.cfg sudah dipasang, tetapi pengaturan "
                "menu gagal disimpan: %s" % e)


# ------------------------------------------------------- entri penyelamat
# Blok menuentry berpenanda di /etc/grub.d/40_custom dengan hotkey:
#   G = boot normal tampilan polos (gfxpayload=text)
#   T = mode teks TTY anti-blank (nomodeset + multi-user.target)
#   R = muat ulang menu GRUB (configfile dicari lewat UUID)
# Hotkey GRUB bekerja saat menu tampil dan saat hitung mundur
# GRUB_TIMEOUT_STYLE=hidden/countdown (langsung memboot entri itu).
# Di prompt grub> hotkey tidak bisa dipakai.
# Semua deteksi generik dari sistem yang berjalan (os-release, fstab,
# proc/mounts, grub.cfg, symlink kernel); tidak ada data mesin tertentu
# yang di-hardcode. Konfigurasi yang tidak bisa dipastikan aman ditolak
# tanpa mengubah apa pun, bukan ditebak.

_UUID_RE = re.compile(
    r"^(?:[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{12}|[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4})$")
_HOTKEY_RE = re.compile(r"--hotkey[= ]\s*['\"]?([A-Za-z0-9])")
_MODULE_RE = re.compile(r"^[a-z0-9_]+$")


def _read_optional(path):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except OSError:
        return None


def _custom40_snapshot():
    """Keadaan 40_custom saat ini untuk transaksi/rollback persis."""
    if not os.path.lexists(CUSTOM_40):
        return {"exists": False, "text": None, "mode": None,
                "executable": False}
    if not os.path.isfile(CUSTOM_40):
        raise Fail("%s ada tetapi bukan berkas biasa; tidak diubah."
                   % real_path(CUSTOM_40))
    text = _read_optional(CUSTOM_40)
    if text is None:
        raise Fail("%s tidak dapat dibaca; tidak diubah."
                   % real_path(CUSTOM_40))
    mode = stat.S_IMODE(os.stat(CUSTOM_40).st_mode)
    return {"exists": True, "text": text, "mode": mode,
            "executable": bool(mode & 0o111)}


def _rescue_span(lines):
    """(awal, akhir) indeks baris blok penyelamat, atau None.

    Penanda tidak berpasangan/duplikat = Fail: blok seperti itu tidak
    boleh ditebak batasnya karena entri pengguna bisa ikut terhapus."""
    begins = [i for i, l in enumerate(lines) if l.strip() == RESCUE_BEGIN]
    ends = [i for i, l in enumerate(lines) if l.strip() == RESCUE_END]
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise Fail("Penanda blok entri penyelamat di %s tidak berpasangan "
                   "atau duplikat. Periksa berkas itu manual; tidak ada "
                   "yang diubah." % real_path(CUSTOM_40))
    return begins[0], ends[0]


def _validate_custom40(text):
    """Pastikan 40_custom pola tail standar; kembalikan span blok/None.

    Berkas kosong boleh diisi header standar. Berkas berisi yang bukan
    pola `exec tail -n +3 $0` adalah skrip shell sungguhan: menolak
    menyentuhnya agar logika pengguna tidak rusak."""
    if not text.strip():
        return None
    lines = text.splitlines()
    head = [l.strip() for l in lines[:2]]
    if (len(head) < 2 or head[0] not in ("#!/bin/sh", "#!/bin/sh -e")
            or head[1] not in ("exec tail -n +3 $0",
                               'exec tail -n +3 "$0"')):
        raise Fail("%s bukan pola standar 40_custom (header "
                   "'exec tail -n +3 $0' tidak ditemukan), jadi mungkin "
                   "skrip shell buatan sendiri. Demi keamanan tidak "
                   "diubah; tambahkan entri penyelamat manual atau "
                   "kembalikan ke pola standar dulu."
                   % real_path(CUSTOM_40))
    return _rescue_span(lines)


def _strip_rescue_block(text):
    """Teks 40_custom tanpa blok penyelamat (entri pengguna dipertahankan)."""
    span = _validate_custom40(text)
    if span is None:
        return text
    lines = text.splitlines(keepends=True)
    kept = lines[:span[0]] + lines[span[1] + 1:]
    return "".join(kept)


def _custom40_base(snapshot):
    """Teks dasar 40_custom (header + entri pengguna) tanpa blok lama."""
    if not snapshot["exists"] or not snapshot["text"].strip():
        return ("#!/bin/sh\n"
                "exec tail -n +3 $0\n"
                "# Berkas ini memudahkan penambahan entri menu custom.\n"
                "# Ketik entri menu di bawah baris ini.\n")
    return _strip_rescue_block(snapshot["text"])


def _custom40_has_user_entries(base_text):
    lines = base_text.splitlines()[2:]
    return any(l.strip() and not l.strip().startswith("#") for l in lines)


def _write_custom40(text, force_exec=False, exact_mode=None):
    """Tulis 40_custom atomik (mode/pemilik lama dipertahankan)."""
    _ensure_dir(os.path.dirname(CUSTOM_40))
    _atomic_write(CUSTOM_40, text, mode=0o755, preserve=True)
    target = os.path.realpath(CUSTOM_40) if os.path.islink(CUSTOM_40) \
        else CUSTOM_40
    try:
        mode = stat.S_IMODE(os.stat(target).st_mode)
        if exact_mode is not None:
            os.chmod(target, exact_mode)
        elif force_exec and not mode & 0o111:
            os.chmod(target, mode | 0o111)
    except OSError:
        pass


def _restore_custom40_snapshot(snapshot):
    if not snapshot["exists"]:
        if os.path.lexists(CUSTOM_40):
            os.remove(CUSTOM_40)
    else:
        _write_custom40(snapshot["text"], exact_mode=snapshot["mode"])


def rescue_installed():
    text = _read_optional(CUSTOM_40)
    return bool(text and RESCUE_BEGIN in text)


def _parse_rescue_entries(text):
    """[{id, hotkey, title}] dari baris menuentry ber-id penyelamat."""
    found = []
    for line in (text or "").splitlines():
        m = re.match(r"^[ \t]*menuentry\s+(?:'([^']*)'|\"([^\"]*)\"|(\S+))",
                     line)
        if not m:
            continue
        idm = _ID.search(line)
        if not idm or idm.group(1) not in RESCUE_IDS:
            continue
        hkm = _HOTKEY_RE.search(line)
        found.append({"id": idm.group(1),
                      "hotkey": hkm.group(1).lower() if hkm else None,
                      "title": m.group(1) or m.group(2) or m.group(3) or ""})
    return found


def _rescue_block_hotkeys_strict():
    """{'g':..,'t':..,'r':..} bila blok penyelamat ada; None bila tidak.

    Blok rusak/tidak lengkap = Fail (dipakai run_update agar grub.cfg
    baru tanpa penyelamat tidak pernah dipasang). 40_custom tanpa blok
    tidak diperiksa polanya di sini, jadi skrip custom pengguna tidak
    menghalangi operasi tema biasa."""
    text = _read_optional(CUSTOM_40)
    if not text or (RESCUE_BEGIN not in text and RESCUE_END not in text):
        return None
    span = _validate_custom40(text)
    block = "\n".join(text.splitlines()[span[0]:span[1] + 1])
    entries = _parse_rescue_entries(block)
    by_id = {}
    for e in entries:
        if e["id"] in by_id:
            raise Fail("Entri penyelamat %s duplikat di %s; tidak diubah."
                       % (e["id"], real_path(CUSTOM_40)))
        by_id[e["id"]] = e["hotkey"]
    if set(by_id) != set(RESCUE_IDS) or not all(by_id.values()):
        raise Fail("Blok entri penyelamat di %s tidak lengkap (harus ada "
                   "entri G, T, dan R ber-hotkey). Pasang ulang lewat tab "
                   "Penyelamat; grub.cfg tidak diubah."
                   % real_path(CUSTOM_40))
    keys = {"g": by_id[RESCUE_IDS[0]], "t": by_id[RESCUE_IDS[1]],
            "r": by_id[RESCUE_IDS[2]]}
    _validate_hotkeys(keys["g"], keys["t"], keys["r"])
    return keys


def _validate_hotkeys(g, t, r):
    keys = {}
    for role, value in (("G", g), ("T", t), ("R", r)):
        v = str(value or "").strip().lower()
        if not re.match(r"^[a-z0-9]$", v):
            raise Fail("Hotkey %s harus tepat satu huruf/angka (a-z, 0-9), "
                       "bukan '%s'." % (role, value))
        if v in ("e", "c"):
            raise Fail("Hotkey '%s' tidak boleh dipakai: di menu GRUB, "
                       "'e' membuka editor entri dan 'c' membuka "
                       "command-line. Pilih huruf lain." % v)
        keys[role.lower()] = v
    if len(set(keys.values())) != 3:
        raise Fail("Hotkey G, T, dan R harus berbeda satu sama lain.")
    return keys


def _entry_hotkey(entry_text):
    head = entry_text.split("{", 1)[0]
    m = _HOTKEY_RE.search(head)
    return m.group(1).lower() if m else None


def _check_hotkey_conflicts(keys, custom_base_text):
    """Tolak hotkey yang sudah dipakai entri non-penyelamat."""
    chosen = set(keys.values())
    cfg_text = _read_optional(cfg_path())
    if cfg_text:
        try:
            ents = [v for k, v in parse_cfg(cfg_text) if k == "entry"]
        except Fail:
            ents = []
        for e in ents:
            if e["key"] in RESCUE_IDS:
                continue
            hk = _entry_hotkey(e["text"])
            if hk and hk in chosen:
                raise Fail("Hotkey '%s' sudah dipakai entri menu '%s'. "
                           "Pilih hotkey lain untuk entri penyelamat."
                           % (hk, e["title"][:80]))
    for line in (custom_base_text or "").splitlines():
        if re.match(r"^[ \t]*(menuentry|submenu)\b", line):
            m = _HOTKEY_RE.search(line)
            if m and m.group(1).lower() in chosen:
                raise Fail("Hotkey '%s' sudah dipakai entri custom lain "
                           "di %s. Pilih hotkey lain."
                           % (m.group(1).lower(), real_path(CUSTOM_40)))


def _verify_rescue_in_cfg(cfg_text, keys):
    """Pastikan 3 entri penyelamat tampil di grub.cfg dengan hotkey benar."""
    ents = [v for k, v in parse_cfg(cfg_text) if k == "entry"]
    for role, rid in zip("gtr", RESCUE_IDS):
        matches = [e for e in ents
                   if e["key"] == rid or e["key"].startswith(rid + "#")]
        if len(matches) != 1 or matches[0]["key"] != rid:
            raise Fail("Entri penyelamat %s tidak muncul (atau duplikat) "
                       "di grub.cfg hasil. grub.cfg lama tidak diganti; "
                       "periksa %s executable dan update-grub berjalan."
                       % (role.upper(), real_path(CUSTOM_40)))
        entry = matches[0]
        if _entry_hotkey(entry["text"]) != keys[role]:
            raise Fail("Hotkey entri penyelamat %s di grub.cfg hasil "
                       "tidak sesuai (%s). grub.cfg lama tidak diganti."
                       % (role.upper(), keys[role]))
        if "[%s]" % keys[role].upper() not in entry["title"]:
            raise Fail("Judul entri penyelamat %s di grub.cfg hasil tidak "
                       "memuat [%s]. grub.cfg lama tidak diganti."
                       % (role.upper(), keys[role].upper()))


# ------------------------------------------------- deteksi sistem generik
def _sanitize_title(s, fallback="Linux"):
    s = re.sub(r"[^A-Za-z0-9 .+_-]+", " ", str(s or ""))
    s = re.sub(r"\s+", " ", s).strip()[:40].strip()
    return s or fallback


def _parse_os_release():
    text = _read_optional(ROOT + "/etc/os-release") or \
        _read_optional(ROOT + "/usr/lib/os-release") or ""
    vals = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Z_]+)=(?:\"([^\"]*)\"|'([^']*)'|(.*))$", line)
        if m:
            vals[m.group(1)] = m.group(2) or m.group(3) or m.group(4) or ""
    name = _sanitize_title(vals.get("NAME") or vals.get("PRETTY_NAME"))
    distro_id = re.sub(r"[^a-z0-9._-]+", "-", (vals.get("ID") or "").lower())
    distro_id = distro_id.strip("-.")[:32]
    return name, distro_id


def _parse_fstab():
    """{mountpoint: (spec, fstype, options)} dari etc/fstab."""
    result = {}
    for line in (_read_optional(ROOT + "/etc/fstab") or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) >= 3:
            result[fields[1]] = (fields[0], fields[2],
                                 fields[3] if len(fields) > 3 else "")
    return result


def _parse_mounts():
    """{mountpoint: (device, fstype, options)} dari proc/mounts."""
    result = {}
    for line in (_read_optional(ROOT + "/proc/mounts") or "").splitlines():
        fields = line.split()
        if len(fields) >= 4:
            mount = fields[1].replace("\\040", " ")
            result[mount] = (fields[0], fields[2], fields[3])
    return result


def _uuid_from_spec(spec):
    if spec and spec.startswith("UUID="):
        uuid = spec[5:].strip().strip('"')
        if _UUID_RE.match(uuid):
            return uuid
    return None


def _blkid_uuid(device):
    """UUID lewat blkid; hanya di sistem sungguhan (ROOT kosong)."""
    if ROOT or not device or not device.startswith("/dev/"):
        return None
    tool = _find_tool("blkid")
    if not tool:
        return None
    try:
        r = subprocess.run([tool, "-s", "UUID", "-o", "value", device],
                           capture_output=True, text=True, errors="replace",
                           timeout=15, env=_safe_env())
    except (OSError, subprocess.SubprocessError):
        return None
    uuid = (r.stdout or "").strip()
    return uuid if r.returncode == 0 and _UUID_RE.match(uuid) else None


def _version_key(version):
    return [int(p) if p.isdigit() else p
            for p in re.split(r"(\d+)", version)]


def _kernel_pairs(boot_dir):
    """[(versi, nama_kernel, nama_initrd)] berpasangan di folder boot."""
    try:
        names = os.listdir(boot_dir)
    except OSError:
        return []
    pairs = []
    for name in names:
        if not name.startswith("vmlinuz-") or name.endswith(".old"):
            continue
        version = name[len("vmlinuz-"):]
        if not re.match(r"^[A-Za-z0-9._+-]+$", version):
            continue
        for initrd in ("initrd.img-" + version,
                       "initramfs-" + version + ".img",
                       "initrd-" + version + ".img"):
            if initrd in names and os.path.isfile(
                    os.path.join(boot_dir, name)) and os.path.isfile(
                    os.path.join(boot_dir, initrd)):
                pairs.append((version, name, initrd))
                break
    pairs.sort(key=lambda p: _version_key(p[0]))
    return pairs


def _symlink_pair(directory):
    kernel = os.path.join(directory, "vmlinuz")
    initrd = os.path.join(directory, "initrd.img")
    return (os.path.islink(kernel) and os.path.islink(initrd)
            and os.path.exists(kernel) and os.path.exists(initrd))


def _subvol_of(options):
    for opt in (options or "").split(","):
        if opt.startswith("subvol="):
            value = opt[len("subvol="):].strip()
            if value in ("", "/"):
                return None
            if not re.match(r"^/?[A-Za-z0-9_@][A-Za-z0-9_@./-]*$", value) \
                    or ".." in value.split("/"):
                raise Fail("Subvolume btrfs '%s' tidak dapat dipakai "
                           "dengan aman di entri penyelamat." % value[:60])
            return value.strip("/")
    return None


def _sanitize_cmdline(value):
    """Token cmdline yang aman ditulis ke grub.cfg, atau None bila ada
    karakter shell/kutipan yang tidak aman."""
    if value is None:
        return []
    if not re.match(r"^[A-Za-z0-9 _.,:=/+@%-]*$", value):
        return None
    tokens = []
    for tok in value.split():
        if tok.startswith("root=") or tok.startswith("initrd="):
            continue  # root= ditentukan aplikasi dari UUID terdeteksi
        tokens.append(tok)
    return tokens


def _detect_rescue():
    """Deteksi generik untuk entri penyelamat. Fail = tidak didukung
    aman; alasannya polos dan tidak ada yang diubah pemanggil."""
    warnings = []
    distro, distro_id = _parse_os_release()
    fstab = _parse_fstab()
    mounts = _parse_mounts()
    root_mount = mounts.get("/")
    boot_mount = mounts.get("/boot")
    if mounts and "/boot" in fstab and not boot_mount:
        raise Fail("Partisi /boot ada di fstab tetapi sedang tidak "
                   "terpasang (mount). Pasang dulu, lalu coba lagi; "
                   "entri penyelamat tidak dibuat agar tidak salah path.")
    boot_separate = bool(boot_mount or "/boot" in fstab)
    root_fstype = (root_mount[1] if root_mount else
                   fstab.get("/", ("", "", ""))[1])
    boot_fstype = (boot_mount[1] if boot_mount else
                   fstab.get("/boot", ("", "", ""))[1] or root_fstype)
    root_device = root_mount[0] if root_mount else fstab.get("/", ("",))[0]
    if boot_fstype == "crypto_LUKS":
        raise Fail("Partisi /boot terenkripsi (LUKS). Entri penyelamat "
                   "otomatis tidak didukung untuk konfigurasi ini.")
    if (root_fstype == "crypto_LUKS"
            or str(root_device).startswith("/dev/mapper/")) \
            and not boot_separate:
        raise Fail("Root terenkripsi (LUKS) tanpa partisi /boot terpisah "
                   "yang jelas. Entri penyelamat otomatis tidak "
                   "didukung; jangan menebak konfigurasi boot enkripsi.")
    if root_fstype in ("zfs", "overlay", "squashfs", "tmpfs", "ramfs") \
            or boot_fstype == "zfs":
        raise Fail("Filesystem %s tidak didukung entri penyelamat "
                   "otomatis." % (root_fstype or boot_fstype or "?"))

    cfg_text = _read_optional(cfg_path()) or ""
    cfg_root_uuid = None
    m = re.search(r"\broot=UUID=([0-9A-Fa-f-]+)", cfg_text)
    if m and _UUID_RE.match(m.group(1)):
        cfg_root_uuid = m.group(1)
    cfg_search_uuid = None
    m = re.search(r"search[^\n]*--fs-uuid[^\n]*?\s([0-9A-Fa-f-]{9,})\s*$",
                  cfg_text, re.M)
    if m and _UUID_RE.match(m.group(1)):
        cfg_search_uuid = m.group(1)

    root_uuid = (_uuid_from_spec(fstab.get("/", ("",))[0]) or cfg_root_uuid
                 or _blkid_uuid(root_mount[0] if root_mount else None))
    if not root_uuid:
        raise Fail("UUID filesystem root tidak ditemukan (fstab/grub.cfg/"
                   "blkid). Entri penyelamat tidak dibuat agar tidak "
                   "salah boot.")
    if boot_separate:
        boot_uuid = (_uuid_from_spec(fstab.get("/boot", ("",))[0])
                     or cfg_search_uuid
                     or _blkid_uuid(boot_mount[0] if boot_mount else None))
        if not boot_uuid:
            raise Fail("UUID filesystem /boot terpisah tidak ditemukan. "
                       "Entri penyelamat tidak dibuat agar tidak salah "
                       "boot.")
    else:
        boot_uuid = root_uuid

    boot_dir = ROOT + "/boot"
    pairs = _kernel_pairs(boot_dir)
    kernel_explicit = False
    kernel_version = None
    if boot_separate:
        if _symlink_pair(boot_dir):
            kernel_path, initrd_path = "/vmlinuz", "/initrd.img"
        elif pairs:
            kernel_version, kname, iname = pairs[-1]
            kernel_path, initrd_path = "/" + kname, "/" + iname
            kernel_explicit = True
        else:
            raise Fail("Kernel/initrd berpasangan tidak ditemukan di "
                       "/boot terpisah. Entri penyelamat tidak dibuat.")
    else:
        if _symlink_pair(ROOT or "/"):
            kernel_path, initrd_path = "/vmlinuz", "/initrd.img"
        elif pairs:
            kernel_version, kname, iname = pairs[-1]
            kernel_path = "/boot/" + kname
            initrd_path = "/boot/" + iname
            kernel_explicit = True
        else:
            raise Fail("Symlink /vmlinuz + /initrd.img tidak ada dan "
                       "kernel/initrd berpasangan tidak ditemukan di "
                       "/boot. Entri penyelamat tidak dibuat.")
    if kernel_explicit:
        warnings.append(
            "Symlink kernel terbaru tidak ada, jadi entri penyelamat "
            "memakai kernel eksplisit %s. Entri bisa basi setelah update "
            "kernel; hook apt aplikasi akan memperbaruinya, atau pasang "
            "ulang dari tab Penyelamat." % kernel_version)

    # Prefix path GRUB untuk btrfs subvolume pada filesystem boot.
    boot_options = (boot_mount[2] if boot_mount else
                    root_mount[2] if root_mount and not boot_separate else
                    fstab.get("/boot" if boot_separate else "/",
                              ("", "", ""))[2])
    prefix = ""
    if boot_fstype == "btrfs":
        subvol = _subvol_of(boot_options)
        if subvol:
            prefix = "/" + subvol
    rootflags = ""
    if root_fstype == "btrfs":
        root_subvol = _subvol_of(root_mount[2] if root_mount else
                                 fstab.get("/", ("", "", ""))[2])
        if root_subvol:
            rootflags = " rootflags=subvol=" + root_subvol

    grub_dir = "grub2" if (os.path.isdir(ROOT + "/boot/grub2")
                           and not os.path.isdir(ROOT + "/boot/grub")) \
        else "grub"
    configfile_path = prefix + (("/%s/grub.cfg" % grub_dir) if boot_separate
                                else ("/boot/%s/grub.cfg" % grub_dir))

    # insmod: salin dari entri linux pertama grub.cfg yang ada (sudah
    # terbukti cocok dengan mesin ini), atau fallback dari fstype.
    insmods = []
    try:
        ents = [v for k, v in parse_cfg(cfg_text) if k == "entry"] \
            if cfg_text else []
    except Fail:
        ents = []
    for entry in ents:
        linux_at = re.search(r"^[ \t]*linux(?:efi)?[ \t]", entry["text"],
                             re.M)
        if not linux_at:
            continue
        for mod in re.findall(r"^[ \t]*insmod[ \t]+(\S+)[ \t]*$",
                              entry["text"][:linux_at.start()], re.M):
            if _MODULE_RE.match(mod) and mod not in insmods:
                insmods.append(mod)
        break
    if not insmods:
        fsmod = {"ext2": "ext2", "ext3": "ext2", "ext4": "ext2",
                 "btrfs": "btrfs", "xfs": "xfs", "vfat": "fat",
                 "fat": "fat", "f2fs": "f2fs"}.get(boot_fstype)
        if not fsmod:
            raise Fail("Filesystem boot '%s' tidak dikenal dan grub.cfg "
                       "tidak memberi contoh insmod. Entri penyelamat "
                       "tidak dibuat." % (boot_fstype or "?"))
        insmods = ["part_gpt", "part_msdos", fsmod]

    # Cmdline G dari /etc/default/grub, disanitasi ketat.
    cmdline_tokens = []
    try:
        lines = read_default()
    except (Fail, OSError):
        lines = []
    unsafe = False
    for key in ("GRUB_CMDLINE_LINUX", "GRUB_CMDLINE_LINUX_DEFAULT"):
        tokens = _sanitize_cmdline(_var_value(lines, key))
        if tokens is None:
            unsafe = True
            break
        cmdline_tokens += tokens
    if unsafe:
        cmdline_tokens = ["quiet", "splash"]
        warnings.append(
            "Parameter boot di /etc/default/grub mengandung karakter "
            "yang tidak aman disalin otomatis, jadi entri G memakai "
            "'quiet splash' saja.")
    text_tokens = [t for t in cmdline_tokens
                   if t != "quiet" and not t.startswith("splash")
                   and not t.startswith("systemd.unit=")]
    if "nomodeset" not in text_tokens:
        text_tokens.append("nomodeset")
    text_tokens.append("systemd.unit=multi-user.target")

    classes = []
    for cls in (distro_id, "gnu-linux", "gnu", "os"):
        if cls and cls not in classes:
            classes.append(cls)
    return {
        "distro": distro, "distro_id": distro_id, "classes": classes,
        "root_uuid": root_uuid, "boot_uuid": boot_uuid,
        "root_fstype": root_fstype, "boot_fstype": boot_fstype,
        "boot_separate": boot_separate,
        "kernel_path": prefix + kernel_path,
        "initrd_path": prefix + initrd_path,
        "kernel_explicit": kernel_explicit,
        "kernel_version": kernel_version,
        "configfile_path": configfile_path,
        "insmods": insmods, "rootflags": rootflags,
        "cmdline_g": cmdline_tokens, "cmdline_t": text_tokens,
        "warnings": warnings,
    }


def _rescue_block(det, keys):
    class_opts = "".join(" --class %s" % c for c in det["classes"])
    insmod_lines = "".join("    insmod %s\n" % m for m in det["insmods"])
    search = ("    search --no-floppy --fs-uuid --set=root %s\n"
              % det["boot_uuid"])
    g_args = " ".join(det["cmdline_g"])
    t_args = " ".join(det["cmdline_t"])
    root_arg = "root=UUID=%s ro%s" % (det["root_uuid"], det["rootflags"])
    return (
        "%s\n"
        "menuentry \"Penyelamat: %s boot normal tampilan polos [%s]\" "
        "--hotkey=%s%s --id %s {\n"
        "%s%s"
        "    set gfxpayload=text\n"
        "    linux %s %s%s\n"
        "    initrd %s\n"
        "}\n"
        "menuentry \"Penyelamat: %s mode teks anti-blank [%s]\" "
        "--hotkey=%s%s --id %s {\n"
        "%s%s"
        "    linux %s %s %s\n"
        "    initrd %s\n"
        "}\n"
        "menuentry \"Penyelamat: muat ulang menu GRUB [%s]\" "
        "--hotkey=%s%s --id %s {\n"
        "%s%s"
        "    configfile %s\n"
        "}\n"
        "%s\n"
    ) % (
        RESCUE_BEGIN,
        det["distro"], keys["g"].upper(), keys["g"], class_opts,
        RESCUE_IDS[0], insmod_lines, search, det["kernel_path"], root_arg,
        (" " + g_args) if g_args else "", det["initrd_path"],
        det["distro"], keys["t"].upper(), keys["t"], class_opts,
        RESCUE_IDS[1], insmod_lines, search, det["kernel_path"], root_arg,
        t_args, det["initrd_path"],
        keys["r"].upper(), keys["r"], class_opts, RESCUE_IDS[2],
        insmod_lines, search, det["configfile_path"],
        RESCUE_END)


def _usb_driver_storage_devices():
    """Perangkat USB mode storage/CD driver (mis. adapter WiFi yang
    muncul sebagai CD driver) yang bisa menahan boot."""
    base = ROOT + "/sys/bus/usb/devices"
    devices = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return devices
    for name in names:
        product = _read_optional(os.path.join(base, name, "product"))
        if not product:
            continue
        clean = re.sub(r"[^A-Za-z0-9 .+_/-]+", " ", product)
        clean = re.sub(r"\s+", " ", clean).strip()[:80]
        if not clean:
            continue
        low = clean.lower()
        flagged = ("driver storage" in low
                   or ("storage" in low and "driver" in low)
                   or "cd-rom" in low or "cdrom" in low)
        devices.append({"name": clean, "driver_storage": bool(flagged)})
    return devices


# -------------------------------------- abaikan mode CD driver WiFi USB
def _cmdline_raw_values(lines):
    """Nilai mentah kedua variabel cmdline, divalidasi aman ditulis ulang.

    Nilai di luar regex aman _sanitize_cmdline (mis. $, backtick, kutip
    di dalam nilai) ditolak: menulis ulang nilai seperti itu bisa
    mengubah semantik parameter boot pengguna."""
    values = {}
    for key in ("GRUB_CMDLINE_LINUX", "GRUB_CMDLINE_LINUX_DEFAULT"):
        # Baris penugasannya sendiri harus bersih: satu nilai berkutip
        # utuh atau satu token polos. Bentuk lain (kutip di tengah
        # nilai, gabungan string shell, perintah tambahan) ditolak
        # karena nilai hasil parse tidak mencerminkan semantik shell.
        clean = re.compile(
            r"^[ \t]*(?:export[ \t]+)?%s="
            r"(?:\"[^\"]*\"|'[^']*'|[^\s\"'`$;]*)"
            r"[ \t]*(?:#.*)?$" % re.escape(key))
        assign = _var_pat(key)
        for line in lines:
            if assign.match(line) and not clean.match(line.rstrip("\n")):
                raise Fail("Baris %s di /etc/default/grub bentuknya "
                           "tidak sederhana (mis. tanda kutip di dalam "
                           "nilai), jadi tidak aman ditulis ulang "
                           "otomatis. Tidak ada yang diubah; periksa "
                           "baris itu manual." % key)
        value = _var_value(lines, key)
        if value is not None and _sanitize_cmdline(value) is None:
            raise Fail("Nilai %s di /etc/default/grub mengandung "
                       "karakter yang tidak aman ditulis ulang otomatis "
                       "(mis. $ atau tanda kutip). Tidak ada yang diubah; "
                       "periksa baris itu manual." % key)
        values[key] = value
    return values


def _quirk_entries(value):
    """Entri usb-storage.quirks dari satu nilai cmdline."""
    entries = []
    for tok in (value or "").split():
        if tok.startswith("usb-storage.quirks="):
            entries += [e for e in tok.split("=", 1)[1].split(",") if e]
    return entries


def _usb_cd_enabled_in(value):
    entries = {e.lower() for e in _quirk_entries(value)}
    return all(q in entries for q in USB_CD_QUIRKS)


def usb_cd_ignore_enabled(lines=None):
    """True bila kedua entri quirk ada di salah satu variabel cmdline."""
    try:
        if lines is None:
            lines = read_default()
    except (Fail, OSError):
        return False
    return any(_usb_cd_enabled_in(_var_value(lines, key))
               for key in ("GRUB_CMDLINE_LINUX",
                           "GRUB_CMDLINE_LINUX_DEFAULT"))


def _merge_quirk_token(tokens, entries):
    """Token cmdline tanpa token quirks lama + satu token quirks gabungan
    di akhir (bila entries tidak kosong)."""
    kept = [t for t in tokens
            if not t.startswith("usb-storage.quirks=")]
    if entries:
        kept.append("usb-storage.quirks=" + ",".join(entries))
    return kept


def _usb_cd_transform(lines, enable):
    """(lines_baru, berubah) untuk mengaktifkan/mematikan quirk.

    Aktif: token ditulis ke GRUB_CMDLINE_LINUX_DEFAULT, digabung dengan
    entri quirk pengguna yang sudah ada di sana (satu token, tanpa
    duplikat); bila sudah aktif di GRUB_CMDLINE_LINUX tidak diduplikat.
    Mati: hanya dua entri kita yang dihapus dari kedua variabel, entri
    quirk lain dipertahankan."""
    values = _cmdline_raw_values(lines)  # menolak cmdline tidak aman
    if enable:
        if any(_usb_cd_enabled_in(values[key]) for key in values):
            return lines, False
        tokens = (values["GRUB_CMDLINE_LINUX_DEFAULT"] or "").split()
        entries = _quirk_entries(values["GRUB_CMDLINE_LINUX_DEFAULT"])
        seen = {e.lower() for e in entries}
        for quirk in USB_CD_QUIRKS:
            if quirk not in seen:
                entries.append(quirk)
                seen.add(quirk)
        new_value = " ".join(_merge_quirk_token(tokens, entries))
        return set_var(lines, "GRUB_CMDLINE_LINUX_DEFAULT", new_value), True
    new_lines, changed = lines, False
    for key in ("GRUB_CMDLINE_LINUX", "GRUB_CMDLINE_LINUX_DEFAULT"):
        if values[key] is None:
            continue
        entries = _quirk_entries(values[key])
        kept = [e for e in entries if e.lower() not in USB_CD_QUIRKS]
        if len(kept) == len(entries):
            continue
        tokens = values[key].split()
        new_value = " ".join(_merge_quirk_token(tokens, kept))
        new_lines = set_var(new_lines, key, new_value)
        changed = True
    return new_lines, changed


def _cfg_quirk_entries(cfg_text):
    entries = set()
    for tok in re.findall(r"usb-storage\.quirks=([A-Za-z0-9:,._+-]+)",
                          cfg_text or ""):
        entries.update(e.lower() for e in tok.split(",") if e)
    return entries


def _verify_usb_cd_in_cfg(cfg_text, enable, rescue_keys=None):
    """Verifikasi token quirk di grub.cfg hasil (dan entri G/T bila ada)."""
    entries = _cfg_quirk_entries(cfg_text)
    if enable:
        missing = [q for q in USB_CD_QUIRKS if q not in entries]
        if missing:
            raise Fail("grub.cfg hasil tidak memuat parameter %s; "
                       "keadaan sebelumnya dikembalikan." % USB_CD_PARAM)
    else:
        present = [q for q in USB_CD_QUIRKS if q in entries]
        if present:
            raise Fail("grub.cfg hasil masih memuat entri quirk %s; "
                       "keadaan sebelumnya dikembalikan."
                       % ", ".join(present))
    if rescue_keys:
        ents = {e["key"]: e for e in
                (v for k, v in parse_cfg(cfg_text) if k == "entry")}
        for rid in RESCUE_IDS[:2]:  # G dan T membawa cmdline
            entry = ents.get(rid)
            if entry is None:
                raise Fail("Entri penyelamat %s hilang di grub.cfg "
                           "hasil; keadaan sebelumnya dikembalikan." % rid)
            found = _cfg_quirk_entries(entry["text"])
            if enable and not all(q in found for q in USB_CD_QUIRKS):
                raise Fail("Entri penyelamat %s di grub.cfg hasil tidak "
                           "memuat parameter abaikan mode CD; keadaan "
                           "sebelumnya dikembalikan." % rid)
            if not enable and any(q in found for q in USB_CD_QUIRKS):
                raise Fail("Entri penyelamat %s di grub.cfg hasil masih "
                           "memuat parameter abaikan mode CD; keadaan "
                           "sebelumnya dikembalikan." % rid)


def rescue_status_data():
    data = {"installed": False, "hotkeys": None, "entries_in_cfg": [],
            "usb_cd_ignore": {"enabled": usb_cd_ignore_enabled(),
                              "parameter": USB_CD_PARAM},
            "custom40": {"exists": os.path.isfile(CUSTOM_40),
                         "executable": bool(
                             os.path.isfile(CUSTOM_40)
                             and os.stat(CUSTOM_40).st_mode & 0o111)},
            "detection": {"supported": False, "error": None,
                          "warnings": []},
            "usb_devices": _usb_driver_storage_devices(),
            "warnings": []}
    try:
        keys = _rescue_block_hotkeys_strict()
        if keys:
            data["installed"] = True
            data["hotkeys"] = keys
    except Fail as e:
        data["warnings"].append(str(e))
        data["installed"] = rescue_installed()
    cfg_text = _read_optional(cfg_path())
    if cfg_text:
        present = {e["id"] for e in _parse_rescue_entries(cfg_text)}
        data["entries_in_cfg"] = [i for i in RESCUE_IDS if i in present]
    try:
        det = _detect_rescue()
        data["detection"] = {
            "supported": True, "error": None,
            "distro": det["distro"], "distro_id": det["distro_id"],
            "boot_separate": det["boot_separate"],
            "root_fstype": det["root_fstype"],
            "boot_fstype": det["boot_fstype"],
            "kernel": det["kernel_path"], "initrd": det["initrd_path"],
            "kernel_explicit": det["kernel_explicit"],
            "stale_risk": det["kernel_explicit"],
            "configfile": det["configfile_path"],
            "warnings": det["warnings"],
        }
        data["warnings"] += det["warnings"]
    except Fail as e:
        data["detection"] = {"supported": False, "error": str(e),
                             "warnings": []}
    for dev in data["usb_devices"]:
        if dev["driver_storage"]:
            data["warnings"].append(
                "Perangkat USB '%s' terdeteksi mode CD/driver storage. "
                "Perangkat seperti ini bisa membuat boot tertahan lama "
                "atau blank; cabut sebelum boot dan colok lagi setelah "
                "masuk desktop." % dev["name"])
    return data


def cmd_rescue_status(a):
    print(json.dumps(rescue_status_data()))


def _cfg_snapshot():
    text = _read_optional(cfg_path())
    return text


def _rollback_rescue(snapshot, cfg_text_before):
    """Kembalikan 40_custom persis semula dan grub.cfg lama bila berubah."""
    try:
        _restore_custom40_snapshot(snapshot)
    except (OSError, Fail) as e:
        out("PERINGATAN: rollback %s gagal: %s"
            % (real_path(CUSTOM_40), e))
    try:
        current = _read_optional(cfg_path())
        if cfg_text_before is not None and current != cfg_text_before:
            _install_cfg(cfg_text_before, cfg_path())
    except (OSError, Fail) as e:
        out("PERINGATAN: rollback grub.cfg gagal: %s. Cadangan tersedia "
            "di tab Cadangan." % e)


def _sync_hook_warn(context):
    try:
        sync_hook()
    except (OSError, Fail) as e:
        out("PERINGATAN: %s selesai, tetapi hook apt gagal diatur (%s). "
            "Setelah update kernel, jalankan reapply manual."
            % (context, e))


def cmd_rescue_install(a):
    need_root()
    keys = _validate_hotkeys(a.hotkey_g, a.hotkey_t, a.hotkey_r)
    snapshot = _custom40_snapshot()
    base = _custom40_base(snapshot)  # menolak skrip non-tail / blok rusak
    det = _detect_rescue()
    _check_hotkey_conflicts(keys, base)
    if not _find_tool("grub-mkconfig", "grub2-mkconfig"):
        raise Fail("Perintah grub-mkconfig tidak ditemukan; entri "
                   "penyelamat tidak dipasang karena hasilnya tidak "
                   "bisa diverifikasi.")
    block = _rescue_block(det, keys)
    new_text = base if base.endswith("\n\n") else base.rstrip("\n") + "\n\n"
    new_text += block
    cfg_before = _cfg_snapshot()
    if snapshot["exists"] and snapshot["text"] == new_text \
            and snapshot["executable"] and cfg_before:
        try:
            _verify_rescue_in_cfg(cfg_before, keys)
            out("Entri penyelamat sudah terpasang dan tidak berubah "
                "(G=%s, T=%s, R=%s)."
                % (keys["g"], keys["t"], keys["r"]))
            _sync_hook_warn("Pemeriksaan entri penyelamat")
            out("SELESAI.")
            return
        except Fail:
            pass  # grub.cfg belum memuatnya; regenerasi di bawah
    for warning in det["warnings"]:
        out("PERINGATAN: %s" % warning)
    for dev in _usb_driver_storage_devices():
        if dev["driver_storage"]:
            out("PERINGATAN: perangkat USB '%s' mode CD/driver storage "
                "terdeteksi. Bila boot tertahan/blank, cabut sebelum "
                "boot dan colok setelah masuk desktop." % dev["name"])
    was_inactive_user = (snapshot["exists"] and not snapshot["executable"]
                         and _custom40_has_user_entries(base))
    make_backup("pasang entri penyelamat hotkey")
    wrote = False
    try:
        _write_custom40(new_text, force_exec=True)
        wrote = True
        if was_inactive_user:
            out("Catatan: %s sebelumnya tidak executable, jadi entri "
                "custom lama di dalamnya ikut aktif sekarang."
                % real_path(CUSTOM_40))
        run_update()
        cfg_after = _read_optional(cfg_path()) or ""
        _verify_rescue_in_cfg(cfg_after, keys)
    except BaseException:
        if wrote:
            _rollback_rescue(snapshot, cfg_before)
            out("Pemasangan entri penyelamat gagal; keadaan sebelumnya "
                "dikembalikan.")
        raise
    _sync_hook_warn("Pemasangan entri penyelamat")
    out("")
    out("SELESAI. Entri penyelamat terpasang di menu GRUB:")
    out("  [%s] boot normal tampilan polos (gfxpayload=text)"
        % keys["g"].upper())
    out("  [%s] mode teks TTY anti-blank (nomodeset + multi-user)"
        % keys["t"].upper())
    out("  [%s] muat ulang menu GRUB" % keys["r"].upper())
    out("Tekan tombol itu saat menu/hitung mundur GRUB tampil. Bila "
        "sudah jatuh ke prompt grub>, hotkey tidak bekerja: cabut USB "
        "yang mengganggu atau ketik perintah configfile manual.")
    out("Restart untuk mengujinya satu per satu.")


def cmd_rescue_remove(a):
    need_root()
    snapshot = _custom40_snapshot()
    if not snapshot["exists"] or _validate_custom40(snapshot["text"]) is None:
        out("Entri penyelamat tidak terpasang; tidak ada yang dihapus.")
        _sync_hook_warn("Pemeriksaan entri penyelamat")
        out("SELESAI.")
        return
    if not _find_tool("grub-mkconfig", "grub2-mkconfig"):
        raise Fail("Perintah grub-mkconfig tidak ditemukan; entri "
                   "penyelamat tidak dihapus karena hasilnya tidak bisa "
                   "diverifikasi.")
    base = _strip_rescue_block(snapshot["text"])
    cfg_before = _cfg_snapshot()
    make_backup("hapus entri penyelamat hotkey")
    wrote = False
    try:
        _write_custom40(base)  # mode lama dipertahankan
        wrote = True
        run_update()
        cfg_after = _read_optional(cfg_path()) or ""
        remaining = [e for e in _parse_rescue_entries(cfg_after)]
        if remaining:
            raise Fail("Entri penyelamat masih muncul di grub.cfg hasil; "
                       "keadaan sebelumnya dikembalikan.")
    except BaseException:
        if wrote:
            _rollback_rescue(snapshot, cfg_before)
            out("Penghapusan entri penyelamat gagal; keadaan sebelumnya "
                "dikembalikan.")
        raise
    _sync_hook_warn("Penghapusan entri penyelamat")
    out("Entri penyelamat dihapus. Entri custom pengguna lain di %s "
        "tetap dipertahankan." % real_path(CUSTOM_40))
    out("SELESAI.")


def cmd_usb_cd_ignore(a):
    """Aktifkan/matikan abaikan mode CD driver WiFi USB Realtek.

    Menulis/menghapus token usb-storage.quirks=0bda:1a2b:i,0bda:a192:i
    di /etc/default/grub. Bila entri penyelamat terpasang, bloknya
    diregenerasi dalam transaksi yang sama (hotkey lama dipertahankan)
    agar entri G/T ikut membawa/menghilangkan parameter itu."""
    need_root()
    enable = not getattr(a, "off", False)
    original_lines = read_default()
    # Validasi + transformasi dulu: cmdline tidak aman ditolak di sini,
    # sebelum cadangan/perubahan apa pun.
    new_lines, changed = _usb_cd_transform(original_lines, enable)
    snapshot = _custom40_snapshot()
    rescue_keys = _rescue_block_hotkeys_strict()
    cfg_before = _cfg_snapshot()
    if not changed:
        try:
            _verify_usb_cd_in_cfg(cfg_before or "", enable, rescue_keys)
            out("Abaikan mode CD driver WiFi USB sudah %s; tidak ada "
                "yang diubah." % ("aktif" if enable else "mati"))
            out("SELESAI.")
            return
        except Fail:
            pass  # /etc/default/grub sudah sesuai, grub.cfg belum; sinkronkan
    if not _find_tool("grub-mkconfig", "grub2-mkconfig"):
        raise Fail("Perintah grub-mkconfig tidak ditemukan; pengaturan "
                   "abaikan mode CD tidak diubah karena hasilnya tidak "
                   "bisa diverifikasi.")
    make_backup("aktifkan abaikan mode CD driver WiFi USB" if enable
                else "matikan abaikan mode CD driver WiFi USB")
    wrote = False
    try:
        write_default(new_lines)
        wrote = True
        if rescue_keys:
            # Deteksi membaca /etc/default/grub yang baru, jadi blok
            # hasil membawa/menghilangkan parameter sesuai keadaan baru.
            det = _detect_rescue()
            base = _custom40_base(snapshot)
            block = _rescue_block(det, rescue_keys)
            new_text = base if base.endswith("\n\n") \
                else base.rstrip("\n") + "\n\n"
            new_text += block
            _write_custom40(new_text, force_exec=True)
        run_update()
        cfg_after = _read_optional(cfg_path()) or ""
        _verify_usb_cd_in_cfg(cfg_after, enable, rescue_keys)
        if rescue_keys:
            _verify_rescue_in_cfg(cfg_after, rescue_keys)
    except BaseException:
        if wrote:
            try:
                write_default(original_lines)
            except OSError:
                pass
            _rollback_rescue(snapshot, cfg_before)
            out("Pengaturan abaikan mode CD driver gagal; keadaan "
                "sebelumnya dikembalikan.")
        raise
    _sync_hook_warn("Pengaturan abaikan mode CD driver")
    if enable:
        out("SELESAI. Mode CD driver WiFi USB Realtek sekarang diabaikan "
            "saat boot (%s)." % USB_CD_PARAM)
        out("Yang diabaikan hanya mode CD/storage-nya; adapter tetap "
            "beralih ke mode WiFi dan flashdisk lain tidak terpengaruh.")
        out("Restart untuk mengujinya dengan adapter tercolok: login "
            "seharusnya tidak tertahan/blank, dan WiFi muncul setelah "
            "beralih mode. Bila WiFi tidak muncul, matikan lagi dari "
            "tombol yang sama di tab Penyelamat.")
    else:
        out("SELESAI. Abaikan mode CD driver WiFi USB dimatikan; "
            "parameter %s dihapus dari konfigurasi boot." % USB_CD_PARAM)
        out("Restart agar perubahan terasa. Bila boot kembali tertahan "
            "karena adapter WiFi USB, aktifkan lagi dari tab Penyelamat.")


def _rescue_kernel_stale(block_text):
    """True bila blok memakai kernel eksplisit dan ada pasangan kernel
    yang lebih baru di /boot."""
    m = re.search(r"^[ \t]*linux[ \t]+\S*/vmlinuz-([A-Za-z0-9._+-]+)",
                  block_text or "", re.M)
    if not m:
        return False
    pairs = _kernel_pairs(ROOT + "/boot")
    return bool(pairs
                and _version_key(pairs[-1][0]) > _version_key(m.group(1)))



# ------------------------------------------------------------ pembaruan
# Pembaruan aplikasi dari GitHub Releases repo publik aplikasi ini.
# TIDAK ada cek otomatis saat aplikasi dibuka (hemat data, tanpa
# kejutan): hanya saat pengguna menekan tombol / menjalankan perintah.
# Unduhan adalah AppImage utuh (bukan delta). Integritas wajib:
# SHA-256 dari field digest aset API GitHub dan/atau aset .sha256 di
# rilis yang sama; tanpa keduanya pembaruan TIDAK dipasang. Perintah
# update berjalan sebagai pengguna biasa (menolak root, tidak pernah
# lewat pkexec/helper): yang diganti hanya berkas AppImage milik
# pengguna; helper admin root diperbarui pada aksi admin berikutnya
# dengan autentikasi seperti biasa.
# Daftar rilis, bukan /releases/latest: repo juga bisa memuat rilis
# non-versi (mis. paket aplikasi+tema) yang tidak boleh menghalangi
# pembaruan. Aplikasi memilih tag versi X.Y.Z tertinggi yang bukan
# draft/prerelease.
# Dua jalur cek: API GitHub dulu (memberi digest + ukuran pasti),
# lalu feed Atom publik rilis sebagai cadangan. API tanpa login
# dibatasi 60 permintaan/jam per IP; IP bersama/NAT (mis. voucher)
# mudah habis dan menjawab HTTP 403/429 padahal internet sehat --
# itu yang membuat tab Pembaruan gagal di 1.1.1/1.2.0. Feed Atom
# tidak kena batas itu; asetnya dibangun deterministik dari tag dan
# SHA-256 wajib dari berkas .sha256 pendamping, jadi validasi
# integritas tidak dilonggarkan. Field 'source' di JSON menunjukkan
# jalur yang menjawab ("api"/"atom").
UPDATE_API_URL = ("https://api.github.com/repos/dumyryzen203/"
                  "Pemasang-Tema-GRUB/releases?per_page=20")
UPDATE_RELEASES_URL = ("https://github.com/dumyryzen203/"
                       "Pemasang-Tema-GRUB/releases")
UPDATE_ATOM_URL = UPDATE_RELEASES_URL + ".atom"
_UPDATE_REPO_PATH = "/dumyryzen203/Pemasang-Tema-GRUB/"
_UPDATE_HOSTS = {"api.github.com", "github.com",
                 "objects.githubusercontent.com",
                 "release-assets.githubusercontent.com"}
MAX_UPDATE_BYTES = 50 * 1024 * 1024


def _euid():
    return os.geteuid()


def _parse_version(text):
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", str(text or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect hanya https ke host GitHub yang wajar untuk rilis."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname not in _UPDATE_HOSTS:
            raise urllib.error.URLError(
                "Redirect pembaruan ke host tidak dikenal ditolak: %s"
                % (parsed.hostname or "?"))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_update_url(url, opener=None, timeout=30, accept=None,
                     method=None):
    """Buka URL pembaruan; opener dapat diinject untuk tes (callable
    (url, timeout) -> response). URL akhir selalu divalidasi."""
    headers = {"User-Agent": "%s/%s" % (APP.replace(" ", "-"), VERSION)}
    if accept:
        headers["Accept"] = accept
    if opener is not None:
        resp = opener(url, timeout, method) if method else opener(url, timeout)
    else:
        req = urllib.request.Request(url, headers=headers, method=method)
        opener_obj = urllib.request.build_opener(_SafeRedirectHandler())
        resp = opener_obj.open(req, timeout=timeout)
    final = resp.geturl() if hasattr(resp, "geturl") else url
    parsed = urllib.parse.urlparse(final or "")
    if parsed.scheme != "https" or parsed.hostname not in _UPDATE_HOSTS:
        try:
            resp.close()
        except Exception:
            pass
        raise Fail("URL pembaruan berakhir di host tidak dikenal (%s); "
                   "ditolak." % (parsed.hostname or "?"))
    status = getattr(resp, "status", None)
    if status is None and hasattr(resp, "getcode"):
        status = resp.getcode()
    if status and status >= 400:
        try:
            resp.close()
        except Exception:
            pass
        raise Fail("Server pembaruan menjawab HTTP %s." % status)
    return resp


def _read_limited(resp, limit):
    data = resp.read(limit + 1)
    if len(data) > limit:
        raise Fail("Data pembaruan terlalu besar; ditolak.")
    return data


def _valid_release_asset_url(url, asset_name):
    parsed = urllib.parse.urlparse(str(url or ""))
    return (parsed.scheme == "https" and parsed.hostname == "github.com"
            and parsed.path.startswith(_UPDATE_REPO_PATH
                                       + "releases/download/")
            and parsed.path.endswith("/" + asset_name))


def _sanitize_notes(body):
    text = str(body or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f<>]", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:600].strip()


def _size_text(size):
    if isinstance(size, int) and size > 0:
        return "%.1f MB" % (size / (1024 * 1024))
    return "sekitar 1 MB"


def _fetch_sha256_asset(sha_url, asset_name, opener=None):
    """Ambil SHA-256 dari berkas .sha256 pendamping. Mengembalikan
    (hash, None) atau (None, pesan_error). Nama berkas di dalam
    .sha256, bila ada, harus cocok dengan aset yang akan diunduh."""
    try:
        resp = _open_update_url(sha_url, opener=opener, timeout=20)
        try:
            text = _read_limited(resp, 64 * 1024).decode(
                "utf-8", "replace")
        finally:
            resp.close()
    except (OSError, Fail) as e:
        return None, ("berkas .sha256 tidak dapat diambil (%s)"
                      % _sanitize_notes(str(e))[:160])
    for line in text.splitlines():
        m = re.match(r"^\s*([0-9A-Fa-f]{64})(?:\s+\*?(\S+))?\s*$", line)
        if not m:
            continue
        name = m.group(2)
        if name and os.path.basename(name) != asset_name:
            return None, ("berkas .sha256 menyebut nama berkas lain "
                          "(%s), bukan %s"
                          % (os.path.basename(name)[:80], asset_name))
        return m.group(1).lower(), None
    return None, "berkas .sha256 tidak memuat hash SHA-256 yang valid"


def _head_update_size(url, opener=None):
    """Ukuran aset lewat HEAD (redirect hanya ke host GitHub wajar,
    divalidasi _open_update_url). Gagal/tidak wajar -> None; ukuran
    hanya untuk ditampilkan, integritas dijaga SHA-256."""
    try:
        resp = _open_update_url(url, opener=opener, timeout=20,
                                method="HEAD")
        try:
            headers = getattr(resp, "headers", None) or {}
            raw = None
            if hasattr(headers, "get"):
                raw = headers.get("Content-Length") or \
                    headers.get("content-length")
            size = int(raw) if raw is not None else None
        finally:
            resp.close()
    except Exception:
        return None
    if size is None or size <= 0 or size > MAX_UPDATE_BYTES:
        return None
    return size


def _atom_release_candidates(raw):
    """[(versi_tuple, versi_str, catatan, release_url)] dari feed
    Atom rilis; tag non-versi dilewati. Raise ValueError bila feed
    tidak dapat diurai."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ValueError("feed rilis tidak dapat diurai (%s)" % e)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for entry in root.findall("a:entry", ns):
        link = ""
        for el in entry.findall("a:link", ns):
            href = el.get("href") or ""
            if "/releases/tag/" in href:
                link = href
                break
        ident = entry.findtext("a:id", default="", namespaces=ns)
        tag = None
        for text in (link, ident):
            m = re.search(r"/releases/tag/(v?\d+\.\d+\.\d+)$",
                          str(text or "").strip())
            if m:
                tag = m.group(1)
                break
            m = re.search(r"[:/](v\d+\.\d+\.\d+)$",
                          str(text or "").strip())
            if m:
                tag = m.group(1)
                break
        parsed = _parse_version(tag or "")
        if parsed is None:
            continue
        if link:
            u = urllib.parse.urlparse(link)
            if u.scheme != "https" or u.hostname != "github.com" \
                    or not u.path.startswith(_UPDATE_REPO_PATH
                                             + "releases/tag/"):
                continue
        content = entry.findtext("a:content", default="",
                                 namespaces=ns)
        notes = html.unescape(re.sub(r"<[^>]+>", " ", content or ""))
        version_str = "%d.%d.%d" % parsed
        out.append((parsed, version_str, _sanitize_notes(notes),
                    link or (UPDATE_RELEASES_URL + "/tag/v"
                             + version_str)))
    return out


def _update_check_atom(data, current, opener, api_error):
    """Jalur cadangan feed Atom. Mengisi data; error akhir menyebut
    penyebab API dan kegagalan cadangan apa adanya."""
    try:
        resp = _open_update_url(UPDATE_ATOM_URL, opener=opener,
                                timeout=20,
                                accept="application/atom+xml")
        try:
            raw = _read_limited(resp, 4 * 1024 * 1024)
        finally:
            resp.close()
        candidates = _atom_release_candidates(raw)
    except urllib.error.HTTPError as e:
        detail = "feed rilis menjawab HTTP %s" % e.code
        data["error"] = ("%s dan jalur cadangan juga gagal: %s. "
                         "Coba lagi nanti." % (api_error, detail))
        return data
    except (OSError, ValueError, Fail) as e:
        detail = _sanitize_notes(str(e))[:200] or type(e).__name__
        data["error"] = ("%s dan jalur cadangan juga gagal: %s. "
                         "Coba lagi nanti." % (api_error, detail))
        return data
    data["source"] = "atom"
    if not candidates:
        data["error"] = ("Belum ada rilis versi aplikasi (tag vX.Y.Z) "
                         "di GitHub Releases.")
        return data
    latest, latest_str, notes, release_url = max(
        candidates, key=lambda c: c[0])
    data["latest"] = latest_str
    data["notes"] = notes
    data["release_url"] = release_url
    if latest <= current:
        return data  # sudah terbaru; downgrade/sama tidak ditawarkan
    asset_name = "Pemasang-Tema-GRUB-%s-x86_64.AppImage" % latest_str
    base = (UPDATE_RELEASES_URL + "/download/v" + latest_str + "/")
    download_url = base + asset_name
    sha_url = download_url + ".sha256"
    if not _valid_release_asset_url(download_url, asset_name) \
            or not _valid_release_asset_url(sha_url,
                                            asset_name + ".sha256"):
        data["error"] = ("URL unduhan aset rilis %s tidak menunjuk "
                         "repo resmi aplikasi; ditolak demi keamanan."
                         % latest_str)
        return data
    data.update({"available": True, "asset_name": asset_name,
                 "download_url": download_url,
                 "size": _head_update_size(download_url,
                                           opener=opener)})
    digest, problem = _fetch_sha256_asset(sha_url, asset_name,
                                          opener=opener)
    if digest is None:
        data["error"] = ("Rilis %s ada, tetapi SHA-256-nya tidak "
                         "dapat diverifikasi (%s), jadi pembaruan "
                         "tidak dipasang otomatis. Unduh manual dari "
                         "%s dan periksa sendiri."
                         % (latest_str, problem, release_url))
        return data
    data["sha256"] = digest
    data["sha256_source"] = "sha256-asset"
    data["can_install"] = True
    return data


def update_check_data(opener=None, current=None):
    """Cek rilis terbaru. Tidak pernah raise untuk kegagalan jaringan:
    error dilaporkan di field 'error' agar GUI/CLI bisa menampilkannya.
    current dapat dipaksa (tes/diagnosis); default versi aplikasi."""
    current_str = current or VERSION
    current_tuple = _parse_version(current_str) or (0, 0, 0)
    data = {"current": current_str, "latest": None, "available": False,
            "size": None, "notes": "", "asset_name": None,
            "download_url": None, "sha256": None, "sha256_source": None,
            "can_install": False, "release_url": UPDATE_RELEASES_URL,
            "source": None, "error": None}
    try:
        resp = _open_update_url(UPDATE_API_URL, opener=opener, timeout=20,
                                accept="application/vnd.github+json")
        try:
            raw = _read_limited(resp, 4 * 1024 * 1024)
        finally:
            resp.close()
        releases = json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            data["error"] = ("Belum ada rilis yang diterbitkan di "
                             "GitHub (HTTP 404).")
            return data
        if e.code in (403, 429):
            api_error = ("GitHub membatasi permintaan dari jaringan "
                         "ini (HTTP %s, batas API tanpa login)"
                         % e.code)
        else:
            api_error = "API GitHub menjawab HTTP %s" % e.code
        return _update_check_atom(data, current_tuple, opener,
                                  api_error)
    except (OSError, ValueError, Fail) as e:
        detail = _sanitize_notes(str(e))[:200] or type(e).__name__
        api_error = "API GitHub tidak dapat dihubungi (%s)" % detail
        return _update_check_atom(data, current_tuple, opener,
                                  api_error)
    data["source"] = "api"
    if isinstance(releases, dict):
        releases = [releases]
    if not isinstance(releases, list):
        data["error"] = "Jawaban GitHub tidak dikenali."
        return data
    # Rilis non-versi (paket tema/aplikasi), draft, dan prerelease
    # dilewati; yang dipakai tag versi tertinggi.
    candidates = []
    for item in releases:
        if not isinstance(item, dict) or item.get("draft") \
                or item.get("prerelease"):
            continue
        parsed = _parse_version(str(item.get("tag_name") or ""))
        if parsed is not None:
            candidates.append((parsed, item))
    if not candidates:
        data["error"] = ("Belum ada rilis versi aplikasi (tag vX.Y.Z) "
                         "di GitHub Releases.")
        return data
    latest, release = max(candidates, key=lambda c: c[0])
    latest_str = "%d.%d.%d" % latest
    data["latest"] = latest_str
    data["notes"] = _sanitize_notes(release.get("body"))
    html_url = str(release.get("html_url") or "")
    if _valid_release_asset_url(html_url, "") or (
            urllib.parse.urlparse(html_url).hostname == "github.com"
            and urllib.parse.urlparse(html_url).path.startswith(
                _UPDATE_REPO_PATH + "releases/")):
        data["release_url"] = html_url
    if latest <= current_tuple:
        return data  # sudah terbaru; downgrade/sama tidak ditawarkan
    asset_name = "Pemasang-Tema-GRUB-%s-x86_64.AppImage" % latest_str
    assets = release.get("assets") if isinstance(
        release.get("assets"), list) else []
    asset = next((a for a in assets if isinstance(a, dict)
                  and a.get("name") == asset_name), None)
    if asset is None:
        data["error"] = ("Rilis %s ada, tetapi aset %s tidak ditemukan. "
                         "Unduh manual dari %s"
                         % (latest_str, asset_name, data["release_url"]))
        return data
    download_url = str(asset.get("browser_download_url") or "")
    if not _valid_release_asset_url(download_url, asset_name):
        data["error"] = ("URL unduhan aset rilis %s tidak menunjuk repo "
                         "resmi aplikasi; ditolak demi keamanan."
                         % latest_str)
        return data
    size = asset.get("size")
    if not isinstance(size, int) or size <= 0 or size > MAX_UPDATE_BYTES:
        data["error"] = ("Ukuran aset rilis %s tidak wajar; ditolak."
                         % latest_str)
        return data
    data.update({"available": True, "size": size,
                 "asset_name": asset_name, "download_url": download_url})
    digest = str(asset.get("digest") or "")
    m = re.match(r"^sha256:([0-9A-Fa-f]{64})$", digest)
    if m:
        data["sha256"] = m.group(1).lower()
        data["sha256_source"] = "digest"
        data["can_install"] = True
        return data
    sha_asset = next((a for a in assets if isinstance(a, dict)
                      and a.get("name") == asset_name + ".sha256"), None)
    if sha_asset is not None:
        sha_url = str(sha_asset.get("browser_download_url") or "")
        if _valid_release_asset_url(sha_url, asset_name + ".sha256"):
            digest, _problem = _fetch_sha256_asset(
                sha_url, asset_name, opener=opener)
            if digest is not None:
                data["sha256"] = digest
                data["sha256_source"] = "sha256-asset"
                data["can_install"] = True
                return data
    data["error"] = ("Rilis %s tidak menyertakan SHA-256 (digest API "
                     "maupun berkas .sha256), jadi pembaruan tidak "
                     "dipasang otomatis. Unduh manual dari %s dan "
                     "periksa sendiri." % (latest_str, data["release_url"]))
    return data


def cmd_update_check(a):
    print(json.dumps(update_check_data()))


def _download_verified(data, target_dir, opener=None):
    """Unduh aset ke berkas sementara di target_dir, verifikasi ukuran,
    SHA-256, dan magic ELF. Mengembalikan path sementara; pemanggil
    yang mengganti target secara atomik. Berkas unduhan tidak pernah
    dieksekusi untuk verifikasi."""
    fd, tmp = tempfile.mkstemp(dir=target_dir, prefix=".gti-update-",
                               suffix=".AppImage")
    digest = hashlib.sha256()
    total = 0
    try:
        resp = _open_update_url(data["download_url"], opener=opener,
                                timeout=120)
        try:
            with os.fdopen(fd, "wb") as f:
                fd = None
                first = True
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    if first:
                        if not chunk.startswith(b"\x7fELF"):
                            raise Fail("Berkas unduhan bukan AppImage "
                                       "(magic ELF tidak ada); ditolak.")
                        first = False
                    total += len(chunk)
                    if total > MAX_UPDATE_BYTES:
                        raise Fail("Unduhan pembaruan melebihi batas "
                                   "%d MB; ditolak."
                                   % (MAX_UPDATE_BYTES // (1024 * 1024)))
                    digest.update(chunk)
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
        finally:
            resp.close()
        if data.get("size") is not None and total != data["size"]:
            raise Fail("Ukuran unduhan (%d byte) tidak sama dengan yang "
                       "diumumkan rilis (%d byte); ditolak."
                       % (total, data["size"]))
        if total <= 0:
            raise Fail("Unduhan pembaruan kosong; ditolak.")
        if digest.hexdigest() != data["sha256"]:
            raise Fail("SHA-256 unduhan tidak cocok dengan rilis; "
                       "berkas ditolak dan versi lama tetap utuh.")
        os.chmod(tmp, 0o755)
        return tmp
    except BaseException:
        if fd is not None:
            os.close(fd)
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def perform_update(opener=None, confirm=None):
    """Unduh & pasang pembaruan sebagai pengguna biasa.

    confirm(data) -> bool dipanggil sebelum unduh bila diberikan.
    Mengembalikan dict hasil. Fail = tidak ada yang diganti."""
    if _euid() == 0:
        raise Fail("Pembaruan tidak boleh dijalankan sebagai root. "
                   "Jalankan aplikasi sebagai pengguna biasa; yang "
                   "diganti hanya berkas AppImage milik pengguna.")
    data = update_check_data(opener=opener)
    if data["error"] and not data["available"]:
        raise Fail(data["error"])
    if not data["available"]:
        out("Sudah versi terbaru (%s)." % VERSION)
        return {"updated": False, "current": VERSION,
                "latest": data["latest"]}
    if not data["can_install"]:
        raise Fail(data["error"] or "Pembaruan tidak dapat dipasang "
                                    "otomatis.")
    if confirm is not None and not confirm(data):
        out("Pembaruan dibatalkan.")
        return {"updated": False, "current": VERSION,
                "latest": data["latest"]}
    appimage = _appimage_path()
    if appimage:
        target = os.path.abspath(appimage)
    else:
        downloads = os.path.join(os.path.expanduser("~"), "Downloads")
        folder = downloads if os.path.isdir(downloads) else os.getcwd()
        target = os.path.join(folder, data["asset_name"])
    target_dir = os.path.dirname(target) or "."
    if not os.path.isdir(target_dir) or not os.access(target_dir, os.W_OK):
        raise Fail("Folder %s tidak dapat ditulis; pembaruan dibatalkan."
                   % target_dir)
    out("Mengunduh %s (%s, unduhan penuh)..."
        % (data["asset_name"], _size_text(data.get("size"))))
    tmp = _download_verified(data, target_dir, opener=opener)
    backup = None
    try:
        if os.path.isfile(target):
            backup = target + ".bak-" + VERSION
            fd, btmp = tempfile.mkstemp(dir=target_dir,
                                        prefix=".gti-bak-")
            try:
                with os.fdopen(fd, "wb") as dst, open(target, "rb") as src:
                    shutil.copyfileobj(src, dst)
                    dst.flush()
                    os.fsync(dst.fileno())
                os.chmod(btmp, 0o755)
                os.replace(btmp, backup)
            except BaseException:
                try:
                    os.remove(btmp)
                except OSError:
                    pass
                raise
        os.replace(tmp, target)
        tmp = None
        os.chmod(target, 0o755)
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)
    out("Pembaruan %s terpasang: %s" % (data["latest"], target))
    if backup:
        out("Cadangan versi lama: %s" % backup)
    if appimage:
        out("Mulai ulang aplikasi untuk memakai versi baru. Helper "
            "admin root akan diperbarui pada aksi admin berikutnya "
            "dengan autentikasi seperti biasa.")
    else:
        out("Aplikasi tidak berjalan sebagai AppImage, jadi berkas .py "
            "tidak ditimpa. Jalankan AppImage baru dari path di atas.")
    return {"updated": True, "current": VERSION,
            "latest": data["latest"], "path": target, "backup": backup}


def cmd_update(a):
    if _euid() == 0:
        raise Fail("Pembaruan tidak boleh dijalankan sebagai root. "
                   "Jalankan sebagai pengguna biasa tanpa sudo.")
    if a.yes:
        confirm = None
    elif sys.stdin.isatty():
        def confirm(data):
            out("Versi baru %s tersedia (%s). Versi sekarang %s."
                % (data["latest"], _size_text(data.get("size")), VERSION))
            if data["notes"]:
                out(data["notes"])
            answer = input("Unduh & perbarui sekarang? [y/N] ")
            return answer.strip().lower() in ("y", "ya", "yes")
    else:
        raise Fail("Pembaruan butuh konfirmasi. Jalankan di terminal, "
                   "atau tambahkan --yes bila memang ingin memperbarui.")
    perform_update(confirm=confirm)
    out("SELESAI.")



# ----------------------------------------------------------------- perintah
def _validate_theme_assets(root):
    """Periksa theme.txt dan berkas yang dirujuknya ada di dalam tema."""
    txt_path = theme_txt_path(root)
    if not txt_path:
        raise Fail("theme.txt tidak ditemukan. Ini bukan tema GRUB yang valid.")
    if os.path.getsize(txt_path) > MAX_THEME_TXT:
        raise Fail("theme.txt terlalu besar; ini bukan tema GRUB yang wajar.")
    with _open_regular(txt_path) as f:
        text = f.read(MAX_THEME_TXT).decode("utf-8", "replace")
    # Parser tema GRUB hanya menerima bilangan bulat; angka desimal seperti
    # "top = 72.5%" membuat boot menampilkan "error: unrecognized number"
    # dan tema gagal dimuat. Tolak sebelum dipasang. Teks di dalam tanda
    # kutip (judul, label) tidak ikut diperiksa.
    unquoted = re.sub(r'"[^"]*"', '""', text)
    decimals = re.findall(r'[:=]\s*(-?\d+\.\d+\s*%?)', unquoted)
    if decimals:
        raise Fail(
            "theme.txt mengandung angka desimal (%s). GRUB hanya menerima "
            "bilangan bulat untuk posisi/ukuran tema; angka desimal "
            "menyebabkan error 'unrecognized number' saat boot. Ubah "
            "menjadi bilangan bulat, misalnya 72.5%% menjadi 72%%, lalu "
            "coba lagi." % ", ".join(decimals[:4]))
    refs = []
    img = desktop_image(text)
    if img:
        refs.append(img)
    refs += re.findall(r'^\s*file\s*:\s*"([^"]+)"', text, re.M)
    missing = []
    for ref in dict.fromkeys(refs):
        if ref.startswith("(") or os.path.isabs(ref):
            continue  # path khusus GRUB, tidak bisa diperiksa dari sini
        target = os.path.normpath(os.path.join(root, ref))
        if target != root and not target.startswith(root + os.sep):
            missing.append(ref + " (di luar folder tema)")
        elif not os.path.isfile(target) or os.path.islink(target):
            missing.append(ref)
    if missing:
        out("PERINGATAN: berkas yang dirujuk theme.txt tidak ada di tema: %s. "
            "Tema mungkin tampil tidak lengkap." % ", ".join(missing[:8]))


def _cleanup_extract_temp(path):
    """Hapus folder hasil ekstrak sementara yang dibuat GUI/mode terminal
    sebelum elevasi. Hanya path <tmp>/gti-extract-* bukan symlink."""
    if not path:
        return
    try:
        rp = os.path.realpath(path)
        if (os.path.dirname(rp) == os.path.realpath(tempfile.gettempdir())
                and os.path.basename(rp).startswith("gti-extract-")
                and os.path.isdir(rp) and not os.path.islink(path)):
            shutil.rmtree(rp, ignore_errors=True)
    except OSError:
        pass


def cmd_install(a):
    need_root()
    src = a.source
    try:
        if not os.path.isdir(src):
            if not os.path.isfile(src):
                raise Fail("Sumber harus berupa arsip tema atau folder tema: %s" % src)
            if not stat.S_ISREG(os.stat(src).st_mode):
                raise Fail("Sumber bukan berkas biasa: %s" % src)
        name = safe_name(a.name) if a.name else name_from_path(src)
        if a.gfxmode and not GFX_RE.match(a.gfxmode):
            raise Fail("Format resolusi tidak valid. Contoh: 1920x1080 atau 1920x1080,auto")
        original_lines = read_default()  # validasi sebelum mengubah apa pun
        if not a.no_update and not update_tool():
            raise Fail("Perintah grub-mkconfig / update-grub tidak ditemukan; "
                       "tidak ada yang diubah.")
        grub_parent = os.path.dirname(themes_dir())
        if not os.path.isdir(grub_parent):
            raise Fail("Folder GRUB %s tidak ditemukan. Apakah sistem ini "
                       "memakai GRUB?" % real_path(grub_parent))
        tmp = tempfile.mkdtemp(prefix="gti-")
        dest = os.path.join(themes_dir(), name)
        old_theme = None
        changed = False
        try:
            if os.path.isdir(src):
                work = src
            else:
                out("Mengekstrak arsip...")
                skipped = extract_archive(src, tmp)
                if skipped:
                    out("  %d anggota arsip dilewati (symlink/berkas khusus)." % skipped)
                work = tmp
            roots = find_theme_roots(work)
            if not roots:
                raise Fail("theme.txt tidak ditemukan. Ini bukan tema GRUB yang valid.")
            if len(roots) > 1:
                raise Fail("Arsip/folder berisi %d tema sejajar (%s). Ekstrak dulu, "
                           "lalu pilih folder varian yang diinginkan."
                           % (len(roots), ", ".join(os.path.basename(r) for r in roots[:5])))
            root = roots[0]
            _validate_theme_assets(root)
            make_backup("pasang tema %s" % name)
            out("Menyalin tema ke %s ..." % real_path(dest))
            n, skipped, old_theme = copy_theme(root, dest, require_theme=True,
                                               keep_old=True)
            changed = True
            out("  %d file disalin%s." % (n, ", %d dilewati (symlink/berkas khusus)"
                                          % skipped if skipped else ""))
            lines = disable_console_terminal(read_default())
            lines = set_var(lines, "GRUB_THEME", real_path(dest) + "/theme.txt")
            if a.gfxmode:
                lines = set_var(lines, "GRUB_GFXMODE", a.gfxmode)
            write_default(lines)
            out("GRUB_THEME diatur ke %s/theme.txt" % real_path(dest))
            check_theme_visibility_warning()
            if a.no_update:
                out("Lewati update-grub (--no-update). Jalankan sendiri nanti.")
            else:
                run_update()
        except BaseException:
            if changed:
                # grub.cfg lama tidak pernah diganti bila run_update gagal,
                # jadi cukup pulihkan /etc/default/grub dan tema lama.
                try:
                    write_default(original_lines)
                except OSError:
                    pass
                _restore_old_theme(dest, old_theme)
                out("Pemasangan gagal; keadaan sebelumnya dikembalikan. "
                    "Cadangan juga tersedia di tab Cadangan.")
            raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if old_theme:
            shutil.rmtree(old_theme, ignore_errors=True)
        out("")
        out("SELESAI. Restart komputer untuk melihat tema baru.")
        out("Catatan: pasang hanya tema dari sumber tepercaya; tema dibaca "
            "GRUB sebelum sistem operasi berjalan.")
    finally:
        _cleanup_extract_temp(getattr(a, "cleanup_temp", None))


def cmd_disable(a):
    need_root()
    original = read_default()
    if not update_tool():
        raise Fail("Perintah grub-mkconfig / update-grub tidak ditemukan; "
                   "tidak ada yang diubah.")
    make_backup("nonaktifkan tema")
    try:
        write_default(unset_var(read_default(), "GRUB_THEME"))
        out("GRUB_THEME dinonaktifkan (GRUB kembali ke tampilan bawaan).")
        run_update()
    except BaseException:
        try:
            write_default(original)
        except OSError:
            pass
        raise
    out("SELESAI.")


def _exact_theme_name(name):
    if (not name or "/" in name or "\x00" in name or name in (".", "..")
            or len(name) > 255):
        raise Fail("Nama tema tidak valid.")
    return name


def cmd_remove(a):
    need_root()
    name = _exact_theme_name(a.name)
    path = os.path.join(themes_dir(), name)
    if os.path.islink(path) or not os.path.isdir(path):
        raise Fail("Tema '%s' tidak ada di %s" % (name, real_path(themes_dir())))
    original = read_default()
    act = active_theme_path()
    is_active = False
    if act:
        act_dir = os.path.dirname(act) if act.lower().endswith("theme.txt") else act
        is_active = (os.path.realpath(act_dir) == os.path.realpath(path)
                     or os.path.basename(act_dir.rstrip("/")) == name)
    if is_active and not update_tool():
        raise Fail("Perintah grub-mkconfig / update-grub tidak ditemukan; "
                   "tidak ada yang diubah.")
    make_backup("hapus tema %s" % name)
    if is_active:
        out("Tema ini sedang aktif; GRUB_THEME dinonaktifkan dan GRUB "
            "diperbarui dulu, baru foldernya dihapus.")
        try:
            write_default(unset_var(read_default(), "GRUB_THEME"))
            run_update()
        except BaseException:
            try:
                write_default(original)
            except OSError:
                pass
            raise
    _remove_tree(path)
    out("Tema '%s' dihapus." % name)
    out("SELESAI.")


def cmd_list(a):
    d = themes_dir()
    names = []
    if os.path.isdir(d) and not os.path.islink(d):
        try:
            for n in sorted(os.listdir(d)):
                p = os.path.join(d, n)
                if os.path.isdir(p) and not os.path.islink(p) and theme_txt_path(p):
                    names.append(n)
        except OSError:
            names = []
    active = None
    try:
        act = active_theme_path()
        if act:
            act_dir = os.path.dirname(act) if act.lower().endswith("theme.txt") else act
            active = os.path.basename(act_dir.rstrip("/")) or None
    except (Fail, OSError):
        pass
    print(json.dumps({"themes": names, "active": active, "dir": real_path(d)}))


def cmd_backup(a):
    need_root()
    make_backup(a.note or "cadangan manual", kind="manual")
    out("SELESAI.")


def cmd_backups(a):
    print(json.dumps({"backups": list_backups()}))


def cmd_delete_backup(a):
    need_root()
    d, meta = get_backup(a.id)
    if meta.get("kind") == "original":
        raise Fail("Cadangan awal (sebelum aplikasi ini) dilindungi dan "
                   "tidak bisa dihapus.")
    _remove_tree(d)
    out("Cadangan %s dihapus." % a.id)


def cmd_restore(a):
    need_root()
    d, meta = get_backup(a.id)
    src = os.path.join(d, "default-grub")
    if not os.path.isfile(src) or os.path.islink(src):
        raise Fail("Cadangan ini tidak memuat /etc/default/grub yang valid.")
    with open(src, encoding="utf-8", errors="surrogateescape") as f:
        restored_lines = f.readlines()
    tar = os.path.join(d, "themes.tar.gz")
    has_tar = os.path.isfile(tar) and not os.path.islink(tar)
    if meta.get("has_themes") and not has_tar:
        raise Fail("Cadangan ini seharusnya memuat folder tema, tetapi "
                   "berkasnya hilang. Tidak ada yang diubah.")
    # 40_custom di cadangan: has_custom40 None = cadangan lama sebelum
    # 1.1.0, keadaan 40_custom saat ini tidak disentuh (peringatan di bawah).
    custom40_src = os.path.join(d, "40_custom")
    restored_custom40 = None
    if meta.get("has_custom40"):
        if not os.path.isfile(custom40_src) or os.path.islink(custom40_src):
            raise Fail("Cadangan ini seharusnya memuat 40_custom, tetapi "
                       "berkasnya hilang. Tidak ada yang diubah.")
        restored_custom40 = read_text(custom40_src)
    sp = os.path.join(d, "boot-order.json")
    restored_state = None
    if os.path.isfile(sp) and not os.path.islink(sp):
        try:
            with open(sp, encoding="utf-8") as f:
                restored_state = _clean_state(json.load(f))
        except (OSError, ValueError):
            raise Fail("Pengaturan urutan menu di cadangan rusak. "
                       "Tidak ada yang diubah.")
    # Ekstrak & validasi dulu, sebelum mengubah apa pun.
    tmp = tempfile.mkdtemp(prefix="gti-")
    td = themes_dir()
    old_themes = None
    original_lines = read_default()
    original_state = load_state()
    original_custom40 = _custom40_snapshot()
    changed = False
    try:
        themes_src = None
        if has_tar:
            extract_archive(tar, tmp, max_total=MAX_BACKUP_THEMES,
                            max_files=100000, max_file=MAX_BACKUP_THEMES)
            themes_src = os.path.join(tmp, "themes")
            if not os.path.isdir(themes_src):
                raise Fail("Cadangan folder tema rusak (folder themes tidak "
                           "ada). Tidak ada yang diubah.")
        make_backup("sebelum memulihkan %s" % a.id, keep=(a.id,))
        write_default(restored_lines)
        changed = True
        out("/etc/default/grub dipulihkan.")
        if themes_src:
            n, _skipped, old_themes = copy_theme(themes_src, td, keep_old=True)
            out("Folder tema dipulihkan (%d file)." % n)
        elif not meta.get("has_themes") and os.path.isdir(td) \
                and not os.path.islink(td):
            old_themes = tempfile.mkdtemp(prefix=".gti-lama-",
                                          dir=os.path.dirname(td))
            os.rmdir(old_themes)
            os.rename(td, old_themes)
            out("Folder tema dikosongkan (sesuai cadangan).")
        if restored_state is not None:
            save_state(restored_state)
        else:
            clear_state()
        if meta.get("has_custom40") is None:
            out("PERINGATAN: cadangan ini dibuat sebelum versi 1.1.0 dan "
                "tidak memuat 40_custom, jadi %s (termasuk entri "
                "penyelamat bila ada) tidak diubah."
                % real_path(CUSTOM_40))
        elif meta.get("has_custom40"):
            _write_custom40(restored_custom40,
                            exact_mode=meta.get("custom40_mode") or 0o755)
            out("40_custom dipulihkan dari cadangan.")
        elif os.path.lexists(CUSTOM_40):
            os.remove(CUSTOM_40)
            out("40_custom dihapus (sesuai cadangan: saat itu tidak ada).")
        try:
            run_update()
        except Fail as e:
            out("Pembaruan GRUB gagal: %s" % e)
            old_cfg = os.path.join(d, "grub.cfg")
            if not os.path.isfile(old_cfg) or os.path.islink(old_cfg):
                raise
            old_cfg_text = read_text(old_cfg)
            keys = _rescue_block_hotkeys_strict()
            if keys:
                _verify_rescue_in_cfg(old_cfg_text, keys)
            _install_cfg(old_cfg_text, cfg_path())
            out("grub.cfg dikembalikan langsung dari cadangan.")
    except BaseException:
        if changed:
            try:
                write_default(original_lines)
                if is_custom(original_state):
                    save_state(original_state)
                else:
                    clear_state()
            except (OSError, Fail):
                pass
            try:
                _restore_custom40_snapshot(original_custom40)
            except (OSError, Fail):
                pass
            _restore_old_theme(td, old_themes)
            out("Pemulihan gagal; keadaan sebelumnya dikembalikan.")
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if old_themes:
        shutil.rmtree(old_themes, ignore_errors=True)
    try:
        sync_hook()
    except (OSError, Fail) as e:
        out("PERINGATAN: pemulihan selesai, tetapi hook apt gagal diatur: %s" % e)
    out("SELESAI. Restart komputer untuk melihat hasilnya.")


def cmd_reset(a):
    need_root()
    original = read_default()
    original_state = load_state()
    original_custom40 = _custom40_snapshot()
    # Validasi blok penyelamat dulu: blok rusak = berhenti tanpa perubahan.
    # 40_custom skrip shell tanpa blok penyelamat tidak disentuh reset.
    rescue_keys = _rescue_block_hotkeys_strict()
    if not update_tool():
        raise Fail("Perintah grub-mkconfig / update-grub tidak ditemukan; "
                   "tidak ada yang diubah.")
    make_backup("sebelum reset ke bawaan")
    try:
        write_default(unset_var(read_default(), "GRUB_THEME"))
        clear_state()
        if rescue_keys:
            _write_custom40(_strip_rescue_block(original_custom40["text"]))
        run_update()
    except BaseException:
        try:
            write_default(original)
            if is_custom(original_state):
                save_state(original_state)
            _restore_custom40_snapshot(original_custom40)
        except (OSError, Fail):
            pass
        raise
    try:
        sync_hook()
    except (OSError, Fail) as e:
        out("PERINGATAN: hook apt gagal dihapus: %s" % e)
    out("Tema dinonaktifkan; pengaturan urutan/sembunyi/ganti nama "
        "menu dihapus (semua entri tampil lagi dengan nama asli).")
    if usb_cd_ignore_enabled(original):
        out("Catatan: abaikan mode CD driver WiFi USB tetap aktif "
            "(itu perbaikan boot, bukan tema). Matikan dari tab "
            "Penyelamat bila tidak diinginkan.")
    if rescue_keys:
        out("Entri penyelamat hotkey juga dihapus; entri custom pengguna "
            "lain di %s tetap dipertahankan." % real_path(CUSTOM_40))
    out("SELESAI. GRUB kembali ke tampilan bawaan.")


def cmd_entries(a):
    try:
        ents = [v for k, v in parse_cfg(read_text(cfg_path())) if k == "entry"]
        st = load_state()
        renames = st.get("renames") or {}
        by = {e["key"]: e for e in ents}
        # Entri tanpa --id yang sudah diganti nama: kuncinya di grub.cfg
        # berasal dari nama baru. Petakan kembali ke kunci pengaturan
        # agar urutan/sembunyi/nama tetap menempel ke entri yang sama.
        remap = {}
        for e in ents:
            if e["key"] in renames or e["key"] in st["order"]:
                continue
            for k, v in renames.items():
                if k not in by and k not in remap.values() \
                        and e["title"] == v and k.startswith("t:"):
                    remap[e["key"]] = k
                    by[k] = e
                    break
        hidden = set(st["hidden"])
        cfg_keys = [remap.get(e["key"], e["key"]) for e in ents]
        keys = list(dict.fromkeys(
            st["order"] + cfg_keys + st["hidden"] + list(renames)))
        rows = []
        for k in keys:
            renamed = k in renames
            if k in by:
                e = by[k]
                typ = e["type"]
                original = st["titles"].get(k, e["title"]) if renamed \
                    else e["title"]
                title = renames[k] if renamed else e["title"]
            elif k in hidden or renamed:
                # Tersembunyi: tidak ada di grub.cfg, tetap terdaftar
                # dari pengaturan agar bisa ditampilkan lagi utuh.
                typ = (st.get("types") or {}).get(k, "entry")
                original = st["titles"].get(k, k)
                title = renames[k] if renamed else original
            else:
                continue
            rows.append({"key": k, "title": title,
                         "original_title": original,
                         "renamed": renamed, "type": typ,
                         # Penyelamat selalu tampil, tidak bisa
                         # disembunyikan/diganti nama.
                         "hidden": k in hidden and k not in RESCUE_IDS,
                         "rescue": k in RESCUE_IDS})
        print(json.dumps({"entries": rows}))
    except (OSError, Fail) as e:
        print(json.dumps({"error": str(e)}))


def cmd_set_order(a):
    """Atur urutan/sembunyi/ganti nama entri menu.

    JSON: {"order": [...], "hidden": [...], "renames": {key: nama}}.
    "renames" opsional: GUI selalu mengirim daftar lengkapnya; CLI
    tanpa "renames" mempertahankan ganti nama yang sudah ada."""
    need_root()
    try:
        d = json.loads(a.data)
        order, hidden = d["order"], d["hidden"]
        renames = d.get("renames")  # None = pertahankan yang lama
        ok = (isinstance(order, list) and isinstance(hidden, list)
              and len(order) <= 500 and len(hidden) <= 500
              and all(isinstance(x, str) and 0 < len(x) <= 300 for x in order + hidden)
              and (renames is None or (isinstance(renames, dict)
                   and len(renames) <= 500
                   and all(isinstance(k, str) and 0 < len(k) <= 300
                           for k in renames))))
    except (ValueError, KeyError, TypeError, AttributeError):
        ok = False
    if not ok:
        raise Fail("Data urutan tidak valid.")
    if renames is not None:
        cleaned = {}
        for k, v in renames.items():
            name = _valid_new_name(v)
            if name is None:
                raise Fail("Nama baru entri tidak valid: %r. Nama harus "
                           "1-120 karakter, tanpa tanda kutip, $, `, \\, "
                           "atau baris baru. Tidak ada yang diubah." % (v,))
            cleaned[k] = name
        renames = cleaned
    lines = read_default()
    if not _find_tool("grub-mkconfig", "grub2-mkconfig"):
        raise Fail("Perintah grub-mkconfig tidak ditemukan; tidak ada yang diubah.")
    old = load_state()
    if renames is None:
        renames = dict(old.get("renames") or {})
    stripped = [k for k in hidden if k in RESCUE_IDS]
    if stripped:
        hidden = [k for k in hidden if k not in RESCUE_IDS]
        out("PERINGATAN: entri penyelamat tidak boleh disembunyikan; "
            "penyembunyiannya dibatalkan agar hotkey tetap bisa dipakai.")
    stripped = [k for k in renames if k in RESCUE_IDS]
    if stripped:
        renames = {k: v for k, v in renames.items()
                   if k not in RESCUE_IDS}
        out("PERINGATAN: entri penyelamat tidak boleh diganti nama "
            "(judulnya memuat petunjuk hotkey); ganti namanya dibatalkan.")
    # Nama sama dengan judul asli = kembali ke nama asli (rename dihapus).
    originals = dict(old["titles"])
    try:
        for k, v in parse_cfg(read_text(cfg_path())):
            if k == "entry" and not (v["key"] in (old.get("renames") or {})
                                     and v["key"] in originals):
                originals[v["key"]] = v["title"]
    except (OSError, Fail):
        pass
    renames = {k: v for k, v in renames.items()
               if originals.get(k) != v}
    new = _clean_state(dict(old, order=order, hidden=hidden,
                            renames=renames))
    default = _var_value(lines, "GRUB_DEFAULT")
    if default and default not in ("0", "saved") and not default.isdigit():
        affected = list(new["hidden"]) + list(new["renames"])
        if default in affected or default in (
                originals.get(k) for k in affected):
            out("PERINGATAN: GRUB_DEFAULT menunjuk entri yang "
                "disembunyikan/diganti nama; GRUB bisa memilih entri "
                "lain saat boot.")
    make_backup("atur urutan/sembunyi/ganti nama menu")
    try:
        if is_custom(new):
            save_state(new)
            check_default_warning()
        else:
            clear_state()
        run_update()
    except BaseException:
        try:
            if is_custom(old):
                save_state(old)
            else:
                clear_state()
        except (OSError, Fail):
            pass
        raise
    try:
        sync_hook()
    except (OSError, Fail) as e:
        out("PERINGATAN: urutan menu sudah diterapkan, tetapi hook apt gagal "
            "dipasang (%s). Setelah update kernel, jalankan reapply manual." % e)
    out("SELESAI. Restart komputer untuk melihat urutan menu baru.")


def cmd_reset_order(a):
    need_root()
    original_state = load_state()
    if not _find_tool("grub-mkconfig", "grub2-mkconfig"):
        raise Fail("Perintah grub-mkconfig tidak ditemukan; tidak ada yang diubah.")
    make_backup("reset urutan menu")
    try:
        clear_state()
        run_update()
    except BaseException:
        try:
            if is_custom(original_state):
                save_state(original_state)
        except (OSError, Fail):
            pass
        raise
    try:
        sync_hook()  # hook tetap bila entri penyelamat terpasang
    except (OSError, Fail) as e:
        out("PERINGATAN: hook apt gagal diatur: %s" % e)
    out("SELESAI. Urutan menu kembali ke bawaan: semua entri tampil "
        "lagi dengan nama aslinya.")
    if rescue_installed():
        out("Entri penyelamat tetap terpasang dan hook apt tetap aktif "
            "untuk menjaganya setelah update kernel.")


def cmd_reapply(a):
    """Terapkan ulang pengaturan menu & jaga entri penyelamat (hook apt).

    Penyelamat: bila entri hilang/tersembunyi dari grub.cfg atau kernel
    eksplisitnya basi (ada kernel lebih baru), blok diregenerasi sekali
    dan grub.cfg dibuat ulang dengan rollback bila gagal. cfg_sha
    mencegah kerja berulang/loop pada pemanggilan berikutnya."""
    need_root()
    try:
        st = load_state()
        custom = is_custom(st)
        keys = _rescue_block_hotkeys_strict()
        if not custom and not keys:
            out("Tidak ada pengaturan urutan/sembunyi/ganti nama menu "
                "dan tidak ada entri penyelamat.")
            return
        cfg = cfg_path()
        text = read_text(cfg)
        hidden_cleaned = any(k in RESCUE_IDS for k in st["hidden"])
        if hidden_cleaned:
            st["hidden"] = [k for k in st["hidden"] if k not in RESCUE_IDS]
        rescue_ok, stale = True, False
        if keys:
            try:
                _verify_rescue_in_cfg(text, keys)
            except Fail:
                rescue_ok = False
            stale = _rescue_kernel_stale(_read_optional(CUSTOM_40) or "")
        if a.if_changed and st.get("cfg_sha") == sha(text) \
                and rescue_ok and not stale and not hidden_cleaned:
            return
        if keys and (not rescue_ok or stale):
            snapshot = _custom40_snapshot()
            try:
                if stale:
                    det = _detect_rescue()
                    base = _custom40_base(snapshot)
                    new_text = base if base.endswith("\n\n") else \
                        base.rstrip("\n") + "\n\n"
                    new_text += _rescue_block(det, keys)
                    _write_custom40(new_text, force_exec=True)
                    _log("reapply: kernel eksplisit entri penyelamat "
                         "basi, blok diregenerasi")
                elif not snapshot["executable"]:
                    _write_custom40(snapshot["text"], force_exec=True)
                    _log("reapply: 40_custom dibuat executable agar entri "
                         "penyelamat muncul")
                run_update()
            except BaseException:
                _rollback_rescue(snapshot, text)
                raise
            if hidden_cleaned:
                st2 = load_state()
                st2["hidden"] = [k for k in st2["hidden"]
                                 if k not in RESCUE_IDS]
                try:
                    save_state(st2)
                except (OSError, Fail):
                    pass
            out("Entri penyelamat dipastikan ada dan tampil di grub.cfg.")
            _log("reapply penyelamat berhasil")
            return
        if custom:
            result = apply_state(text, st)
            _install_cfg(result, cfg)
            st["cfg_sha"] = sha(result)
            try:
                save_state(st)
            except (OSError, Fail) as e:
                out("PERINGATAN: pengaturan menu gagal disimpan: %s" % e)
            out("Urutan, penyembunyian & ganti nama menu diterapkan ulang.")
            _log("reapply berhasil")
            return
        # Penyelamat saja dan grub.cfg sudah benar (mis. baru dibuat ulang
        # apt): cukup catat sha agar pemanggilan berikut tidak bekerja lagi.
        st["cfg_sha"] = sha(text)
        try:
            save_state(st)
        except (OSError, Fail) as e:
            out("PERINGATAN: pengaturan menu gagal disimpan: %s" % e)
        out("Entri penyelamat sudah ada dan tampil di grub.cfg.")
        _log("reapply penyelamat: sudah benar")
    except BaseException as e:
        _log("reapply GAGAL: %s" % e)
        raise


def cmd_install_helper(a):
    need_root()
    install_helper()
    out("Helper admin terpasang: %s" % real_path(HELPER))
    out("SELESAI.")


def cmd_uninstall_helper(a):
    """Hapus helper admin, kebijakan polkit, dan hook apt aplikasi ini.
    Tema, cadangan, dan pengaturan urutan menu tidak dihapus; tanpa hook,
    urutan menu tidak diterapkan ulang setelah update kernel."""
    need_root()
    if os.path.lexists(APT_HOOK):
        os.remove(APT_HOOK)
    if os.path.lexists(POLICY_FILE):
        os.remove(POLICY_FILE)
    if os.path.isfile(HELPER) and not os.path.islink(HELPER):
        os.remove(HELPER)
    try:
        os.rmdir(LIB_DIR)
    except OSError:
        pass
    out("Helper admin, kebijakan polkit, dan hook apt dihapus.")
    out("SELESAI.")


# ----------------------------------------------------------------- pratinjau
def _preview_candidates(img):
    names = []
    if img:
        names.append(img)
    for fallback in ("background.png", "background.jpg", "background.jpeg",
                     "wallpaper.png", "wallpaper.jpg"):
        if fallback not in names:
            names.append(fallback)
    return names


def preview_bytes(path):
    """Ambil byte gambar latar dari arsip/folder untuk pratinjau GUI.

    Dibatasi ukurannya dan hanya berkas di dalam tema yang dibaca, agar
    theme.txt jahat tidak membuat GUI membaca berkas sembarang, FIFO, atau
    gambar raksasa yang menghabiskan memori.
    """
    if os.path.isdir(path):
        root = find_theme_root(path)
        if not root:
            return None
        txt_path = theme_txt_path(root)
        if not txt_path or os.path.getsize(txt_path) > MAX_THEME_TXT:
            return None
        with _open_regular(txt_path) as f:
            img = desktop_image(f.read(MAX_THEME_TXT).decode("utf-8", "ignore"))
        root_real = os.path.realpath(root)
        for name in _preview_candidates(img):
            if os.path.isabs(name) or name.startswith("("):
                continue
            p = os.path.normpath(os.path.join(root, name))
            if p != root and not p.startswith(root + os.sep):
                continue
            if os.path.isfile(p) and not os.path.islink(p) \
                    and os.path.realpath(p).startswith(root_real + os.sep) \
                    and os.path.getsize(p) <= MAX_PREVIEW_BYTES:
                with _open_regular(p) as f:
                    data = f.read(MAX_PREVIEW_BYTES + 1)
                return data if len(data) <= MAX_PREVIEW_BYTES else None
        return None

    if not os.path.isfile(path):
        return None
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            infos = {os.path.normpath(i.filename.lstrip("/")): i
                     for i in z.infolist() if not i.filename.endswith("/")}
            txts = sorted((k for k in infos
                           if os.path.basename(k).lower() == "theme.txt"),
                          key=lambda k: (k.count(os.sep), k))
            if not txts or infos[txts[0]].file_size > MAX_THEME_TXT:
                return None
            img = desktop_image(
                z.read(infos[txts[0]])[:MAX_THEME_TXT].decode("utf-8", "ignore"))
            prefix = os.path.dirname(txts[0])
            for name in _preview_candidates(img):
                if os.path.isabs(name) or name.startswith("("):
                    continue
                key = os.path.normpath(os.path.join(prefix, name))
                info = infos.get(key)
                if info and info.file_size <= MAX_PREVIEW_BYTES:
                    data = z.read(info)
                    return data if len(data) <= MAX_PREVIEW_BYTES else None
            return None
    if tarfile.is_tarfile(path):
        with tarfile.open(path) as t:
            members = {}
            for m in t:
                if m.isfile():
                    members[os.path.normpath(m.name.lstrip("/"))] = m
                    if len(members) > MAX_ARCHIVE_FILES:
                        return None
            txts = sorted((k for k in members
                           if os.path.basename(k).lower() == "theme.txt"),
                          key=lambda k: (k.count(os.sep), k))
            if not txts or members[txts[0]].size > MAX_THEME_TXT:
                return None
            f = t.extractfile(members[txts[0]])
            if f is None:
                return None
            with f:
                img = desktop_image(f.read(MAX_THEME_TXT).decode("utf-8", "ignore"))
            prefix = os.path.dirname(txts[0])
            for name in _preview_candidates(img):
                if os.path.isabs(name) or name.startswith("("):
                    continue
                key = os.path.normpath(os.path.join(prefix, name))
                m = members.get(key)
                if m and m.size <= MAX_PREVIEW_BYTES:
                    f = t.extractfile(m)
                    if f is None:
                        return None
                    with f:
                        data = f.read(MAX_PREVIEW_BYTES + 1)
                    return data if len(data) <= MAX_PREVIEW_BYTES else None
            return None
    return None


def _parse_json_output(text):
    """Ambil objek JSON dari keluaran subproses (baris JSON terakhir)."""
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        pass
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def _pkexec_path():
    for p in ("/usr/bin/pkexec", "/bin/pkexec"):
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _sudo_path():
    for p in ("/usr/bin/sudo", "/bin/sudo"):
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _appimage_path():
    p = os.environ.get("APPIMAGE", "")
    return p if p and os.path.isfile(p) else None


def _privileged_command(argv, script=None):
    """Perintah admin untuk GUI/elevasi.

    Urutan: helper root-owned (kebijakan polkit sendiri, tanpa cache
    autentikasi) -> berkas AppImage itu sendiri -> skrip .py dengan
    /usr/bin/python3. Path di mount FUSE AppImage tidak dipakai untuk
    proses root. Bila helper belum terpasang/berbeda versi, perintah
    dibungkus __helper-run agar helper dipasang dalam autentikasi yang sama.
    """
    pkexec = _pkexec_path()
    if not pkexec:
        return None
    if helper_is_current():
        return [pkexec, real_path(HELPER)] + list(argv)
    appimage = _appimage_path()
    direct = list(argv) and argv[0] in ("install-helper", "uninstall-helper")
    if appimage:
        return [pkexec, appimage] + (list(argv) if direct else
                                     ["__helper-run", json.dumps(list(argv))])
    script = script or os.path.abspath(__file__)
    python = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else sys.executable
    return [pkexec, python, script] + (list(argv) if direct else
                                       ["__helper-run", json.dumps(list(argv))])


# ------------------------------------------------------------------------ GUI
def run_gui():
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk, GLib, GdkPixbuf
    except Exception:
        out("GTK3 untuk Python tidak ditemukan.")
        out("Aplikasi ini memakai Python 3 + GTK3 dari sistem (Linux Mint/Ubuntu")
        out("biasanya sudah memilikinya). Pasang dengan:")
        out("  sudo apt install python3-gi gir1.2-gtk-3.0")
        out("Atau pakai mode terminal: %s --help" % os.path.basename(__file__))
        return 1
    import threading

    script = os.path.abspath(__file__)

    class Win(Gtk.Window):
        def __init__(self):
            super().__init__(title="%s %s" % (APP, VERSION))
            self.set_default_size(760, 800)
            self.set_border_width(14)
            self.busy = False
            self.source = None
            self.preview_token = 0
            self.cleanup_temp = None

            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            self.add(root)
            self.controls = Gtk.Notebook()
            root.pack_start(self.controls, False, False, 0)
            self.entries_need_root = False
            tema = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            tema.set_border_width(10)
            self.controls.append_page(tema, Gtk.Label(label="Tema"))

            # --- 1. pilih tema
            f1 = Gtk.Frame(label=" 1. Pilih tema ")
            b1 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            b1.set_border_width(10)
            f1.add(b1)
            tema.pack_start(f1, False, False, 0)

            r = Gtk.Box(spacing=6)
            self.src_entry = Gtk.Entry(editable=False, hexpand=True)
            self.src_entry.set_placeholder_text("Belum ada tema dipilih")
            bf = Gtk.Button(label="Arsip…")
            bd = Gtk.Button(label="Folder…")
            bf.connect("clicked", lambda *_: self.pick(False))
            bd.connect("clicked", lambda *_: self.pick(True))
            r.pack_start(self.src_entry, True, True, 0)
            r.pack_start(bf, False, False, 0)
            r.pack_start(bd, False, False, 0)
            b1.pack_start(r, False, False, 0)

            r = Gtk.Box(spacing=6)
            r.pack_start(Gtk.Label(label="Nama tema:"), False, False, 0)
            self.name_entry = Gtk.Entry(hexpand=True)
            r.pack_start(self.name_entry, True, True, 0)
            r.pack_start(Gtk.Label(label="Resolusi (opsional):"), False, False, 6)
            self.gfx_entry = Gtk.Entry(width_chars=12)
            self.gfx_entry.set_placeholder_text("1920x1080")
            r.pack_start(self.gfx_entry, False, False, 0)
            b1.pack_start(r, False, False, 0)

            self.preview = Gtk.Image()
            self.preview.set_size_request(-1, 150)
            b1.pack_start(self.preview, False, False, 0)

            self.btn_install = Gtk.Button(label="Pasang tema")
            self.btn_install.get_style_context().add_class("suggested-action")
            self.btn_install.connect("clicked", self.on_install)
            b1.pack_start(self.btn_install, False, False, 0)

            # --- 2. tema terpasang
            f2 = Gtk.Frame(label=" 2. Tema terpasang ")
            b2 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            b2.set_border_width(10)
            f2.add(b2)
            tema.pack_start(f2, False, False, 0)

            self.status = Gtk.Label(xalign=0, wrap=True)
            b2.pack_start(self.status, False, False, 0)
            r = Gtk.Box(spacing=6)
            self.combo = Gtk.ComboBoxText(hexpand=True)
            br = Gtk.Button(label="Hapus")
            bx = Gtk.Button(label="Nonaktifkan tema")
            br.connect("clicked", self.on_remove)
            bx.connect("clicked", self.on_disable)
            r.pack_start(self.combo, True, True, 0)
            r.pack_start(br, False, False, 0)
            r.pack_start(bx, False, False, 0)
            b2.pack_start(r, False, False, 0)

            self.build_order_tab()
            self.build_rescue_tab()
            self.build_backup_tab()
            self.build_update_tab()

            # --- log
            self.buf = Gtk.TextBuffer()
            tv = Gtk.TextView(buffer=self.buf, editable=False, monospace=True)
            tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            sw = Gtk.ScrolledWindow()
            sw.set_min_content_height(200)
            sw.add(tv)
            self.tv = tv
            root.pack_start(sw, True, True, 0)

            self.connect("delete-event", self.on_delete_event)
            self.connect("destroy", Gtk.main_quit)
            self.refresh()
            self.log("Pilih arsip tema (.tar/.zip) atau folder, lalu klik 'Pasang tema'.\n")
            self.log("Pasang hanya tema dari sumber tepercaya. Cadangan otomatis "
                     "dibuat sebelum setiap perubahan.\n")

        # -- tab urutan menu boot
        def build_order_tab(self):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_border_width(10)
            self.controls.append_page(box, Gtk.Label(label="Urutan menu boot"))
            info = Gtk.Label(xalign=0, wrap=True)
            info.set_text("Centang = tampil di menu GRUB. Hilangkan centang untuk "
                          "menyembunyikan entri (termasuk submenu seperti "
                          "\"Advanced options for Ubuntu\") — entri tidak dihapus, "
                          "centang lagi untuk menampilkannya kembali utuh. Klik "
                          "dua kali nama entri untuk mengganti namanya. Semua "
                          "perubahan reversibel dan bertahan setelah update "
                          "kernel. Entri paling atas menjadi default boot (bila "
                          "GRUB_DEFAULT=0). Entri penyelamat hotkey tidak bisa "
                          "disembunyikan/diganti nama. Cadangan dibuat otomatis "
                          "sebelum perubahan diterapkan.")
            box.pack_start(info, False, False, 0)
            # tampil, nama, jenis, key, nama asli, bisa diganti nama
            self.ostore = Gtk.ListStore(bool, str, str, str, str, bool)
            self.otree = Gtk.TreeView(model=self.ostore)
            cell = Gtk.CellRendererToggle()
            cell.connect("toggled", self.on_toggle_entry)
            self.otree.append_column(Gtk.TreeViewColumn("Tampil", cell, active=0))
            self.oname_cell = Gtk.CellRendererText()
            self.oname_cell.set_property("editable", True)
            self.oname_cell.connect("edited", self.on_name_edited)
            col = Gtk.TreeViewColumn("Nama entri (klik dua kali untuk "
                                     "ganti nama)", self.oname_cell,
                                     text=1, editable=5)
            col.set_expand(True)
            self.otree.append_column(col)
            self.otree.append_column(Gtk.TreeViewColumn("Jenis", Gtk.CellRendererText(), text=2))
            sw = Gtk.ScrolledWindow()
            sw.set_min_content_height(230)
            sw.add(self.otree)
            box.pack_start(sw, True, True, 0)
            self.ostatus = Gtk.Label(xalign=0)
            box.pack_start(self.ostatus, False, False, 0)
            r = Gtk.Box(spacing=6)
            for label, cb in (("▲ Naik", lambda *_: self.move_entry(-1)),
                              ("▼ Turun", lambda *_: self.move_entry(1)),
                              ("Jadikan utama", lambda *_: self.move_entry(0)),
                              ("Kembalikan nama asli",
                               lambda *_: self.on_restore_name()),
                              ("Muat ulang", lambda *_: self.load_entries(self.entries_need_root))):
                b = Gtk.Button(label=label)
                b.connect("clicked", cb)
                r.pack_start(b, False, False, 0)
            bres = Gtk.Button(label="Reset urutan")
            bres.connect("clicked", self.on_reset_order)
            bapp = Gtk.Button(label="Terapkan ke GRUB")
            bapp.get_style_context().add_class("suggested-action")
            bapp.connect("clicked", self.on_apply_order)
            r.pack_end(bapp, False, False, 0)
            r.pack_end(bres, False, False, 0)
            box.pack_start(r, False, False, 0)

        # -- tab cadangan
        def build_backup_tab(self):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_border_width(10)
            self.controls.append_page(box, Gtk.Label(label="Cadangan"))
            info = Gtk.Label(xalign=0, wrap=True)
            info.set_text("Cadangan otomatis dibuat sebelum setiap perubahan (maks. %d terbaru; "
                          "cadangan Awal & Manual tidak dihapus otomatis). Isinya: "
                          "/etc/default/grub, grub.cfg, folder tema, pengaturan urutan menu, "
                          "dan /etc/grub.d/40_custom (termasuk entri penyelamat). "
                          "Cadangan disimpan privat (hanya root yang bisa membaca)."
                          % MAX_AUTO_BACKUPS)
            box.pack_start(info, False, False, 0)
            self.bstore = Gtk.ListStore(str, str, str, str)  # id, waktu, jenis, keterangan
            self.btree = Gtk.TreeView(model=self.bstore)
            for i, t in ((1, "Waktu"), (2, "Jenis"), (3, "Keterangan")):
                self.btree.append_column(Gtk.TreeViewColumn(t, Gtk.CellRendererText(), text=i))
            sw = Gtk.ScrolledWindow()
            sw.set_min_content_height(230)
            sw.add(self.btree)
            box.pack_start(sw, True, True, 0)
            r = Gtk.Box(spacing=6)
            bn = Gtk.Button(label="Cadangkan sekarang")
            bn.connect("clicked", self.on_backup_now)
            br = Gtk.Button(label="Pulihkan yang dipilih")
            br.connect("clicked", self.on_restore)
            bd = Gtk.Button(label="Hapus")
            bd.connect("clicked", self.on_delete_backup)
            bz = Gtk.Button(label="Kembalikan ke bawaan")
            bz.get_style_context().add_class("destructive-action")
            bz.connect("clicked", self.on_reset)
            for b in (bn, br, bd):
                r.pack_start(b, False, False, 0)
            r.pack_end(bz, False, False, 0)
            box.pack_start(r, False, False, 0)
            r2 = Gtk.Box(spacing=6)
            bh = Gtk.Button(label="Hapus helper admin & hook apt")
            bh.connect("clicked", self.on_uninstall_helper)
            r2.pack_start(bh, False, False, 0)
            box.pack_start(r2, False, False, 0)

        # -- tab penyelamat
        def build_rescue_tab(self):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_border_width(10)
            self.controls.append_page(box, Gtk.Label(label="Penyelamat"))
            info = Gtk.Label(xalign=0, wrap=True)
            info.set_text(
                "Entri penyelamat di menu GRUB dengan tombol hotkey, "
                "supaya tidak perlu menghafal perintah saat boot "
                "bermasalah:\n"
                "• G — boot normal sampai desktop, tampilan polos tanpa "
                "tema (gfxpayload=text).\n"
                "• T — mode teks TTY anti-blank (nomodeset + "
                "multi-user.target), untuk diagnosis.\n"
                "• R — muat ulang menu GRUB.\n"
                "Tekan tombolnya saat menu/hitung mundur GRUB tampil "
                "(termasuk menu tersembunyi yang sedang hitung mundur). "
                "Bila sudah jatuh ke prompt grub>, hotkey tidak bekerja: "
                "cabut perangkat USB yang mengganggu (mis. adapter WiFi "
                "mode CD driver) atau ketik perintah configfile manual. "
                "Cadangan dibuat otomatis sebelum perubahan, dan entri "
                "penyelamat tidak bisa disembunyikan dari tab Urutan.")
            box.pack_start(info, False, False, 0)
            self.rescue_status = Gtk.Label(xalign=0, wrap=True)
            self.rescue_status.set_text("Status: membaca…")
            box.pack_start(self.rescue_status, False, False, 0)
            self.rescue_usb = Gtk.Label(xalign=0, wrap=True)
            box.pack_start(self.rescue_usb, False, False, 0)
            r = Gtk.Box(spacing=6)
            self.hotkey_entries = {}
            for role, label, default in (
                    ("g", "Hotkey G:", "g"), ("t", "Hotkey T:", "t"),
                    ("r", "Hotkey R:", "r")):
                r.pack_start(Gtk.Label(label=label), False, False, 0)
                entry = Gtk.Entry(width_chars=3)
                entry.set_max_length(1)
                entry.set_text(default)
                self.hotkey_entries[role] = entry
                r.pack_start(entry, False, False, 0)
            r.pack_start(Gtk.Label(
                label="(satu huruf/angka, berbeda, bukan e/c)"),
                False, False, 6)
            box.pack_start(r, False, False, 0)
            r = Gtk.Box(spacing=6)
            b_install = Gtk.Button(label="Pasang / Perbarui penyelamat")
            b_install.get_style_context().add_class("suggested-action")
            b_install.connect("clicked", self.on_rescue_install)
            b_remove = Gtk.Button(label="Hapus penyelamat")
            b_remove.connect("clicked", self.on_rescue_remove)
            b_reload = Gtk.Button(label="Muat ulang status")
            b_reload.connect("clicked", lambda *_: self.load_rescue())
            for b in (b_install, b_remove, b_reload):
                r.pack_start(b, False, False, 0)
            box.pack_start(r, False, False, 0)
            # Abaikan mode CD driver WiFi USB Realtek.
            self.usb_cd_enabled = False
            usb_info = Gtk.Label(xalign=0, wrap=True)
            usb_info.set_text(
                "Adapter WiFi USB Realtek tertentu muncul dulu sebagai "
                "CD berisi driver Windows, dan mode CD itu bisa membuat "
                "boot tertahan lama/blank. Tombol di bawah membuat "
                "Linux mengabaikan mode CD-nya saja (%s); adapter tetap "
                "beralih ke mode WiFi dan flashdisk lain tidak "
                "terpengaruh. Perlu restart agar terasa." % USB_CD_PARAM)
            box.pack_start(usb_info, False, False, 0)
            self.usb_cd_status = Gtk.Label(xalign=0, wrap=True)
            self.usb_cd_status.set_text(
                "Abaikan mode CD driver: membaca status…")
            box.pack_start(self.usb_cd_status, False, False, 0)
            r = Gtk.Box(spacing=6)
            self.btn_usb_cd = Gtk.Button(
                label="Abaikan mode CD driver WiFi USB")
            self.btn_usb_cd.connect("clicked", self.on_usb_cd_toggle)
            r.pack_start(self.btn_usb_cd, False, False, 0)
            box.pack_start(r, False, False, 0)

        def load_rescue(self):
            def done(data):
                if not data or "installed" not in data:
                    self.rescue_status.set_text(
                        "Status: belum terbaca. Klik 'Muat ulang status'.")
                    return
                det = data.get("detection") or {}
                if data.get("installed"):
                    keys = data.get("hotkeys") or {}
                    for role in ("g", "t", "r"):
                        if keys.get(role):
                            self.hotkey_entries[role].set_text(keys[role])
                    in_cfg = len(data.get("entries_in_cfg") or [])
                    text = ("Status: TERPASANG (G=%s, T=%s, R=%s), "
                            "%d/3 entri tampil di grub.cfg."
                            % (keys.get("g", "?"), keys.get("t", "?"),
                               keys.get("r", "?"), in_cfg))
                else:
                    text = "Status: belum terpasang."
                if det.get("supported"):
                    text += (" Deteksi: %s, kernel %s%s, /boot %s."
                             % (det.get("distro", "?"),
                                det.get("kernel", "?"),
                                " (eksplisit, bisa basi)"
                                if det.get("stale_risk") else "",
                                "terpisah" if det.get("boot_separate")
                                else "satu filesystem dengan root"))
                elif det.get("error"):
                    text += " Belum bisa dipasang otomatis: %s" \
                        % det["error"]
                self.rescue_status.set_text(text)
                usb = [d.get("name", "") for d in data.get("usb_devices", [])
                       if isinstance(d, dict) and d.get("driver_storage")]
                self.rescue_usb.set_text(
                    ("PERINGATAN USB: %s terdeteksi mode CD/driver "
                     "storage. Perangkat seperti ini bisa membuat boot "
                     "tertahan lama/blank; cabut sebelum boot dan colok "
                     "lagi setelah masuk desktop, atau aktifkan abaikan "
                     "mode CD driver di bawah." % ", ".join(usb))
                    if usb else "")
                usb_cd = data.get("usb_cd_ignore") or {}
                self.usb_cd_enabled = bool(usb_cd.get("enabled"))
                self.usb_cd_status.set_text(
                    "Abaikan mode CD driver: %s."
                    % ("AKTIF" if self.usb_cd_enabled else "tidak aktif"))
                self.btn_usb_cd.set_label(
                    "Matikan abaikan mode CD driver"
                    if self.usb_cd_enabled
                    else "Abaikan mode CD driver WiFi USB")
            self.run_json(["rescue-status"], False, done)

        def on_rescue_install(self, *_):
            keys = {role: self.hotkey_entries[role].get_text().strip().lower()
                    for role in ("g", "t", "r")}
            try:
                _validate_hotkeys(keys["g"], keys["t"], keys["r"])
            except Fail as e:
                self.log("%s\n" % e)
                return
            if self.confirm(
                    "Pasang/perbarui entri penyelamat hotkey "
                    "G=%s, T=%s, R=%s?\n\nBlok berpenanda ditulis ke "
                    "/etc/grub.d/40_custom (entri custom lain "
                    "dipertahankan), cadangan dibuat, lalu GRUB "
                    "diperbarui dan hasilnya diverifikasi. Kata sandi "
                    "admin akan diminta."
                    % (keys["g"], keys["t"], keys["r"])):
                self.start(["rescue-install",
                            "--hotkey-g", keys["g"],
                            "--hotkey-t", keys["t"],
                            "--hotkey-r", keys["r"]])

        def on_rescue_remove(self, *_):
            if self.confirm(
                    "Hapus entri penyelamat hotkey?\n\nHanya blok "
                    "penyelamat di /etc/grub.d/40_custom yang dihapus; "
                    "entri custom lain dipertahankan. Cadangan dibuat "
                    "dulu dan GRUB diperbarui."):
                self.start(["rescue-remove"])

        def on_usb_cd_toggle(self, *_):
            if self.usb_cd_enabled:
                if self.confirm(
                        "Matikan abaikan mode CD driver WiFi USB?\n\n"
                        "Parameter %s dihapus dari konfigurasi boot "
                        "(cadangan dibuat dulu, GRUB diperbarui). Mode "
                        "CD adapter akan dibaca lagi saat boot, jadi "
                        "boot bisa kembali tertahan. Perlu restart agar "
                        "terasa." % USB_CD_PARAM):
                    self.start(["usb-cd-ignore", "--off"])
            else:
                if self.confirm(
                        "Abaikan mode CD driver WiFi USB?\n\n"
                        "Hanya mode CD/storage adapter Realtek yang "
                        "diabaikan (%s); adapter tetap beralih ke mode "
                        "WiFi dan flashdisk lain tidak terpengaruh. "
                        "Cadangan dibuat dulu, GRUB diperbarui, dan "
                        "hasilnya diverifikasi. Kata sandi admin akan "
                        "diminta. Perlu restart agar terasa: uji dengan "
                        "adapter tercolok, login seharusnya tidak "
                        "tertahan dan WiFi muncul setelah beralih mode."
                        % USB_CD_PARAM):
                    self.start(["usb-cd-ignore"])

        # -- tab pembaruan
        def build_update_tab(self):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_border_width(10)
            self.controls.append_page(box, Gtk.Label(label="Pembaruan"))
            info = Gtk.Label(xalign=0, wrap=True)
            info.set_text(
                "Versi sekarang: %s\n"
                "Pembaruan diperiksa ke GitHub Releases hanya saat "
                "tombol di bawah ditekan (tidak ada cek otomatis saat "
                "aplikasi dibuka, jadi hemat data). Unduhan berupa "
                "AppImage utuh (bukan delta) dan hanya dipasang bila "
                "SHA-256-nya cocok dengan rilis resmi. Yang diganti "
                "hanya berkas AppImage milik Anda (cadangan versi lama "
                "disimpan di sampingnya); helper admin root diperbarui "
                "pada aksi admin berikutnya dengan autentikasi seperti "
                "biasa." % VERSION)
            box.pack_start(info, False, False, 0)
            self.update_status = Gtk.Label(xalign=0, wrap=True)
            self.update_status.set_text(
                "Belum diperiksa. Tekan 'Periksa pembaruan'.")
            box.pack_start(self.update_status, False, False, 0)
            self.update_notes = Gtk.Label(xalign=0, wrap=True)
            box.pack_start(self.update_notes, False, False, 0)
            r = Gtk.Box(spacing=6)
            b_check = Gtk.Button(label="Periksa pembaruan")
            b_check.connect("clicked", self.on_update_check)
            self.btn_update_download = Gtk.Button(
                label="Unduh & perbarui")
            self.btn_update_download.get_style_context().add_class(
                "suggested-action")
            self.btn_update_download.set_sensitive(False)
            self.btn_update_download.connect(
                "clicked", self.on_update_download)
            self.btn_update_restart = Gtk.Button(
                label="Mulai ulang dengan versi baru")
            self.btn_update_restart.set_sensitive(False)
            self.btn_update_restart.connect(
                "clicked", self.on_update_restart)
            for b in (b_check, self.btn_update_download,
                      self.btn_update_restart):
                r.pack_start(b, False, False, 0)
            box.pack_start(r, False, False, 0)

        def on_update_check(self, *_):
            self.update_status.set_text("Memeriksa pembaruan…")
            self.btn_update_download.set_sensitive(False)

            def done(data):
                if not data or "current" not in data:
                    # Tampilkan penyebab asli bila ada; jangan tutupi
                    # dengan pesan generik "periksa koneksi".
                    detail = ""
                    if isinstance(data, dict) and data.get("error"):
                        detail = _sanitize_notes(
                            str(data["error"]))[:400]
                    self.update_status.set_text(
                        detail or
                        "Pemeriksaan pembaruan tidak menghasilkan "
                        "jawaban (proses pemeriksa gagal atau "
                        "kehabisan waktu). Coba lagi; bila berulang, "
                        "jalankan perintah update-check dari terminal "
                        "untuk melihat penyebabnya.")
                    return
                if data.get("available"):
                    self.update_status.set_text(
                        "Versi baru %s tersedia (unduhan penuh %s). "
                        "Versi sekarang %s."
                        % (data.get("latest"),
                           _size_text(data.get("size")),
                           data.get("current")))
                    self.btn_update_download.set_sensitive(
                        bool(data.get("can_install")))
                    if not data.get("can_install") and data.get("error"):
                        self.update_status.set_text(
                            self.update_status.get_text() + " "
                            + str(data["error"]))
                elif data.get("error"):
                    self.update_status.set_text(str(data["error"]))
                else:
                    self.update_status.set_text(
                        "Sudah versi terbaru (%s)." % data.get("current"))
                self.update_notes.set_text(
                    ("Catatan rilis:\n" + str(data["notes"]))
                    if data.get("notes") else "")
            self.run_json(["update-check"], False, done, timeout=90)

        def on_update_download(self, *_):
            if not self.confirm(
                    "Unduh & pasang pembaruan sekarang?\n\nAppImage "
                    "baru diunduh utuh, SHA-256 diverifikasi, lalu "
                    "berkas AppImage Anda diganti (cadangan versi lama "
                    "disimpan di sampingnya). Tanpa kata sandi admin."):
                return
            self.btn_update_download.set_sensitive(False)

            def done(rc):
                if rc == 0:
                    self.update_status.set_text(
                        "Pembaruan terpasang. Mulai ulang aplikasi "
                        "untuk memakai versi baru.")
                    self.btn_update_restart.set_sensitive(True)
                else:
                    self.update_status.set_text(
                        "Pembaruan gagal; versi lama tetap utuh. "
                        "Lihat catatan di bawah.")
            self.start_user(["update", "--yes"], done)

        def on_update_restart(self, *_):
            appimage = _appimage_path()
            if appimage:
                try:
                    os.execv(appimage, [appimage])
                except OSError as e:
                    self.log("Tidak dapat memulai ulang: %s\n" % e)
            else:
                self.log("AppImage baru ada di folder Downloads; "
                         "jalankan berkas itu untuk versi baru.\n")


        # -- helpers
        def on_delete_event(self, *_):
            if self.busy:
                self.log("Operasi admin sedang berjalan; tunggu sampai selesai "
                         "sebelum menutup jendela.\n")
                return True  # jangan tutup di tengah operasi root
            return False

        def on_toggle_entry(self, _cell, path):
            row = self.ostore[path]
            if row[3] in RESCUE_IDS:
                row[0] = True
                self.ostatus.set_text(
                    "Entri penyelamat tidak bisa disembunyikan agar "
                    "hotkey tetap bisa dipakai.")
                return
            row[0] = not row[0]

        def on_name_edited(self, _cell, path, new_text):
            row = self.ostore[path]
            if row[3] in RESCUE_IDS:
                self.ostatus.set_text(
                    "Entri penyelamat tidak bisa diganti nama "
                    "(judulnya memuat petunjuk hotkey).")
                return
            name = _valid_new_name(new_text)
            if name is None:
                self.ostatus.set_text(
                    "Nama tidak valid: harus 1-120 karakter, tanpa "
                    "tanda kutip, $, `, \\, atau baris baru.")
                return
            row[1] = name
            self.ostatus.set_text(
                "Nama akan diganti saat 'Terapkan ke GRUB' ditekan."
                if name != row[4] else
                "Nama kembali ke nama asli saat 'Terapkan ke GRUB' "
                "ditekan.")

        def on_restore_name(self, *_):
            try:
                model, it = self.otree.get_selection().get_selected()
            except (TypeError, ValueError):
                model, it = self.ostore, None
            if not it:
                self.ostatus.set_text(
                    "Pilih dulu entri yang namanya mau dikembalikan.")
                return
            row = model[it]
            if row[3] in RESCUE_IDS:
                self.ostatus.set_text(
                    "Entri penyelamat tidak bisa diganti nama.")
                return
            row[1] = row[4]
            self.ostatus.set_text(
                "Nama asli akan kembali saat 'Terapkan ke GRUB' "
                "ditekan.")

        def run_json(self, argv, root, cb, timeout=30):
            def work():
                # Nama berbeda dari parameter timeout: menugaskan
                # 'timeout' di cabang root membuat Python menganggapnya
                # variabel lokal work() dan jalur non-root crash
                # UnboundLocalError (bug 1.2.1, tab Pembaruan).
                eff_timeout = timeout
                try:
                    if root:
                        cmd = _privileged_command(argv, script)
                        if not cmd:
                            raise Fail("pkexec tidak ditemukan")
                        # Baca-saja: jangan pasang helper hanya untuk membaca.
                        if "__helper-run" in cmd:
                            pkexec = _pkexec_path()
                            appimage = _appimage_path()
                            if appimage:
                                cmd = [pkexec, appimage] + argv
                            else:
                                python = "/usr/bin/python3" \
                                    if os.path.isfile("/usr/bin/python3") \
                                    else sys.executable
                                cmd = [pkexec, python, script] + argv
                        eff_timeout = 300  # beri waktu mengetik kata sandi
                    else:
                        cmd = [sys.executable, script] + argv
                    r = subprocess.run(cmd, capture_output=True, text=True,
                                       errors="replace",
                                       timeout=eff_timeout)
                    data = _parse_json_output(r.stdout)
                    if data is None and (r.stderr or "").strip():
                        data = {"error": _sanitize_notes(
                            r.stderr.strip().splitlines()[-1])[:400]}
                except Exception as e:
                    data = {"error": _sanitize_notes(
                        "%s: %s" % (type(e).__name__, e))[:400]}
                GLib.idle_add(cb, data)
            threading.Thread(target=work, daemon=True).start()

        def load_entries(self, root=False):
            if root and not _pkexec_path():
                self.ostatus.set_text("pkexec tidak ditemukan.")
                return

            def done(data):
                if not data or "entries" not in data:
                    self.entries_need_root = True
                    if len(self.ostore):
                        self.ostatus.set_text(
                            "Daftar lama ditampilkan. Klik 'Muat ulang' untuk "
                            "membaca ulang (minta hak admin).")
                    else:
                        self.ostatus.set_text(
                            (data or {}).get("error") or
                            "Daftar belum terbaca. Klik 'Muat ulang' (minta hak admin).")
                    return
                self.entries_need_root = False
                self.ostore.clear()
                for e in data["entries"]:
                    if isinstance(e, dict) and isinstance(e.get("key"), str):
                        title = str(e.get("title", e["key"]))
                        self.ostore.append([
                            not e.get("hidden"), title,
                            "Submenu" if e.get("type") == "submenu" else "Entri",
                            e["key"],
                            str(e.get("original_title", title)),
                            e["key"] not in RESCUE_IDS])
                self.ostatus.set_text("%d entri." % len(self.ostore))
            self.run_json(["entries"], root, done)

        def load_backups(self):
            kinds = {"auto": "Otomatis", "manual": "Manual",
                     "original": "Awal (sebelum aplikasi ini)"}

            def done(data):
                self.bstore.clear()
                for b in (data or {}).get("backups", []):
                    if isinstance(b, dict) and isinstance(b.get("id"), str):
                        self.bstore.append([b["id"], str(b.get("time", b["id"])),
                                            kinds.get(b.get("kind"), "-"),
                                            str(b.get("reason", ""))])
            self.run_json(["backups"], False, done)

        def selected_backup(self):
            model, it = self.btree.get_selection().get_selected()
            if not it:
                self.log("Pilih cadangan dulu di daftar.\n")
                return None
            return model[it][0]

        def move_entry(self, d):
            model, it = self.otree.get_selection().get_selected()
            if not it:
                return
            if d == 0:
                model.move_after(it, None)
            elif d < 0:
                prev = model.iter_previous(it)
                if prev:
                    model.swap(it, prev)
            else:
                nxt = model.iter_next(it)
                if nxt:
                    model.swap(it, nxt)
            self.otree.get_selection().select_iter(it)

        def log(self, text):
            if self.buf.get_char_count() > 200000:
                start = self.buf.get_start_iter()
                mid = self.buf.get_iter_at_offset(100000)
                self.buf.delete(start, mid)
            self.buf.insert(self.buf.get_end_iter(), text)
            mark = self.buf.create_mark(None, self.buf.get_end_iter(), False)
            self.tv.scroll_to_mark(mark, 0, False, 0, 0)
            self.buf.delete_mark(mark)

        def confirm(self, text):
            d = Gtk.MessageDialog(transient_for=self, modal=True,
                                  message_type=Gtk.MessageType.QUESTION,
                                  buttons=Gtk.ButtonsType.OK_CANCEL, text=text)
            d.set_default_response(Gtk.ResponseType.CANCEL)
            ok = d.run() == Gtk.ResponseType.OK
            d.destroy()
            return ok

        def pick(self, folder):
            act = Gtk.FileChooserAction.SELECT_FOLDER if folder else Gtk.FileChooserAction.OPEN
            d = Gtk.FileChooserDialog(title="Pilih folder tema" if folder else "Pilih arsip tema",
                                      parent=self, action=act)
            d.add_buttons("Batal", Gtk.ResponseType.CANCEL, "Pilih", Gtk.ResponseType.OK)
            if not folder:
                flt = Gtk.FileFilter()
                flt.set_name("Arsip tema")
                for e in ("*.tar", "*.tar.gz", "*.tgz", "*.tar.xz", "*.tar.bz2", "*.zip"):
                    flt.add_pattern(e)
                d.add_filter(flt)
                semua = Gtk.FileFilter()
                semua.set_name("Semua berkas")
                semua.add_pattern("*")
                d.add_filter(semua)
            if d.run() == Gtk.ResponseType.OK:
                self.set_source(d.get_filename())
            d.destroy()

        def set_source(self, path):
            self.source = path
            self.src_entry.set_text(path)
            self.name_entry.set_text(name_from_path(path))
            self.preview.clear()
            self.preview_token += 1
            token = self.preview_token

            def work():
                try:
                    data = preview_bytes(path)
                except Exception:
                    data = None
                GLib.idle_add(self._show_preview, token, data)
            threading.Thread(target=work, daemon=True).start()

        def _show_preview(self, token, data):
            if token != self.preview_token:
                return
            if not data:
                self.log("Peringatan: theme.txt tidak ditemukan / pratinjau "
                         "tidak tersedia.\n")
                return
            try:
                ld = GdkPixbuf.PixbufLoader()

                def on_size_prepared(loader, width, height):
                    # Batasi ukuran dekode agar gambar raksasa tidak
                    # menghabiskan memori.
                    scale = min(1.0, 1280.0 / max(1, width),
                                720.0 / max(1, height))
                    if scale < 1.0:
                        loader.set_size(max(1, int(width * scale)),
                                        max(1, int(height * scale)))
                ld.connect("size-prepared", on_size_prepared)
                ld.write(data)
                ld.close()
                pb = ld.get_pixbuf()
                if not pb:
                    raise ValueError("gambar tidak terbaca")
                scale = min(640.0 / max(1, pb.get_width()),
                            220.0 / max(1, pb.get_height()))
                w = max(1, int(pb.get_width() * scale))
                h = max(1, int(pb.get_height() * scale))
                self.preview.set_from_pixbuf(
                    pb.scale_simple(w, h, GdkPixbuf.InterpType.BILINEAR))
            except Exception:
                self.log("Pratinjau gambar tidak dapat ditampilkan.\n")

        def refresh(self):
            # Tanpa prompt admin otomatis: daftar entri dibaca biasa dulu;
            # prompt hanya bila pengguna mengklik Muat ulang.
            self.load_entries(False)
            self.load_backups()
            self.load_rescue()
            # Pembaruan TIDAK diperiksa otomatis di sini (hemat data);
            # hanya tombol di tab Pembaruan yang memeriksanya.

            def done(info):
                self.combo.remove_all()
                if not info or "themes" not in info:
                    self.status.set_text("Tidak dapat membaca daftar tema.")
                    return
                for n in info["themes"]:
                    self.combo.append_text(str(n))
                if info.get("active") in info["themes"]:
                    self.combo.set_active(info["themes"].index(info["active"]))
                elif info["themes"]:
                    self.combo.set_active(0)
                self.status.set_text("Tema aktif: %s    (folder: %s)" %
                                     (info.get("active") or "— tidak ada —",
                                      info.get("dir", "")))
            self.run_json(["list"], False, done)

        def start(self, argv, already_busy=False):
            if self.busy and not already_busy:
                return
            cmd = _privileged_command(argv, script)
            if not cmd:
                self.busy = False
                self.controls.set_sensitive(True)
                self.log("pkexec tidak ditemukan. Jalankan lewat terminal "
                         "dengan sudo.\n")
                return
            self.busy = True
            self.controls.set_sensitive(False)
            self.log("\n" + "=" * 50 + "\n")

            def work():
                try:
                    p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True,
                                         errors="replace", bufsize=1)
                    timer = threading.Timer(900, p.kill)
                    timer.daemon = True
                    timer.start()
                    try:
                        for line in p.stdout:
                            GLib.idle_add(self.log, line[:4000])
                        rc = p.wait()
                    finally:
                        timer.cancel()
                        if p.stdout:
                            p.stdout.close()
                except Exception as e:
                    GLib.idle_add(self.log, "%s\n" % e)
                    rc = 1
                GLib.idle_add(self.finish, rc)

            threading.Thread(target=work, daemon=True).start()

        def start_user(self, argv, on_done=None):
            """Jalankan perintah sebagai pengguna biasa (pembaruan
            aplikasi; TIDAK pernah lewat pkexec/helper)."""
            if self.busy:
                return
            self.busy = True
            self.controls.set_sensitive(False)
            self.log("\n" + "=" * 50 + "\n")
            cmd = [sys.executable, script] + list(argv)

            def work():
                try:
                    p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True,
                                         errors="replace", bufsize=1)
                    timer = threading.Timer(600, p.kill)
                    timer.daemon = True
                    timer.start()
                    try:
                        for line in p.stdout:
                            GLib.idle_add(self.log, line[:4000])
                        rc = p.wait()
                    finally:
                        timer.cancel()
                        if p.stdout:
                            p.stdout.close()
                except Exception as e:
                    GLib.idle_add(self.log, "%s\n" % e)
                    rc = 1
                GLib.idle_add(self.finish_user, rc, on_done)

            threading.Thread(target=work, daemon=True).start()

        def finish_user(self, rc, on_done):
            self.busy = False
            self.controls.set_sensitive(True)
            if rc != 0:
                self.log("\nGAGAL (kode %d).\n" % rc)
            if on_done:
                on_done(rc)
            self.refresh()

        def _extract_failed(self, msg):
            self.busy = False
            self.controls.set_sensitive(True)
            self.log("GAGAL: %s\nTidak ada yang diubah.\n" % msg)

        def finish(self, rc):
            self.busy = False
            self.controls.set_sensitive(True)
            if self.cleanup_temp:
                shutil.rmtree(self.cleanup_temp, ignore_errors=True)
                self.cleanup_temp = None
            if rc in (126, 127):
                self.log("Autentikasi dibatalkan.\n")
            elif rc != 0:
                self.log("\nGAGAL (kode %d). Cadangan otomatis tersedia di "
                         "tab 'Cadangan'.\n" % rc)
            self.refresh()

        # -- aksi
        def on_install(self, *_):
            if not self.source or self.busy:
                if not self.source:
                    self.log("Pilih arsip atau folder tema dulu.\n")
                return
            name = safe_name(self.name_entry.get_text().strip() or name_from_path(self.source))
            gfx = self.gfx_entry.get_text().strip()
            if gfx and not GFX_RE.match(gfx):
                self.log("Resolusi tidak valid. Contoh: 1920x1080\n")
                return
            if not self.confirm(
                    "Pasang tema '%s'?\n\n/etc/default/grub akan diubah "
                    "(dengan cadangan otomatis) dan GRUB diperbarui. "
                    "Kata sandi admin akan diminta." % name):
                return
            if os.path.isdir(self.source):
                argv = ["install", self.source, "--name", name]
                if gfx:
                    argv += ["--gfxmode", gfx]
                self.start(argv)
                return
            # Arsip diekstrak & divalidasi sebagai pengguna biasa dulu, jadi
            # parser arsip dari internet tidak berjalan sebagai root. Proses
            # admin hanya menyalin folder hasil ekstrak yang sudah bersih.
            self.busy = True
            self.controls.set_sensitive(False)
            self.log("\nMengekstrak arsip sebagai pengguna biasa...\n")
            source = self.source

            def work():
                tmp = None
                try:
                    tmp = tempfile.mkdtemp(prefix="gti-extract-")
                    skipped = extract_archive(source, tmp)
                    roots = find_theme_roots(tmp)
                    if not roots:
                        raise Fail("theme.txt tidak ditemukan. Ini bukan "
                                   "tema GRUB yang valid.")
                    if len(roots) > 1:
                        raise Fail("Arsip berisi %d tema sejajar. Ekstrak "
                                   "dulu, lalu pilih folder variannya."
                                   % len(roots))
                    _validate_theme_assets(roots[0])
                    argv = ["install", roots[0], "--name", name,
                            "--cleanup-temp", tmp]
                    if gfx:
                        argv += ["--gfxmode", gfx]
                    if skipped:
                        GLib.idle_add(self.log, "%d anggota arsip dilewati "
                                      "(symlink/berkas khusus).\n" % skipped)
                    self.cleanup_temp = tmp
                    tmp = None
                    GLib.idle_add(self.start, argv, True)
                except Exception as e:
                    if tmp:
                        shutil.rmtree(tmp, ignore_errors=True)
                    GLib.idle_add(self._extract_failed, str(e))
            threading.Thread(target=work, daemon=True).start()

        def on_remove(self, *_):
            name = self.combo.get_active_text()
            if name and self.confirm("Hapus tema '%s'?" % name):
                self.start(["remove", name])

        def on_disable(self, *_):
            if self.confirm("Nonaktifkan tema? GRUB kembali ke tampilan bawaan "
                            "(file tema tidak dihapus)."):
                self.start(["disable"])

        def on_apply_order(self, *_):
            order = [r[3] for r in self.ostore]
            hidden = [r[3] for r in self.ostore if not r[0]]
            renames = {}
            for r in self.ostore:
                if r[3] in RESCUE_IDS or r[1] == r[4]:
                    continue
                name = _valid_new_name(r[1])
                if name is None:
                    self.ostatus.set_text(
                        "Nama entri '%s' tidak valid: harus 1-120 "
                        "karakter, tanpa tanda kutip, $, `, \\, atau "
                        "baris baru." % r[4])
                    return
                renames[r[3]] = name
            if not order:
                self.log("Daftar entri kosong. Klik 'Muat ulang'.\n")
            elif len(hidden) == len(order):
                self.log("Minimal satu entri harus tampil.\n")
            elif self.confirm("Terapkan urutan, penyembunyian & ganti nama menu?\n\n"
                              "Entri yang tidak dicentang disembunyikan "
                              "(tidak dihapus; centang lagi untuk "
                              "menampilkannya kembali). grub.cfg akan "
                              "dibuat ulang (dengan cadangan otomatis)."):
                self.start(["set-order", "--data",
                            json.dumps({"order": order, "hidden": hidden,
                                        "renames": renames})])

        def on_reset_order(self, *_):
            if self.confirm("Kembalikan urutan menu ke bawaan, tampilkan semua "
                            "entri, dan kembalikan semua nama ke nama asli?"):
                self.start(["reset-order"])

        def on_backup_now(self, *_):
            self.start(["backup", "--note", "cadangan manual"])

        def on_restore(self, *_):
            bid = self.selected_backup()
            if bid and self.confirm(
                    "Pulihkan cadangan %s?\n\n/etc/default/grub, folder tema, "
                    "pengaturan menu, dan 40_custom (termasuk entri penyelamat) "
                    "dikembalikan lalu GRUB diperbarui. Kondisi saat ini "
                    "dicadangkan dulu." % bid):
                self.start(["restore", bid])

        def on_delete_backup(self, *_):
            bid = self.selected_backup()
            if bid and self.confirm("Hapus cadangan %s?" % bid):
                self.start(["delete-backup", bid])

        def on_reset(self, *_):
            if self.confirm("Kembalikan GRUB ke tampilan bawaan?\n\nTema dinonaktifkan, "
                            "pengaturan urutan/sembunyi/ganti nama menu dihapus "
                            "(semua entri tampil lagi dengan nama asli), dan entri "
                            "penyelamat hotkey juga dihapus (file tema dan entri "
                            "custom lain tidak dihapus). Abaikan mode CD "
                            "driver WiFi USB tidak ikut dimatikan. Kondisi "
                            "saat ini dicadangkan dulu."):
                self.start(["reset"])

        def on_uninstall_helper(self, *_):
            if self.confirm(
                    "Hapus helper admin, kebijakan polkit, dan hook apt?\n\n"
                    "Tema, cadangan, pengaturan urutan menu, dan entri "
                    "penyelamat tidak dihapus, tetapi urutan menu dan "
                    "penyelamat tidak lagi dijaga otomatis setelah update "
                    "kernel. Aksi admin berikutnya akan memasang helper lagi."):
                self.start(["uninstall-helper"])

    Win().show_all()
    Gtk.main()
    return 0


# ----------------------------------------------------------------------- main
# Perintah yang butuh root (whitelist __helper-run otomatis dari sini).
# rescue-status/update-check/update TIDAK di sini: update justru menolak
# root dan tidak pernah dijalankan lewat pkexec/helper.
ROOT_CMDS = ("install", "remove", "disable", "backup", "restore",
             "delete-backup", "reset", "set-order", "reset-order", "reapply",
             "install-helper", "uninstall-helper",
             "rescue-install", "rescue-remove", "usb-cd-ignore")


def _build_parser():
    ap = argparse.ArgumentParser(
        description="%s %s — pasang tema GRUB, atur urutan menu boot, "
                    "entri penyelamat hotkey, dengan cadangan otomatis."
                    % (APP, VERSION),
        allow_abbrev=False)
    ap.add_argument("--version", action="version",
                    version="%s %s" % (APP, VERSION))
    sub = ap.add_subparsers(dest="cmd", metavar="{install,list,remove,disable,backup,backups,restore,delete-backup,reset,entries,set-order,reset-order,reapply,rescue-status,rescue-install,rescue-remove,usb-cd-ignore,update-check,update,install-helper,uninstall-helper,gui}")
    i = sub.add_parser("install", help="pasang tema dari arsip/folder")
    i.add_argument("source")
    i.add_argument("--name", help="nama folder tema (default: nama arsip)")
    i.add_argument("--gfxmode", help="mis. 1920x1080 (opsional)")
    i.add_argument("--no-update", action="store_true",
                   help="jangan jalankan update-grub")
    i.add_argument("--cleanup-temp", help=argparse.SUPPRESS)
    sub.add_parser("list", help="daftar tema terpasang (JSON)")
    r = sub.add_parser("remove", help="hapus tema terpasang")
    r.add_argument("name")
    sub.add_parser("disable", help="nonaktifkan GRUB_THEME")
    b = sub.add_parser("backup", help="buat cadangan manual")
    b.add_argument("--note", help="keterangan cadangan")
    sub.add_parser("backups", help="daftar cadangan (JSON)")
    rs = sub.add_parser("restore", help="pulihkan cadangan")
    rs.add_argument("id")
    db = sub.add_parser("delete-backup", help="hapus cadangan")
    db.add_argument("id")
    sub.add_parser("reset", help="kembalikan GRUB ke bawaan (tema off + urutan menu default)")
    sub.add_parser("entries", help="daftar entri menu boot (JSON)")
    so = sub.add_parser("set-order", help="atur urutan/sembunyi/ganti nama entri menu")
    so.add_argument("--data", required=True,
                    help='JSON: {"order":[...],"hidden":[...]}')
    sub.add_parser("reset-order", help="hapus pengaturan urutan/sembunyi/ganti nama menu")
    ra = sub.add_parser("reapply", help="terapkan ulang pengaturan menu ke grub.cfg")
    ra.add_argument("--if-changed", action="store_true")
    sub.add_parser("rescue-status",
                   help="status entri penyelamat hotkey (JSON, tanpa root)")
    ri = sub.add_parser("rescue-install",
                        help="pasang/perbarui entri penyelamat hotkey G/T/R")
    ri.add_argument("--hotkey-g", default="g",
                    help="hotkey boot normal polos (default g)")
    ri.add_argument("--hotkey-t", default="t",
                    help="hotkey mode teks anti-blank (default t)")
    ri.add_argument("--hotkey-r", default="r",
                    help="hotkey muat ulang menu GRUB (default r)")
    sub.add_parser("rescue-remove", help="hapus entri penyelamat hotkey")
    uc = sub.add_parser(
        "usb-cd-ignore",
        help="abaikan mode CD driver WiFi USB Realtek saat boot")
    uc.add_argument("--off", action="store_true",
                    help="matikan abaikan mode CD driver")
    sub.add_parser("update-check",
                   help="periksa pembaruan aplikasi di GitHub Releases (JSON)")
    up = sub.add_parser("update",
                        help="unduh & pasang pembaruan aplikasi (pengguna biasa)")
    up.add_argument("--yes", action="store_true",
                    help="tanpa konfirmasi terminal")
    sub.add_parser("install-helper",
                   help="pasang helper admin milik root + kebijakan polkit")
    sub.add_parser("uninstall-helper",
                   help="hapus helper admin, kebijakan polkit, dan hook apt")
    hr = sub.add_parser("__helper-run")
    hr.add_argument("data")
    sub._choices_actions = [c for c in sub._choices_actions
                            if c.dest != "__helper-run"]
    sub.add_parser("gui", help="buka antarmuka grafis (default)")
    return ap


def _dispatch(a):
    if a.cmd == "__helper-run":
        # Dipakai GUI/elevasi saat helper belum terpasang: pasang helper
        # root-owned dalam autentikasi yang sama, lalu jalankan perintahnya.
        need_root()
        try:
            argv = json.loads(a.data)
        except ValueError:
            raise Fail("Data perintah tidak valid.")
        if (not isinstance(argv, list) or not argv
                or not all(isinstance(x, str) for x in argv)
                or argv[0] not in ROOT_CMDS):
            raise Fail("Perintah tidak valid.")
        install_helper()
        return main(argv)
    {"install": cmd_install, "remove": cmd_remove, "disable": cmd_disable,
     "list": cmd_list, "backup": cmd_backup, "backups": cmd_backups,
     "restore": cmd_restore, "delete-backup": cmd_delete_backup,
     "reset": cmd_reset, "entries": cmd_entries, "set-order": cmd_set_order,
     "reset-order": cmd_reset_order, "reapply": cmd_reapply,
     "rescue-status": cmd_rescue_status,
     "rescue-install": cmd_rescue_install,
     "rescue-remove": cmd_rescue_remove,
     "usb-cd-ignore": cmd_usb_cd_ignore,
     "update-check": cmd_update_check, "update": cmd_update,
     "install-helper": cmd_install_helper,
     "uninstall-helper": cmd_uninstall_helper}[a.cmd](a)
    return 0


def _prepare_install_argv(a):
    """Argumen install untuk proses admin. Arsip diekstrak sebagai pengguna
    biasa dulu (parser arsip tidak berjalan sebagai root)."""
    source = os.path.abspath(a.source)
    if os.path.isdir(source):
        argv = ["install", source]
        if a.name:
            argv += ["--name", a.name]
    elif os.path.isfile(source):
        tmp = tempfile.mkdtemp(prefix="gti-extract-")
        try:
            extract_archive(source, tmp)
            roots = find_theme_roots(tmp)
            if not roots:
                raise Fail("theme.txt tidak ditemukan. Ini bukan tema GRUB "
                           "yang valid.")
            if len(roots) > 1:
                raise Fail("Arsip berisi %d tema sejajar. Ekstrak dulu, lalu "
                           "pilih folder variannya." % len(roots))
            _validate_theme_assets(roots[0])
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        argv = ["install", roots[0], "--name",
                safe_name(a.name) if a.name else name_from_path(source),
                "--cleanup-temp", tmp]
    else:
        raise Fail("Sumber tidak ditemukan: %s" % a.source)
    if a.gfxmode:
        argv += ["--gfxmode", a.gfxmode]
    if a.no_update:
        argv.append("--no-update")
    return argv


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    a = _build_parser().parse_args(argv)

    if a.cmd in (None, "gui"):
        return run_gui()

    if a.cmd in ROOT_CMDS and os.geteuid() != 0:
        try:
            cmd_argv = _prepare_install_argv(a) if a.cmd == "install" else argv
        except (Fail, OSError) as e:
            out("GAGAL: %s" % e)
            return 1
        if sys.stdin.isatty():
            sudo = _sudo_path()
            if not sudo:
                out("GAGAL: sudo tidak ditemukan. Jalankan sebagai root.")
                return 1
            appimage = _appimage_path()
            if appimage:
                cmd = [sudo, appimage] + cmd_argv
            else:
                python = "/usr/bin/python3" \
                    if os.path.isfile("/usr/bin/python3") else sys.executable
                cmd = [sudo, python, os.path.abspath(__file__)] + cmd_argv
        else:
            cmd = _privileged_command(cmd_argv)
            if not cmd:
                out("GAGAL: pkexec tidak ditemukan. Jalankan lewat terminal "
                    "dengan sudo.")
                return 1
        try:
            os.execv(cmd[0], cmd)
        except OSError as e:
            out("GAGAL: tidak dapat menjalankan %s: %s" % (cmd[0], e))
            return 1

    try:
        return _dispatch(a)
    except (Fail, OSError) as e:
        out("GAGAL: %s" % e)
        return 1
    except KeyboardInterrupt:
        out("Dibatalkan.")
        return 130
    except BrokenPipeError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
