#!/bin/sh
# Run as a regular user in a NEW build directory. No install or package hooks.
set -eu
test "$(uname -m)" = x86_64
src=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
mkdir stage
mkdir -p stage/DEBIAN stage/usr/bin stage/usr/share/applications
program=stage/usr/bin/confonmr-preview
if command -v cc >/dev/null && pkg-config --exists gtk+-3.0; then
    cc -Wall -O2 "$src/preview.c" -o "$program" $(pkg-config --cflags --libs gtk+-3.0)
else
    # The existing Jammy lab image has cc1 and binutils but no development headers.
    /usr/lib/gcc/x86_64-linux-gnu/11/cc1 -quiet -Wall -O2 -fPIE -DMINIMAL_BUILD \
        "$src/preview.c" -o main.s
    as main.s -o main.o
    as "$src/start.S" -o start.o
    ld -pie -z relro -z now -z noexecstack -dynamic-linker /lib64/ld-linux-x86-64.so.2 \
       -o "$program" start.o main.o -L/usr/lib/x86_64-linux-gnu \
       -l:libgtk-3.so.0 -l:libgdk-3.so.0 -l:libgdk_pixbuf-2.0.so.0 \
       -l:libgobject-2.0.so.0 -l:libglib-2.0.so.0 -l:libc.so.6
fi
cat >stage/DEBIAN/control <<'META'
Package: confonmr-desktop-preview
Version: 0.1.0
Section: science
Priority: optional
Architecture: amd64
Maintainer: Auto-ConfoNMR preview <preview@invalid.example>
Depends: libc6 (>= 2.34), libgtk-3-0 | libgtk-3-0t64, libgdk-pixbuf-2.0-0, libglib2.0-0 | libglib2.0-0t64
Description: Auto-ConfoNMR offline desktop first-screen prototype
 Opens an independent welcome window. No chemistry programs included.
META
cat >stage/usr/share/applications/confonmr-preview.desktop <<'ENTRY'
[Desktop Entry]
Type=Application
Name=Auto-ConfoNMR Preview
Exec=/usr/bin/confonmr-preview
Terminal=false
Categories=Education;Science;Chemistry;
ENTRY
chmod 755 "$program"
echo "Installed-Size: $(du -sk stage/usr | cut -f1)" >>stage/DEBIAN/control
export SOURCE_DATE_EPOCH=1704067200
find stage -exec touch -d "@$SOURCE_DATE_EPOCH" {} +
dpkg-deb --root-owner-group --build stage preview.deb
dpkg-deb --info preview.deb
dpkg-deb --contents preview.deb
dpkg-deb --extract preview.deb unpacked
cmp "$program" unpacked/usr/bin/confonmr-preview
readelf -d unpacked/usr/bin/confonmr-preview | grep NEEDED
mkdir private empty
# WSLg's session probes use cat. No Python, browser or developer utilities in PATH.
ln -s /bin/cat empty/cat
env -i PATH="$PWD/empty" HOME="$PWD/private" LANG=C.UTF-8 DISPLAY="$DISPLAY" \
    GDK_BACKEND=x11 NO_AT_BRIDGE=1 GSETTINGS_BACKEND=memory \
    "$PWD/unpacked/usr/bin/confonmr-preview" --probe
test -s ubuntu.png
sha256sum preview.deb unpacked/usr/bin/confonmr-preview ubuntu.png
