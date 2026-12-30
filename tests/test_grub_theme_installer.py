#!/usr/bin/env python3
"""Uji otomatis Pemasang Tema GRUB. Jalankan dari folder proyek:

    TMPDIR=$PWD/.tmp python3 -m unittest discover -s tests -v

Semua path sistem diarahkan ke folder sandbox sementara (monkeypatch
konstanta modul), grub-mkconfig diganti skrip palsu. Tidak menyentuh
/boot, /etc, atau GRUB sungguhan.
"""
import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import types
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
SCRIPT = os.path.join(PROJECT, "grub-theme-installer.py")
TMPBASE = os.path.join(PROJECT, ".tmp")
os.makedirs(TMPBASE, exist_ok=True)
tempfile.tempdir = TMPBASE

spec = importlib.util.spec_from_file_location("gti", SCRIPT)
gti = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gti)

ROOT_UUID = "11111111-2222-3333-4444-555555555555"
BOOT_UUID = "66666666-7777-8888-9999-aaaaaaaaaaaa"

CFG = """set default=0
menuentry 'Linux Mint' --class linux --id mint {
    insmod part_gpt
    insmod ext2
    linux /vmlinuz root=/dev/sda1
}
submenu 'Pilihan lanjutan' --id advanced {
    menuentry 'Linux Mint (recovery)' --id mint-recovery {
        linux /vmlinuz recovery
    }
}
menuentry 'Windows' --id windows {
    chainloader /EFI/Microsoft/Boot/bootmgfw.efi
}
if [ "$grub_platform" = "efi" ]; then
menuentry 'Pengaturan UEFI' --id uefi {
    fwsetup
}
fi
case "$x" in
a) menuentry 'Di Dalam Case' --id case-entry { true; } ;;
esac
"""


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gti-test-", dir=TMPBASE)
        for d in ("etc/default", "boot/grub/themes", "var/backups",
                  "etc/grub-theme-installer", "usr/local/lib",
                  "usr/share/polkit-1/actions", "var/log",
                  "etc/apt/apt.conf.d", "bin", "etc/grub.d", "proc",
                  "sys/bus/usb/devices"):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        self.saved = {}
        values = {
            "ROOT": self.root,
            "DEFAULT_GRUB": self.root + "/etc/default/grub",
            "BACKUP_DIR": self.root + "/var/backups/grub-theme-installer",
            "STATE_FILE": self.root + "/etc/grub-theme-installer/boot-order.json",
            "LIB_DIR": self.root + "/usr/local/lib/grub-theme-installer",
            "HELPER": self.root + "/usr/local/lib/grub-theme-installer/gti.py",
            "POLICY_FILE": self.root + "/usr/share/polkit-1/actions/"
                           "com.github.dumyryzen203.grub-theme-installer.policy",
            "LOG_FILE": self.root + "/var/log/grub-theme-installer.log",
            "APT_HOOK": self.root + "/etc/apt/apt.conf.d/99-grub-theme-installer",
            "CUSTOM_40": self.root + "/etc/grub.d/40_custom",
        }
        for k, v in values.items():
            self.saved[k] = getattr(gti, k)
            setattr(gti, k, v)
        with open(gti.DEFAULT_GRUB, "w") as f:
            f.write('GRUB_DEFAULT=0\nGRUB_TIMEOUT=5\nGRUB_TERMINAL=console\n'
                    'GRUB_CMDLINE_LINUX=""\n'
                    'GRUB_CMDLINE_LINUX_DEFAULT="quiet splash"\n')
        # Sistem generik untuk deteksi penyelamat (bukan data mesin nyata).
        with open(os.path.join(self.root, "etc/os-release"), "w") as f:
            f.write('NAME="Distro Uji"\nID=distrouji\n'
                    'PRETTY_NAME="Distro Uji 1.0"\n')
        with open(os.path.join(self.root, "etc/fstab"), "w") as f:
            f.write("UUID=%s / ext4 errors=remount-ro 0 1\n"
                    "UUID=1234-ABCD /boot/efi vfat umask=0077 0 1\n"
                    % ROOT_UUID)
        with open(os.path.join(self.root, "proc/mounts"), "w") as f:
            f.write("/dev/sda2 / ext4 rw,relatime 0 0\n"
                    "proc /proc proc rw,nosuid,nodev,noexec 0 0\n")
        for name in ("vmlinuz-6.8.0-1-generic",
                     "initrd.img-6.8.0-1-generic"):
            with open(os.path.join(self.root, "boot", name), "w") as f:
                f.write("kernel-uji")
        os.symlink("boot/vmlinuz-6.8.0-1-generic",
                   os.path.join(self.root, "vmlinuz"))
        os.symlink("boot/initrd.img-6.8.0-1-generic",
                   os.path.join(self.root, "initrd.img"))
        with open(gti.cfg_path(), "w") as f:
            f.write(CFG)
        # grub-mkconfig palsu: menulis CFG ke berkas -o
        self.cfg_src = os.path.join(self.root, "cfg-source")
        with open(self.cfg_src, "w") as f:
            f.write(CFG)
        self.mkconfig = os.path.join(self.root, "bin", "grub-mkconfig")
        self.write_mkconfig(ok=True)
        self.saved_find_tool = gti._find_tool
        gti._find_tool = lambda *names: (
            self.mkconfig if "grub-mkconfig" in names else None)

    def write_mkconfig(self, ok=True):
        with open(self.mkconfig, "w") as f:
            if ok:
                # Seperti grub-mkconfig sungguhan: entri dasar memuat
                # GRUB_CMDLINE_LINUX + GRUB_CMDLINE_LINUX_DEFAULT, lalu
                # 40_custom pola tail dijalankan bila executable,
                # sehingga entri custom/penyelamat benar-benar muncul
                # di cfg hasil.
                f.write(
                    "#!/usr/bin/env python3\n"
                    "import os, re, subprocess, sys\n"
                    "cfg = open(%r).read()\n"
                    "default = open(%r).read()\n"
                    "tokens = []\n"
                    "for key in ('GRUB_CMDLINE_LINUX',\n"
                    "            'GRUB_CMDLINE_LINUX_DEFAULT'):\n"
                    "    vals = re.findall(r'^' + key + r'=\"([^\"]*)\"',\n"
                    "                      default, re.M)\n"
                    "    if vals:\n"
                    "        tokens += vals[-1].split()\n"
                    "if tokens:\n"
                    "    cfg = cfg.replace(\n"
                    "        'linux /vmlinuz root=/dev/sda1\\n',\n"
                    "        'linux /vmlinuz root=/dev/sda1 '\n"
                    "        + ' '.join(tokens) + '\\n', 1)\n"
                    "custom = %r\n"
                    "if os.access(custom, os.X_OK):\n"
                    "    cfg += subprocess.run([custom],\n"
                    "                          capture_output=True,\n"
                    "                          text=True).stdout\n"
                    "open(sys.argv[2], 'w').write(cfg)\n"
                    % (self.cfg_src, gti.DEFAULT_GRUB, gti.CUSTOM_40))
            else:
                f.write('#!/bin/sh\necho "mkconfig gagal" >&2\nexit 1\n')
        os.chmod(self.mkconfig, 0o755)

    def rescue_args(self, g="g", t="t", r="r"):
        return argparse.Namespace(hotkey_g=g, hotkey_t=t, hotkey_r=r)

    def write_custom40(self, text, mode=0o755):
        with open(gti.CUSTOM_40, "w") as f:
            f.write(text)
        os.chmod(gti.CUSTOM_40, mode)

    def read_custom40(self):
        with open(gti.CUSTOM_40) as f:
            return f.read()

    def read_cfg(self):
        return gti.read_text(gti.cfg_path())

    def tearDown(self):
        gti._find_tool = self.saved_find_tool
        for k, v in self.saved.items():
            setattr(gti, k, v)
        shutil.rmtree(self.root, ignore_errors=True)

    def make_theme(self, name="tema-saya", img=b"\x89PNG-fake"):
        d = os.path.join(self.root, "sumber", name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "theme.txt"), "w") as f:
            f.write('desktop-image: "background.png"\n')
        with open(os.path.join(d, "background.png"), "wb") as f:
            f.write(img)
        return d

    def install_args(self, source, **kw):
        a = argparse.Namespace(source=source, name=kw.get("name"),
                               gfxmode=kw.get("gfxmode"),
                               no_update=kw.get("no_update", False),
                               cleanup_temp=kw.get("cleanup_temp"))
        return a


class TestUtil(Sandbox):
    def test_safe_name(self):
        self.assertEqual(gti.safe_name("../../etc/passwd"), "etc-passwd")
        self.assertEqual(gti.safe_name(".."), "tema-grub")
        self.assertLessEqual(len(gti.safe_name("a" * 300)), 64)

    def test_set_var_export_and_duplicates(self):
        lines = ["export GRUB_THEME=/lama\n", "GRUB_THEME=/lama2\n", "X=1\n"]
        out = gti.set_var(lines, "GRUB_THEME", "/baru/theme.txt")
        self.assertEqual(out[0], 'GRUB_THEME="/baru/theme.txt"\n')
        self.assertTrue(out[1].startswith("#"))
        with self.assertRaises(gti.Fail):
            gti.set_var(lines, "GRUB_THEME", 'x"; rm -rf / #')

    def test_var_value(self):
        lines = ['GRUB_THEME="/a b/theme.txt" # komentar\n']
        self.assertEqual(gti._var_value(lines, "GRUB_THEME"), "/a b/theme.txt")
        self.assertEqual(gti._var_value(["GRUB_DEFAULT=saved\n"], "GRUB_DEFAULT"),
                         "saved")

    def test_parse_json_output_noisy(self):
        self.assertEqual(gti._parse_json_output('peringatan\n{"a": 1}\n'),
                         {"a": 1})
        self.assertIsNone(gti._parse_json_output("bukan json"))

    def test_load_state_cleans_types(self):
        os.makedirs(os.path.dirname(gti.STATE_FILE), exist_ok=True)
        with open(gti.STATE_FILE, "w") as f:
            json.dump({"order": ["a", 123, [], "a"], "hidden": "bukan-list",
                       "titles": {"a": "A", "b": 5}, "cfg_sha": 9}, f)
        st = gti.load_state()
        self.assertEqual(st["order"], ["a"])
        self.assertEqual(st["hidden"], [])
        self.assertEqual(st["titles"], {"a": "A"})
        self.assertEqual(st["cfg_sha"], "")
        self.assertEqual(st["renames"], {})


class TestArchive(Sandbox):
    def test_zip_traversal_rejected(self):
        zpath = os.path.join(self.root, "jahat.zip")
        with zipfile.ZipFile(zpath, "w") as z:
            z.writestr("../keluar.txt", "x")
        with self.assertRaises(gti.Fail):
            gti.extract_archive(zpath, os.path.join(self.root, "out"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "keluar.txt")))

    def test_zip_absolute_stripped_and_symlink_skipped(self):
        zpath = os.path.join(self.root, "tema.zip")
        with zipfile.ZipFile(zpath, "w") as z:
            z.writestr("/tema/theme.txt", "desktop-image: \"bg.png\"\n")
            info = zipfile.ZipInfo("tema/tautan")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "/etc/passwd")
        dest = os.path.join(self.root, "out")
        skipped = gti.extract_archive(zpath, dest)
        self.assertEqual(skipped, 1)
        self.assertTrue(os.path.isfile(os.path.join(dest, "tema/theme.txt")))
        self.assertFalse(os.path.lexists(os.path.join(dest, "tema/tautan")))

    def test_zip_bomb_limits(self):
        zpath = os.path.join(self.root, "bom.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("besar.bin", b"\0" * (2 * 1024 * 1024))
        with self.assertRaises(gti.Fail):
            gti.extract_archive(zpath, os.path.join(self.root, "out"),
                                max_total=1024 * 1024)
        with self.assertRaises(gti.Fail):
            gti.extract_archive(zpath, os.path.join(self.root, "out2"),
                                max_files=0)

    def test_tar_dangerous_members(self):
        tpath = os.path.join(self.root, "jahat.tar")
        with tarfile.open(tpath, "w") as t:
            data = b"isi"
            info = tarfile.TarInfo("tema/theme.txt")
            info.size = len(data)
            info.mode = 0o4755  # setuid harus dinormalkan
            t.addfile(info, io.BytesIO(data))
            link = tarfile.TarInfo("tema/tautan")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            t.addfile(link)
            hard = tarfile.TarInfo("tema/hard")
            hard.type = tarfile.LNKTYPE
            hard.linkname = "/etc/shadow"
            t.addfile(hard)
            dev = tarfile.TarInfo("tema/dev")
            dev.type = tarfile.CHRTYPE
            dev.devmajor, dev.devminor = 1, 3
            t.addfile(dev)
        dest = os.path.join(self.root, "out")
        skipped = gti.extract_archive(tpath, dest)
        self.assertEqual(skipped, 3)
        mode = stat.S_IMODE(os.stat(os.path.join(dest, "tema/theme.txt")).st_mode)
        self.assertEqual(mode, 0o644)
        for name in ("tautan", "hard", "dev"):
            self.assertFalse(os.path.lexists(os.path.join(dest, "tema", name)))

    def test_tar_traversal_rejected(self):
        tpath = os.path.join(self.root, "jahat2.tar")
        with tarfile.open(tpath, "w") as t:
            info = tarfile.TarInfo("../../keluar.txt")
            info.size = 1
            t.addfile(info, io.BytesIO(b"x"))
        with self.assertRaises(gti.Fail):
            gti.extract_archive(tpath, os.path.join(self.root, "out"))


class TestCopyTheme(Sandbox):
    def test_copy_skips_symlink_and_renames_theme_txt(self):
        src = os.path.join(self.root, "sumber", "kapital")
        os.makedirs(src)
        with open(os.path.join(src, "Theme.txt"), "w") as f:
            f.write("x")
        os.symlink("/etc/passwd", os.path.join(src, "tautan"))
        dst = os.path.join(self.root, "boot/grub/themes/kapital")
        n, skipped, old = gti.copy_theme(src, dst, require_theme=True)
        self.assertEqual((n, skipped, old), (1, 1, None))
        self.assertTrue(os.path.isfile(os.path.join(dst, "theme.txt")))
        self.assertFalse(os.path.lexists(os.path.join(dst, "tautan")))

    def test_copy_failure_keeps_old_theme(self):
        src = self.make_theme()
        dst = os.path.join(self.root, "boot/grub/themes/tema-saya")
        gti.copy_theme(src, dst, require_theme=True)
        real_open = gti._open_regular

        def boom(path):
            raise OSError("disk penuh (simulasi)")
        gti._open_regular = boom
        try:
            with self.assertRaises(OSError):
                gti.copy_theme(src, dst, require_theme=True)
        finally:
            gti._open_regular = real_open
        self.assertTrue(os.path.isfile(os.path.join(dst, "theme.txt")))

    def test_find_roots_ambiguous_and_symlink_ignored(self):
        base = os.path.join(self.root, "multi")
        for name in ("satu", "dua"):
            d = os.path.join(base, name)
            os.makedirs(d)
            with open(os.path.join(d, "theme.txt"), "w") as f:
                f.write("x")
        self.assertEqual(len(gti.find_theme_roots(base)), 2)
        linkbase = os.path.join(self.root, "linktema")
        os.makedirs(linkbase)
        os.symlink("/etc/hostname", os.path.join(linkbase, "theme.txt"))
        self.assertEqual(gti.find_theme_roots(linkbase), [])


class TestThemeValidation(Sandbox):
    def test_decimal_geometry_rejected(self):
        # Regresi 2026-12-27: top = 72.5% membuat GRUB menampilkan
        # "error: unrecognized number" dan tema gagal dimuat.
        root = os.path.join(self.root, "tema-desimal")
        os.makedirs(root)
        with open(os.path.join(root, "theme.txt"), "w") as f:
            f.write('desktop-image: "bg.png"\n+ label {\n'
                    '    top = 72.5%\n    text = "Versi 1.0"\n}\n')
        with open(os.path.join(root, "bg.png"), "wb") as f:
            f.write(b"GAMBAR")
        with self.assertRaises(gti.Fail) as cm:
            gti._validate_theme_assets(root)
        self.assertIn("72.5%", str(cm.exception))

    def test_quoted_decimal_and_integer_percent_ok(self):
        root = os.path.join(self.root, "tema-bulat")
        os.makedirs(root)
        with open(os.path.join(root, "theme.txt"), "w") as f:
            f.write('desktop-image: "bg.png"\ntitle-text: "Mint 22.3"\n'
                    '+ label {\n    top = 72%\n    left = 50%+10\n}\n')
        with open(os.path.join(root, "bg.png"), "wb") as f:
            f.write(b"GAMBAR")
        gti._validate_theme_assets(root)  # tidak boleh raise


class TestPreview(Sandbox):
    def test_preview_folder_traversal(self):
        secret = os.path.join(self.root, "rahasia.png")
        with open(secret, "wb") as f:
            f.write(b"RAHASIA")
        theme = os.path.join(self.root, "sumber", "jahat")
        os.makedirs(theme)
        with open(os.path.join(theme, "theme.txt"), "w") as f:
            f.write('desktop-image: "../../rahasia.png"\n')
        self.assertIsNone(gti.preview_bytes(theme))

    def test_preview_archive_and_size_limit(self):
        zpath = os.path.join(self.root, "tema.zip")
        with zipfile.ZipFile(zpath, "w") as z:
            z.writestr("tema/theme.txt", 'desktop-image: "bg.png"\n')
            z.writestr("tema/bg.png", b"GAMBAR")
        self.assertEqual(gti.preview_bytes(zpath), b"GAMBAR")
        big = os.path.join(self.root, "besar.zip")
        with zipfile.ZipFile(big, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("tema/theme.txt", 'desktop-image: "bg.png"\n')
            z.writestr("tema/bg.png", b"\0" * (gti.MAX_PREVIEW_BYTES + 1))
        self.assertIsNone(gti.preview_bytes(big))


class TestParseCfg(Sandbox):
    def test_submenu_key_not_child_id(self):
        ents = [v for k, v in gti.parse_cfg(CFG) if k == "entry"]
        keys = [e["key"] for e in ents]
        self.assertIn("advanced", keys)
        self.assertNotIn("mint-recovery", keys)
        self.assertIn("uefi", keys)          # blok if
        self.assertNotIn("case-entry", keys)  # blok case tidak diutak-atik

    def test_apply_order_hidden(self):
        st = {"order": ["windows", "mint", "advanced", "uefi"],
              "hidden": ["uefi"], "titles": {}, "cfg_sha": ""}
        new = gti.apply_state(CFG, st)
        ents = [v for k, v in gti.parse_cfg(new) if k == "entry"]
        self.assertEqual([e["key"] for e in ents],
                         ["windows", "mint", "advanced"])
        self.assertIn("case-entry", new)  # teks case tetap ada

    def test_apply_all_hidden_rejected(self):
        st = {"order": [], "hidden": ["mint", "advanced", "windows", "uefi"],
              "titles": {}, "cfg_sha": ""}
        with self.assertRaises(gti.Fail):
            gti.apply_state(CFG, st)


class TestWriteAtomic(Sandbox):
    def test_write_default_preserves_mode_and_symlink(self):
        target = os.path.join(self.root, "etc/default/grub-asli")
        os.rename(gti.DEFAULT_GRUB, target)
        os.chmod(target, 0o640)
        os.symlink(target, gti.DEFAULT_GRUB)
        gti.write_default(["GRUB_DEFAULT=0\n"])
        self.assertTrue(os.path.islink(gti.DEFAULT_GRUB))
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o640)
        with open(target) as f:
            self.assertEqual(f.read(), "GRUB_DEFAULT=0\n")

    def test_install_cfg_preserves_symlink(self):
        target = os.path.join(self.root, "boot/grub/grub-asli.cfg")
        os.rename(gti.cfg_path(), target)
        os.symlink(target, gti.cfg_path())
        gti._install_cfg(CFG, gti.cfg_path())
        self.assertTrue(os.path.islink(gti.cfg_path()))
        with open(target) as f:
            self.assertIn("Linux Mint", f.read())


class TestBackup(Sandbox):
    def test_backup_permissions_and_original_protected(self):
        bid = gti.make_backup("uji")
        d = os.path.join(gti.BACKUP_DIR, bid)
        self.assertEqual(stat.S_IMODE(os.stat(gti.BACKUP_DIR).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(
            os.stat(os.path.join(d, "manifest.json")).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(
            os.stat(os.path.join(d, "default-grub")).st_mode), 0o600)
        self.assertEqual(gti.list_backups()[0]["kind"], "original")
        with self.assertRaises(gti.Fail):
            gti.cmd_delete_backup(argparse.Namespace(id=bid))

    def test_corrupt_manifest_ignored(self):
        bid = gti.make_backup("uji")
        with open(os.path.join(gti.BACKUP_DIR, bid, "manifest.json"), "w") as f:
            json.dump(["bukan", "dict"], f)
        self.assertEqual(gti.list_backups(), [])

    def test_auto_backup_pruning(self):
        gti.make_backup("awal")
        for i in range(25):
            gti.make_backup("auto %d" % i)
            time.sleep(0.01)
        kinds = [b["kind"] for b in gti.list_backups()]
        self.assertLessEqual(kinds.count("auto"), gti.MAX_AUTO_BACKUPS)
        self.assertEqual(kinds.count("original"), 1)


class TestInstallRemove(Sandbox):
    def test_install_success(self):
        src = self.make_theme()
        gti.cmd_install(self.install_args(src))
        dest = os.path.join(self.root, "boot/grub/themes/tema-saya")
        self.assertTrue(os.path.isfile(os.path.join(dest, "theme.txt")))
        self.assertEqual(gti.active_theme_path(),
                         "/boot/grub/themes/tema-saya/theme.txt")
        lines = gti.read_default()
        self.assertNotIn("GRUB_TERMINAL=console\n",
                         [l for l in lines if not l.startswith("#")])
        self.assertTrue(gti.list_backups())

    def test_install_rollback_on_update_failure(self):
        src = self.make_theme()
        gti.cmd_install(self.install_args(src))
        before_default = gti.read_default()
        before_cfg = gti.read_text(gti.cfg_path())
        # Tema baru dengan nama sama, update-grub gagal di tengah jalan.
        src2 = self.make_theme(img=b"BARU")
        self.write_mkconfig(ok=False)
        with self.assertRaises(gti.Fail):
            gti.cmd_install(self.install_args(src2))
        self.assertEqual(gti.read_default(), before_default)
        self.assertEqual(gti.read_text(gti.cfg_path()), before_cfg)
        with open(os.path.join(self.root,
                               "boot/grub/themes/tema-saya/background.png"),
                  "rb") as f:
            self.assertEqual(f.read(), b"\x89PNG-fake")  # tema lama kembali

    def test_install_ambiguous_rejected(self):
        base = os.path.join(self.root, "multi")
        for name in ("satu", "dua"):
            d = os.path.join(base, name)
            os.makedirs(d)
            with open(os.path.join(d, "theme.txt"), "w") as f:
                f.write("x")
        with self.assertRaises(gti.Fail):
            gti.cmd_install(self.install_args(base))
        self.assertIsNone(gti.active_theme_path())

    def test_remove_active_and_inactive_and_space_name(self):
        src = self.make_theme()
        gti.cmd_install(self.install_args(src))
        # Tema lain ber-spasi (dipasang tool lain) bisa dihapus persis.
        spaced = os.path.join(self.root, "boot/grub/themes/Tema Saya")
        os.makedirs(spaced)
        with open(os.path.join(spaced, "theme.txt"), "w") as f:
            f.write("x")
        gti.cmd_remove(argparse.Namespace(name="Tema Saya"))
        self.assertFalse(os.path.exists(spaced))
        self.assertIsNotNone(gti.active_theme_path())
        with self.assertRaises(gti.Fail):
            gti.cmd_remove(argparse.Namespace(name="../tema-saya"))
        gti.cmd_remove(argparse.Namespace(name="tema-saya"))
        self.assertIsNone(gti.active_theme_path())
        self.assertFalse(os.path.exists(
            os.path.join(self.root, "boot/grub/themes/tema-saya")))

    def test_disable_rollback(self):
        src = self.make_theme()
        gti.cmd_install(self.install_args(src))
        self.write_mkconfig(ok=False)
        with self.assertRaises(gti.Fail):
            gti.cmd_disable(argparse.Namespace())
        self.assertIsNotNone(gti.active_theme_path())


class TestOrderAndRestore(Sandbox):
    def test_set_order_hook_helper_policy(self):
        data = json.dumps({"order": ["windows", "mint", "advanced", "uefi"],
                           "hidden": ["uefi"]})
        gti.cmd_set_order(argparse.Namespace(data=data))
        ents = [v for k, v in gti.parse_cfg(gti.read_text(gti.cfg_path()))
                if k == "entry"]
        self.assertEqual([e["key"] for e in ents],
                         ["windows", "mint", "advanced"])
        self.assertTrue(os.path.isfile(gti.APT_HOOK))
        self.assertTrue(gti.helper_is_current())
        with open(gti.POLICY_FILE) as f:
            policy = f.read()
        self.assertIn("auth_admin", policy)
        self.assertNotIn("auth_admin_keep", policy)
        with open(gti.APT_HOOK) as f:
            self.assertIn("reapply --if-changed", f.read())
        # Helper yang bisa ditulis semua orang tidak dipercaya lagi.
        os.chmod(gti.HELPER, 0o777)
        self.assertFalse(gti.helper_is_current())
        os.chmod(gti.HELPER, 0o755)
        gti.cmd_reset_order(argparse.Namespace())
        self.assertFalse(os.path.exists(gti.APT_HOOK))
        self.assertFalse(gti.is_custom(gti.load_state()))

    def test_set_order_failure_rolls_back_state(self):
        data = json.dumps({"order": ["windows", "mint"], "hidden": []})
        self.write_mkconfig(ok=False)
        with self.assertRaises(gti.Fail):
            gti.cmd_set_order(argparse.Namespace(data=data))
        self.assertFalse(gti.is_custom(gti.load_state()))

    def test_restore_success_and_corrupt_rejected(self):
        src = self.make_theme()
        gti.cmd_install(self.install_args(src))
        bid = gti.make_backup("sesudah pasang", kind="manual")
        gti.cmd_disable(argparse.Namespace())
        self.assertIsNone(gti.active_theme_path())
        gti.cmd_restore(argparse.Namespace(id=bid))
        self.assertIsNotNone(gti.active_theme_path())
        # Cadangan rusak: has_themes tapi tar hilang -> tidak mengubah apa pun.
        bid2 = gti.make_backup("akan dirusak", kind="manual")
        os.remove(os.path.join(gti.BACKUP_DIR, bid2, "themes.tar.gz"))
        before = gti.read_default()
        with self.assertRaises(gti.Fail):
            gti.cmd_restore(argparse.Namespace(id=bid2))
        self.assertEqual(gti.read_default(), before)

    def test_reset_and_uninstall_helper(self):
        src = self.make_theme()
        gti.cmd_install(self.install_args(src))
        data = json.dumps({"order": ["windows", "mint"], "hidden": []})
        gti.cmd_set_order(argparse.Namespace(data=data))
        gti.cmd_reset(argparse.Namespace())
        self.assertIsNone(gti.active_theme_path())
        self.assertFalse(os.path.exists(gti.APT_HOOK))
        self.assertTrue(os.path.isfile(gti.HELPER))  # helper tetap ada
        gti.cmd_uninstall_helper(argparse.Namespace())
        self.assertFalse(os.path.exists(gti.HELPER))
        self.assertFalse(os.path.exists(gti.POLICY_FILE))

    def test_reapply_logs_failure(self):
        gti.save_state({"order": ["windows", "mint"], "hidden": [],
                        "titles": {}, "cfg_sha": ""})
        with open(gti.cfg_path(), "w") as f:
            f.write("menuentry 'Rusak' {\n")  # blok tidak tertutup
        with self.assertRaises(gti.Fail):
            gti.cmd_reapply(argparse.Namespace(if_changed=False))
        with open(gti.LOG_FILE) as f:
            self.assertIn("reapply GAGAL", f.read())


ADV_KEY = "gnulinux-advanced-" + ROOT_UUID  # UUID fiktif untuk tes
ADV_CFG = """set default=0
menuentry 'Ubuntu' --class ubuntu --class gnu-linux --class gnu --class os $menuentry_id_option 'gnulinux-simple-%(u)s' {
    linux /vmlinuz root=UUID=%(u)s ro quiet splash
    initrd /initrd.img
}
submenu 'Advanced options for Ubuntu' $menuentry_id_option 'gnulinux-advanced-%(u)s' {
    menuentry 'Ubuntu, with Linux 6.8.0-1-generic' --class ubuntu $menuentry_id_option 'gnulinux-6.8.0-1-generic-advanced-%(u)s' {
        linux /vmlinuz-6.8.0-1-generic root=UUID=%(u)s ro quiet splash
        initrd /initrd.img-6.8.0-1-generic
    }
    menuentry 'Ubuntu, with Linux 6.8.0-1-generic (recovery mode)' --class ubuntu $menuentry_id_option 'gnulinux-6.8.0-1-generic-recovery-%(u)s' {
        linux /vmlinuz-6.8.0-1-generic root=UUID=%(u)s ro recovery nomodeset
        initrd /initrd.img-6.8.0-1-generic
    }
}
menuentry 'Windows Boot Manager (on /dev/sda1)' --class windows --class os $menuentry_id_option 'osprober-efi-1234-ABCD' {
    chainloader /EFI/Microsoft/Boot/bootmgfw.efi
}
""" % {"u": ROOT_UUID}


class TestRenameHideAdvanced(Sandbox):
    def use_adv_cfg(self):
        with open(self.cfg_src, "w") as f:
            f.write(ADV_CFG)
        with open(gti.cfg_path(), "w") as f:
            f.write(ADV_CFG)

    def set_order(self, order, hidden, renames="absen"):
        d = {"order": order, "hidden": hidden}
        if renames != "absen":
            d["renames"] = renames
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_set_order(argparse.Namespace(data=json.dumps(d)))
        return buf.getvalue()

    def entries_rows(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_entries(argparse.Namespace())
        return {r["key"]: r
                for r in json.loads(buf.getvalue())["entries"]}

    def test_hide_advanced_submenu_show_again_intact(self):
        self.use_adv_cfg()
        order = ["gnulinux-simple-" + ROOT_UUID, ADV_KEY,
                 "osprober-efi-1234-ABCD"]
        self.set_order(order, [ADV_KEY], {})
        cfg = self.read_cfg()
        self.assertNotIn("Advanced options for Ubuntu", cfg)
        self.assertNotIn("recovery mode", cfg)
        self.assertIn("Ubuntu", cfg)
        rows = self.entries_rows()
        self.assertTrue(rows[ADV_KEY]["hidden"])
        self.assertEqual(rows[ADV_KEY]["type"], "submenu")
        self.assertEqual(rows[ADV_KEY]["original_title"],
                         "Advanced options for Ubuntu")
        # Update kernel membuat ulang grub.cfg utuh; reapply
        # menyembunyikan lagi tanpa menghapus apa pun.
        with open(gti.cfg_path(), "w") as f:
            f.write(ADV_CFG)
        gti.cmd_reapply(argparse.Namespace(if_changed=False))
        self.assertNotIn("Advanced options for Ubuntu", self.read_cfg())
        # Centang lagi: tampil kembali utuh beserta anak-anaknya.
        self.set_order(order, [], {})
        cfg = self.read_cfg()
        self.assertIn("submenu 'Advanced options for Ubuntu'", cfg)
        self.assertIn("Ubuntu, with Linux 6.8.0-1-generic'", cfg)
        self.assertIn("(recovery mode)'", cfg)
        self.assertIn("linux /vmlinuz-6.8.0-1-generic root=UUID=%s "
                      "ro recovery nomodeset" % ROOT_UUID, cfg)
        self.assertFalse(self.entries_rows()[ADV_KEY]["hidden"])

    def test_rename_entry_submenu_and_if_block(self):
        self.set_order(
            ["mint", "advanced", "windows", "uefi"], [],
            {"mint": "Mint Saya", "advanced": "Pilihan Lain",
             "uefi": "Firmware UEFI"})
        cfg = self.read_cfg()
        self.assertIn("menuentry 'Mint Saya' --class linux --id mint", cfg)
        self.assertIn("submenu 'Pilihan Lain' --id advanced", cfg)
        self.assertIn("menuentry 'Firmware UEFI' --id uefi", cfg)
        # Isi blok selain judul persis seperti semula.
        self.assertIn("menuentry 'Linux Mint (recovery)'", cfg)
        self.assertIn("linux /vmlinuz root=/dev/sda1", cfg)
        self.assertIn("fwsetup", cfg)
        rows = self.entries_rows()
        self.assertEqual(rows["mint"]["title"], "Mint Saya")
        self.assertEqual(rows["mint"]["original_title"], "Linux Mint")
        self.assertTrue(rows["mint"]["renamed"])
        self.assertFalse(rows["windows"]["renamed"])
        self.assertEqual(rows["windows"]["original_title"], "Windows")

    def test_rename_and_hidden_together_then_show_new_name(self):
        self.use_adv_cfg()
        order = ["gnulinux-simple-" + ROOT_UUID, ADV_KEY,
                 "osprober-efi-1234-ABCD"]
        self.set_order(order, [ADV_KEY], {ADV_KEY: "Kernel Lain"})
        self.assertNotIn("Kernel Lain", self.read_cfg())
        rows = self.entries_rows()
        self.assertEqual(rows[ADV_KEY]["title"], "Kernel Lain")
        self.assertEqual(rows[ADV_KEY]["original_title"],
                         "Advanced options for Ubuntu")
        self.assertTrue(rows[ADV_KEY]["hidden"])
        self.assertTrue(rows[ADV_KEY]["renamed"])
        self.set_order(order, [], {ADV_KEY: "Kernel Lain"})
        cfg = self.read_cfg()
        self.assertIn("submenu 'Kernel Lain'", cfg)
        self.assertIn("(recovery mode)'", cfg)

    def test_restore_original_name_and_cli_without_renames_keeps(self):
        self.set_order(["mint", "advanced", "windows", "uefi"], [],
                       {"mint": "Mint Saya"})
        self.assertIn("Mint Saya", self.read_cfg())
        # CLI tanpa "renames" mempertahankan ganti nama lama.
        self.set_order(["mint", "advanced", "windows", "uefi"], [])
        self.assertIn("Mint Saya", self.read_cfg())
        self.assertEqual(gti.load_state()["renames"],
                         {"mint": "Mint Saya"})
        # Nama sama dengan judul asli = kembali ke nama asli.
        self.set_order(["mint", "advanced", "windows", "uefi"], [],
                       {"mint": "Linux Mint"})
        self.assertEqual(gti.load_state()["renames"], {})
        self.assertIn("menuentry 'Linux Mint'", self.read_cfg())

    def test_invalid_names_rejected_no_change(self):
        before = self.read_cfg()
        for bad in ("", "   ", "a'b", 'a"b', "a$b", "a`b", "a\\b",
                    "a\nb", "x" * 121, 123, None):
            with self.assertRaises(gti.Fail):
                self.set_order(["mint"], [], {"mint": bad})
            self.assertEqual(self.read_cfg(), before)
            self.assertFalse(gti.is_custom(gti.load_state()))

    def test_rescue_rename_dropped_with_warning(self):
        gti.cmd_rescue_install(self.rescue_args())
        out = self.set_order(
            [], [], {gti.RESCUE_IDS[0]: "Nama Baru", "mint": "Mint Saya"})
        self.assertIn("tidak boleh diganti nama", out)
        self.assertEqual(gti.load_state()["renames"],
                         {"mint": "Mint Saya"})
        self.assertIn("[G]", self.read_cfg())
        self.assertNotIn("Nama Baru", self.read_cfg())

    def test_reset_order_clears_renames_and_hidden(self):
        self.set_order(["mint", "advanced", "windows", "uefi"],
                       ["advanced"], {"mint": "Mint Saya"})
        self.assertTrue(os.path.isfile(gti.APT_HOOK))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_reset_order(argparse.Namespace())
        self.assertIn("nama aslinya", buf.getvalue())
        cfg = self.read_cfg()
        self.assertIn("menuentry 'Linux Mint'", cfg)
        self.assertIn("submenu 'Pilihan lanjutan'", cfg)
        self.assertFalse(gti.is_custom(gti.load_state()))
        self.assertFalse(os.path.exists(gti.APT_HOOK))

    def test_rename_survives_regeneration_and_reapply_idempotent(self):
        self.use_adv_cfg()
        order = ["gnulinux-simple-" + ROOT_UUID, ADV_KEY,
                 "osprober-efi-1234-ABCD"]
        self.set_order(order, [], {ADV_KEY: "Kernel Lain"})
        # grub.cfg dibuat ulang dari nol (update kernel), lalu reapply.
        with open(gti.cfg_path(), "w") as f:
            f.write(ADV_CFG)
        gti.cmd_reapply(argparse.Namespace(if_changed=False))
        cfg = self.read_cfg()
        self.assertIn("submenu 'Kernel Lain'", cfg)
        self.assertIn("(recovery mode)'", cfg)
        # Reapply lagi pada cfg yang sudah ter-rename: judul asli di
        # pengaturan tidak boleh tertimpa nama baru.
        st = gti.load_state()
        again = gti.apply_state(cfg, st)
        self.assertIn("submenu 'Kernel Lain'", again)
        self.assertEqual(st["titles"][ADV_KEY],
                         "Advanced options for Ubuntu")

    def test_grub_default_warning_on_rename(self):
        self.use_adv_cfg()
        with open(gti.DEFAULT_GRUB) as f:
            text = f.read()
        with open(gti.DEFAULT_GRUB, "w") as f:
            f.write(text.replace(
                "GRUB_DEFAULT=0",
                'GRUB_DEFAULT="Advanced options for Ubuntu"'))
        out = self.set_order([], [], {ADV_KEY: "Kernel Lain"})
        self.assertIn("GRUB_DEFAULT", out)
        self.assertIn("diganti nama", out)

    def test_clean_state_renames_and_hook_with_rename_only(self):
        st = gti._clean_state({"renames": {
            "mint": " Mint Saya ", "windows": "a'b",
            gti.RESCUE_IDS[0]: "Baru", "uefi": ""}})
        self.assertEqual(st["renames"], {"mint": "Mint Saya"})
        self.assertTrue(gti.is_custom(st))
        self.set_order(["mint", "advanced", "windows", "uefi"], [],
                       {"mint": "Mint Saya"})
        self.assertTrue(os.path.isfile(gti.APT_HOOK))

    def test_rename_entry_without_id_keeps_identity(self):
        cfg = ("menuentry 'Entri Saya' {\n    true\n}\n"
               "menuentry 'Linux Mint' --id mint {\n"
               "    linux /vmlinuz root=/dev/sda1\n}\n")
        with open(self.cfg_src, "w") as f:
            f.write(cfg)
        with open(gti.cfg_path(), "w") as f:
            f.write(cfg)
        self.set_order(["t:Entri Saya", "mint"], [],
                       {"t:Entri Saya": "Entri Baru"})
        self.assertIn("menuentry 'Entri Baru'", self.read_cfg())
        rows = self.entries_rows()
        self.assertEqual(rows["t:Entri Saya"]["title"], "Entri Baru")
        self.assertEqual(rows["t:Entri Saya"]["original_title"],
                         "Entri Saya")
        self.assertTrue(rows["t:Entri Saya"]["renamed"])
        # Terapkan lagi dari daftar itu (seperti GUI): tetap menempel.
        self.set_order(["t:Entri Saya", "mint"], [],
                       {"t:Entri Saya": "Entri Baru"})
        self.assertIn("menuentry 'Entri Baru'", self.read_cfg())


class TestPrivilegedCommand(Sandbox):
    def setUp(self):
        super().setUp()
        self.saved_pkexec = gti._pkexec_path
        gti._pkexec_path = lambda: "/usr/bin/pkexec"

    def tearDown(self):
        gti._pkexec_path = self.saved_pkexec
        os.environ.pop("APPIMAGE", None)
        super().tearDown()

    def test_helper_current_uses_helper(self):
        gti.install_helper()
        cmd = gti._privileged_command(["disable"])
        self.assertEqual(cmd, ["/usr/bin/pkexec", gti.real_path(gti.HELPER), "disable"])

    def test_appimage_reexec_not_mount_path(self):
        fake = os.path.join(self.root, "Aplikasi.AppImage")
        with open(fake, "w") as f:
            f.write("x")
        os.environ["APPIMAGE"] = fake
        cmd = gti._privileged_command(["disable"])
        self.assertEqual(cmd[:3], ["/usr/bin/pkexec", fake, "__helper-run"])
        cmd = gti._privileged_command(["uninstall-helper"])
        self.assertEqual(cmd, ["/usr/bin/pkexec", fake, "uninstall-helper"])

    def test_helper_run_dispatch(self):
        rc = gti.main(["__helper-run",
                       json.dumps(["backup", "--note", "lewat helper"])])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(gti.HELPER))
        self.assertTrue(gti.list_backups())
        rc = gti.main(["__helper-run", json.dumps(["gui"])])
        self.assertEqual(rc, 1)


class TestPrepareInstall(Sandbox):
    def test_archive_extracted_before_elevation_and_cleaned(self):
        zpath = os.path.join(self.root, "tema-keren.zip")
        with zipfile.ZipFile(zpath, "w") as z:
            z.writestr("tema/theme.txt", 'desktop-image: "bg.png"\n')
            z.writestr("tema/bg.png", b"GAMBAR")
        a = argparse.Namespace(source=zpath, name=None, gfxmode=None,
                               no_update=False)
        argv = gti._prepare_install_argv(a)
        self.assertEqual(argv[0], "install")
        self.assertIn("--cleanup-temp", argv)
        tmp = argv[argv.index("--cleanup-temp") + 1]
        self.assertTrue(os.path.isdir(tmp))
        # Proses admin memasang dari folder hasil ekstrak lalu membersihkannya.
        ns = gti._build_parser().parse_args(argv)
        gti.cmd_install(ns)
        self.assertFalse(os.path.exists(tmp))
        self.assertEqual(gti.active_theme_path(),
                         "/boot/grub/themes/tema-keren/theme.txt")


USER_CUSTOM = """#!/bin/sh
exec tail -n +3 $0
# entri buatan pengguna, jangan dihapus
menuentry 'Entri Saya' --id entri-saya {
    linux /vmlinuz root=/dev/sda2
}
"""


class TestRescue(Sandbox):
    def test_install_success_gtr(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_rescue_install(self.rescue_args())
        text = self.read_custom40()
        self.assertTrue(text.startswith("#!/bin/sh\nexec tail -n +3 $0\n"))
        self.assertTrue(os.access(gti.CUSTOM_40, os.X_OK))
        self.assertEqual(text.count(gti.RESCUE_BEGIN), 1)
        for rid, hk, tag in zip(gti.RESCUE_IDS, "gtr", "GTR"):
            self.assertIn("--hotkey=%s" % hk, text)
            self.assertIn("--id %s" % rid, text)
            self.assertIn("[%s]" % tag, text)
        self.assertIn("Distro Uji", text)
        self.assertIn("--class distrouji --class gnu-linux --class gnu "
                      "--class os", text)
        # UUID dari fstab sandbox, bukan hardcode.
        self.assertIn("search --no-floppy --fs-uuid --set=root %s"
                      % ROOT_UUID, text)
        self.assertIn("linux /vmlinuz root=UUID=%s ro quiet splash"
                      % ROOT_UUID, text)
        self.assertIn("set gfxpayload=text", text)
        self.assertIn("nomodeset systemd.unit=multi-user.target", text)
        t_line = [l for l in text.splitlines()
                  if "nomodeset" in l][0]
        self.assertNotIn("quiet", t_line)
        self.assertNotIn("splash", t_line)
        self.assertIn("configfile /boot/grub/grub.cfg", text)
        self.assertIn("insmod part_gpt", text)  # disalin dari grub.cfg
        cfg = self.read_cfg()
        for rid in gti.RESCUE_IDS:
            self.assertIn(rid, cfg)
        self.assertTrue(os.path.isfile(gti.APT_HOOK))  # hook rescue saja
        backups = gti.list_backups()
        self.assertTrue(backups)
        d = os.path.join(gti.BACKUP_DIR, backups[0]["id"])
        with open(os.path.join(d, "manifest.json")) as f:
            self.assertFalse(json.load(f)["has_custom40"])
        status = gti.rescue_status_data()
        self.assertTrue(status["installed"])
        self.assertEqual(status["hotkeys"], {"g": "g", "t": "t", "r": "r"})
        self.assertEqual(len(status["entries_in_cfg"]), 3)
        self.assertTrue(status["detection"]["supported"])
        self.assertNotIn(ROOT_UUID, json.dumps(status))

    def test_idempotent_and_update_hotkeys(self):
        gti.cmd_rescue_install(self.rescue_args())
        first = self.read_custom40()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertIn("sudah terpasang", buf.getvalue())
        self.assertEqual(self.read_custom40(), first)
        gti.cmd_rescue_install(self.rescue_args("x", "y", "z"))
        text = self.read_custom40()
        self.assertEqual(text.count(gti.RESCUE_BEGIN), 1)
        self.assertIn("--hotkey=x", text)
        self.assertIn("[X]", text)
        self.assertNotIn("--hotkey=g", text)
        cfg = self.read_cfg()
        self.assertIn("--hotkey=z", cfg)
        self.assertNotIn("--hotkey=r", cfg)

    def test_user_custom_preserved_and_nonexec_warning(self):
        self.write_custom40(USER_CUSTOM, mode=0o644)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertIn("ikut aktif", buf.getvalue())
        text = self.read_custom40()
        self.assertIn("Entri Saya", text)
        self.assertIn("# entri buatan pengguna, jangan dihapus", text)
        self.assertTrue(os.access(gti.CUSTOM_40, os.X_OK))
        self.assertIn("entri-saya", self.read_cfg())

    def test_non_tail_and_broken_markers_rejected_unchanged(self):
        script = "#!/bin/sh\necho halo\nmenuentry 'X' { true; }\n"
        self.write_custom40(script)
        before_cfg = self.read_cfg()
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertEqual(self.read_custom40(), script)
        self.assertEqual(self.read_cfg(), before_cfg)
        broken = USER_CUSTOM + gti.RESCUE_BEGIN + "\nmenuentry 'Y' { true; }\n"
        self.write_custom40(broken)
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertEqual(self.read_custom40(), broken)
        dup = (USER_CUSTOM + gti.RESCUE_BEGIN + "\n" + gti.RESCUE_END
               + "\n" + gti.RESCUE_BEGIN + "\n" + gti.RESCUE_END + "\n")
        self.write_custom40(dup)
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_remove(argparse.Namespace())
        self.assertEqual(self.read_custom40(), dup)

    def test_hotkey_validation_and_conflicts(self):
        for args in (self.rescue_args("gg", "t", "r"),
                     self.rescue_args("g", "g", "r"),
                     self.rescue_args("e", "t", "r"),
                     self.rescue_args("g", "c", "r"),
                     self.rescue_args("!", "t", "r")):
            with self.assertRaises(gti.Fail):
                gti.cmd_rescue_install(args)
            self.assertFalse(os.path.exists(gti.CUSTOM_40))
        # Bentrok dengan entri custom pengguna.
        conflict = USER_CUSTOM.replace(
            "menuentry 'Entri Saya' --id entri-saya",
            "menuentry 'Entri Saya' --hotkey=g --id entri-saya")
        self.write_custom40(conflict)
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertEqual(self.read_custom40(), conflict)
        # Bentrok dengan entri non-penyelamat di grub.cfg.
        self.write_custom40(USER_CUSTOM)
        with open(self.cfg_src, "w") as f:
            f.write(CFG.replace("menuentry 'Windows' --id windows",
                                "menuentry 'Windows' --hotkey=t --id windows"))
        with open(gti.cfg_path(), "w") as f:
            f.write(gti.read_text(self.cfg_src))
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertEqual(self.read_custom40(), USER_CUSTOM)

    def test_remove_clean_preserves_user(self):
        self.write_custom40(USER_CUSTOM)
        gti.cmd_rescue_install(self.rescue_args())
        gti.cmd_rescue_remove(argparse.Namespace())
        text = self.read_custom40()
        self.assertIn("Entri Saya", text)
        self.assertNotIn(gti.RESCUE_BEGIN, text)
        cfg = self.read_cfg()
        self.assertNotIn("gti-penyelamat", cfg)
        self.assertIn("entri-saya", cfg)
        self.assertFalse(os.path.exists(gti.APT_HOOK))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_rescue_remove(argparse.Namespace())
        self.assertIn("tidak terpasang", buf.getvalue())

    def test_rollback_on_mkconfig_failure(self):
        self.write_custom40(USER_CUSTOM, mode=0o644)
        before_cfg = self.read_cfg()
        self.write_mkconfig(ok=False)
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertEqual(self.read_custom40(), USER_CUSTOM)
        self.assertEqual(stat.S_IMODE(os.stat(gti.CUSTOM_40).st_mode),
                         0o644)
        self.assertEqual(self.read_cfg(), before_cfg)
        # Rollback remove juga.
        self.write_mkconfig(ok=True)
        gti.cmd_rescue_install(self.rescue_args())
        installed = self.read_custom40()
        before_cfg = self.read_cfg()
        self.write_mkconfig(ok=False)
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_remove(argparse.Namespace())
        self.assertEqual(self.read_custom40(), installed)
        self.assertEqual(self.read_cfg(), before_cfg)

    def test_run_update_fails_if_rescue_missing_in_result(self):
        gti.cmd_rescue_install(self.rescue_args())
        before_cfg = self.read_cfg()
        os.chmod(gti.CUSTOM_40, 0o644)  # mkconfig tidak menjalankannya
        with self.assertRaises(gti.Fail):
            gti.run_update()
        self.assertEqual(self.read_cfg(), before_cfg)

    def test_backup_restore_custom40(self):
        gti.cmd_rescue_install(self.rescue_args())
        bid = gti.make_backup("dengan penyelamat", kind="manual")
        d = os.path.join(gti.BACKUP_DIR, bid)
        self.assertEqual(stat.S_IMODE(
            os.stat(os.path.join(d, "40_custom")).st_mode), 0o600)
        gti.cmd_rescue_remove(argparse.Namespace())
        self.assertNotIn(gti.RESCUE_BEGIN, self.read_custom40())
        gti.cmd_restore(argparse.Namespace(id=bid))
        self.assertIn(gti.RESCUE_BEGIN, self.read_custom40())
        self.assertIn("gti-penyelamat-g", self.read_cfg())
        self.assertTrue(os.path.isfile(gti.APT_HOOK))
        # Cadangan sebelum penyelamat (40_custom tidak ada) menghapusnya.
        os.remove(gti.CUSTOM_40)
        bid2 = gti.make_backup("tanpa 40_custom", kind="manual")
        gti.cmd_rescue_install(self.rescue_args())
        gti.cmd_restore(argparse.Namespace(id=bid2))
        self.assertFalse(os.path.exists(gti.CUSTOM_40))
        self.assertNotIn("gti-penyelamat", self.read_cfg())
        self.assertFalse(os.path.exists(gti.APT_HOOK))

    def test_restore_old_backup_without_custom40_marker(self):
        gti.cmd_rescue_install(self.rescue_args())
        bid = gti.make_backup("cadangan lama", kind="manual")
        d = os.path.join(gti.BACKUP_DIR, bid)
        with open(os.path.join(d, "manifest.json")) as f:
            meta = json.load(f)
        del meta["has_custom40"]
        del meta["custom40_mode"]
        with open(os.path.join(d, "manifest.json"), "w") as f:
            json.dump(meta, f)
        os.remove(os.path.join(d, "40_custom"))
        before = self.read_custom40()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_restore(argparse.Namespace(id=bid))
        self.assertIn("tidak memuat 40_custom", buf.getvalue())
        self.assertEqual(self.read_custom40(), before)

    def test_reset_removes_block_preserves_user_and_rollback(self):
        self.write_custom40(USER_CUSTOM)
        gti.cmd_rescue_install(self.rescue_args())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_reset(argparse.Namespace())
        self.assertIn("Entri penyelamat hotkey juga dihapus",
                      buf.getvalue())
        text = self.read_custom40()
        self.assertIn("Entri Saya", text)
        self.assertNotIn(gti.RESCUE_BEGIN, text)
        self.assertNotIn("gti-penyelamat", self.read_cfg())
        self.assertIn("entri-saya", self.read_cfg())
        self.assertFalse(os.path.exists(gti.APT_HOOK))
        # Rollback reset saat mkconfig gagal.
        gti.cmd_rescue_install(self.rescue_args())
        installed = self.read_custom40()
        self.write_mkconfig(ok=False)
        with self.assertRaises(gti.Fail):
            gti.cmd_reset(argparse.Namespace())
        self.assertEqual(self.read_custom40(), installed)

    def test_never_hidden_apply_and_set_order(self):
        gti.cmd_rescue_install(self.rescue_args())
        cfg = self.read_cfg()
        st = {"order": [], "hidden": list(gti.RESCUE_IDS) + ["windows"],
              "titles": {}, "cfg_sha": ""}
        new = gti.apply_state(cfg, st)
        for rid in gti.RESCUE_IDS:
            self.assertIn(rid, new)
        self.assertNotIn("--id windows", new)
        data = json.dumps({"order": [], "hidden": [gti.RESCUE_IDS[0]]})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_set_order(argparse.Namespace(data=data))
        self.assertIn("tidak boleh disembunyikan", buf.getvalue())
        self.assertEqual(gti.load_state()["hidden"], [])
        self.assertIn("gti-penyelamat-g", self.read_cfg())
        # entries JSON menandai rescue dan tidak hidden.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_entries(argparse.Namespace())
        rows = {r["key"]: r for r in json.loads(buf.getvalue())["entries"]}
        self.assertTrue(rows[gti.RESCUE_IDS[0]]["rescue"])
        self.assertFalse(rows[gti.RESCUE_IDS[0]]["hidden"])

    def test_hook_rescue_only_and_reapply_restores_missing(self):
        gti.cmd_rescue_install(self.rescue_args())
        self.assertFalse(gti.is_custom(gti.load_state()))
        self.assertTrue(os.path.isfile(gti.APT_HOOK))
        # apt membuat ulang grub.cfg tanpa penyelamat (simulasi).
        with open(gti.cfg_path(), "w") as f:
            f.write(CFG)
        gti.cmd_reapply(argparse.Namespace(if_changed=True))
        self.assertIn("gti-penyelamat-g", self.read_cfg())
        # Sudah benar + sha sama: tidak bekerja lagi.
        before = self.read_cfg()
        gti.cmd_reapply(argparse.Namespace(if_changed=True))
        self.assertEqual(self.read_cfg(), before)
        # Reset urutan tidak menghapus hook selama penyelamat terpasang.
        gti.cmd_reset_order(argparse.Namespace())
        self.assertTrue(os.path.isfile(gti.APT_HOOK))
        self.assertIn("gti-penyelamat-g", self.read_cfg())

    def test_separate_boot_paths(self):
        with open(os.path.join(self.root, "etc/fstab"), "a") as f:
            f.write("UUID=%s /boot ext4 defaults 0 2\n" % BOOT_UUID)
        with open(os.path.join(self.root, "proc/mounts"), "a") as f:
            f.write("/dev/sda3 /boot ext4 rw,relatime 0 0\n")
        os.symlink("vmlinuz-6.8.0-1-generic",
                   os.path.join(self.root, "boot/vmlinuz"))
        os.symlink("initrd.img-6.8.0-1-generic",
                   os.path.join(self.root, "boot/initrd.img"))
        gti.cmd_rescue_install(self.rescue_args())
        text = self.read_custom40()
        self.assertIn("search --no-floppy --fs-uuid --set=root %s"
                      % BOOT_UUID, text)
        self.assertIn("linux /vmlinuz root=UUID=%s" % ROOT_UUID, text)
        self.assertNotIn("linux /boot/vmlinuz", text)
        self.assertIn("configfile /grub/grub.cfg", text)
        self.assertTrue(gti.rescue_status_data()["detection"]
                        ["boot_separate"])

    def test_explicit_kernel_warning_and_reapply_stale(self):
        os.remove(os.path.join(self.root, "vmlinuz"))
        os.remove(os.path.join(self.root, "initrd.img"))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertIn("kernel eksplisit", buf.getvalue())
        text = self.read_custom40()
        self.assertIn("linux /boot/vmlinuz-6.8.0-1-generic", text)
        self.assertTrue(gti.rescue_status_data()["detection"]
                        ["stale_risk"])
        # Kernel lebih baru muncul; reapply meregenerasi blok.
        for name in ("vmlinuz-6.9.0-2-generic",
                     "initrd.img-6.9.0-2-generic"):
            with open(os.path.join(self.root, "boot", name), "w") as f:
                f.write("baru")
        gti.cmd_reapply(argparse.Namespace(if_changed=True))
        text = self.read_custom40()
        self.assertIn("linux /boot/vmlinuz-6.9.0-2-generic", text)
        self.assertIn("vmlinuz-6.9.0-2-generic", self.read_cfg())

    def test_btrfs_subvol_prefix_and_rootflags(self):
        with open(os.path.join(self.root, "etc/fstab"), "w") as f:
            f.write("UUID=%s / btrfs subvol=@ 0 0\n" % ROOT_UUID)
        with open(os.path.join(self.root, "proc/mounts"), "w") as f:
            f.write("/dev/sda2 / btrfs rw,subvol=/@,subvolid=256 0 0\n")
        gti.cmd_rescue_install(self.rescue_args())
        text = self.read_custom40()
        self.assertIn("linux /@/vmlinuz root=UUID=%s ro "
                      "rootflags=subvol=@ quiet splash" % ROOT_UUID, text)
        self.assertIn("initrd /@/initrd.img", text)
        self.assertIn("configfile /@/boot/grub/grub.cfg", text)

    def test_unsupported_configs_rejected(self):
        # UUID root tidak ketemu.
        with open(os.path.join(self.root, "etc/fstab"), "w") as f:
            f.write("/dev/sda2 / ext4 defaults 0 1\n")
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertFalse(os.path.exists(gti.CUSTOM_40))
        # Root LUKS tanpa /boot terpisah.
        with open(os.path.join(self.root, "etc/fstab"), "w") as f:
            f.write("UUID=%s / ext4 defaults 0 1\n" % ROOT_UUID)
        with open(os.path.join(self.root, "proc/mounts"), "w") as f:
            f.write("/dev/mapper/cryptroot / ext4 rw 0 0\n")
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertFalse(os.path.exists(gti.CUSTOM_40))
        # Kernel tanpa pasangan initrd.
        with open(os.path.join(self.root, "proc/mounts"), "w") as f:
            f.write("/dev/sda2 / ext4 rw 0 0\n")
        os.remove(os.path.join(self.root, "vmlinuz"))
        os.remove(os.path.join(self.root, "initrd.img"))
        os.remove(os.path.join(self.root,
                               "boot/initrd.img-6.8.0-1-generic"))
        with self.assertRaises(gti.Fail):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertFalse(os.path.exists(gti.CUSTOM_40))
        status = gti.rescue_status_data()
        self.assertFalse(status["detection"]["supported"])
        self.assertTrue(status["detection"]["error"])

    def test_cmdline_unsafe_fallback(self):
        with open(gti.DEFAULT_GRUB, "w") as f:
            f.write('GRUB_DEFAULT=0\n'
                    'GRUB_CMDLINE_LINUX="quiet $(jahat); rm"\n'
                    'GRUB_CMDLINE_LINUX_DEFAULT="splash"\n')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_rescue_install(self.rescue_args())
        self.assertIn("tidak aman disalin", buf.getvalue())
        text = self.read_custom40()
        self.assertNotIn("jahat", text)
        self.assertIn("ro quiet splash", text)

    def test_usb_driver_storage_detection(self):
        base = os.path.join(self.root, "sys/bus/usb/devices")
        os.makedirs(os.path.join(base, "1-1"))
        os.makedirs(os.path.join(base, "1-2"))
        with open(os.path.join(base, "1-1/product"), "w") as f:
            f.write("Realtek Driver Storage\n")
        with open(os.path.join(base, "1-2/product"), "w") as f:
            f.write("USB Keyboard\n")
        status = gti.rescue_status_data()
        flagged = [d for d in status["usb_devices"] if d["driver_storage"]]
        self.assertEqual(len(flagged), 1)
        self.assertIn("Driver Storage", flagged[0]["name"])
        self.assertTrue(any("cabut sebelum boot" in w
                            for w in status["warnings"]))

    def test_rescue_status_cli_json(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_rescue_status(argparse.Namespace())
        data = json.loads(buf.getvalue())
        self.assertFalse(data["installed"])
        self.assertTrue(data["detection"]["supported"])
        self.assertIn("rescue-install", gti.ROOT_CMDS)
        self.assertNotIn("rescue-status", gti.ROOT_CMDS)


class TestUsbCdIgnore(Sandbox):
    def set_cmdline(self, linux="", default="quiet splash"):
        with open(gti.DEFAULT_GRUB, "w") as f:
            f.write('GRUB_DEFAULT=0\nGRUB_TIMEOUT=5\n'
                    'GRUB_CMDLINE_LINUX="%s"\n'
                    'GRUB_CMDLINE_LINUX_DEFAULT="%s"\n' % (linux, default))

    def cmdline_value(self, key):
        return gti._var_value(gti.read_default(), key)

    def ignore_args(self, off=False):
        return argparse.Namespace(off=off)

    def test_enable_adds_token_preserves_quiet_splash_idempotent(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_usb_cd_ignore(self.ignore_args())
        self.assertIn("Restart untuk mengujinya", buf.getvalue())
        self.assertEqual(
            self.cmdline_value("GRUB_CMDLINE_LINUX_DEFAULT"),
            "quiet splash " + gti.USB_CD_PARAM)
        self.assertIn(gti.USB_CD_PARAM, self.read_cfg())
        status = gti.rescue_status_data()
        self.assertTrue(status["usb_cd_ignore"]["enabled"])
        self.assertEqual(status["usb_cd_ignore"]["parameter"],
                         gti.USB_CD_PARAM)
        self.assertTrue(gti.list_backups())
        # Idempoten: tidak duplikat, tidak berubah.
        before = gti.read_text(gti.DEFAULT_GRUB)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_usb_cd_ignore(self.ignore_args())
        self.assertIn("sudah aktif", buf.getvalue())
        self.assertEqual(gti.read_text(gti.DEFAULT_GRUB), before)
        self.assertEqual(
            self.cmdline_value("GRUB_CMDLINE_LINUX_DEFAULT")
            .count("usb-storage.quirks="), 1)

    def test_enable_merges_existing_user_quirks(self):
        self.set_cmdline(
            default="quiet usb-storage.quirks=1234:5678:u splash")
        gti.cmd_usb_cd_ignore(self.ignore_args())
        value = self.cmdline_value("GRUB_CMDLINE_LINUX_DEFAULT")
        self.assertEqual(value.count("usb-storage.quirks="), 1)
        self.assertIn("1234:5678:u", value)
        self.assertIn("0bda:1a2b:i", value)
        self.assertIn("0bda:a192:i", value)
        self.assertTrue(value.startswith("quiet splash")
                        or "quiet" in value.split())
        self.assertIn("splash", value.split())

    def test_already_active_in_cmdline_linux_not_duplicated(self):
        self.set_cmdline(linux=gti.USB_CD_PARAM, default="quiet splash")
        # grub.cfg awal belum memuatnya; sinkronisasi tetap berjalan.
        gti.cmd_usb_cd_ignore(self.ignore_args())
        self.assertNotIn("usb-storage.quirks",
                         self.cmdline_value("GRUB_CMDLINE_LINUX_DEFAULT"))
        self.assertIn(gti.USB_CD_PARAM, self.read_cfg())
        self.assertTrue(gti.usb_cd_ignore_enabled())

    def test_disable_removes_only_ours_keeps_other_quirks(self):
        self.set_cmdline(
            linux="usb-storage.quirks=0bda:1a2b:i,9999:8888:u",
            default="quiet splash usb-storage.quirks=0bda:a192:i,"
                    "1234:5678:u")
        gti.cmd_usb_cd_ignore(self.ignore_args(off=True))
        self.assertEqual(self.cmdline_value("GRUB_CMDLINE_LINUX"),
                         "usb-storage.quirks=9999:8888:u")
        self.assertEqual(
            self.cmdline_value("GRUB_CMDLINE_LINUX_DEFAULT"),
            "quiet splash usb-storage.quirks=1234:5678:u")
        cfg = self.read_cfg()
        self.assertNotIn("0bda:1a2b:i", cfg)
        self.assertNotIn("0bda:a192:i", cfg)
        self.assertIn("1234:5678:u", cfg)
        self.assertFalse(gti.rescue_status_data()
                         ["usb_cd_ignore"]["enabled"])
        # Idempoten mati.
        before = gti.read_text(gti.DEFAULT_GRUB)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_usb_cd_ignore(self.ignore_args(off=True))
        self.assertIn("sudah mati", buf.getvalue())
        self.assertEqual(gti.read_text(gti.DEFAULT_GRUB), before)

    def test_unsafe_cmdline_rejected_unchanged(self):
        for linux, default in (("quiet $(jahat)", "splash"),
                               ("", 'quiet "splash"'),
                               ("", "quiet `id`")):
            self.set_cmdline(linux=linux, default=default)
            before = gti.read_text(gti.DEFAULT_GRUB)
            before_cfg = self.read_cfg()
            with self.assertRaises(gti.Fail):
                gti.cmd_usb_cd_ignore(self.ignore_args())
            self.assertEqual(gti.read_text(gti.DEFAULT_GRUB), before)
            self.assertEqual(self.read_cfg(), before_cfg)
            with self.assertRaises(gti.Fail):
                gti.cmd_usb_cd_ignore(self.ignore_args(off=True))
            self.assertEqual(gti.read_text(gti.DEFAULT_GRUB), before)

    def test_rollback_on_mkconfig_failure(self):
        self.write_custom40(USER_CUSTOM)
        gti.cmd_rescue_install(self.rescue_args())
        before_default = gti.read_text(gti.DEFAULT_GRUB)
        before_custom = self.read_custom40()
        before_cfg = self.read_cfg()
        self.write_mkconfig(ok=False)
        with self.assertRaises(gti.Fail):
            gti.cmd_usb_cd_ignore(self.ignore_args())
        self.assertEqual(gti.read_text(gti.DEFAULT_GRUB), before_default)
        self.assertEqual(self.read_custom40(), before_custom)
        self.assertEqual(self.read_cfg(), before_cfg)

    def test_rescue_block_regenerated_with_and_without_token(self):
        gti.cmd_rescue_install(self.rescue_args("x", "y", "z"))
        self.assertNotIn("usb-storage.quirks", self.read_custom40())
        gti.cmd_usb_cd_ignore(self.ignore_args())
        text = self.read_custom40()
        self.assertIn("--hotkey=x", text)  # hotkey lama dipertahankan
        g_lines = [l for l in text.splitlines()
                   if "gfxpayload" not in l and "linux /vmlinuz" in l]
        self.assertTrue(g_lines)
        for line in g_lines:  # entri G dan T
            self.assertIn("0bda:1a2b:i", line)
            self.assertIn("0bda:a192:i", line)
        cfg = self.read_cfg()
        self.assertIn("gti-penyelamat-g", cfg)
        gti.cmd_usb_cd_ignore(self.ignore_args(off=True))
        self.assertNotIn("usb-storage.quirks", self.read_custom40())
        self.assertNotIn("0bda:1a2b:i", self.read_cfg())
        self.assertIn("--hotkey=x", self.read_custom40())

    def test_reset_keeps_usb_cd_ignore(self):
        gti.cmd_usb_cd_ignore(self.ignore_args())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_reset(argparse.Namespace())
        self.assertIn("tetap aktif", buf.getvalue())
        self.assertTrue(gti.usb_cd_ignore_enabled())
        self.assertIn(gti.USB_CD_PARAM, self.read_cfg())

    def test_status_json_and_root_cmd(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_rescue_status(argparse.Namespace())
        data = json.loads(buf.getvalue())
        self.assertEqual(data["usb_cd_ignore"],
                         {"enabled": False,
                          "parameter": gti.USB_CD_PARAM})
        self.assertIn("usb-cd-ignore", gti.ROOT_CMDS)


class _FakeResponse:
    def __init__(self, body, url, status=200, headers=None):
        self._body = body
        self._url = url
        self.status = status
        self.headers = headers or {}
        self._pos = 0

    def read(self, n=-1):
        if n is None or n < 0:
            chunk = self._body[self._pos:]
            self._pos = len(self._body)
            return chunk
        chunk = self._body[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def geturl(self):
        return self._url

    def close(self):
        pass


def _release_payload(version="1.3.0", body=b"\x7fELF-appimage-baru",
                     digest=True, sha_asset=False, asset_name=None,
                     url=None, notes="Perbaikan penting."):
    name = asset_name or ("Pemasang-Tema-GRUB-%s-x86_64.AppImage" % version)
    asset = {"name": name, "size": len(body),
             "browser_download_url": url or (
                 "https://github.com/dumyryzen203/Pemasang-Tema-GRUB/"
                 "releases/download/v%s/%s" % (version, name))}
    if digest:
        asset["digest"] = "sha256:" + hashlib.sha256(body).hexdigest()
    assets = [asset]
    if sha_asset:
        assets.append({
            "name": name + ".sha256", "size": 90,
            "browser_download_url": (
                "https://github.com/dumyryzen203/Pemasang-Tema-GRUB/"
                "releases/download/v%s/%s.sha256" % (version, name))})
    payload = {"tag_name": "v" + version, "body": notes,
               "html_url": ("https://github.com/dumyryzen203/"
                            "Pemasang-Tema-GRUB/releases/tag/v" + version),
               "assets": assets}
    return payload, body


def _mock_opener(payload, body, sha_body=None, final_url=None):
    def opener(url, timeout):
        if url == gti.UPDATE_API_URL:
            releases = payload if isinstance(payload, list) else [payload]
            return _FakeResponse(json.dumps(releases).encode(), url)
        if url.endswith(".sha256"):
            return _FakeResponse(sha_body or b"", final_url or url)
        return _FakeResponse(body, final_url or url)
    return opener


def _atom_feed(entries):
    """entries: [(tag, catatan_html)] -> bytes feed Atom seperti GitHub."""
    items = []
    for tag, notes in entries:
        tag = tag.replace("&", "&amp;")  # seperti feed GitHub asli
        items.append(
            "<entry><id>tag:github.com,2008:Repository/1/%s</id>"
            "<link rel=\"alternate\" href=\"https://github.com/"
            "dumyryzen203/Pemasang-Tema-GRUB/releases/tag/%s\"/>"
            "<title>Rilis %s</title>"
            "<content type=\"html\">&lt;p&gt;%s&lt;/p&gt;</content>"
            "</entry>" % (tag, tag, tag, notes))
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
            "<feed xmlns=\"http://www.w3.org/2005/Atom\">"
            + "".join(items) + "</feed>").encode()


def _atom_opener(feed, body, sha_body=None, api_code=403,
                 head_size="auto", sha_error=False):
    """API gagal (default 403 rate limit), feed Atom menjawab."""
    def opener(url, timeout, method=None):
        if url == gti.UPDATE_API_URL:
            raise gti.urllib.error.HTTPError(url, api_code, "x",
                                             None, None)
        if url == gti.UPDATE_ATOM_URL:
            if isinstance(feed, Exception):
                raise feed
            return _FakeResponse(feed, url)
        if url.endswith(".sha256"):
            if sha_error:
                raise gti.urllib.error.HTTPError(url, 404, "x",
                                                 None, None)
            return _FakeResponse(sha_body or b"", url)
        if method == "HEAD":
            if head_size is None:
                raise gti.urllib.error.URLError("HEAD gagal")
            size = len(body) if head_size == "auto" else head_size
            return _FakeResponse(b"", url,
                                 headers={"Content-Length": str(size)})
        return _FakeResponse(body, url)
    return opener


class TestUpdate(Sandbox):
    def setUp(self):
        super().setUp()
        self.saved_euid = gti._euid
        gti._euid = lambda: 1000
        self.saved_appimage_env = os.environ.pop("APPIMAGE", None)

    def tearDown(self):
        gti._euid = self.saved_euid
        os.environ.pop("APPIMAGE", None)
        if self.saved_appimage_env:
            os.environ["APPIMAGE"] = self.saved_appimage_env
        super().tearDown()

    def test_version_compare_and_latest(self):
        self.assertEqual(gti._parse_version("v1.10.2"), (1, 10, 2))
        self.assertIsNone(gti._parse_version("rilis-1"))
        payload, body = _release_payload(version=gti.VERSION)
        data = gti.update_check_data(opener=_mock_opener(payload, body))
        self.assertFalse(data["available"])
        self.assertIsNone(data["error"])
        payload, body = _release_payload(version="0.9.0")
        data = gti.update_check_data(opener=_mock_opener(payload, body))
        self.assertFalse(data["available"])  # downgrade tidak ditawarkan
        payload, body = _release_payload(version="1.3.0")
        data = gti.update_check_data(opener=_mock_opener(payload, body))
        self.assertTrue(data["available"])
        self.assertTrue(data["can_install"])
        self.assertEqual(data["size"], len(body))
        self.assertIn("Perbaikan", data["notes"])

    def test_non_version_release_ignored_highest_version_wins(self):
        # Repo bisa memuat rilis paket non-versi sebagai rilis terbaru;
        # itu tidak boleh menghalangi pembaruan versi aplikasi.
        payload, body = _release_payload(version="1.3.0")
        older, _ = _release_payload(version="1.1.5")
        paket = {"tag_name": "Paket_Aplikasi_dan_Tema", "body": "tema",
                 "html_url": "https://github.com/dumyryzen203/"
                             "Pemasang-Tema-GRUB/releases/tag/paket",
                 "assets": []}
        draft, _ = _release_payload(version="9.9.9")
        draft["draft"] = True
        data = gti.update_check_data(
            opener=_mock_opener([paket, older, draft, payload], body))
        self.assertTrue(data["available"])
        self.assertEqual(data["latest"], "1.3.0")
        self.assertTrue(data["can_install"])
        # Hanya rilis non-versi: belum ada rilis versi aplikasi.
        data = gti.update_check_data(opener=_mock_opener([paket], body))
        self.assertFalse(data["available"])
        self.assertIn("Belum ada rilis versi", data["error"])

    def test_no_release_404_and_network_error(self):
        def opener404(url, timeout):
            raise gti.urllib.error.HTTPError(url, 404, "Not Found",
                                             None, None)
        data = gti.update_check_data(opener=opener404)
        self.assertFalse(data["available"])
        self.assertIn("Belum ada rilis", data["error"])

        def opener_down(url, timeout):
            raise gti.urllib.error.URLError("tidak ada jaringan")
        data = gti.update_check_data(opener=opener_down)
        self.assertIn("API GitHub tidak dapat dihubungi", data["error"])
        self.assertIn("jalur cadangan juga gagal", data["error"])
        self.assertIsNone(data["source"])

    def test_wrong_asset_and_evil_url_rejected(self):
        payload, body = _release_payload(asset_name="aplikasi-lain.AppImage")
        data = gti.update_check_data(opener=_mock_opener(payload, body))
        self.assertFalse(data["available"])
        self.assertIn("tidak ditemukan", data["error"])
        payload, body = _release_payload(
            url="https://jahat.example/Pemasang-Tema-GRUB-1.3.0-x86_64.AppImage")
        data = gti.update_check_data(opener=_mock_opener(payload, body))
        self.assertFalse(data["available"])
        self.assertIn("repo resmi", data["error"])
        # Redirect akhir ke host asing juga ditolak saat unduh.
        payload, body = _release_payload()
        target = os.path.join(self.root, "Aplikasi.AppImage")
        with open(target, "wb") as f:
            f.write(b"\x7fELF-lama")
        os.environ["APPIMAGE"] = target
        with self.assertRaises(gti.Fail):
            gti.perform_update(opener=_mock_opener(
                payload, body,
                final_url="https://jahat.example/evil.AppImage"))
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"\x7fELF-lama")

    def test_digest_ok_replaces_atomically_with_backup(self):
        payload, body = _release_payload()
        target = os.path.join(self.root, "Pemasang-Tema-GRUB.AppImage")
        with open(target, "wb") as f:
            f.write(b"\x7fELF-versi-lama")
        os.chmod(target, 0o755)
        os.environ["APPIMAGE"] = target
        result = gti.perform_update(opener=_mock_opener(payload, body))
        self.assertTrue(result["updated"])
        with open(target, "rb") as f:
            self.assertEqual(f.read(), body)
        self.assertTrue(os.access(target, os.X_OK))
        backup = target + ".bak-" + gti.VERSION
        with open(backup, "rb") as f:
            self.assertEqual(f.read(), b"\x7fELF-versi-lama")
        leftovers = [n for n in os.listdir(self.root)
                     if n.startswith(".gti-update-")]
        self.assertEqual(leftovers, [])

    def test_digest_mismatch_keeps_old(self):
        payload, body = _release_payload()
        payload["assets"][0]["digest"] = "sha256:" + "0" * 64
        target = os.path.join(self.root, "Aplikasi.AppImage")
        with open(target, "wb") as f:
            f.write(b"\x7fELF-lama")
        os.environ["APPIMAGE"] = target
        with self.assertRaises(gti.Fail):
            gti.perform_update(opener=_mock_opener(payload, body))
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"\x7fELF-lama")
        self.assertFalse(os.path.exists(target + ".bak-" + gti.VERSION))

    def test_no_digest_no_sha_asset_refused_and_sha_asset_ok(self):
        payload, body = _release_payload(digest=False)
        data = gti.update_check_data(opener=_mock_opener(payload, body))
        self.assertTrue(data["available"])
        self.assertFalse(data["can_install"])
        self.assertIn("SHA-256", data["error"])
        with self.assertRaises(gti.Fail):
            gti.perform_update(opener=_mock_opener(payload, body))
        payload, body = _release_payload(digest=False, sha_asset=True)
        sha_body = ("%s  %s\n" % (
            hashlib.sha256(body).hexdigest(),
            payload["assets"][0]["name"])).encode()
        data = gti.update_check_data(
            opener=_mock_opener(payload, body, sha_body=sha_body))
        self.assertTrue(data["can_install"])
        self.assertEqual(data["sha256_source"], "sha256-asset")

    def test_non_appimage_downloads_to_downloads(self):
        payload, body = _release_payload()
        home = os.path.join(self.root, "home")
        os.makedirs(os.path.join(home, "Downloads"))
        saved_home = os.environ.get("HOME")
        os.environ["HOME"] = home
        try:
            result = gti.perform_update(opener=_mock_opener(payload, body))
        finally:
            if saved_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = saved_home
        self.assertTrue(result["updated"])
        self.assertEqual(os.path.dirname(result["path"]),
                         os.path.join(home, "Downloads"))
        with open(result["path"], "rb") as f:
            self.assertEqual(f.read(), body)
        self.assertTrue(os.access(result["path"], os.X_OK))

    def test_root_rejected_and_not_root_cmd(self):
        gti._euid = lambda: 0
        with self.assertRaises(gti.Fail):
            gti.perform_update(opener=_mock_opener(*_release_payload()))
        with self.assertRaises(gti.Fail):
            gti.cmd_update(argparse.Namespace(yes=True))
        self.assertNotIn("update", gti.ROOT_CMDS)
        self.assertNotIn("update-check", gti.ROOT_CMDS)

    def test_api_403_atom_fallback_finds_update_and_installs(self):
        # Kasus pengguna: API 403 rate limit, rilis v1.2.0 ada.
        body = b"\x7fELF-appimage-1.2.0"
        name = "Pemasang-Tema-GRUB-1.2.0-x86_64.AppImage"
        sha_body = ("%s  %s\n" % (hashlib.sha256(body).hexdigest(),
                                  name)).encode()
        feed = _atom_feed([("v1.2.0", "Perbaikan &amp; fitur baru."),
                           ("Aplikasi_&_Tema_Grub", "paket"),
                           ("v1.1.1", "lama")])
        opener = _atom_opener(feed, body, sha_body=sha_body)
        data = gti.update_check_data(opener=opener, current="1.1.1")
        self.assertEqual(data["source"], "atom")
        self.assertTrue(data["available"])
        self.assertTrue(data["can_install"])
        self.assertEqual(data["latest"], "1.2.0")
        self.assertEqual(data["size"], len(body))  # dari HEAD
        self.assertEqual(
            data["download_url"],
            "https://github.com/dumyryzen203/Pemasang-Tema-GRUB/"
            "releases/download/v1.2.0/" + name)
        self.assertEqual(data["sha256"],
                         hashlib.sha256(body).hexdigest())
        self.assertEqual(data["sha256_source"], "sha256-asset")
        self.assertIn("Perbaikan", data["notes"])
        self.assertNotIn("<p>", data["notes"])
        # Unduhan lewat jalur cadangan terverifikasi + terpasang.
        target = os.path.join(self.root, "Aplikasi.AppImage")
        with open(target, "wb") as f:
            f.write(b"\x7fELF-lama")
        os.environ["APPIMAGE"] = target
        saved_version = gti.VERSION
        gti.VERSION = "1.1.1"
        try:
            result = gti.perform_update(opener=opener)
        finally:
            gti.VERSION = saved_version
        self.assertTrue(result["updated"])
        with open(target, "rb") as f:
            self.assertEqual(f.read(), body)

    def test_api_403_atom_also_fails_error_names_both(self):
        feed = gti.urllib.error.URLError("feed tidak terjangkau")
        data = gti.update_check_data(
            opener=_atom_opener(feed, b""), current="1.1.1")
        self.assertFalse(data["available"])
        self.assertIsNone(data["source"])
        self.assertIn("HTTP 403", data["error"])
        self.assertIn("membatasi permintaan", data["error"])
        self.assertIn("jalur cadangan juga gagal", data["error"])
        self.assertNotIn("Periksa koneksi internet", data["error"])

    def test_atom_only_non_version_and_same_version(self):
        feed = _atom_feed([("Aplikasi_&_Tema_Grub", "paket")])
        data = gti.update_check_data(
            opener=_atom_opener(feed, b""), current="1.1.1")
        self.assertFalse(data["available"])
        self.assertEqual(data["source"], "atom")
        self.assertIn("Belum ada rilis versi", data["error"])
        feed = _atom_feed([("v1.2.1", "sama")])
        data = gti.update_check_data(opener=_atom_opener(feed, b""))
        self.assertFalse(data["available"])  # sudah terbaru
        self.assertIsNone(data["error"])
        self.assertEqual(data["latest"], "1.2.1")
        self.assertEqual(data["source"], "atom")

    def test_atom_sha256_missing_or_broken_refused(self):
        body = b"\x7fELF-baru"
        feed = _atom_feed([("v1.3.0", "baru")])
        # .sha256 tidak bisa diambil
        data = gti.update_check_data(
            opener=_atom_opener(feed, body, sha_error=True))
        self.assertTrue(data["available"])
        self.assertFalse(data["can_install"])
        self.assertIn("SHA-256", data["error"])
        # isi .sha256 rusak
        data = gti.update_check_data(
            opener=_atom_opener(feed, body, sha_body=b"bukan hash\n"))
        self.assertFalse(data["can_install"])
        # hash untuk berkas lain
        wrong = ("%s  Berkas-Lain.AppImage\n"
                 % hashlib.sha256(body).hexdigest()).encode()
        data = gti.update_check_data(
            opener=_atom_opener(feed, body, sha_body=wrong))
        self.assertFalse(data["can_install"])
        self.assertIn("nama berkas lain", data["error"])
        with self.assertRaises(gti.Fail):
            gti.perform_update(
                opener=_atom_opener(feed, body, sha_body=wrong))

    def test_atom_head_fails_size_none_still_installs(self):
        body = b"\x7fELF-tanpa-ukuran"
        name = "Pemasang-Tema-GRUB-1.3.0-x86_64.AppImage"
        sha_body = ("%s  %s\n" % (hashlib.sha256(body).hexdigest(),
                                  name)).encode()
        feed = _atom_feed([("v1.3.0", "baru")])
        opener = _atom_opener(feed, body, sha_body=sha_body,
                              head_size=None)
        data = gti.update_check_data(opener=opener)
        self.assertTrue(data["can_install"])
        self.assertIsNone(data["size"])
        self.assertEqual(gti._size_text(data["size"]), "sekitar 1 MB")
        target = os.path.join(self.root, "Aplikasi.AppImage")
        with open(target, "wb") as f:
            f.write(b"\x7fELF-lama")
        os.environ["APPIMAGE"] = target
        result = gti.perform_update(opener=opener)
        self.assertTrue(result["updated"])
        with open(target, "rb") as f:
            self.assertEqual(f.read(), body)

    def test_api_success_source_api(self):
        payload, body = _release_payload()
        data = gti.update_check_data(opener=_mock_opener(payload, body))
        self.assertEqual(data["source"], "api")
        self.assertTrue(data["can_install"])




# ------------------------------------------------------------------ GUI stub
class _Stub:
    def __init__(self, *a, **k):
        self._text = k.get("label", "")
        self._items = []
        self._active = -1
        self._pages = []
        self._sensitive = True

    def append_page(self, child, label):
        self._pages.append((child, label))

    def set_sensitive(self, value):
        self._sensitive = bool(value)

    def __getattr__(self, name):
        def method(*a, **k):
            return _Stub()
        return method

    def connect(self, *a, **k):
        return 1

    def set_text(self, text):
        self._text = text

    def set_label(self, text):
        self._text = text

    def get_label(self):
        return self._text

    def get_text(self):
        return self._text

    def append_text(self, text):
        self._items.append(text)

    def remove_all(self):
        self._items = []
        self._active = -1

    def set_active(self, i):
        self._active = i

    def get_active_text(self):
        return self._items[self._active] if 0 <= self._active < len(self._items) else None


class _ListStore(_Stub):
    def __init__(self, *a, **k):
        self.rows = []

    def append(self, row):
        self.rows.append(list(row))

    def clear(self):
        self.rows = []

    def __len__(self):
        return len(self.rows)

    def __iter__(self):
        return iter(self.rows)

    def __getitem__(self, path):
        return self.rows[int(path)]


class _TextBuffer(_Stub):
    def __init__(self, *a, **k):
        self.text = ""

    def insert(self, _iter, text):
        self.text += text

    def get_char_count(self):
        return len(self.text)

    def get_end_iter(self):
        return None

    def get_start_iter(self):
        return None

    def get_iter_at_offset(self, _n):
        return None

    def delete(self, *_a):
        self.text = ""

    def create_mark(self, *_a):
        return object()

    def delete_mark(self, *_a):
        pass


def _install_gtk_stub():
    gi = types.ModuleType("gi")
    gi.require_version = lambda *a: None
    repo = types.ModuleType("gi.repository")

    class Window(_Stub):
        instances = []

        def show_all(self):
            Window.instances.append(self)

    gtk = types.SimpleNamespace(
        Window=Window, Box=_Stub, Notebook=_Stub, Frame=_Stub, Entry=_Stub,
        Button=_Stub, Label=_Stub, Image=_Stub, ComboBoxText=_Stub,
        ListStore=_ListStore, TreeView=_Stub, CellRendererToggle=_Stub,
        CellRendererText=_Stub, TreeViewColumn=_Stub, ScrolledWindow=_Stub,
        TextBuffer=_TextBuffer, TextView=_Stub, MessageDialog=_Stub,
        FileChooserDialog=_Stub, FileFilter=_Stub,
        Orientation=types.SimpleNamespace(VERTICAL=1, HORIZONTAL=0),
        WrapMode=types.SimpleNamespace(WORD_CHAR=1),
        MessageType=types.SimpleNamespace(QUESTION=1),
        ButtonsType=types.SimpleNamespace(OK_CANCEL=1),
        ResponseType=types.SimpleNamespace(OK=-5, CANCEL=-6),
        FileChooserAction=types.SimpleNamespace(SELECT_FOLDER=1, OPEN=0),
        main=lambda: None, main_quit=lambda: None,
    )
    glib = types.SimpleNamespace(idle_add=lambda fn, *a: fn(*a))
    pixbuf = types.SimpleNamespace(
        PixbufLoader=_Stub,
        InterpType=types.SimpleNamespace(BILINEAR=1))
    repo.Gtk, repo.GLib, repo.GdkPixbuf = gtk, glib, pixbuf
    gi.repository = repo
    sys.modules["gi"] = gi
    sys.modules["gi.repository"] = repo
    return gtk


class TestGuiStub(Sandbox):
    def test_gui_constructs_and_install_flow(self):
        gtk = _install_gtk_stub()
        saved_priv = gti._privileged_command
        calls = []

        def fake_priv(argv, script=None):
            calls.append(list(argv))
            return ["/bin/true"]
        gti._privileged_command = fake_priv
        try:
            # run_gui membuat jendela; Gtk.main stub langsung kembali.
            # Tangkap instance lewat subclass tidak mudah, jadi uji alur
            # konstruksi + refresh saja di sini, alur install di bawah
            # memakai metode Win yang sama lewat run_gui kedua tidak perlu.
            rc = gti.run_gui()
            self.assertEqual(rc, 0)
            win = gtk.Window.instances[-1]
            tab_labels = [label._text for _child, label
                          in win.controls._pages]
            self.assertIn("Penyelamat", tab_labels)
            self.assertIn("Pembaruan", tab_labels)
            self.assertEqual(win.hotkey_entries["g"].get_text(), "g")
            self.assertFalse(win.btn_update_download._sensitive)
            # Tab Pembaruan menampilkan penyebab asli, bukan generik.
            win.run_json = lambda argv, root, cb, timeout=30: cb(
                {"current": gti.VERSION, "available": False,
                 "error": "GitHub membatasi permintaan dari jaringan "
                          "ini (HTTP 403) dan jalur cadangan juga "
                          "gagal: feed tidak terjangkau."})
            win.on_update_check()
            self.assertIn("HTTP 403",
                          win.update_status.get_text())
            self.assertNotIn("Periksa koneksi internet",
                             win.update_status.get_text())
            win.run_json = lambda argv, root, cb, timeout=30: cb(
                {"error": "TimeoutExpired: update-check"})
            win.on_update_check()
            self.assertIn("TimeoutExpired",
                          win.update_status.get_text())
            # Tombol abaikan mode CD: label mengikuti status.
            self.assertEqual(win.btn_usb_cd.get_label(),
                             "Abaikan mode CD driver WiFi USB")
            self.assertFalse(win.usb_cd_enabled)
            gti.cmd_usb_cd_ignore(argparse.Namespace(off=False))
            # run_json asli menjalankan subproses di sistem sungguhan;
            # beri data status sandbox langsung ke callback-nya.
            win.run_json = lambda argv, root, cb: cb(
                gti.rescue_status_data())
            win.load_rescue()
            self.assertTrue(win.usb_cd_enabled)
            self.assertEqual(win.btn_usb_cd.get_label(),
                             "Matikan abaikan mode CD driver")
            self.assertIn("AKTIF", win.usb_cd_status.get_text())
            # Tab Urutan: entri penyelamat tidak bisa di-uncheck dan
            # tidak bisa diganti nama; entri biasa bisa diganti nama
            # dan kiriman Terapkan memuat renames.
            win.run_json = lambda argv, root, cb: cb({"entries": [
                {"key": gti.RESCUE_IDS[0], "title": "Penyelamat [G]",
                 "original_title": "Penyelamat [G]", "renamed": False,
                 "type": "entry", "hidden": False, "rescue": True},
                {"key": "mint", "title": "Linux Mint",
                 "original_title": "Linux Mint", "renamed": False,
                 "type": "entry", "hidden": False, "rescue": False},
                {"key": "advanced",
                 "title": "Advanced options for Ubuntu",
                 "original_title": "Advanced options for Ubuntu",
                 "renamed": False, "type": "submenu",
                 "hidden": True, "rescue": False}]})
            win.load_entries()
            self.assertEqual(len(win.ostore.rows), 3)
            self.assertFalse(win.ostore.rows[0][5])  # penyelamat
            self.assertTrue(win.ostore.rows[1][5])   # bisa ganti nama
            self.assertFalse(win.ostore.rows[2][0])  # tersembunyi tampil
            win.on_toggle_entry(None, "0")
            self.assertTrue(win.ostore.rows[0][0])
            win.on_name_edited(None, "0", "Nama Baru")
            self.assertEqual(win.ostore.rows[0][1], "Penyelamat [G]")
            win.on_name_edited(None, "1", "a'b")
            self.assertEqual(win.ostore.rows[1][1], "Linux Mint")
            win.on_name_edited(None, "1", "Mint Saya")
            self.assertEqual(win.ostore.rows[1][1], "Mint Saya")
            sent = []
            orig_start = win.start
            win.start = lambda argv, *a, **k: sent.append(list(argv))
            win.confirm = lambda text: True
            try:
                win.on_apply_order()
            finally:
                win.start = orig_start
            self.assertEqual(sent[0][:2], ["set-order", "--data"])
            payload = json.loads(sent[0][2])
            self.assertEqual(payload["renames"], {"mint": "Mint Saya"})
            self.assertEqual(payload["hidden"], ["advanced"])
            # Kembalikan nama asli entri terpilih.
            win.ostore.rows[1][1] = win.ostore.rows[1][4]
            self.assertEqual(win.ostore.rows[1][1], "Linux Mint")
            # Alur pasang dari arsip: ekstrak sebagai pengguna, lalu perintah
            # admin menerima folder hasil ekstrak + cleanup-temp.
            zpath = os.path.join(self.root, "tema-gui.zip")
            with zipfile.ZipFile(zpath, "w") as z:
                z.writestr("tema/theme.txt", 'desktop-image: "bg.png"\n')
                z.writestr("tema/bg.png", b"GAMBAR")
            win.confirm = lambda text: True
            win.set_source(zpath)
            win.name_entry.set_text("tema-gui")
            win.gfx_entry.set_text("")
            win.on_install()
            for _ in range(100):
                if calls and not win.busy:
                    break
                time.sleep(0.05)
            self.assertTrue(calls, "perintah admin tidak dipanggil")
            self.assertEqual(calls[0][0], "install")
            self.assertIn("--cleanup-temp", calls[0])
            self.assertFalse(win.busy)
            time.sleep(0.5)  # thread refresh selesai
        finally:
            gti._privileged_command = saved_priv


# ------------------------------------------------------------------ audit
class TestAudit121(Sandbox):
    """Audit menyeluruh 1.2.1: celah yang belum dibuktikan tes lama."""

    def test_cli_invalid_args_no_traceback(self):
        import subprocess
        cases = [["perintah-aneh"], ["install"], ["install", "--bogus", "x"],
                 ["remove"], ["restore"], ["restore", "../../etc"],
                 ["delete-backup", "../../etc"], ["set-order"],
                 ["set-order", "--data", "bukan-json"],
                 ["rescue-install", "--hotkey-g", "ee"],
                 ["usb-cd-ignore", "--bogus"], ["update", "--bogus"],
                 ["entries", "--bogus"], ["list", "--bogus"],
                 ["backup", "--bogus"], ["reset", "--bogus"]]
        for argv in cases:
            r = subprocess.run([sys.executable, SCRIPT] + argv,
                               capture_output=True, text=True, timeout=30)
            self.assertNotEqual(r.returncode, 0, argv)
            self.assertNotIn("Traceback", r.stderr, argv)
            self.assertTrue((r.stdout + r.stderr).strip(), argv)
        for argv in (["--help"], ["--version"]):
            r = subprocess.run([sys.executable, SCRIPT] + argv,
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, argv)
            self.assertNotIn("Traceback", r.stderr, argv)

    def test_shell_injection_names_rejected(self):
        for evil in ("$(reboot)", "`reboot`", "a;reboot", "a|reboot",
                     "../keluar", "a/b"):
            with self.assertRaises(gti.Fail, msg=evil):
                gti.cmd_remove(argparse.Namespace(name=evil))
        # Argumen helper selalu daftar argv, bukan string shell; perintah
        # di luar ROOT_CMDS ditolak dispatch helper.
        self.assertNotIn("update", gti.ROOT_CMDS)
        self.assertNotIn("update-check", gti.ROOT_CMDS)
        self.assertNotIn("gui", gti.ROOT_CMDS)
        for evil in (["gui"], ["update", "--yes"], ["sh", "-c", "id"],
                     ["disable;reboot"], []):
            rc = gti.main(["__helper-run", json.dumps(evil)])
            self.assertEqual(rc, 1, evil)
        with open(SCRIPT, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("shell=True", src)
        self.assertNotIn("os.system", src)

    def test_auto_backup_before_each_change(self):
        src = self.make_theme()
        gti.cmd_install(self.install_args(src))
        n = len(gti.list_backups())
        self.assertGreaterEqual(n, 1)
        gti.cmd_set_order(argparse.Namespace(
            data=json.dumps({"order": ["windows", "mint"],
                             "hidden": [], "renames": {}})))
        self.assertGreater(len(gti.list_backups()), n)
        n = len(gti.list_backups())
        gti.cmd_disable(argparse.Namespace())
        self.assertGreater(len(gti.list_backups()), n)

    def test_all_gui_tabs_and_confirm_gates(self):
        gtk = _install_gtk_stub()
        self.assertEqual(gti.run_gui(), 0)
        win = gtk.Window.instances[-1]
        labels = [label._text for _c, label in win.controls._pages]
        self.assertEqual(labels, ["Tema", "Urutan menu boot",
                                  "Penyelamat", "Cadangan",
                                  "Pembaruan"])
        # Aksi berbahaya berhenti di konfirmasi "tidak": tidak ada
        # perintah yang dijalankan.
        sent = []
        win.start = lambda argv, *a, **k: sent.append(list(argv))
        win.start_user = lambda argv, *a, **k: sent.append(list(argv))
        win.confirm = lambda text: False
        win.on_disable()
        win.on_reset_order()
        win.on_reset()
        win.on_update_download()
        win.on_rescue_remove()
        self.assertEqual(sent, [])

    def test_install_from_tar_and_zip_and_list(self):
        src = self.make_theme("tema-arsip")
        tar_path = os.path.join(self.root, "tema-arsip.tar.gz")
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(src, arcname="tema-arsip")
        gti.cmd_install(self.install_args(tar_path))
        self.assertEqual(gti.active_theme_path(),
                         "/boot/grub/themes/tema-arsip/theme.txt")
        zip_path = os.path.join(self.root, "tema-zip.zip")
        with zipfile.ZipFile(zip_path, "w") as z:
            z.writestr("tema-zip/theme.txt",
                       'desktop-image: "background.png"\n')
            z.writestr("tema-zip/background.png", b"GAMBAR")
        gti.cmd_install(self.install_args(zip_path))
        self.assertEqual(gti.active_theme_path(),
                         "/boot/grub/themes/tema-zip/theme.txt")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gti.cmd_list(argparse.Namespace())
        self.assertIn("tema-arsip", buf.getvalue())
        self.assertIn("tema-zip", buf.getvalue())


class TestRunJsonRegression122(Sandbox):
    """Regresi 1.2.2: work() run_json jalur non-root crash
    UnboundLocalError 'timeout' karena cabang root menugaskan nama yang
    sama dengan parameter run_json. Tes ini mengeksekusi work() asli
    secara sinkron (Thread diganti eksekutor langsung, subprocess.run
    dimock, GLib.idle_add stub sinkron) — bukan mengganti run_json."""

    def test_run_json_nonroot_and_root_execute_work(self):
        import subprocess
        import threading
        gtk = _install_gtk_stub()
        self.assertEqual(gti.run_gui(), 0)
        win = gtk.Window.instances[-1]
        time.sleep(0.3)  # thread refresh konstruksi selesai
        calls = []

        def fake_run(cmd, **kw):
            calls.append((list(cmd), kw.get("timeout")))
            return types.SimpleNamespace(
                stdout='{"current": "1.2.2", "available": false}',
                stderr="", returncode=0)

        class SyncThread:
            def __init__(self, target=None, daemon=None):
                self._target = target

            def start(self):
                self._target()

        saved_run = subprocess.run
        saved_thread = threading.Thread
        saved_priv = gti._privileged_command
        subprocess.run = fake_run
        threading.Thread = SyncThread
        gti._privileged_command = lambda argv, script=None: ["/bin/true"]
        try:
            got = []
            win.run_json(["update-check"], False, got.append, timeout=90)
            self.assertEqual(got, [{"current": "1.2.2",
                                    "available": False}])
            self.assertEqual(calls[-1][0][-1], "update-check")
            self.assertEqual(calls[-1][1], 90)
            got_root = []
            win.run_json(["entries"], True, got_root.append)
            self.assertEqual(got_root, [{"current": "1.2.2",
                                         "available": False}])
            self.assertEqual(calls[-1][0], ["/bin/true"])
            self.assertEqual(calls[-1][1], 300)
        finally:
            subprocess.run = saved_run
            threading.Thread = saved_thread
            gti._privileged_command = saved_priv


if __name__ == "__main__":
    unittest.main()
