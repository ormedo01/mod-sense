"""Universal Linux CPU TDP (Watts), Clock Ceiling, Boost & EPP Controller.

Supports 3 automatic backends:
1. Intel RAPL native (/sys/class/powercap/intel-rapl:0/constraint_*_power_limit_uw)
2. AMD Ryzen Mobile via ryzenadj (STAPM / Slow / Fast Watts + Tctl temp ceiling)
3. Universal kernel fallback via amd-pstate-epp / intel_pstate / cpufreq
   (scaling_max_freq, Turbo Boost, Energy Performance Preference)
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

RAPL_DIR = Path("/sys/class/powercap/intel-rapl:0")
RAPL_PL1 = RAPL_DIR / "constraint_0_power_limit_uw"
RAPL_PL2 = RAPL_DIR / "constraint_1_power_limit_uw"
RAPL_MAX = RAPL_DIR / "constraint_0_max_power_uw"

CPUFREQ_CPU0 = Path("/sys/devices/system/cpu/cpu0/cpufreq")
AMD_BOOST_FILE = Path("/sys/devices/system/cpu/cpufreq/boost")
INTEL_NO_TURBO_FILE = Path("/sys/devices/system/cpu/intel_pstate/no_turbo")

EPP_LABELS = {
    "default": "Padrão do Sistema",
    "performance": "Performance (Clocks altos)",
    "balance_performance": "Equilíbrio Performance (Recomendado Gamer)",
    "balance_power": "Equilíbrio Economia (Mais frio)",
    "power": "Economia Máxima",
}


@dataclass
class CpuPowerProfile:
    model_name: str = "CPU Linux"
    vendor: str = "unknown"  # "amd" | "intel" | "unknown"
    cpu_class: str = "Genérica"
    watt_backend: str = "cpufreq_only"  # "intel_rapl" | "ryzenadj" | "ryzenadj_missing" | "cpufreq_only"
    watt_backend_label: str = "Clock / Boost / EPP (Nativo)"
    min_w: int = 15
    default_w: int = 35
    max_w: int = 65
    min_mhz: int = 800
    max_mhz: int = 4500
    current_max_mhz: int = 4500
    scaling_driver: str = ""
    has_boost: bool = False
    boost_enabled: bool = True
    available_epps: list[str] = field(default_factory=list)
    current_epp: str = ""

    @property
    def supports_watts(self) -> bool:
        return self.watt_backend in ("intel_rapl", "ryzenadj")


def _read_txt(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _read_int(path: Path) -> Optional[int]:
    txt = _read_txt(path)
    if not txt:
        return None
    try:
        return int(float(txt))
    except ValueError:
        return None


def _classify_cpu_tdp_bounds(vendor: str, model: str) -> tuple[str, int, int, int]:
    """Auto-classify safe (class_label, min_w, default_w, max_w) from CPU model suffix."""
    m = model.upper()
    # Handheld / Ultrabook low-power chips
    if re.search(r"\b(Z1|Z2)\b", m) or re.search(r"\d{3,4}[UP]\b", m) or re.search(r"\d{4}G[147]\b", m):
        return "Notebook Ultrafino / Baixo Consumo (U/P)", 10, 20, 35
    # Enthusiast mobile HX
    if re.search(r"\d{3,4}HX\d*\b", m):
        return "Notebook Entusiasta (HX)", 25, 55, 95
    # Performance / Gaming mobile H / HS / HK
    if re.search(r"\d{3,4}(HS|HK|H)\b", m) or "MOBILE" in m:
        return "Notebook Gamer / Performance (H/HS)", 15, 35, 54
    # Desktop Ryzen / Intel K / X / X3D / Threadripper
    if any(tok in m for tok in ("THREADRIPPER", "XEON", "X3D")) or re.search(r"\d{4,5}(KF|KS|K|X|XT|F)\b", m):
        return "Desktop", 35, 65, 170
    if vendor == "amd" and "WITH RADEON" in m:
        return "APU / Notebook AMD", 15, 35, 54
    return "Processador Padrão", 15, 35, 65


def detect_cpu_power_profile() -> CpuPowerProfile:
    """Detect CPU vendor, safe TDP range, Watt-limiting backend, clocks, boost, and EPP."""
    prof = CpuPowerProfile()

    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("vendor_id"):
                v = line.split(":", 1)[1].strip().lower()
                if "amd" in v:
                    prof.vendor = "amd"
                elif "intel" in v:
                    prof.vendor = "intel"
            elif line.startswith("model name"):
                prof.model_name = line.split(":", 1)[1].strip()
                break

    cls_lbl, min_w, def_w, max_w = _classify_cpu_tdp_bounds(prof.vendor, prof.model_name)
    prof.cpu_class = cls_lbl
    prof.min_w = min_w
    prof.default_w = def_w
    prof.max_w = max_w

    # Detect Watt backend
    if RAPL_PL1.exists():
        prof.watt_backend = "intel_rapl"
        prof.watt_backend_label = "Intel RAPL Nativo (Watts PL1/PL2)"
        hw_max_uw = _read_int(RAPL_MAX)
        if hw_max_uw and 10_000_000 <= hw_max_uw <= 300_000_000:
            hw_max_w = int(hw_max_uw // 1_000_000)
            prof.max_w = max(prof.min_w + 5, min(200, hw_max_w))
            prof.default_w = min(prof.default_w, prof.max_w)
    elif prof.vendor == "amd":
        if shutil.which("ryzenadj"):
            prof.watt_backend = "ryzenadj"
            prof.watt_backend_label = "AMD ryzenadj (Watts STAPM/Fast/Slow + °C)"
        else:
            prof.watt_backend = "ryzenadj_missing"
            prof.watt_backend_label = "Nativo Clock/Boost/EPP (instale 'ryzenadj' p/ Watts exatos)"
    else:
        prof.watt_backend = "cpufreq_only"
        prof.watt_backend_label = "Nativo Clock / Boost / EPP (cpufreq)"

    # cpufreq clock range & EPP
    prof.scaling_driver = _read_txt(CPUFREQ_CPU0 / "scaling_driver")
    min_khz = _read_int(CPUFREQ_CPU0 / "cpuinfo_min_freq")
    max_khz = _read_int(CPUFREQ_CPU0 / "cpuinfo_max_freq")
    cur_khz = _read_int(CPUFREQ_CPU0 / "scaling_max_freq")
    if min_khz and min_khz > 0:
        prof.min_mhz = max(400, int(round(min_khz / 1000.0)))
    if max_khz and max_khz > 0:
        prof.max_mhz = int(round(max_khz / 1000.0))
    if cur_khz and cur_khz > 0:
        prof.current_max_mhz = int(round(cur_khz / 1000.0))
    else:
        prof.current_max_mhz = prof.max_mhz

    epps_raw = _read_txt(CPUFREQ_CPU0 / "energy_performance_available_preferences")
    avail_govs = _read_txt(CPUFREQ_CPU0 / "scaling_available_governors").split()
    if (
        prof.scaling_driver in ("amd-pstate-epp", "intel_pstate")
        and (CPUFREQ_CPU0 / "energy_performance_preference").exists()
        and "powersave" in avail_govs
    ):
        # On amd-pstate-epp/intel_pstate, switching to powersave unlocks all EPP levels
        prof.available_epps = ["performance", "balance_performance", "balance_power", "power"]
    elif epps_raw:
        prof.available_epps = [e for e in epps_raw.split() if e in EPP_LABELS]
    prof.current_epp = _read_txt(CPUFREQ_CPU0 / "energy_performance_preference")

    if AMD_BOOST_FILE.exists():
        prof.has_boost = True
        prof.boost_enabled = _read_txt(AMD_BOOST_FILE) != "0"
    elif INTEL_NO_TURBO_FILE.exists():
        prof.has_boost = True
        prof.boost_enabled = _read_txt(INTEL_NO_TURBO_FILE) == "0"

    return prof


def clamp_cpu_power_cfg(raw: dict[str, Any] | None, prof: CpuPowerProfile) -> dict[str, Any]:
    """Sanitize a CPU power config dict against detected safe hardware bounds."""
    data = raw if isinstance(raw, dict) else {}
    try:
        watts = int(round(float(data.get("tdp_watts", prof.default_w))))
    except (TypeError, ValueError):
        watts = prof.default_w
    watts = max(prof.min_w, min(prof.max_w, watts))

    try:
        tctl = int(round(float(data.get("tctl_temp_c", 85))))
    except (TypeError, ValueError):
        tctl = 85
    tctl = max(70, min(95, tctl))

    try:
        clk = int(round(float(data.get("max_clock_mhz", 0))))
    except (TypeError, ValueError):
        clk = 0
    if clk > 0:
        clk = max(max(1200, prof.min_mhz), min(prof.max_mhz, clk))

    epp = str(data.get("epp", "default") or "default")
    if epp not in EPP_LABELS:
        epp = "default"

    return {
        "enabled": bool(data.get("enabled", False)),
        "tdp_watts": watts,
        "tctl_temp_c": tctl,
        "max_clock_mhz": clk,
        "boost_enabled": bool(data.get("boost_enabled", True)),
        "epp": epp,
    }


def _write_sysfs_file(path: Path, value: str) -> tuple[bool, str]:
    if os.access(path, os.W_OK):
        try:
            path.write_text(value + "\n", encoding="utf-8")
            return True, "ok"
        except OSError as exc:
            return False, str(exc)
    if shutil.which("sudo"):
        tee_bin = shutil.which("tee") or "/usr/bin/tee"
        res = subprocess.run(
            ["sudo", "-n", tee_bin, str(path)],
            input=value + "\n",
            text=True,
            capture_output=True,
            timeout=2.0,
        )
        if res.returncode == 0:
            return True, "sudo"
    return False, f"sem permissão em {path}"


def _any_core_freq_mismatch(target_mhz: int, hw_max_mhz: int = 0) -> bool:
    """Return True if any core scaling_max_freq escaped above cap (or differs on Auto/unlimited)."""
    target_khz = target_mhz * 1000
    files = sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_max_freq"))
    if not files:
        return False
    capped = hw_max_mhz > 0 and target_mhz < hw_max_mhz
    for f in files:
        cur = _read_int(f)
        if cur is None:
            return True
        if capped:
            # Firmware/amd_pmf may temporarily dip scaling_max_freq below cap; only re-apply if it rises above cap
            if cur > target_khz + 25_000:
                return True
        elif abs(cur - target_khz) > 25_000:
            return True
    return False


def _mismatched_epp_files(epp: str) -> list[Path]:
    """Return only CPU EPP sysfs nodes whose current preference differs from target."""
    files = sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/energy_performance_preference"))
    return [f for f in files if _read_txt(f) != epp]


def apply_cpu_power_settings(
    settings: dict[str, Any],
    prof: Optional[CpuPowerProfile] = None,
    allow_pkexec: bool = False,
    force_all: bool = True,
    apply_watts: bool = True,
) -> tuple[bool, str]:
    """Apply CPU TDP (Watts), clock ceiling, boost, and EPP using the best available backend."""
    profile = prof or detect_cpu_power_profile()
    cfg = clamp_cpu_power_cfg(settings, profile)

    watts = cfg["tdp_watts"]
    tctl = cfg["tctl_temp_c"]
    clk_mhz = cfg["max_clock_mhz"]
    boost_on = cfg["boost_enabled"]
    epp = cfg["epp"]

    applied: list[str] = []
    pkexec_cmds: list[str] = []
    errors: list[str] = []

    # 1) Direct Watt limiting (Intel RAPL or AMD ryzenadj) — skip on quiet steady-state ticks
    if apply_watts and profile.watt_backend == "intel_rapl" and RAPL_PL1.exists():
        pl1_uw = str(watts * 1_000_000)
        pl2_uw = str(min(profile.max_w, int(round(watts * 1.15))) * 1_000_000)
        ok1, _ = _write_sysfs_file(RAPL_PL1, pl1_uw)
        if RAPL_PL2.exists():
            _write_sysfs_file(RAPL_PL2, pl2_uw)
        if ok1:
            applied.append(f"RAPL {watts}W")
        else:
            pkexec_cmds.append(f"echo {pl1_uw} > {shlex.quote(str(RAPL_PL1))}")
            if RAPL_PL2.exists():
                pkexec_cmds.append(f"echo {pl2_uw} > {shlex.quote(str(RAPL_PL2))}")
    elif apply_watts and profile.watt_backend == "ryzenadj" and shutil.which("ryzenadj"):
        ryz_bin = shutil.which("ryzenadj") or "/usr/bin/ryzenadj"
        mw = watts * 1000
        # Enforce strict Watt ceiling on fast/slow/stapm so CPU stays pinned at configured TDP
        fast_mw = mw
        cmd = [
            ryz_bin,
            f"--stapm-limit={mw}",
            f"--slow-limit={mw}",
            f"--fast-limit={fast_mw}",
            f"--tctl-temp={tctl}",
        ]
        ok_r = False
        err_r = ""
        if os.geteuid() == 0:
            res_r = subprocess.run(cmd, capture_output=True, text=True, timeout=3.0)
            ok_r = res_r.returncode == 0
            err_r = res_r.stderr.strip()
        elif shutil.which("sudo"):
            res_r = subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True, timeout=3.0)
            ok_r = res_r.returncode == 0
            err_r = res_r.stderr.strip()
        if ok_r:
            applied.append(f"RyzenAdj {watts}W / {tctl}°C")
        else:
            if err_r:
                errors.append(f"ryzenadj: {err_r}")
            pkexec_cmds.append(" ".join(shlex.quote(c) for c in cmd))

    # 2) Clock ceiling (cpupower or scaling_max_freq across all cores)
    target_mhz = clk_mhz if clk_mhz > 0 else profile.max_mhz
    need_clk = force_all or _any_core_freq_mismatch(target_mhz, profile.max_mhz)
    cpupower_bin = shutil.which("cpupower")
    if need_clk:
        if cpupower_bin:
            c_cmd = [cpupower_bin, "-c", "all", "frequency-set", "-u", f"{target_mhz}MHz"]
            ok_c = False
            if os.geteuid() == 0:
                ok_c = subprocess.run(c_cmd, capture_output=True, timeout=3.0).returncode == 0
            elif shutil.which("sudo"):
                ok_c = subprocess.run(["sudo", "-n", *c_cmd], capture_output=True, timeout=3.0).returncode == 0
            if ok_c:
                applied.append(f"Clock máx: {'Auto' if clk_mhz == 0 else f'{clk_mhz} MHz'}")
            else:
                pkexec_cmds.append(" ".join(shlex.quote(c) for c in c_cmd))
        else:
            khz_val = str(target_mhz * 1000)
            freq_files = sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_max_freq"))
            if freq_files:
                ok_all = all(_write_sysfs_file(f, khz_val)[0] for f in freq_files)
                if ok_all:
                    applied.append(f"Clock máx: {'Auto' if clk_mhz == 0 else f'{clk_mhz} MHz'}")
                else:
                    pkexec_cmds.append(
                        f"for f in /sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_max_freq; do echo {khz_val} > \"$f\"; done"
                    )

    # 3) Turbo Boost toggle
    if AMD_BOOST_FILE.exists():
        bval = "1" if boost_on else "0"
        if force_all or _read_txt(AMD_BOOST_FILE) != bval:
            ok_b, _ = _write_sysfs_file(AMD_BOOST_FILE, bval)
            if ok_b:
                applied.append(f"Boost: {'ON' if boost_on else 'OFF'}")
            else:
                pkexec_cmds.append(f"echo {bval} > {shlex.quote(str(AMD_BOOST_FILE))}")
    elif INTEL_NO_TURBO_FILE.exists():
        bval = "0" if boost_on else "1"
        if force_all or _read_txt(INTEL_NO_TURBO_FILE) != bval:
            ok_b, _ = _write_sysfs_file(INTEL_NO_TURBO_FILE, bval)
            if ok_b:
                applied.append(f"Turbo: {'ON' if boost_on else 'OFF'}")
            else:
                pkexec_cmds.append(f"echo {bval} > {shlex.quote(str(INTEL_NO_TURBO_FILE))}")

    # 4) Energy Performance Preference (EPP)
    # Unlock full EPP range on amd-pstate-epp/intel_pstate by ensuring 'powersave' governor when EPP != performance
    if epp != "default" and epp in profile.available_epps:
        cur_gov = _read_txt(CPUFREQ_CPU0 / "scaling_governor")
        avail_govs = _read_txt(CPUFREQ_CPU0 / "scaling_available_governors").split()
        if epp != "performance" and cur_gov == "performance" and "powersave" in avail_govs:
            if cpupower_bin:
                g_cmd = [cpupower_bin, "-c", "all", "frequency-set", "-g", "powersave"]
                ok_g = (
                    (os.geteuid() == 0 and subprocess.run(g_cmd, capture_output=True, timeout=3.0).returncode == 0)
                    or (shutil.which("sudo") is not None and subprocess.run(["sudo", "-n", *g_cmd], capture_output=True, timeout=3.0).returncode == 0)
                )
                if not ok_g:
                    pkexec_cmds.append(" ".join(shlex.quote(c) for c in g_cmd))
            else:
                gov_files = sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_governor"))
                if gov_files and not all(_write_sysfs_file(gf, "powersave")[0] for gf in gov_files):
                    pkexec_cmds.append(
                        'for f in /sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_governor; do echo powersave > "$f"; done'
                    )

        epp_targets = (
            sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/energy_performance_preference"))
            if force_all
            else _mismatched_epp_files(epp)
        )
        if epp_targets:
            ok_e = True
            for ef in epp_targets:
                if not _write_sysfs_file(ef, epp)[0]:
                    ok_e = False
                    break
            if ok_e:
                applied.append(f"EPP: {epp}")
            else:
                pkexec_cmds.append(
                    f"for f in /sys/devices/system/cpu/cpu[0-9]*/cpufreq/energy_performance_preference; do echo {shlex.quote(epp)} > \"$f\"; done"
                )

    # Fallback: batch all privileged writes into ONE pkexec prompt if explicitly requested
    if pkexec_cmds and allow_pkexec and shutil.which("pkexec"):
        script = "set -e\n" + "\n".join(pkexec_cmds) + "\n"
        res = subprocess.run(["pkexec", "sh", "-c", script], capture_output=True, text=True, timeout=25.0)
        if res.returncode == 0:
            return True, "Limites da CPU aplicados com autenticação."
        return False, res.stderr.strip() or "Autenticação cancelada."

    if pkexec_cmds and not applied:
        detail = f" ({errors[0]})" if errors else ""
        return False, f"Sem permissão de escrita{detail} (clique em 'Ativar Controle Sem Senha')."
    if pkexec_cmds:
        return True, f"Parcialmente aplicado ({', '.join(applied)}) — atualize 'Ativar Controle Sem Senha' para todos os controles."
    return True, f"CPU ajustada: {', '.join(applied) if applied else 'ok'}"


def restore_cpu_power_defaults(prof: Optional[CpuPowerProfile] = None) -> tuple[bool, str]:
    """Restore full hardware clock ceiling and Turbo Boost cleanly."""
    profile = prof or detect_cpu_power_profile()
    return apply_cpu_power_settings(
        {
            "enabled": True,
            "tdp_watts": profile.max_w,
            "tctl_temp_c": 92,
            "max_clock_mhz": 0,
            "boost_enabled": True,
            "epp": "default",
        },
        prof=profile,
        allow_pkexec=False,
    )


class CpuPowerController:
    """Periodic enforcer for CPU TDP/clock settings (counters laptop EC SMU resets)."""

    def __init__(self, on_status_fn: Optional[Callable[[str], None]] = None) -> None:
        self.profile = detect_cpu_power_profile()
        self._on_status = on_status_fn
        self._lock = threading.Lock()
        self._settings: dict[str, Any] = clamp_cpu_power_cfg({}, self.profile)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def refresh_profile(self) -> CpuPowerProfile:
        self.profile = detect_cpu_power_profile()
        return self.profile

    def update_settings(self, settings: dict[str, Any], apply_now: bool = True, allow_pkexec: bool = False) -> tuple[bool, str]:
        clean = clamp_cpu_power_cfg(settings, self.profile)
        with self._lock:
            was_enabled = bool(self._settings.get("enabled", False))
            self._settings = clean
        if clean["enabled"] and apply_now:
            ok, msg = apply_cpu_power_settings(clean, self.profile, allow_pkexec=allow_pkexec)
            if self._on_status:
                self._on_status(msg)
            return ok, msg
        if not clean["enabled"] and was_enabled:
            restore_cpu_power_defaults(self.profile)
            if self._on_status:
                self._on_status("Limite de CPU desativado (padrão restaurado).")
            return True, "Limite de CPU desativado (padrão restaurado)."
        return True, "Configuração salva."

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ModSenseCpuPower", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            was_enabled = bool(self._settings.get("enabled", False))
        if was_enabled:
            restore_cpu_power_defaults(self.profile)

    def _loop(self) -> None:
        tick = 0
        last_plat_profile = _read_txt(Path("/sys/firmware/acpi/platform_profile"))
        while not self._stop.is_set():
            with self._lock:
                cur = dict(self._settings)
            if cur.get("enabled", False):
                cur_plat = _read_txt(Path("/sys/firmware/acpi/platform_profile"))
                prof_changed = cur_plat != last_plat_profile
                last_plat_profile = cur_plat
                target_mhz = int(cur.get("max_clock_mhz") or 0) or self.profile.max_mhz
                freq_drifted = _any_core_freq_mismatch(target_mhz, self.profile.max_mhz)
                # Only re-invoke ryzenadj/RAPL when hardware drifted, profile changed, or every 30s (12 * 2.5s)
                # to avoid SMU PCI mailbox stutters & sudo PAM overhead during gameplay.
                should_apply_watts = prof_changed or freq_drifted or (tick > 0 and tick % 12 == 0)
                ok, msg = apply_cpu_power_settings(
                    cur,
                    self.profile,
                    allow_pkexec=False,
                    force_all=False,
                    apply_watts=should_apply_watts,
                )
                if not ok and self._on_status:
                    self._on_status(msg)
            tick += 1
            self._stop.wait(2.5)
