#!/usr/bin/env python3
"""Uji otomatis Pemasang Tema GRUB. Jalankan dari folder proyek:

    TMPDIR=$PWD/.tmp python3 -m unittest discover -s tests -v

Semua path sistem diarahkan ke folder sandbox sementara (monkeypatch
konstanta modul), grub-mkconfig diganti skrip palsu. Tidak menyentuh
/boot, /etc, atau GRUB sungguhan.
"""
import argparse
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

CFG = """set default=0
menuentry 'Linux Mint' --class linux --id mint {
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
                  "etc/apt/apt.conf.d", "bin"):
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
        }
        for k, v in values.items():
            self.saved[k] = getattr(gti, k)
            setattr(gti, k, v)
        with open(gti.DEFAULT_GRUB, "w") as f:
            f.write('GRUB_DEFAULT=0\nGRUB_TIMEOUT=5\nGRUB_TERMINAL=console\n')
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
                f.write('#!/bin/sh\ncp "%s" "$2"\n' % self.cfg_src)
            else:
                f.write('#!/bin/sh\necho "mkconfig gagal" >&2\nexit 1\n')
        os.chmod(self.mkconfig, 0o755)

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


# ------------------------------------------------------------------ GUI stub
class _Stub:
    def __init__(self, *a, **k):
        self._text = k.get("label", "")
        self._items = []
        self._active = -1

    def __getattr__(self, name):
        def method(*a, **k):
            return _Stub()
        return method

    def connect(self, *a, **k):
        return 1

    def set_text(self, text):
        self._text = text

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


if __name__ == "__main__":
    unittest.main()
