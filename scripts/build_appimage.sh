#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

APPDIR="$ROOT/build/AppDir"
PYI_DIST="$ROOT/build/linux-dist"
PYI_WORK="$ROOT/build/pyinstaller-linux"
TOOL_DIR="$ROOT/build/tools"
APPIMAGETOOL="$TOOL_DIR/appimagetool-x86_64.AppImage"
OUTPUT="$ROOT/dist/ghosdr-x86_64.AppImage"

rm -rf "$APPDIR" "$PYI_DIST" "$PYI_WORK"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib" "$APPDIR/usr/share/applications" \
    "$APPDIR/usr/share/ghosdr" "$TOOL_DIR" "$(dirname "$OUTPUT")"

uv run --group packaging pyinstaller "$ROOT/packaging/ghosdr.spec" \
    --distpath "$PYI_DIST" \
    --workpath "$PYI_WORK" \
    --noconfirm \
    --clean

cp -a "$PYI_DIST/ghosdr/." "$APPDIR/usr/share/ghosdr/"
cp "$ROOT/packaging/ghosdr.desktop" "$APPDIR/ghosdr.desktop"
cp "$ROOT/packaging/ghosdr.desktop" "$APPDIR/usr/share/applications/ghosdr.desktop"
cp "$ROOT/packaging/ghosdr.svg" "$APPDIR/ghosdr.svg"

# librtlsdr is system-owned on Linux; copy it when present so the AppImage is
# usable without separately installing the dongle library. Host udev rules are
# still required for non-root USB access.
if command -v ldconfig >/dev/null 2>&1; then
    for pattern in '^librtlsdr[.]so' '^libusb-1[.]0[.]so'; do
        library="$(ldconfig -p | awk -v pattern="$pattern" '$1 ~ pattern && !found { print $NF; found = 1 }')"
        if [[ -n "$library" ]]; then
            cp -L "$library" "$APPDIR/usr/lib/"
        else
            echo "warning: no shared library matched $pattern" >&2
        fi
    done
else
    echo "warning: ldconfig not available; librtlsdr was not bundled" >&2
fi

cat > "$APPDIR/usr/bin/ghosdr" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(dirname "$(dirname "$(readlink -f "$0")")")")"
exec "$HERE/usr/share/ghosdr/ghosdr" "$@"
EOF
chmod +x "$APPDIR/usr/bin/ghosdr"

cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
export PATH="$HERE/usr/bin:$PATH"
export PYWEBVIEW_GUI=qt
export LD_LIBRARY_PATH="$HERE/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec ghosdr "$@"
EOF
chmod +x "$APPDIR/AppRun"

if [[ ! -x "$APPIMAGETOOL" ]]; then
    curl -fL --retry 3 -o "$APPIMAGETOOL" \
        https://github.com/AppImage/AppImageKit/releases/download/continuous/appimagetool-x86_64.AppImage
    chmod +x "$APPIMAGETOOL"
fi

ARCH=x86_64 "$APPIMAGETOOL" --appimage-extract-and-run "$APPDIR" "$OUTPUT"

echo "Built $OUTPUT"
