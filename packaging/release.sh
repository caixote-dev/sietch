#!/bin/sh
# Build the .deb and publish it as a GitHub release: packaging/release.sh [--draft]
# Needs the GitHub CLI (gh), logged in with `gh auth login`.
set -eu
cd "$(dirname "$0")/.."

VERSION=$(python3 -c 'import re;print(re.search(r"__version__ = \"(.+)\"", open("sietch/__init__.py").read()).group(1))')
TAG="v$VERSION"

command -v gh >/dev/null || { echo "Install the GitHub CLI first: sudo apt install gh" >&2; exit 1; }
if [ -n "$(git status --porcelain)" ]; then
    echo "You have uncommitted changes. Commit them first, so the release matches the code." >&2
    exit 1
fi
if gh release view "$TAG" >/dev/null 2>&1; then
    echo "Release $TAG already exists. Bump __version__ in sietch/__init__.py first." >&2
    exit 1
fi

packaging/build-deb.sh
DEB="dist/sietch_${VERSION}_all.deb"

git push
gh release create "$TAG" "$DEB" --title "Sietch $VERSION" --generate-notes \
    --notes "Install on Debian 13 / Ubuntu 24.10 or newer:

\`\`\`
sudo apt install ./sietch_${VERSION}_all.deb
\`\`\`" "$@"
echo "Published $TAG"
