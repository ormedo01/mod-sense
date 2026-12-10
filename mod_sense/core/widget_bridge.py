"""Shared live telemetry bridge, control IPC, and DE widget installers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

from mod_sense.config import DATA_DIR, POWER_MODES, PROJECT_ROOT, ensure_dirs
from mod_sense.core.gamer_extras import read_live_fps_metrics
from mod_sense.core.telemetry import HardwareInfo, TelemetrySample

WIDGET_STATE_FILE = DATA_DIR / "widget_state.json"
WIDGET_CMD_FILE = DATA_DIR / "widget_cmd.json"
WIDGET_GEOM_FILE = DATA_DIR / "widget_pos.json"
KDE_PLASMOID_ID = "dev.modsense.widget"
GNOME_EXTENSION_UUID = "dev.modsense@modsense.dev"


def find_widgets_dir() -> Optional[Path]:
    """Locate packaged desktop widget files (KDE Plasmoid / GNOME Extension)."""
    candidates = [
        PROJECT_ROOT.parent / "widgets",
        Path("/usr/share/mod-sense/widgets"),
        Path("/opt/mod-sense/widgets"),
        Path.home() / ".local/share/mod-sense/app/widgets",
    ]
    for cand in candidates:
        if cand.exists() and (cand / "kde").exists():
            return cand
    return None


def _thermal_status_tuple(sample: TelemetrySample) -> tuple[str, str]:
    flags = set(sample.gpu_throttle_flags or [])
    if "Thermal Throttle" in flags:
        return "Thermal Throttle", "crit"
    if sample.cpu_high_temp_warn or (sample.cpu_temp_c is not None and sample.cpu_temp_c >= 88.0):
        return f"CPU Alta ({sample.cpu_temp_c:.0f}°C)" if sample.cpu_temp_c else "CPU Alta", "warn"
    if "Power Cap" in flags:
        return "Power Cap GPU", "warn"
    return "Térmico Normal", "ok"


def build_widget_payload(
    sample: TelemetrySample,
    hw_info: HardwareInfo,
    cfg: dict[str, Any],
    cpu_cfg: Optional[dict[str, Any]] = None,
    source: str = "daemon",
    fps_metrics: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build a compact JSON payload containing exclusive Mod Sense telemetry & active limits."""
    pm = str(cfg.get("power_mode", "balanced"))
    if pm not in POWER_MODES:
        pm = "balanced"
    eff_cpu = cpu_cfg if cpu_cfg is not None else cfg.get("cpu_power", {}).get(pm, {})
    tdp_lim = int(eff_cpu.get("tdp_watts", 0) or 0) if eff_cpu.get("enabled", False) else 0
    clk_lim = int(eff_cpu.get("max_clock_mhz", 0) or 0) if eff_cpu.get("enabled", False) else 0

    therm_lbl, therm_level = _thermal_status_tuple(sample)
    ag = sample.active_game
    gpu_limit = sample.gpu_power_limit_w or (hw_info.gpu_power_max_w or None)
    live_fps = fps_metrics if fps_metrics is not None else (read_live_fps_metrics() if ag is not None else None)

    return {
        "ts": round(time.time(), 2),
        "source": source,
        "power_mode": pm,
        "power_mode_label": POWER_MODES[pm]["label"],
        "fan_daemon_active": bool(cfg.get("fan_daemon_active", False)),
        "fan_sensor_mode": str(cfg.get("fan_sensor_mode", "smoothed")),
        "thermal_status": therm_lbl,
        "thermal_level": therm_level,
        "cpu": {
            "model": hw_info.cpu_model,
            "pct": round(float(sample.cpu_pct or 0.0), 1),
            "temp_c": round(sample.cpu_temp_c, 1) if sample.cpu_temp_c is not None else None,
            "power_w": round(sample.cpu_power_w, 1) if sample.cpu_power_w is not None else None,
            "clock_mhz": round(sample.cpu_clock_mhz, 0) if sample.cpu_clock_mhz is not None else None,
            "tdp_limit_w": tdp_lim,
            "max_clock_mhz": clk_lim,
            "high_temp_warn": bool(sample.cpu_high_temp_warn),
        },
        "ram": {
            "pct": round(float(sample.ram_pct or 0.0), 1),
            "used_gb": round(float(sample.ram_used_gb or 0.0), 2),
            "total_gb": round(float(sample.ram_total_gb or 0.0), 1),
        },
        "gpu": {
            "name": hw_info.gpu_name,
            "vendor": hw_info.gpu_vendor,
            "pct": round(sample.gpu_pct, 1) if sample.gpu_pct is not None else None,
            "temp_c": round(sample.gpu_temp_c, 1) if sample.gpu_temp_c is not None else None,
            "power_w": round(sample.gpu_power_w, 1) if sample.gpu_power_w is not None else None,
            "power_limit_w": round(gpu_limit, 0) if gpu_limit else None,
            "power_max_w": round(hw_info.gpu_power_max_w, 0) if hw_info.gpu_power_max_w else None,
            "clock_mhz": round(sample.gpu_clock_mhz, 0) if sample.gpu_clock_mhz is not None else None,
            "mem_clock_mhz": round(sample.gpu_mem_clock_mhz, 0) if sample.gpu_mem_clock_mhz is not None else None,
            "fan_pct": round(sample.gpu_fan_pct, 0) if sample.gpu_fan_pct is not None else None,
            "vram_used_mb": round(sample.vram_used_mb, 0) if sample.vram_used_mb is not None else None,
            "vram_total_mb": round(sample.vram_total_mb, 0) if sample.vram_total_mb is not None else None,
            "vram_pct": round(sample.vram_pct, 1) if sample.vram_pct is not None else None,
            "throttle_flags": list(sample.gpu_throttle_flags or []),
        },
        "igpu": {
            "name": hw_info.igpu_name or "",
            "pct": round(sample.igpu_pct, 1) if sample.igpu_pct is not None else None,
            "temp_c": round(sample.igpu_temp_c, 1) if sample.igpu_temp_c is not None else None,
            "clock_mhz": round(sample.igpu_clock_mhz, 0) if sample.igpu_clock_mhz is not None else None,
            "vram_used_mb": round(sample.igpu_vram_used_mb, 0) if sample.igpu_vram_used_mb is not None else None,
            "vram_total_mb": round(sample.igpu_vram_total_mb, 0) if sample.igpu_vram_total_mb is not None else None,
            "vram_pct": round(sample.igpu_vram_pct, 1) if sample.igpu_vram_pct is not None else None,
        },
        "fans": {
            "target": sample.active_fan_target or "Auto",
            "items": [{"name": n, "rpm": int(r)} for n, r in (sample.fans_rpm or [])],
        },
        "network": {
            "rx_kbs": round(float(sample.net_rx_kbs or 0.0), 1),
            "tx_kbs": round(float(sample.net_tx_kbs or 0.0), 1),
        },
        "disk": {
            "read_mbs": round(float(sample.disk_read_mbs or 0.0), 2),
            "write_mbs": round(float(sample.disk_write_mbs or 0.0), 2),
        },
        "active_game": (
            {
                "appid": str(ag.appid),
                "name": ag.name,
                "pid": int(ag.main_pid),
                "process_count": int(ag.process_count),
                "cpu_pct": round(float(ag.cpu_pct), 1),
                "ram_mb": round(float(ag.ram_mb), 0),
                "ram_pct": round(float(ag.ram_pct), 1),
                "vram_mb": round(float(ag.vram_mb), 0) if ag.vram_mb is not None else None,
                "gpu_pct": round(float(ag.gpu_pct), 1) if ag.gpu_pct is not None else None,
                "uptime_s": int(ag.uptime_s),
                "likely_using_igpu": bool(getattr(ag, "likely_using_igpu", False)),
            }
            if ag is not None
            else None
        ),
        "fps": live_fps,
    }


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    ensure_dirs()
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def publish_widget_state(
    sample: TelemetrySample,
    hw_info: HardwareInfo,
    cfg: dict[str, Any],
    cpu_cfg: Optional[dict[str, Any]] = None,
    source: str = "daemon",
) -> dict[str, Any]:
    """Serialize & atomically write live widget state JSON."""
    payload = build_widget_payload(sample, hw_info, cfg, cpu_cfg=cpu_cfg, source=source)
    try:
        _write_json_atomic(WIDGET_STATE_FILE, payload)
    except OSError:
        pass
    return payload


def read_widget_state(max_age_s: float = 3.5) -> Optional[dict[str, Any]]:
    """Return cached live widget state if written within max_age_s seconds."""
    if not WIDGET_STATE_FILE.exists():
        return None
    try:
        data = json.loads(WIDGET_STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        ts = float(data.get("ts", 0.0) or 0.0)
        if (time.time() - ts) <= max_age_s:
            return data
    except Exception:
        pass
    return None


def write_widget_command(action: str, value: str = "") -> None:
    """Queue a lightweight control command from a desktop widget to Mod Sense."""
    _write_json_atomic(
        WIDGET_CMD_FILE,
        {"ts": round(time.time(), 3), "action": str(action), "value": str(value)},
    )


def pop_widget_command() -> Optional[dict[str, Any]]:
    """Read and consume any pending widget control command atomically."""
    if not WIDGET_CMD_FILE.exists():
        return None
    try:
        claim = WIDGET_CMD_FILE.with_name(f".{WIDGET_CMD_FILE.name}.{os.getpid()}.claim")
        WIDGET_CMD_FILE.replace(claim)
        raw = json.loads(claim.read_text(encoding="utf-8"))
        claim.unlink(missing_ok=True)
        if isinstance(raw, dict) and (time.time() - float(raw.get("ts", 0.0) or 0.0)) < 15.0:
            return raw
    except Exception:
        pass
    return None


def is_kde_plasmoid_installed() -> bool:
    dest = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "plasma/plasmoids" / KDE_PLASMOID_ID
    return (dest / "metadata.json").exists()


def is_gnome_extension_installed() -> bool:
    dest = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "gnome-shell/extensions" / GNOME_EXTENSION_UUID
    return (dest / "metadata.json").exists()


def install_kde_plasmoid() -> tuple[bool, str]:
    """Install or upgrade the Mod Sense native KDE Plasma 6 plasmoid."""
    wdir = find_widgets_dir()
    src = (wdir / "kde" / KDE_PLASMOID_ID) if wdir else None
    if not src or not (src / "metadata.json").exists():
        return False, "Pacote do widget KDE Plasma não encontrado neste diretório de instalação."

    dest_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "plasma/plasmoids"
    dest = dest_root / KDE_PLASMOID_ID
    kpkg = shutil.which("kpackagetool6")
    if kpkg:
        flag = "--upgrade" if dest.exists() else "--install"
        res = subprocess.run([kpkg, "--type", "Plasma/Applet", flag, str(src)], capture_output=True, text=True, timeout=15.0)
        if res.returncode == 0:
            return True, "Widget KDE Plasma 6 instalado! Clique com o botão direito na área de trabalho → Adicionar widgets → Mod Sense."
        # Fallback if metadata existed partially
        if flag == "--upgrade":
            subprocess.run([kpkg, "--type", "Plasma/Applet", "--remove", KDE_PLASMOID_ID], capture_output=True, timeout=10.0)
            res2 = subprocess.run([kpkg, "--type", "Plasma/Applet", "--install", str(src)], capture_output=True, text=True, timeout=15.0)
            if res2.returncode == 0:
                return True, "Widget KDE Plasma 6 atualizado com sucesso!"

    dest_root.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(src, dest)
    return True, f"Widget KDE Plasma copiado para {dest}. Procure por 'Mod Sense Monitor' em Adicionar Widgets."


def install_gnome_extension() -> tuple[bool, str]:
    """Install the Mod Sense GNOME Shell Extension for the top panel."""
    wdir = find_widgets_dir()
    src = (wdir / "gnome" / GNOME_EXTENSION_UUID) if wdir else None
    if not src or not (src / "metadata.json").exists():
        return False, "Arquivos da extensão GNOME não encontrados nesta instalação."

    dest_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "gnome-shell/extensions"
    dest = dest_root / GNOME_EXTENSION_UUID
    dest_root.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(src, dest)

    gext = shutil.which("gnome-extensions")
    if gext:
        subprocess.run([gext, "enable", GNOME_EXTENSION_UUID], capture_output=True, text=True, timeout=5.0)
    return True, (
        "Extensão GNOME instalada em ~/.local/share/gnome-shell/extensions/. "
        "No Wayland, faça logout/login (ou ative em Extensões) caso não apareça no painel."
    )
