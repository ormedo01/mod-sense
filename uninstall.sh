#!/usr/bin/env bash
set -euo pipefail

echo "Removendo instalação local de Mod Sense..."
rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}/mod-sense/app"
rm -f "$HOME/.local/bin/mod-sense" "$HOME/.local/bin/mod-sense-launch" "$HOME/.local/bin/mod-sense-ctl"
rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}/plasma/plasmoids/dev.modsense.widget"
rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions/dev.modsense@modsense.dev"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps/mod-sense.svg"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor"/*/apps/mod-sense.png
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/mod-sense.desktop"

if [ -d /usr/share/mod-sense ] || [ -L /usr/local/bin/mod-sense ]; then
  echo "Instalação global detectada (/usr/share/mod-sense). Removendo via sudo..."
  sudo rm -rf /usr/share/mod-sense
  sudo rm -f /usr/local/bin/mod-sense /usr/local/bin/mod-sense-launch /usr/local/bin/mod-sense-ctl
  sudo rm -f /usr/share/icons/hicolor/scalable/apps/mod-sense.svg
  sudo rm -f /usr/share/icons/hicolor/*/apps/mod-sense.png
  sudo rm -f /usr/share/applications/mod-sense.desktop
fi

echo "Mod Sense removido (seus backups de mods em ~/.local/share/mod-sense/backups foram preservados)."
