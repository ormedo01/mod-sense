#!/usr/bin/env bash
set -euo pipefail

# Mod Sense — Instalador Multi-Distro Linux
# Suporta: Arch / CachyOS / Manjaro, Debian / Ubuntu / Mint / Pop!_OS, Fedora / Nobara, openSUSE
# Uso:
#   ./install.sh            # Instalação local do usuário (~/.local) + checagem de dependências
#   ./install.sh --system   # Instalação global (/usr/share/mod-sense + /usr/local/bin)
#   ./install.sh --no-deps  # Pula instalação de pacotes da distro

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="user"
INSTALL_DEPS=1

for arg in "$@"; do
  case "$arg" in
    --system) MODE="system" ;;
    --user) MODE="user" ;;
    --no-deps) INSTALL_DEPS=0 ;;
    -h|--help)
      echo "Uso: $0 [--user | --system] [--no-deps]"
      exit 0
      ;;
  esac
done

detect_distro() {
  if [ -f /etc/os-release ]; then
    . /etc/os-release
    echo "${ID:-unknown}:${ID_LIKE:-}"
  else
    echo "unknown:"
  fi
}

install_distro_deps() {
  local info id like
  info="$(detect_distro)"
  id="${info%%:*}"
  like="${info#*:}"

  # Verifica rapidamente se os módulos Python GTK4/Adwaita/Cairo/psutil e gtk4-layer-shell já existem
  if python3 -c "import gi, cairo, psutil; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1'); gi.require_version('Gtk4LayerShell','1.0'); from gi.repository import Gtk, Adw, Gtk4LayerShell" 2>/dev/null; then
    echo "[OK] Dependências Python + GTK4 + Libadwaita + Layer Shell + Cairo + psutil já estão instaladas."
    return 0
  fi

  echo "[Info] Instalando dependências para distro: $id ($like)..."
  case "$id $like" in
    *arch*|*cachyos*|*manjaro*|*endeavouros*)
      sudo pacman -S --needed --noconfirm python python-gobject python-cairo python-psutil gtk4 libadwaita gtk4-layer-shell lm_sensors pciutils
      ;;
    *debian*|*ubuntu*|*linuxmint*|*pop*)
      sudo apt-get update
      sudo apt-get install -y python3 python3-gi python3-gi-cairo python3-psutil gir1.2-gtk-4.0 gir1.2-adw-1 lm-sensors pciutils
      sudo apt-get install -y gir1.2-gtk4layershell-1.0 2>/dev/null || true
      ;;
    *fedora*|*nobara*|*rhel*)
      sudo dnf install -y python3 python3-gobject python3-cairo python3-psutil gtk4 libadwaita gtk4-layer-shell lm_sensors pciutils
      ;;
    *opensuse*|*suse*)
      sudo zypper install -y python3 python3-gobject python3-gobject-cairo python3-psutil gtk4 typelib-1_0-Adw-1 gtk4-layer-shell sensors pciutils || true
      ;;
    *)
      echo "[Aviso] Distro não reconhecida automaticamente ($id). Instale manualmente: python3, PyGObject (GTK4 + Adw1), python-cairo, python-psutil, lm-sensors."
      ;;
  esac
}

if [ "$INSTALL_DEPS" -eq 1 ]; then
  install_distro_deps
fi

if [ "$MODE" = "system" ]; then
  APP_DIR="/usr/share/mod-sense"
  BIN_DIR="/usr/local/bin"
  ICON_DIR="/usr/share/icons/hicolor/scalable/apps"
  DESK_DIR="/usr/share/applications"

  echo "[Info] Instalando Mod Sense globalmente em $APP_DIR..."
  sudo rm -rf "$APP_DIR"
  sudo mkdir -p "$APP_DIR" "$BIN_DIR" "$ICON_DIR" "$DESK_DIR"
  sudo cp -r "$SCRIPT_DIR/mod_sense" "$SCRIPT_DIR/packs" "$SCRIPT_DIR/bin" "$SCRIPT_DIR/assets" "$SCRIPT_DIR/widgets" "$APP_DIR/"
  sudo chmod +x "$APP_DIR/bin/mod-sense" "$APP_DIR/bin/mod-sense-launch" "$APP_DIR/bin/mod-sense-ctl"
  sudo ln -sf "$APP_DIR/bin/mod-sense" "$BIN_DIR/mod-sense"
  sudo ln -sf "$APP_DIR/bin/mod-sense-launch" "$BIN_DIR/mod-sense-launch"
  sudo ln -sf "$APP_DIR/bin/mod-sense-ctl" "$BIN_DIR/mod-sense-ctl"
  sudo cp "$SCRIPT_DIR/assets/mod-sense.svg" "$ICON_DIR/mod-sense.svg"
  for sz in 512 256 128 64 48; do
    sudo mkdir -p "/usr/share/icons/hicolor/${sz}x${sz}/apps"
    sudo cp "$SCRIPT_DIR/assets/icons/mod-sense-${sz}.png" "/usr/share/icons/hicolor/${sz}x${sz}/apps/mod-sense.png"
  done
  sudo cp "$SCRIPT_DIR/assets/mod-sense.desktop" "$DESK_DIR/mod-sense.desktop"
  sudo update-desktop-database "$DESK_DIR" 2>/dev/null || true
  sudo gtk-update-icon-cache /usr/share/icons/hicolor 2>/dev/null || true
else
  APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/mod-sense/app"
  BIN_DIR="$HOME/.local/bin"
  ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
  DESK_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

  echo "[Info] Instalando Mod Sense para o usuário em $APP_DIR..."
  rm -rf "$APP_DIR"
  mkdir -p "$APP_DIR" "$BIN_DIR" "$ICON_DIR" "$DESK_DIR"
  cp -r "$SCRIPT_DIR/mod_sense" "$SCRIPT_DIR/packs" "$SCRIPT_DIR/bin" "$SCRIPT_DIR/assets" "$SCRIPT_DIR/widgets" "$APP_DIR/"
  chmod +x "$APP_DIR/bin/mod-sense" "$APP_DIR/bin/mod-sense-launch" "$APP_DIR/bin/mod-sense-ctl"
  ln -sf "$APP_DIR/bin/mod-sense" "$BIN_DIR/mod-sense"
  ln -sf "$APP_DIR/bin/mod-sense-launch" "$BIN_DIR/mod-sense-launch"
  ln -sf "$APP_DIR/bin/mod-sense-ctl" "$BIN_DIR/mod-sense-ctl"
  if command -v kpackagetool6 >/dev/null 2>&1; then
    if [ -d "${XDG_DATA_HOME:-$HOME/.local/share}/plasma/plasmoids/dev.modsense.widget" ]; then
      kpackagetool6 --type Plasma/Applet --upgrade "$APP_DIR/widgets/kde/dev.modsense.widget" >/dev/null 2>&1 || true
    else
      kpackagetool6 --type Plasma/Applet --install "$APP_DIR/widgets/kde/dev.modsense.widget" >/dev/null 2>&1 || true
    fi
  fi
  cp "$SCRIPT_DIR/assets/mod-sense.svg" "$ICON_DIR/mod-sense.svg"
  for sz in 512 256 128 64 48; do
    mkdir -p "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/${sz}x${sz}/apps"
    cp "$SCRIPT_DIR/assets/icons/mod-sense-${sz}.png" "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/${sz}x${sz}/apps/mod-sense.png"
  done
  sed "s|^Exec=.*|Exec=$BIN_DIR/mod-sense|" "$SCRIPT_DIR/assets/mod-sense.desktop" > "$DESK_DIR/mod-sense.desktop"
  update-desktop-database "$DESK_DIR" 2>/dev/null || true
  gtk-update-icon-cache "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true
fi

echo ""
echo "=== Mod Sense instalado com sucesso! ==="
echo "  - Executar GUI:     $BIN_DIR/mod-sense"
echo "  - Widget Desktop:   $BIN_DIR/mod-sense --widget"
echo "  - CLI Widget/Ctl:   $BIN_DIR/mod-sense-ctl status"
echo "  - Wrapper Steam:    $BIN_DIR/mod-sense-launch <appid> %command%"
echo "  - Menu do sistema:  Mod Sense (categoria Jogos / Utilitários)"
