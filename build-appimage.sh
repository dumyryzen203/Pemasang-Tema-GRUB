#!/bin/bash
# Membuat Pemasang-Tema-GRUB-1.2.0-x86_64.AppImage
#
# Aplikasi ini memakai Python 3 + GTK3 (python3-gi) dari sistem, yang di
# Linux Mint/Ubuntu biasanya sudah terpasang. AppImage hanya membungkus
# aplikasi, ikon, dan desktop entry-nya; AppRun memeriksa syarat itu dan
# memberi pesan jelas bila belum ada.
set -euo pipefail
cd "$(dirname "$0")"
VERSION="1.2.0"
OUT="Pemasang-Tema-GRUB-${VERSION}-x86_64.AppImage"
export TMPDIR="${TMPDIR:-$PWD/.tmp}"
mkdir -p "$TMPDIR"

python3 tools/make-icon.py
python3 -m py_compile grub-theme-installer.py

APPDIR="AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/share/grub-theme-installer" \
         "$APPDIR/usr/share/applications" \
         "$APPDIR/usr/share/icons/hicolor/256x256/apps" \
         "$APPDIR/usr/share/doc/pemasang-tema-grub"

cp grub-theme-installer.py "$APPDIR/usr/share/grub-theme-installer/"
cp pemasang-tema-grub.desktop "$APPDIR/pemasang-tema-grub.desktop"
cp pemasang-tema-grub.desktop "$APPDIR/usr/share/applications/"
cp pemasang-tema-grub.png "$APPDIR/pemasang-tema-grub.png"
cp pemasang-tema-grub.png \
   "$APPDIR/usr/share/icons/hicolor/256x256/apps/pemasang-tema-grub.png"
ln -s pemasang-tema-grub.png "$APPDIR/.DirIcon"
cp README.md LICENSE NOTICE "$APPDIR/usr/share/doc/pemasang-tema-grub/" 2>/dev/null || true

cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
SCRIPT="$HERE/usr/share/grub-theme-installer/grub-theme-installer.py"

show_error() {
    echo "$1" >&2
    if [ -n "${DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
        zenity --error --title="Pemasang Tema GRUB" --text="$1" 2>/dev/null || true
    fi
}

if [ ! -x /usr/bin/python3 ]; then
    show_error "Python 3 (/usr/bin/python3) tidak ditemukan. Pasang dulu: sudo apt install python3"
    exit 1
fi

# Pemeriksaan GTK hanya untuk mode GUI; perintah terminal/admin tidak
# membutuhkannya (termasuk saat AppImage dijalankan pkexec sebagai root).
case "${1:-gui}" in
    gui)
        if ! /usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' 2>/dev/null; then
            show_error "GTK3 untuk Python belum terpasang. Pasang dengan: sudo apt install python3-gi gir1.2-gtk-3.0 — lalu jalankan lagi AppImage ini."
            exit 1
        fi
        ;;
esac

exec /usr/bin/python3 "$SCRIPT" "$@"
EOF
chmod +x "$APPDIR/AppRun" \
         "$APPDIR/usr/share/grub-theme-installer/grub-theme-installer.py"
chmod -R a+rX "$APPDIR"

if [ -n "${APPIMAGETOOL:-}" ]; then
    TOOL="$APPIMAGETOOL"
elif command -v appimagetool >/dev/null 2>&1; then
    TOOL="appimagetool"
elif [ -x tools/appimagetool-x86_64.AppImage ]; then
    TOOL="tools/appimagetool-x86_64.AppImage --appimage-extract-and-run"
elif [ -x ../diskjaga/tools/appimagetool-x86_64.AppImage ]; then
    TOOL="../diskjaga/tools/appimagetool-x86_64.AppImage --appimage-extract-and-run"
else
    echo "appimagetool tidak ditemukan. Unduh dari:"
    echo "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
    echo "lalu letakkan di tools/ atau atur APPIMAGETOOL=/path/ke/appimagetool"
    exit 1
fi

ARCH=x86_64 $TOOL --no-appstream "$APPDIR" "$OUT"
chmod +x "$OUT"
echo "Selesai: $OUT"
ls -lh "$OUT"
sha256sum "$OUT"
