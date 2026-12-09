#!/usr/bin/env bash
set -euo pipefail

# Gera pacote .deb para Ubuntu / Debian / Linux Mint / Pop!_OS
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
VERSION="1.0.0"
BUILD_DIR="$SCRIPT_DIR/build/mod-sense_${VERSION}_all"

rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/DEBIAN" \
         "$BUILD_DIR/usr/share/mod-sense" \
         "$BUILD_DIR/usr/bin" \
         "$BUILD_DIR/usr/share/icons/hicolor/scalable/apps" \
         "$BUILD_DIR/usr/share/applications"

cp -r "$ROOT_DIR/mod_sense" "$ROOT_DIR/packs" "$ROOT_DIR/bin" "$ROOT_DIR/assets" "$ROOT_DIR/widgets" "$BUILD_DIR/usr/share/mod-sense/"
chmod +x "$BUILD_DIR/usr/share/mod-sense/bin/mod-sense" "$BUILD_DIR/usr/share/mod-sense/bin/mod-sense-launch" "$BUILD_DIR/usr/share/mod-sense/bin/mod-sense-ctl"
ln -sf /usr/share/mod-sense/bin/mod-sense "$BUILD_DIR/usr/bin/mod-sense"
ln -sf /usr/share/mod-sense/bin/mod-sense-launch "$BUILD_DIR/usr/bin/mod-sense-launch"
ln -sf /usr/share/mod-sense/bin/mod-sense-ctl "$BUILD_DIR/usr/bin/mod-sense-ctl"
cp "$ROOT_DIR/assets/mod-sense.svg" "$BUILD_DIR/usr/share/icons/hicolor/scalable/apps/mod-sense.svg"
for sz in 512 256 128 64 48; do
  mkdir -p "$BUILD_DIR/usr/share/icons/hicolor/${sz}x${sz}/apps"
  cp "$ROOT_DIR/assets/icons/mod-sense-${sz}.png" "$BUILD_DIR/usr/share/icons/hicolor/${sz}x${sz}/apps/mod-sense.png"
done
cp "$ROOT_DIR/assets/mod-sense.desktop" "$BUILD_DIR/usr/share/applications/mod-sense.desktop"

cat <<EOF > "$BUILD_DIR/DEBIAN/control"
Package: mod-sense
Version: $VERSION
Section: games
Priority: optional
Architecture: all
Depends: python3, python3-gi, python3-gi-cairo, python3-psutil, gir1.2-gtk-4.0, gir1.2-adw-1, lm-sensors, pciutils
Recommends: power-profiles-daemon
Maintainer: Mod Sense <modsense@local>
Description: Linux Gaming Telemetry, Safe Fan Curve, Steam Launcher, Mod Manager & AI Optimizer
 Modern GTK4/Libadwaita app with real-time pie charts (CPU/GPU/VRAM/RAM/Watts),
 Eco/Balanced/Performance power modes, safety-enforced fan curves, Steam game
 launcher, backup-safe mod manager, and OpenCode/OpenRouter AI integration.
EOF

if command -v dpkg-deb >/dev/null 2>&1; then
  dpkg-deb --build "$BUILD_DIR"
  echo "Pacote .deb gerado: ${BUILD_DIR}.deb"
else
  echo "Estrutura Debian montada em $BUILD_DIR (instale 'dpkg' / 'dpkg-deb' para empacotar em .deb)."
fi
