"""Linux Gaming Environment Diagnostics and 1-Click Proton-GE Manager."""

from __future__ import annotations

import json
import os
import shutil
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import psutil


@dataclass
class EnvCheckItem:
    name: str
    status: str  # "ok" | "warn" | "missing"
    detail: str


def get_compat_tools_dirs() -> list[Path]:
    """Return unique existing or default Steam compatibilitytools.d directories."""
    candidates = [
        Path.home() / ".local/share/Steam/compatibilitytools.d",
        Path.home() / ".steam/root/compatibilitytools.d",
        Path.home() / ".var/app/com.valvesoftware.Steam/data/Steam/compatibilitytools.d",
    ]
    out: list[Path] = []
    seen: set[Path] = set()
    for p in candidates:
        parent = p.parent
        if parent.exists():
            real_p = parent.resolve() / p.name
            if real_p not in seen:
                seen.add(real_p)
                out.append(p)
    if not out:
        out.append(Path.home() / ".local/share/Steam/compatibilitytools.d")
    return out


def list_installed_proton_ge() -> list[tuple[str, Path]]:
    """Return [(folder_name, path)] of installed custom Proton/Proton-GE builds."""
    found: list[tuple[str, Path]] = []
    seen_names: set[str] = set()
    for d in get_compat_tools_dirs():
        if not d.exists():
            continue
        for sub in sorted(d.iterdir(), reverse=True):
            if sub.is_dir() and (sub / "compatibilitytool.vdf").exists() and sub.name not in seen_names:
                seen_names.add(sub.name)
                found.append((sub.name, sub))
    return found


def check_gaming_environment(library_paths: list[Path] | None = None) -> list[EnvCheckItem]:
    items: list[EnvCheckItem] = []

    # 1. Vulkan ICD
    icd_dir = Path("/usr/share/vulkan/icd.d")
    icds = sorted(p.name for p in icd_dir.glob("*.json")) if icd_dir.exists() else []
    has_vk = bool(shutil.which("vulkaninfo")) or len(icds) > 0
    items.append(
        EnvCheckItem(
            name="Vulkan & ICDs de GPU",
            status="ok" if has_vk else "missing",
            detail=", ".join(icds) if icds else "Nenhum ICD Vulkan detectado em /usr/share/vulkan/icd.d",
        )
    )

    # 2. NVIDIA Driver / Powerd
    if shutil.which("nvidia-smi"):
        items.append(EnvCheckItem(name="Driver NVIDIA", status="ok", detail="nvidia-smi disponível"))

    # 3. Feral GameMode
    has_gm = bool(shutil.which("gamemoderun"))
    items.append(
        EnvCheckItem(
            name="Feral GameMode (gamemoderun)",
            status="ok" if has_gm else "warn",
            detail="Instalado e pronto para uso por jogo" if has_gm else "Opcional: instale o pacote 'gamemode' da sua distro",
        )
    )

    # 4. MangoHud
    has_mh = bool(shutil.which("mangohud"))
    items.append(
        EnvCheckItem(
            name="MangoHud (Overlay FPS/Temp)",
            status="ok" if has_mh else "warn",
            detail="Instalado (MANGOHUD=1 funcional)" if has_mh else "Opcional: instale o pacote 'mangohud' para HUD in-game",
        )
    )

    # 5. Steam + Proton-GE
    has_steam = bool(shutil.which("steam"))
    ge_list = list_installed_proton_ge()
    items.append(
        EnvCheckItem(
            name="Proton-GE Custom",
            status="ok" if ge_list else "warn",
            detail=f"{len(ge_list)} instalado(s): {ge_list[0][0]}" if ge_list else "Nenhum Proton-GE instalado (use o botão ao lado)",
        )
    )
    if not has_steam:
        items.append(EnvCheckItem(name="Cliente Steam", status="warn", detail="Comando 'steam' não encontrado no PATH"))

    # 6. Filesystem check (warn if Steam library is on NTFS/fuseblk)
    ntfs_warn: list[str] = []
    if library_paths:
        parts = psutil.disk_partitions(all=True)
        for lp in library_paths:
            best = max((pt for pt in parts if str(lp).startswith(pt.mountpoint)), key=lambda pt: len(pt.mountpoint), default=None)
            if best and ("ntfs" in best.fstype.lower() or "fuseblk" in best.fstype.lower()):
                ntfs_warn.append(f"{lp} ({best.fstype})")
    items.append(
        EnvCheckItem(
            name="Sistema de Arquivos das Bibliotecas",
            status="warn" if ntfs_warn else "ok",
            detail=("Aviso NTFS (pode causar falhas no Proton): " + ", ".join(ntfs_warn))
            if ntfs_warn
            else "Bibliotecas em filesystem Linux nativo (ext4/btrfs/xfs)",
        )
    )
    return items


def fetch_latest_proton_ge_release(timeout_s: float = 15.0) -> tuple[bool, dict[str, object] | str]:
    """Query GitHub API for latest GloriousEggroll Proton-GE release tarball."""
    url = "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest"
    req = urllib.request.Request(url, headers={"User-Agent": "Mod-Sense-Linux/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        tag = str(data.get("tag_name") or "")
        for asset in data.get("assets", []):
            name = str(asset.get("name") or "")
            if name.endswith(".tar.gz"):
                return True, {
                    "tag": tag,
                    "filename": name,
                    "url": str(asset.get("browser_download_url")),
                    "size_mb": round(int(asset.get("size", 0)) / (1024 * 1024), 1),
                }
        return False, "Arquivo .tar.gz não encontrado na última release do Proton-GE."
    except Exception as exc:
        return False, str(exc)


def install_proton_ge_release(
    download_url: str,
    tag: str,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> tuple[bool, str]:
    """Download and extract a Proton-GE .tar.gz release safely into Steam compatibilitytools.d."""
    target_dir = get_compat_tools_dirs()[0]
    target_dir.mkdir(parents=True, exist_ok=True)
    if (target_dir / tag).exists():
        return True, f"{tag} já está instalado em {target_dir}."

    try:
        with tempfile.TemporaryDirectory(prefix="modsense_ge_") as td:
            tar_path = Path(td) / f"{tag}.tar.gz"
            req = urllib.request.Request(download_url, headers={"User-Agent": "Mod-Sense-Linux/1.0"})
            if progress_cb:
                progress_cb(f"Baixando {tag}...")
            with urllib.request.urlopen(req, timeout=120.0) as resp, open(tar_path, "wb") as out_f:
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                last_pct = -5
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    downloaded += len(chunk)
                    if total > 0 and progress_cb:
                        pct = int(100 * downloaded / total)
                        if pct >= last_pct + 5:
                            last_pct = pct
                            progress_cb(f"Baixando {tag}: {pct}% ({downloaded // (1024 * 1024)}/{total // (1024 * 1024)} MB)")

            if progress_cb:
                progress_cb(f"Extraindo {tag} para {target_dir}...")
            with tarfile.open(tar_path, "r:gz") as tf:
                base_resolved = target_dir.resolve()
                for member in tf.getmembers():
                    dest = (target_dir / member.name).resolve()
                    if not str(dest).startswith(str(base_resolved)):
                        raise ValueError(f"Caminho inválido no pacote: {member.name}")
                tf.extractall(target_dir)

        return True, f"{tag} instalado com sucesso em {target_dir}! Reinicie a Steam para selecioná-lo."
    except Exception as exc:
        return False, str(exc)


def remove_proton_ge(path: Path) -> tuple[bool, str]:
    if not path.exists() or "compatibilitytools.d" not in str(path):
        return False, "Caminho inválido para remoção."
    try:
        shutil.rmtree(path)
        return True, f"{path.name} removido."
    except OSError as exc:
        return False, str(exc)
