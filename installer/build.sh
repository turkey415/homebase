#!/usr/bin/env bash
# Build the Windows installer on Linux: installer/dist/homebase-setup-<version>.exe
# Needs makensis (Fedora: sudo dnf install mingw32-nsis), ImageMagick, curl, unzip.
set -euo pipefail
cd "$(dirname "$0")"
PY=3.14.10                                   # Windows embeddable Python bundled with the app
PY_SHA256="90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"   # sha256 of the zip as downloaded 2026-12-03
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' ../server.py)

rm -rf build/stage && mkdir -p build/stage/app build/stage/python dist
zip="build/python-$PY-embed-amd64.zip"
[ -f "$zip" ] || curl -fL -o "$zip" "https://www.python.org/ftp/python/$PY/python-$PY-embed-amd64.zip"
sum=$(sha256sum "$zip" | cut -d' ' -f1)
if [ -n "$PY_SHA256" ] && [ "$sum" != "$PY_SHA256" ]; then echo "python zip checksum mismatch: $sum" >&2; exit 1; fi
unzip -q "$zip" -d build/stage/python
# Embedded Python ignores the script's folder; put the app on its path.
pth=$(ls build/stage/python/python*._pth)
printf '..\\app\r\n' >> "$pth"

# The app: tracked files only, minus Linux-only bits and this folder.
git -C .. ls-files | grep -Ev '^(installer/|defaults/|install\.sh$|homebase\.service$|tools/.*\.sh$|\.gitignore$)' |
  while read -r f; do mkdir -p "build/stage/app/$(dirname "$f")"; cp "../$f" "build/stage/app/$f"; done
python3 make_defaults.py build/stage/app/defaults
cp launch.pyw build/stage/app/

# Icon: the page's favicon (blue rounded square with a house).
cat > build/icon.svg <<'SVG'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="256" height="256"><rect width="24" height="24" rx="6" fill="#3987e5"/><path d="M5 12l7-6 7 6v7h-4.5v-4.5h-5V19H5z" fill="white"/></svg>
SVG
magick -background none -density 384 build/icon.svg -define icon:auto-resize=256,64,48,32,16 build/homebase.ico
cp build/homebase.ico build/stage/

makensis -V2 -DVERSION="$VERSION" homebase.nsi
ls -l "dist/homebase-setup-$VERSION.exe"
