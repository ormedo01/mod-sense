"""Persistent configuration, defaults, and safety floors for Mod Sense."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "mod-sense"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "mod-sense"
CONFIG_FILE = CONFIG_DIR / "config.json"
SECRETS_FILE = CONFIG_DIR / "secrets.json"
BACKUPS_DIR = DATA_DIR / "backups"
MANIFESTS_DIR = DATA_DIR / "manifests"
LOGS_DIR = DATA_DIR / "logs"
SAVE_BACKUPS_DIR = DATA_DIR / "save_backups"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PACKS_DIR = Path(os.environ.get("MOD_SENSE_PACKS_DIR", PROJECT_ROOT / "packs"))

# Pisos mínimos obrigatórios por faixa térmica (impede sub-resfriamento do hardware)
# Formato: (id_faixa, titulo, temp_min_c, piso_recomendado_pct, maximo_pct)
FAN_CURVE_STEPS = [
    {"id": "idle", "label": "< 60°C (Frio / Ocioso)", "temp_c": 0, "min_pct": 0, "max_pct": 100},
    {"id": "warm", "label": "60°C – 69°C (Morno)", "temp_c": 60, "min_pct": 38, "max_pct": 100},
    {"id": "load", "label": "70°C – 77°C (Carga)", "temp_c": 70, "min_pct": 46, "max_pct": 100},
    {"id": "hot", "label": "78°C – 91°C (Intenso)", "temp_c": 78, "min_pct": 52, "max_pct": 100},
]

FAILSAFE_MAX_CPU_C = 92
FAILSAFE_MAX_GPU_C = 86
FAILSAFE_MIN_CPU_C = 82
FAILSAFE_MIN_GPU_C = 78

POWER_MODES = {
    "eco": {
        "label": "Econômico",
        "subtitle": "Menor consumo e ruído mínimo (bateria / jogos leves)",
        "platform_profiles": ["low-power", "quiet", "balanced"],
        "powerprofilesctl": "power-saver",
    },
    "balanced": {
        "label": "Balanceado",
        "subtitle": "Melhor equilíbrio térmico/FPS (recomendado para notebook)",
        "platform_profiles": ["balanced"],
        "powerprofilesctl": "balanced",
    },
    "performance": {
        "label": "Performance",
        "subtitle": "Máximo TGP/clock disponível (permite curva de fan mais forte)",
        "platform_profiles": ["balanced-performance", "performance", "balanced"],
        "powerprofilesctl": "performance",
    },
}

DEFAULT_CURVES = {
    "eco": {
        "enabled": True,
        "steps": {"idle": 0, "warm": 38, "load": 46, "hot": 52},
        "failsafe_cpu_c": 90,
        "failsafe_gpu_c": 84,
    },
    "balanced": {
        "enabled": True,
        # Curva validada Acer Nitro ANV15-41 (~4500 RPM max, silenciosa e segura)
        "steps": {"idle": 0, "warm": 38, "load": 46, "hot": 52},
        "failsafe_cpu_c": 92,
        "failsafe_gpu_c": 86,
    },
    "performance": {
        "enabled": True,
        "steps": {"idle": 0, "warm": 40, "load": 50, "hot": 60},
        "failsafe_cpu_c": 92,
        "failsafe_gpu_c": 86,
    },
}

DEFAULT_CPU_POWER: dict[str, dict[str, Any]] = {
    "eco": {
        "enabled": False,
        "tdp_watts": 20,
        "tctl_temp_c": 78,
        "max_clock_mhz": 0,
        "boost_enabled": False,
        "epp": "balance_power",
    },
    "balanced": {
        "enabled": False,
        "tdp_watts": 30,
        "tctl_temp_c": 82,
        "max_clock_mhz": 0,
        "boost_enabled": True,
        "epp": "balance_performance",
    },
    "performance": {
        "enabled": False,
        "tdp_watts": 35,
        "tctl_temp_c": 85,
        "max_clock_mhz": 0,
        "boost_enabled": True,
        "epp": "balance_performance",
    },
}

DEFAULT_CONFIG: dict[str, Any] = {
    "terms_accepted": False,
    "terms_version": "1.0",
    "terms_accepted_at": "",
    "theme": "dark",  # "dark" | "light"
    "power_mode": "balanced",
    "fan_daemon_active": False,
    "fan_hysteresis": True,
    "fan_sensor_mode": "smoothed",  # "smoothed" | "max" | "gpu_priority"
    "fan_curves": copy.deepcopy(DEFAULT_CURVES),
    "cpu_power": copy.deepcopy(DEFAULT_CPU_POWER),
    "auto_game_mode": True,
    "always_start_balanced": True,
    "inhibit_suspend_in_game": True,
    "prioritize_game_process": True,
    "show_preflight_on_startup": True,
    "mangohud_preset": "afterburner",
    "osd_font_size": 15,
    "osd_glass_opacity": 78,
    "osd_show_bench_summary": True,
    "osd_collect_fps_hidden": True,
    "osd_always_on_top": True,
    "osd_pos_x": 18,
    "osd_pos_y": 18,
    "minimize_to_tray": True,
    "autostart": False,
    "auto_ac_bat": False,
    "ac_power_mode": "balanced",
    "bat_power_mode": "eco",
    "profiler_enabled": True,
    "games": {},  # appid -> {power_mode, isolate_dgpu, dxvk_state_cache, fan_curve, mangohud, fps_limit, extra_args}
    "ai": {
        "backend": "opencode",  # "opencode" | "openrouter" | "custom_api"
        "openrouter_model": "google/gemini-2.5-flash",
        "custom_base_url": "http://127.0.0.1:11434/v1",
        "custom_model": "qwen2.5-coder:14b",
        "opencode_model": "",
        "opencode_path": "",
    },
}


def ensure_dirs() -> None:
    for path in (CONFIG_DIR, DATA_DIR, BACKUPS_DIR, MANIFESTS_DIR, LOGS_DIR, SAVE_BACKUPS_DIR):
        path.mkdir(parents=True, exist_ok=True)


def clamp_fan_curve(mode_key: str, curve: dict[str, Any]) -> dict[str, Any]:
    """Enforce recommended minimum fan speeds and thermal failsafe limits."""
    base = copy.deepcopy(DEFAULT_CURVES.get(mode_key, DEFAULT_CURVES["balanced"]))
    if not isinstance(curve, dict):
        return base

    base["enabled"] = bool(curve.get("enabled", True))
    in_steps = curve.get("steps", {}) if isinstance(curve.get("steps"), dict) else {}

    prev_pct = 0
    for step in FAN_CURVE_STEPS:
        sid = step["id"]
        min_pct = step["min_pct"]
        max_pct = step["max_pct"]
        raw = in_steps.get(sid, base["steps"][sid])
        try:
            val = int(round(float(raw)))
        except (TypeError, ValueError):
            val = base["steps"][sid]
        # Garante piso recomendado e monotonicidade nao-decrescente acima de 60C
        floor = max(min_pct, prev_pct if sid != "idle" else 0)
        val = max(floor, min(max_pct, val))
        base["steps"][sid] = val
        prev_pct = val

    try:
        fs_cpu = int(round(float(curve.get("failsafe_cpu_c", base["failsafe_cpu_c"]))))
    except (TypeError, ValueError):
        fs_cpu = base["failsafe_cpu_c"]
    try:
        fs_gpu = int(round(float(curve.get("failsafe_gpu_c", base["failsafe_gpu_c"]))))
    except (TypeError, ValueError):
        fs_gpu = base["failsafe_gpu_c"]

    base["failsafe_cpu_c"] = max(FAILSAFE_MIN_CPU_C, min(FAILSAFE_MAX_CPU_C, fs_cpu))
    base["failsafe_gpu_c"] = max(FAILSAFE_MIN_GPU_C, min(FAILSAFE_MAX_GPU_C, fs_gpu))
    return base


def _deep_merge(defaults: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(defaults)
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict[str, Any]:
    ensure_dirs()
    if CONFIG_FILE.exists():
        try:
            raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            cfg = _deep_merge(DEFAULT_CONFIG, raw if isinstance(raw, dict) else {})
        except Exception:
            cfg = copy.deepcopy(DEFAULT_CONFIG)
    else:
        cfg = copy.deepcopy(DEFAULT_CONFIG)

    if cfg.get("power_mode") not in POWER_MODES:
        cfg["power_mode"] = "balanced"
    for m in POWER_MODES:
        cfg["fan_curves"][m] = clamp_fan_curve(m, cfg.get("fan_curves", {}).get(m, {}))
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    ensure_dirs()
    clean = copy.deepcopy(cfg)
    for m in POWER_MODES:
        clean["fan_curves"][m] = clamp_fan_curve(m, clean.get("fan_curves", {}).get(m, {}))
    CONFIG_FILE.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")


def load_secrets() -> dict[str, str]:
    ensure_dirs()
    if SECRETS_FILE.exists():
        try:
            data = json.loads(SECRETS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass
    return {"openrouter_api_key": "", "custom_api_key": ""}


def save_secrets(secrets: dict[str, str]) -> None:
    ensure_dirs()
    SECRETS_FILE.write_text(json.dumps(secrets, indent=2), encoding="utf-8")
    try:
        os.chmod(SECRETS_FILE, 0o600)
    except OSError:
        pass


def export_profile_bundle(cfg: dict[str, Any], dest_path: Path) -> tuple[bool, str]:
    """Export Mod Sense profile settings (curves, CPU limits, game profiles) excluding API secrets."""
    try:
        clean = copy.deepcopy(cfg)
        for k in ("api_key", "openrouter_api_key", "custom_api_key", "secrets", "token"):
            clean.pop(k, None)
        if isinstance(clean.get("ai"), dict):
            for k in ("api_key", "openrouter_api_key", "custom_api_key", "token"):
                clean["ai"].pop(k, None)
        for m in POWER_MODES:
            clean["fan_curves"][m] = clamp_fan_curve(m, clean.get("fan_curves", {}).get(m, {}))
        payload = {
            "schema": "mod-sense-profile-v1",
            "config": clean,
        }
        dest_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return True, f"Perfil exportado com sucesso para {dest_path.name}."
    except Exception as exc:
        return False, f"Falha ao exportar perfil: {exc}"


def import_profile_bundle(src_path: Path, current_cfg: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    """Import a previously exported Mod Sense profile bundle safely."""
    try:
        raw = json.loads(src_path.read_text(encoding="utf-8"))
        incoming = raw.get("config") if (isinstance(raw, dict) and raw.get("schema") == "mod-sense-profile-v1") else raw
        if not isinstance(incoming, dict):
            return False, "Arquivo de perfil inválido.", current_cfg
        merged = _deep_merge(DEFAULT_CONFIG, incoming)
        # Preserve acceptance state & local terms metadata
        for tk in ("terms_accepted", "terms_version", "terms_accepted_at"):
            if tk in current_cfg:
                merged[tk] = current_cfg[tk]
        if merged.get("power_mode") not in POWER_MODES:
            merged["power_mode"] = "balanced"
        for m in POWER_MODES:
            merged["fan_curves"][m] = clamp_fan_curve(m, merged.get("fan_curves", {}).get(m, {}))
        return True, f"Perfil importado de {src_path.name} com sucesso!", merged
    except Exception as exc:
        return False, f"Falha ao importar perfil: {exc}", current_cfg
