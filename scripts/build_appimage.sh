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
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/applications" \
    "$APPDIR/usr/share/ghosdr" "$TOOL_DIR" "$(dirname "$OUTPUT")"

uv run --group packaging pyinstaller "$ROOT/packaging/ghosdr.spec" \
    --distpath "$PYI_DIST" \
    --workpath "$PYI_WORK" \
    --noconfirm \
    --clean

# These must come from the runtime host: bundling the build host's copies
# breaks graphics drivers, fontconfig and libva on newer distributions.
for library in libfontconfig.so.1 libfreetype.so.6 libgbm.so.1 libgcc_s.so.1 libstdc++.so.6; do
    if find "$PYI_DIST/ghosdr" -name "$library" -print -quit | grep -q .; then
        echo "error: $library must not be bundled in the AppImage" >&2
        exit 1
    fi
done

# The spec stages librtlsdr/libusb into _internal so pyrtlsdr can load them
# without a system RTL-SDR install. Fail loudly if either is missing.
for library in librtlsdr.so libusb-1.0.so.0; do
    if [[ ! -f "$PYI_DIST/ghosdr/_internal/$library" ]]; then
        echo "error: $library was not bundled in the AppImage" >&2
        exit 1
    fi
done

cp -a "$PYI_DIST/ghosdr/." "$APPDIR/usr/share/ghosdr/"
cp "$ROOT/packaging/ghosdr.desktop" "$APPDIR/ghosdr.desktop"
cp "$ROOT/packaging/ghosdr.desktop" "$APPDIR/usr/share/applications/ghosdr.desktop"
cp "$ROOT/packaging/ghosdr.svg" "$APPDIR/ghosdr.svg"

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
export LD_LIBRARY_PATH="$HERE/usr/share/ghosdr/_internal${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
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
