#!/bin/sh
# Build a Debian package: packaging/build-deb.sh  ->  dist/sietch_<version>_all.deb
set -eu
cd "$(dirname "$0")/.."
VERSION=$(python3 -c 'import re;print(re.search(r"__version__ = \"(.+)\"", open("sietch/__init__.py").read()).group(1))')
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
PKG="$STAGE/sietch"

install -d "$PKG/DEBIAN" "$PKG/usr/bin" "$PKG/usr/lib/sietch/sietch" \
           "$PKG/usr/share/applications" "$PKG/usr/share/icons/hicolor/scalable/apps" \
           "$PKG/usr/share/doc/sietch"
install -m 644 sietch/*.py sietch/style.css "$PKG/usr/lib/sietch/sietch/"
install -m 755 bin/sietch "$PKG/usr/bin/sietch"
install -m 644 data/org.sietch.Sietch.desktop "$PKG/usr/share/applications/"
install -m 644 data/icons/hicolor/scalable/apps/org.sietch.Sietch.svg "$PKG/usr/share/icons/hicolor/scalable/apps/"
install -m 644 README.md "$PKG/usr/share/doc/sietch/"
install -m 644 LICENSE "$PKG/usr/share/doc/sietch/copyright"

SIZE=$(du -sk "$PKG/usr" | cut -f1)
cat > "$PKG/DEBIAN/control" <<CONTROL
Package: sietch
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Installed-Size: $SIZE
Depends: python3 (>= 3.11), python3-gi, python3-gi-cairo, gir1.2-gtk-4.0 (>= 4.12), gir1.2-adw-1 (>= 1.6)
Recommends: gir1.2-poppler-0.18 | poppler-utils, gvfs-backends, gvfs-fuse
Suggests: p7zip-full, libarchive-tools
Maintainer: Sietch contributors <noreply@localhost>
Homepage: https://github.com/caixote-dev/sietch
Description: File explorer with tabs, previews and folder readmes
 Sietch is a GTK4/libadwaita file explorer with tabs, a folder tree,
 quick access, network locations (SMB, SFTP, FTP, WebDAV via GVfs),
 image and PDF previews, configurable columns and sorting, recursive
 search, undo, archives, and README/FOOTER markdown rendered above and
 below each folder listing.
CONTROL
cat > "$PKG/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
POST
cp "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/postrm"
chmod 755 "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/postrm"

mkdir -p dist
dpkg-deb --root-owner-group --build "$PKG" "dist/sietch_${VERSION}_all.deb"
echo "Built dist/sietch_${VERSION}_all.deb"
