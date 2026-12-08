"""Power mode control (Eco / Balanced / Performance) and safe fan curve daemon."""

from __future__ import annotations

from collections import deque
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import psutil

from mod_sense.config import (
    FAILSAFE_MAX_CPU_C,
    FAILSAFE_MAX_GPU_C,
    POWER_MODES,
    clamp_fan_curve,
)
from mod_sense.core.telemetry import TelemetrySample

PLATFORM_PROFILE_FILE = Path("/sys/firmware/acpi/platform_profile")
PLATFORM_CHOICES_FILE = Path("/sys/firmware/acpi/platform_profile_choices")
LINUWU_NITRO_DIR = Path("/sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/nitro_sense")
LINUWU_FAN_FILE = LINUWU_NITRO_DIR / "fan_speed"
LINUWU_BAT_LIMIT_FILE = LINUWU_NITRO_DIR / "battery_limiter"
LINUWU_USB_CHARGING_FILE = LINUWU_NITRO_DIR / "usb_charging"


def get_available_platform_profiles() -> list[str]:
    if not PLATFORM_CHOICES_FILE.exists():
        return []
    try:
        return PLATFORM_CHOICES_FILE.read_text(encoding="utf-8").strip().split()
    except OSError:
        return []


def get_current_platform_profile() -> str:
    if PLATFORM_PROFILE_FILE.exists():
        try:
            return PLATFORM_PROFILE_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    if shutil.which("powerprofilesctl"):
        try:
            return subprocess.check_output(["powerprofilesctl", "get"], text=True, timeout=2.0).strip()
        except Exception:
            pass
    return "desconhecido"


def detect_fan_backend() -> dict[str, Any]:
    """Detect writable or controllable fan speed backend."""
    if LINUWU_FAN_FILE.exists():
        return {
            "kind": "linuwu_sense",
            "path": str(LINUWU_FAN_FILE),
            "writable": os.access(LINUWU_FAN_FILE, os.W_OK),
            "label": "Acer Linuwu-Sense (Nitro)",
        }
    # Check generic Linux hwmon PWM interfaces
    for hw in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        pwms = sorted(hw.glob("pwm[0-9]"))
        if pwms:
            name = (hw / "name").read_text(encoding="utf-8", errors="ignore").strip() if (hw / "name").exists() else hw.name
            return {
                "kind": "hwmon_pwm",
                "path": str(hw),
                "writable": any(os.access(p, os.W_OK) for p in pwms),
                "label": f"hwmon PWM ({name})",
            }
    return {
        "kind": "readonly",
        "path": "",
        "writable": False,
        "label": "Apenas leitura / Automático (EC)",
    }


def _write_sysfs_privileged(path: Path, value: str) -> tuple[bool, str]:
    # 1) Direct write if permission already granted (udev/linuwu_sense group)
    if os.access(path, os.W_OK):
        try:
            path.write_text(value + "\n", encoding="utf-8")
            return True, "ok"
        except OSError as exc:
            return False, str(exc)

    # 2) Passwordless sudo if configured (e.g. /etc/sudoers.d/mod-sense or nitro-performance)
    if shutil.which("sudo"):
        res = subprocess.run(
            ["sudo", "-n", "/usr/bin/tee", str(path)],
            input=value + "\n",
            text=True,
            capture_output=True,
            timeout=2.0,
        )
        if res.returncode == 0:
            return True, "sudo"

    return False, f"Sem permissão de escrita em {path}"


def apply_power_mode(mode_key: str, allow_pkexec: bool = False) -> tuple[bool, str]:
    """Apply Eco / Balanced / Performance across ACPI platform_profile & powerprofilesctl."""
    spec = POWER_MODES.get(mode_key, POWER_MODES["balanced"])
    messages: list[str] = []
    ok_any = False

    # 1) powerprofilesctl (user-level D-Bus / polkit-free on most distros)
    if shutil.which("powerprofilesctl"):
        ppc_target = spec["powerprofilesctl"]
        res = subprocess.run(["powerprofilesctl", "set", ppc_target], capture_output=True, text=True, timeout=3.0)
        if res.returncode == 0:
            ok_any = True
            messages.append(f"powerprofilesctl={ppc_target}")

    # 2) ACPI platform_profile
    choices = get_available_platform_profiles()
    if PLATFORM_PROFILE_FILE.exists() and choices:
        target = next((c for c in spec["platform_profiles"] if c in choices), None)
        if target:
            try:
                current_prof = PLATFORM_PROFILE_FILE.read_text(encoding="utf-8").strip()
            except OSError:
                current_prof = ""
            profile_changed = current_prof != target

            if not profile_changed:
                ok = True
                msg = "unchanged"
            else:
                ok, msg = _write_sysfs_privileged(PLATFORM_PROFILE_FILE, target)
                if not ok and allow_pkexec and shutil.which("pkexec"):
                    cmd = (
                        f"echo '{target}' > '{PLATFORM_PROFILE_FILE}' && "
                        "(systemctl reset-failed nvidia-powerd 2>/dev/null || true) && "
                        "(systemctl restart nvidia-powerd 2>/dev/null || true)"
                    )
                    pk = subprocess.run(["pkexec", "sh", "-c", cmd], capture_output=True, text=True, timeout=20.0)
                    ok = pk.returncode == 0
                    msg = "pkexec" if ok else (pk.stderr.strip() or "pkexec cancelado")
                    profile_changed = False  # already restarted in pkexec
            if ok:
                ok_any = True
                messages.append(f"platform_profile={target}")
                np_active = (
                    shutil.which("systemctl") is not None
                    and subprocess.run(
                        ["systemctl", "is-active", "--quiet", "nvidia-powerd"],
                        capture_output=True,
                        timeout=1.5,
                    ).returncode
                    == 0
                )
                if (profile_changed or not np_active) and shutil.which("sudo"):
                    subprocess.run(
                        ["sudo", "-n", "/usr/bin/systemctl", "reset-failed", "nvidia-powerd"],
                        capture_output=True,
                        timeout=2.0,
                    )
                    subprocess.run(
                        ["sudo", "-n", "/usr/bin/systemctl", "restart", "nvidia-powerd"],
                        capture_output=True,
                        timeout=2.0,
                    )
            else:
                messages.append(f"platform_profile falhou ({msg})")

    return ok_any, " | ".join(messages) if messages else "Nenhum backend de perfil encontrado"


def read_ac_online() -> Optional[bool]:
    bat = psutil.sensors_battery()
    if bat is not None:
        return bool(bat.power_plugged)
    for ac_file in sorted(Path("/sys/class/power_supply").glob("A*/online")):
        try:
            return ac_file.read_text(encoding="utf-8").strip() == "1"
        except OSError:
            pass
    return None


def read_battery_pct() -> Optional[int]:
    bat = psutil.sensors_battery()
    if bat is not None:
        return int(round(bat.percent))
    return None


def get_battery_health_state() -> dict[str, Any]:
    """Read Acer Linuwu-Sense battery limiter (80%) and USB offline charging state."""
    state: dict[str, Any] = {
        "has_limiter": LINUWU_BAT_LIMIT_FILE.exists(),
        "limiter_enabled": False,
        "has_usb_charging": LINUWU_USB_CHARGING_FILE.exists(),
        "usb_charging_pct": 0,
        "ac_online": read_ac_online(),
        "battery_pct": read_battery_pct(),
    }
    if state["has_limiter"]:
        try:
            state["limiter_enabled"] = LINUWU_BAT_LIMIT_FILE.read_text(encoding="utf-8").strip() == "1"
        except OSError:
            pass
    if state["has_usb_charging"]:
        try:
            state["usb_charging_pct"] = int(LINUWU_USB_CHARGING_FILE.read_text(encoding="utf-8").strip() or "0")
        except (OSError, ValueError):
            pass
    return state


def set_battery_limiter(enabled: bool) -> tuple[bool, str]:
    if not LINUWU_BAT_LIMIT_FILE.exists():
        return False, "Limite de bateria 80% não suportado neste driver."
    val = "1" if enabled else "0"
    ok, msg = _write_sysfs_privileged(LINUWU_BAT_LIMIT_FILE, val)
    return ok, ("Limite de bateria em 80% ativado." if enabled else "Carga completa (100%) restaurada.") if ok else msg


def set_usb_charging(pct_threshold: int) -> tuple[bool, str]:
    if not LINUWU_USB_CHARGING_FILE.exists():
        return False, "Controle USB Charging não disponível neste driver."
    allowed = 0 if pct_threshold not in (0, 10, 20, 30) else pct_threshold
    ok, msg = _write_sysfs_privileged(LINUWU_USB_CHARGING_FILE, str(allowed))
    if not ok:
        return False, msg
    return True, ("USB Charging desligado." if allowed == 0 else f"USB Charging ativo até {allowed}% de bateria.")


def install_passwordless_permissions() -> tuple[bool, str]:
    """Use pkexec once to configure sudoers + udev rule for frictionless Mod Sense control."""
    if not shutil.which("pkexec"):
        return False, "pkexec não encontrado nesta distro."
    user = os.environ.get("USER") or os.getlogin()
    tee_bin = shutil.which("tee") or "/usr/bin/tee"
    systemctl_bin = shutil.which("systemctl") or "/usr/bin/systemctl"
    cpupower_bin = shutil.which("cpupower") or "/usr/bin/cpupower"
    ryzenadj_bin = shutil.which("ryzenadj") or "/usr/bin/ryzenadj"
    sudoers_entries = [
        f"{tee_bin} /sys/firmware/acpi/platform_profile",
        f"{tee_bin} /sys/module/linuwu_sense/drivers/platform\\:acer-wmi/acer-wmi/nitro_sense/fan_speed",
        f"{tee_bin} /sys/module/linuwu_sense/drivers/platform\\:acer-wmi/acer-wmi/nitro_sense/battery_limiter",
        f"{tee_bin} /sys/module/linuwu_sense/drivers/platform\\:acer-wmi/acer-wmi/nitro_sense/usb_charging",
        f"{tee_bin} /sys/class/powercap/intel-rapl\\:0/constraint_0_power_limit_uw",
        f"{tee_bin} /sys/class/powercap/intel-rapl\\:0/constraint_1_power_limit_uw",
        f"{tee_bin} /sys/devices/system/cpu/cpufreq/boost",
        f"{tee_bin} /sys/devices/system/cpu/intel_pstate/no_turbo",
        f"{tee_bin} /sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference",
        f"{tee_bin} /sys/devices/system/cpu/cpu*/cpufreq/scaling_max_freq",
        f"{tee_bin} /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor",
        f"{cpupower_bin} -c all frequency-set -u *",
        f"{cpupower_bin} -c all frequency-set -g *",
        f"{ryzenadj_bin} --stapm-limit=* --slow-limit=* --fast-limit=* --tctl-temp=*",
        f"{systemctl_bin} reset-failed nvidia-powerd",
        f"{systemctl_bin} restart nvidia-powerd",
    ]
    sudoers_line = f"{user} ALL=(ALL) NOPASSWD: " + ", ".join(sudoers_entries) + "\n"
    udev_rule = (
        'SUBSYSTEM=="platform", KERNEL=="acer-wmi", '
        'RUN+="/bin/chgrp linuwu_sense /sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/nitro_sense/fan_speed", '
        'RUN+="/bin/chmod 660 /sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/nitro_sense/fan_speed"\n'
    )
    script = f"""set -e
cat <<'EOF' > /etc/sudoers.d/mod-sense
{sudoers_line}EOF
chmod 440 /etc/sudoers.d/mod-sense
if command -v visudo >/dev/null 2>&1; then visudo -cf /etc/sudoers.d/mod-sense; fi
mkdir -p /etc/udev/rules.d
if getent group linuwu_sense >/dev/null 2>&1; then
  usermod -aG linuwu_sense {user} || true
  cat <<'EOF' > /etc/udev/rules.d/90-mod-sense-fans.rules
{udev_rule}EOF
  udevadm control --reload-rules || true
fi
if [ -e /sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/nitro_sense/fan_speed ] && getent group linuwu_sense >/dev/null 2>&1; then
  chgrp linuwu_sense /sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/nitro_sense/fan_speed || true
  chmod 660 /sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/nitro_sense/fan_speed || true
fi
"""
    res = subprocess.run(["pkexec", "sh", "-c", script], capture_output=True, text=True, timeout=30.0)
    if res.returncode == 0:
        return True, "Permissões configuradas! Controles de perfil e fans ativos sem pedir senha."
    return False, res.stderr.strip() or "Autenticação cancelada."


def get_dynamic_boost_state() -> dict[str, Any]:
    """Inspect NVIDIA Dynamic Boost (nvidia-powerd) and enforced vs max TGP."""
    state: dict[str, Any] = {
        "has_nvidia": bool(shutil.which("nvidia-smi")),
        "service_exists": Path("/usr/lib/systemd/system/nvidia-powerd.service").exists()
        or Path("/etc/systemd/system/nvidia-powerd.service").exists(),
        "active": False,
        "failed": False,
        "default_w": None,
        "enforced_w": None,
        "max_w": None,
        "platform_profile": get_current_platform_profile(),
    }
    if shutil.which("systemctl") and state["service_exists"]:
        res_act = subprocess.run(["systemctl", "is-active", "--quiet", "nvidia-powerd"], capture_output=True, timeout=1.5)
        state["active"] = res_act.returncode == 0
        res_fail = subprocess.run(["systemctl", "is-failed", "--quiet", "nvidia-powerd"], capture_output=True, timeout=1.5)
        state["failed"] = res_fail.returncode == 0

    if state["has_nvidia"]:
        try:
            q = subprocess.check_output(
                ["nvidia-smi", "-q", "-d", "POWER"],
                text=True,
                timeout=2.0,
                stderr=subprocess.DEVNULL,
            )
            for line in q.splitlines():
                low = line.strip().lower()
                val_str = line.split(":")[-1].replace("W", "").strip()
                try:
                    val = float(val_str)
                except ValueError:
                    continue
                if low.startswith("default power limit"):
                    state["default_w"] = val
                elif low.startswith("current power limit"):
                    state["enforced_w"] = val
                elif low.startswith("max power limit"):
                    state["max_w"] = val
        except Exception:
            pass
    return state


def recover_dynamic_boost(allow_pkexec: bool = True) -> tuple[bool, str]:
    """Reset any systemd start-limit failure on nvidia-powerd and start/restart it."""
    if not shutil.which("systemctl"):
        return False, "systemctl não encontrado."
    systemctl_bin = shutil.which("systemctl") or "/usr/bin/systemctl"
    if shutil.which("sudo"):
        r1 = subprocess.run(["sudo", "-n", systemctl_bin, "reset-failed", "nvidia-powerd"], capture_output=True, timeout=2.0)
        r2 = subprocess.run(["sudo", "-n", systemctl_bin, "restart", "nvidia-powerd"], capture_output=True, text=True, timeout=4.0)
        if r1.returncode == 0 and r2.returncode == 0:
            return True, "Dynamic Boost (nvidia-powerd) reativado com sucesso."
    if allow_pkexec and shutil.which("pkexec"):
        cmd = "systemctl reset-failed nvidia-powerd 2>/dev/null || true; systemctl restart nvidia-powerd"
        pk = subprocess.run(["pkexec", "sh", "-c", cmd], capture_output=True, text=True, timeout=20.0)
        if pk.returncode == 0:
            return True, "Dynamic Boost (nvidia-powerd) reativado via autenticação."
        return False, pk.stderr.strip() or "Autenticação cancelada."
    return False, "Sem permissão para reiniciar nvidia-powerd (use Ativar Controle Sem Senha)."


def compute_target_fan_pct(
    cpu_temp: Optional[float],
    gpu_temp: Optional[float],
    curve: dict[str, Any],
    mode_key: str,
) -> tuple[int, str]:
    """Compute safe fan speed % from CPU/GPU temperatures using mandatory safety floors."""
    clean = clamp_fan_curve(mode_key, curve)
    if not clean.get("enabled", True):
        return 0, "Auto EC"

    cpu = cpu_temp if cpu_temp is not None else 0.0
    gpu = gpu_temp if gpu_temp is not None else 0.0
    fs_cpu = min(FAILSAFE_MAX_CPU_C, clean["failsafe_cpu_c"])
    fs_gpu = min(FAILSAFE_MAX_GPU_C, clean["failsafe_gpu_c"])

    if cpu >= fs_cpu or gpu >= fs_gpu:
        return 0, f"FAIL-SAFE Auto EC (CPU {cpu:.0f}°C / GPU {gpu:.0f}°C)"

    steps = clean["steps"]
    if cpu >= 78 or gpu >= 78:
        pct = steps["hot"]
        return pct, f"{pct}% (>=78°C)"
    if cpu >= 70 or gpu >= 70:
        pct = steps["load"]
        return pct, f"{pct}% (70-77°C)"
    if cpu >= 60 or gpu >= 60:
        pct = steps["warm"]
        return pct, f"{pct}% (60-69°C)"
    pct = steps["idle"]
    return pct, ("Auto EC (<60°C)" if pct == 0 else f"{pct}% (<60°C)")


class FanCurveController:
    """Background worker enforcing the user's validated fan curve cleanly."""

    def __init__(self, get_sample_fn: Callable[[], TelemetrySample], on_target_fn: Callable[[str], None]) -> None:
        self._get_sample = get_sample_fn
        self._on_target = on_target_fn
        self._lock = threading.Lock()
        self._mode_key = "balanced"
        self._curve: dict[str, Any] = clamp_fan_curve("balanced", {})
        self._active = False
        self._hysteresis = True
        self._sensor_mode = "smoothed"  # "smoothed" | "max" | "gpu_priority"
        self._temp_hist: deque[tuple[Optional[float], Optional[float]]] = deque(maxlen=3)
        self._applied_pct = 0
        self._pending_up_pct: Optional[int] = None
        self._pending_up_count = 0
        self._last_written = ""
        self._last_write_ts = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._backend = detect_fan_backend()

    def refresh_backend(self) -> dict[str, Any]:
        self._backend = detect_fan_backend()
        return self._backend

    def get_backend(self) -> dict[str, Any]:
        return self._backend

    def update_curve(
        self,
        mode_key: str,
        curve: dict[str, Any],
        active: bool,
        hysteresis: Optional[bool] = None,
        sensor_mode: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._mode_key = mode_key
            self._curve = clamp_fan_curve(mode_key, curve)
            self._active = active
            if hysteresis is not None:
                self._hysteresis = bool(hysteresis)
            if sensor_mode in ("smoothed", "max", "gpu_priority"):
                self._sensor_mode = sensor_mode
            self._pending_up_pct = None
            self._pending_up_count = 0
        if not active:
            self._restore_auto()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ModSenseFanCurve", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._restore_auto()

    def _write_fan_pct(self, pct: int) -> bool:
        self._backend = detect_fan_backend()
        kind = self._backend["kind"]
        if kind == "linuwu_sense":
            val = "0,0" if pct <= 0 else f"{pct},{pct}"
            now_mono = time.monotonic()
            # Re-assert active fan duty every ~7.5s so Acer EC dynamic boost cannot override it silently
            if val == self._last_written and (pct <= 0 or (now_mono - self._last_write_ts) < 7.5):
                return True
            ok, _ = _write_sysfs_privileged(LINUWU_FAN_FILE, val)
            if ok:
                self._last_written = val
                self._last_write_ts = now_mono
            return ok
        if kind == "hwmon_pwm":
            hw = Path(self._backend["path"])
            pwm_val = str(max(0, min(255, int(round(pct * 255.0 / 100.0)))))
            wrote = False
            for pwm in sorted(hw.glob("pwm[0-9]")):
                en = hw / f"{pwm.name}_enable"
                if pct <= 0:
                    _write_sysfs_privileged(en, "2")
                    wrote = True
                else:
                    _write_sysfs_privileged(en, "1")
                    ok, _ = _write_sysfs_privileged(pwm, pwm_val)
                    wrote = wrote or ok
            return wrote
        return False

    def _apply_hysteresis(
        self,
        raw_pct: int,
        raw_label: str,
        cpu_temp: Optional[float],
        gpu_temp: Optional[float],
        curve: dict[str, Any],
        hysteresis: bool,
    ) -> tuple[int, str]:
        """Smooth sudden 1-sample CPU spikes while keeping fail-safe instant."""
        if not hysteresis or raw_label.startswith("FAIL-SAFE"):
            self._pending_up_pct = None
            self._pending_up_count = 0
            self._applied_pct = raw_pct
            return raw_pct, raw_label

        cur_pct = self._applied_pct
        max_temp = max(cpu_temp or 0.0, gpu_temp or 0.0)
        steps = curve.get("steps", {})

        # Step up: require 2 consecutive loops (~5s) above threshold to ignore momentary CPU spikes
        if raw_pct > cur_pct and cur_pct > 0:
            if self._pending_up_pct == raw_pct:
                self._pending_up_count += 1
            else:
                self._pending_up_pct = raw_pct
                self._pending_up_count = 1
            if self._pending_up_count < 2:
                return cur_pct, f"{cur_pct}% (histerese)"
            self._pending_up_pct = None
            self._pending_up_count = 0
            self._applied_pct = raw_pct
            return raw_pct, raw_label

        # Step down: hold current fan speed until temp drops 3C below the current band threshold
        self._pending_up_pct = None
        self._pending_up_count = 0
        if raw_pct < cur_pct:
            band_thresh = 0
            if cur_pct >= steps.get("hot", 52):
                band_thresh = 78
            elif cur_pct >= steps.get("load", 46):
                band_thresh = 70
            elif cur_pct >= steps.get("warm", 38):
                band_thresh = 60
            if band_thresh > 0 and max_temp > (band_thresh - 3):
                return cur_pct, f"{cur_pct}% (histerese)"

        self._applied_pct = raw_pct
        return raw_pct, raw_label

    def _restore_auto(self) -> None:
        self._last_written = ""
        self._last_write_ts = 0.0
        self._applied_pct = 0
        self._pending_up_pct = None
        self._pending_up_count = 0
        self._write_fan_pct(0)
        self._on_target("Auto (EC)")

    def _effective_temps(
        self,
        cpu_temp: Optional[float],
        gpu_temp: Optional[float],
        curve: dict[str, Any],
        sensor_mode: str,
    ) -> tuple[Optional[float], Optional[float]]:
        """Select effective temperatures (keeping raw temperatures for instant fail-safe)."""
        self._temp_hist.append((cpu_temp, gpu_temp))
        fs_cpu = min(FAILSAFE_MAX_CPU_C, curve.get("failsafe_cpu_c", FAILSAFE_MAX_CPU_C))
        fs_gpu = min(FAILSAFE_MAX_GPU_C, curve.get("failsafe_gpu_c", FAILSAFE_MAX_GPU_C))
        # Always trigger fail-safe instantaneously from raw reading
        if (cpu_temp is not None and cpu_temp >= fs_cpu) or (gpu_temp is not None and gpu_temp >= fs_gpu):
            return cpu_temp, gpu_temp

        if sensor_mode == "gpu_priority":
            eff_cpu = cpu_temp if (cpu_temp is not None and cpu_temp >= 84.0) else None
            return eff_cpu, gpu_temp

        if sensor_mode == "smoothed":
            cpus = [c for c, _ in self._temp_hist if c is not None]
            gpus = [g for _, g in self._temp_hist if g is not None]
            avg_cpu = (sum(cpus) / len(cpus)) if cpus else cpu_temp
            avg_gpu = (sum(gpus) / len(gpus)) if gpus else gpu_temp
            return avg_cpu, avg_gpu

        return cpu_temp, gpu_temp

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                active = self._active
                mode_key = self._mode_key
                curve = dict(self._curve)
                hyst = self._hysteresis
                smode = self._sensor_mode
            if active:
                sample = self._get_sample()
                eff_cpu, eff_gpu = self._effective_temps(sample.cpu_temp_c, sample.gpu_temp_c, curve, smode)
                raw_pct, raw_label = compute_target_fan_pct(eff_cpu, eff_gpu, curve, mode_key)
                pct, label = self._apply_hysteresis(
                    raw_pct, raw_label, eff_cpu, eff_gpu, curve, hyst
                )
                ok = self._write_fan_pct(pct)
                if ok:
                    self._on_target(label)
                else:
                    self._on_target(f"{label} (sem permissão de escrita)")
            else:
                self._on_target("Auto (EC)")
            self._stop.wait(2.5)
