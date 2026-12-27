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
  * Urutan & penyembunyian entri menu boot (seperti Grub Customizer).
  * Cadangan otomatis sebelum setiap perubahan (/var/backups/grub-theme-installer),
    pemulihan cadangan, dan reset ke tampilan bawaan.

  python3 grub-theme-installer.py entries | set-order --data JSON | reset-order | reapply
  python3 grub-theme-installer.py backup | backups | restore ID | delete-backup ID | reset

Versi AppImage menjalankan perintah admin dengan memanggil berkas AppImage
itu sendiri lewat pkexec (bukan berkas di mount FUSE sementara), karena mount
AppImage milik pengguna biasa dan belum tentu bisa dibaca proses root.
"""
import argparse
import hashlib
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
import zipfile

APP = "Pemasang Tema GRUB"
VERSION = "1.0.1"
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
            "has_themes": bool(m.get("has_themes"))}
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
                          (STATE_FILE, "boot-order.json")):
            if os.path.isfile(src):
                _backup_copy(src, os.path.join(d, name))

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
                "reason": reason, "has_themes": has_themes, "version": VERSION}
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


# ---------------------------------------- urutan & penyembunyian entri menu
def _clean_state(d):
    """Validasi isi pengaturan urutan menu dari berkas JSON mana pun."""
    st = {"order": [], "hidden": [], "titles": {}, "cfg_sha": ""}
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
    return bool(st["order"] or st["hidden"])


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
    title = " / ".join(titles[:2]) if is_if else titles[0]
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
            "key": m.group(1) if m else "t:" + title}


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


def apply_state(text, st):
    """Kembalikan teks grub.cfg dengan urutan & penyembunyian sesuai st."""
    segs = parse_cfg(text)
    ents = [v for k, v in segs if k == "entry"]
    if not ents:
        raise Fail("Tidak ada entri menu di grub.cfg.")
    by = {e["key"]: e for e in ents}
    in_order = set(st["order"])
    hidden = set(st["hidden"])
    ordered = [by[k] for k in dict.fromkeys(st["order"]) if k in by]
    ordered += [e for e in ents if e["key"] not in in_order]
    vis = [e for e in ordered if e["key"] not in hidden]
    if not vis:
        raise Fail("Semua entri disembunyikan. Minimal satu entri harus tampil.")
    it = iter(vis)
    parts = []
    for kind, val in segs:  # entri mengisi "slot" aslinya sesuai urutan baru
        if kind == "text":
            parts.append(val)
        else:
            nxt = next(it, None)
            parts.append(nxt["text"] if nxt else "")
    new = "".join(parts)
    again = sorted(v["text"] for k, v in parse_cfg(new) if k == "entry")
    if again != sorted(e["text"] for e in vis):
        raise Fail("Verifikasi hasil gagal; grub.cfg tidak diubah.")
    keep = {e["key"] for e in ents} | hidden
    st["titles"] = {k: v for k, v in st["titles"].items() if k in keep}
    st["titles"].update({e["key"]: e["title"] for e in ents})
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


def sync_hook(custom):
    """Pasang/hapus hook apt agar pengaturan menu diterapkan ulang setelah
    update kernel/GRUB. Kegagalan penerapan ulang dicatat ke log sistem."""
    apt = os.path.dirname(APT_HOOK)
    if custom:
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
    mk = _find_tool("grub-mkconfig", "grub2-mkconfig")
    cfg = cfg_path()
    cfg_dir = os.path.dirname(os.path.realpath(cfg)) if os.path.islink(cfg) \
        else os.path.dirname(cfg)
    if not mk:
        tool = _find_tool("update-grub")
        if not tool:
            raise Fail("Perintah update-grub / grub-mkconfig tidak ditemukan.")
        if is_custom(st):
            raise Fail("Pengaturan urutan menu butuh grub-mkconfig, "
                       "tetapi perintah itu tidak ditemukan.")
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
        if is_custom(st):
            out("Menerapkan urutan & penyembunyian menu...")
            result = apply_state(result, st)
        _install_cfg(result, cfg)
    finally:
        if os.path.exists(gen):
            os.remove(gen)
    if is_custom(st):
        st["cfg_sha"] = sha(result)
        try:
            save_state(st)
        except (OSError, Fail) as e:
            out("PERINGATAN: grub.cfg sudah dipasang, tetapi pengaturan "
                "menu gagal disimpan: %s" % e)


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
        try:
            run_update()
        except Fail as e:
            out("Pembaruan GRUB gagal: %s" % e)
            old_cfg = os.path.join(d, "grub.cfg")
            if not os.path.isfile(old_cfg) or os.path.islink(old_cfg):
                raise
            _install_cfg(read_text(old_cfg), cfg_path())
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
            _restore_old_theme(td, old_themes)
            out("Pemulihan gagal; keadaan sebelumnya dikembalikan.")
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if old_themes:
        shutil.rmtree(old_themes, ignore_errors=True)
    try:
        sync_hook(is_custom(load_state()))
    except (OSError, Fail) as e:
        out("PERINGATAN: pemulihan selesai, tetapi hook apt gagal diatur: %s" % e)
    out("SELESAI. Restart komputer untuk melihat hasilnya.")


def cmd_reset(a):
    need_root()
    original = read_default()
    original_state = load_state()
    if not update_tool():
        raise Fail("Perintah grub-mkconfig / update-grub tidak ditemukan; "
                   "tidak ada yang diubah.")
    make_backup("sebelum reset ke bawaan")
    try:
        write_default(unset_var(read_default(), "GRUB_THEME"))
        clear_state()
        run_update()
    except BaseException:
        try:
            write_default(original)
            if is_custom(original_state):
                save_state(original_state)
        except (OSError, Fail):
            pass
        raise
    try:
        sync_hook(False)
    except (OSError, Fail) as e:
        out("PERINGATAN: hook apt gagal dihapus: %s" % e)
    out("Tema dinonaktifkan; pengaturan urutan/sembunyi menu dihapus.")
    out("SELESAI. GRUB kembali ke tampilan bawaan.")


def cmd_entries(a):
    try:
        ents = [v for k, v in parse_cfg(read_text(cfg_path())) if k == "entry"]
        st = load_state()
        by = {e["key"]: e for e in ents}
        hidden = set(st["hidden"])
        keys = list(dict.fromkeys(st["order"] + [e["key"] for e in ents] + st["hidden"]))
        rows = []
        for k in keys:
            if k in by:
                title, typ = by[k]["title"], by[k]["type"]
            elif k in hidden:
                title, typ = st["titles"].get(k, k), "entry"
            else:
                continue
            rows.append({"key": k, "title": title, "type": typ, "hidden": k in hidden})
        print(json.dumps({"entries": rows}))
    except (OSError, Fail) as e:
        print(json.dumps({"error": str(e)}))


def cmd_set_order(a):
    need_root()
    try:
        d = json.loads(a.data)
        order, hidden = d["order"], d["hidden"]
        ok = (isinstance(order, list) and isinstance(hidden, list)
              and len(order) <= 500 and len(hidden) <= 500
              and all(isinstance(x, str) and 0 < len(x) <= 300 for x in order + hidden))
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise Fail("Data urutan tidak valid.")
    lines = read_default()
    if not _find_tool("grub-mkconfig", "grub2-mkconfig"):
        raise Fail("Perintah grub-mkconfig tidak ditemukan; tidak ada yang diubah.")
    old = load_state()
    new = _clean_state(dict(old, order=order, hidden=hidden))
    default = _var_value(lines, "GRUB_DEFAULT")
    if default and default not in ("0", "saved") and not default.isdigit():
        if default in new["hidden"] or default in (
                old["titles"].get(k) for k in new["hidden"]):
            out("PERINGATAN: GRUB_DEFAULT menunjuk entri yang disembunyikan; "
                "GRUB bisa memilih entri lain saat boot.")
    make_backup("atur urutan/sembunyi menu")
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
        sync_hook(is_custom(load_state()))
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
        sync_hook(False)
    except (OSError, Fail) as e:
        out("PERINGATAN: hook apt gagal dihapus: %s" % e)
    out("SELESAI. Urutan menu kembali ke bawaan.")


def cmd_reapply(a):
    """Terapkan ulang pengaturan menu pada grub.cfg yang ada (hook apt)."""
    need_root()
    try:
        st = load_state()
        if not is_custom(st):
            out("Tidak ada pengaturan urutan/sembunyi menu.")
            return
        cfg = cfg_path()
        text = read_text(cfg)
        if a.if_changed and st.get("cfg_sha") == sha(text):
            return
        result = apply_state(text, st)
        _install_cfg(result, cfg)
        st["cfg_sha"] = sha(result)
        try:
            save_state(st)
        except (OSError, Fail) as e:
            out("PERINGATAN: pengaturan menu gagal disimpan: %s" % e)
        out("Urutan & penyembunyian menu diterapkan ulang.")
        _log("reapply berhasil")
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
            self.build_backup_tab()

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
            info.set_text("Centang = tampil di menu GRUB. Entri paling atas menjadi default "
                          "boot (bila GRUB_DEFAULT=0). Cadangan dibuat otomatis sebelum "
                          "perubahan diterapkan.")
            box.pack_start(info, False, False, 0)
            self.ostore = Gtk.ListStore(bool, str, str, str)  # tampil, nama, jenis, key
            self.otree = Gtk.TreeView(model=self.ostore)
            cell = Gtk.CellRendererToggle()
            cell.connect("toggled", lambda c, path: self.ostore[path].__setitem__(
                0, not self.ostore[path][0]))
            self.otree.append_column(Gtk.TreeViewColumn("Tampil", cell, active=0))
            col = Gtk.TreeViewColumn("Nama entri", Gtk.CellRendererText(), text=1)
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
                          "/etc/default/grub, grub.cfg, folder tema, dan pengaturan urutan menu. "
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

        # -- helpers
        def on_delete_event(self, *_):
            if self.busy:
                self.log("Operasi admin sedang berjalan; tunggu sampai selesai "
                         "sebelum menutup jendela.\n")
                return True  # jangan tutup di tengah operasi root
            return False

        def run_json(self, argv, root, cb):
            def work():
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
                        timeout = 300  # beri waktu mengetik kata sandi
                    else:
                        cmd = [sys.executable, script] + argv
                        timeout = 30
                    r = subprocess.run(cmd, capture_output=True, text=True,
                                       errors="replace", timeout=timeout)
                    data = _parse_json_output(r.stdout)
                except Exception:
                    data = None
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
                        self.ostore.append([
                            not e.get("hidden"), str(e.get("title", e["key"])),
                            "Submenu" if e.get("type") == "submenu" else "Entri",
                            e["key"]])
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
            if not order:
                self.log("Daftar entri kosong. Klik 'Muat ulang'.\n")
            elif len(hidden) == len(order):
                self.log("Minimal satu entri harus tampil.\n")
            elif self.confirm("Terapkan urutan & penyembunyian menu?\n\ngrub.cfg akan dibuat "
                              "ulang (dengan cadangan otomatis)."):
                self.start(["set-order", "--data",
                            json.dumps({"order": order, "hidden": hidden})])

        def on_reset_order(self, *_):
            if self.confirm("Kembalikan urutan menu ke bawaan dan tampilkan semua entri?"):
                self.start(["reset-order"])

        def on_backup_now(self, *_):
            self.start(["backup", "--note", "cadangan manual"])

        def on_restore(self, *_):
            bid = self.selected_backup()
            if bid and self.confirm(
                    "Pulihkan cadangan %s?\n\n/etc/default/grub, folder tema, dan "
                    "pengaturan menu dikembalikan lalu GRUB diperbarui. Kondisi saat ini "
                    "dicadangkan dulu." % bid):
                self.start(["restore", bid])

        def on_delete_backup(self, *_):
            bid = self.selected_backup()
            if bid and self.confirm("Hapus cadangan %s?" % bid):
                self.start(["delete-backup", bid])

        def on_reset(self, *_):
            if self.confirm("Kembalikan GRUB ke tampilan bawaan?\n\nTema dinonaktifkan dan "
                            "pengaturan urutan/sembunyi menu dihapus (file tema tidak "
                            "dihapus). Kondisi saat ini dicadangkan dulu."):
                self.start(["reset"])

        def on_uninstall_helper(self, *_):
            if self.confirm(
                    "Hapus helper admin, kebijakan polkit, dan hook apt?\n\n"
                    "Tema, cadangan, dan pengaturan urutan menu tidak dihapus, "
                    "tetapi urutan menu tidak lagi diterapkan ulang otomatis "
                    "setelah update kernel. Aksi admin berikutnya akan "
                    "memasang helper lagi."):
                self.start(["uninstall-helper"])

    Win().show_all()
    Gtk.main()
    return 0


# ----------------------------------------------------------------------- main
ROOT_CMDS = ("install", "remove", "disable", "backup", "restore",
             "delete-backup", "reset", "set-order", "reset-order", "reapply",
             "install-helper", "uninstall-helper")


def _build_parser():
    ap = argparse.ArgumentParser(
        description="%s %s — pasang tema GRUB, atur urutan menu boot, "
                    "dengan cadangan otomatis." % (APP, VERSION),
        allow_abbrev=False)
    ap.add_argument("--version", action="version",
                    version="%s %s" % (APP, VERSION))
    sub = ap.add_subparsers(dest="cmd", metavar="{install,list,remove,disable,backup,backups,restore,delete-backup,reset,entries,set-order,reset-order,reapply,install-helper,uninstall-helper,gui}")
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
    so = sub.add_parser("set-order", help="atur urutan/sembunyi entri menu")
    so.add_argument("--data", required=True,
                    help='JSON: {"order":[...],"hidden":[...]}')
    sub.add_parser("reset-order", help="hapus pengaturan urutan/sembunyi menu")
    ra = sub.add_parser("reapply", help="terapkan ulang pengaturan menu ke grub.cfg")
    ra.add_argument("--if-changed", action="store_true")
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
