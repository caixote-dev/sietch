#!/bin/sh
# Install Sietch for the current user only (no root): ~/.local
set -eu
cd "$(dirname "$0")/.."
PREFIX="${PREFIX:-$HOME/.local}"
install -d "$PREFIX/lib/sietch/sietch" "$PREFIX/bin" "$PREFIX/share/applications" \
           "$PREFIX/share/icons/hicolor/scalable/apps"
install -m 644 sietch/*.py sietch/style.css "$PREFIX/lib/sietch/sietch/"
install -m 755 bin/sietch "$PREFIX/bin/sietch"
sed "s#^Exec=sietch#Exec=$PREFIX/bin/sietch#" data/org.sietch.Sietch.desktop > "$PREFIX/share/applications/org.sietch.Sietch.desktop"
install -m 644 data/icons/hicolor/scalable/apps/org.sietch.Sietch.svg "$PREFIX/share/icons/hicolor/scalable/apps/"
update-desktop-database -q "$PREFIX/share/applications" 2>/dev/null || true
echo "Installed to $PREFIX. Run: sietch"
