"""Real-time hardware inventory and 1 Hz telemetry collector (CPU, GPU, VRAM, RAM, Fans, Watts)."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import psutil


@dataclass
class ActiveGameUsage:
    appid: str
    name: str
    engine: str = ""
    main_pid: int = 0
    exe_name: str = ""
    process_count: int = 0
    threads: int = 0
    cpu_pct: float = 0.0
    ram_mb: float = 0.0
    ram_pct: float = 0.0
    vram_mb: Optional[float] = None
    gpu_pct: Optional[float] = None
    uptime_s: float = 0.0
    likely_using_igpu: bool = False


@dataclass
class HardwareInfo:
    distro: str = "Linux"
    kernel: str = ""
    hostname: str = ""
    cpu_model: str = "CPU Desconhecida"
    cpu_cores_phys: int = 0
    cpu_cores_log: int = 0
    ram_total_gb: float = 0.0
    gpu_name: str = "GPU não detectada"
    gpu_vendor: str = "unknown"
    gpu_driver: str = ""
    vram_total_mb: int = 0
    gpu_power_default_w: float = 0.0
    gpu_power_max_w: float = 0.0
    igpu_name: str = ""
    fan_controller: str = "Automático (EC)"
    power_controller: str = "N/D"


@dataclass
class TelemetrySample:
    ts: float = 0.0
    cpu_pct: float = 0.0
    cpu_temp_c: Optional[float] = None
    cpu_power_w: Optional[float] = None
    cpu_clock_mhz: Optional[float] = None
    ram_pct: float = 0.0
    ram_used_gb: float = 0.0
    ram_total_gb: float = 0.0
    gpu_pct: Optional[float] = None
    gpu_temp_c: Optional[float] = None
    gpu_power_w: Optional[float] = None
    gpu_power_limit_w: Optional[float] = None
    gpu_clock_mhz: Optional[float] = None
    gpu_mem_clock_mhz: Optional[float] = None
    gpu_fan_pct: Optional[float] = None
    vram_used_mb: Optional[float] = None
    vram_total_mb: Optional[float] = None
    vram_pct: Optional[float] = None
    fans_rpm: list[tuple[str, int]] = field(default_factory=list)
    active_fan_target: str = "Auto"
    active_game: Optional[ActiveGameUsage] = None
    net_rx_kbs: float = 0.0
    net_tx_kbs: float = 0.0
    disk_read_mbs: float = 0.0
    disk_write_mbs: float = 0.0
    mounts: list[tuple[str, float, float, float]] = field(default_factory=list)  # [(mount, used_gb, total_gb, free_pct)]
    gpu_throttle_flags: list[str] = field(default_factory=list)
    cpu_high_temp_warn: bool = False
    igpu_pct: Optional[float] = None
    igpu_temp_c: Optional[float] = None
    igpu_power_w: Optional[float] = None
    igpu_clock_mhz: Optional[float] = None
    igpu_vram_used_mb: Optional[float] = None
    igpu_vram_total_mb: Optional[float] = None
    igpu_vram_pct: Optional[float] = None


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _read_float(path: Path) -> Optional[float]:
    txt = _read_text(path)
    if not txt:
        return None
    try:
        return float(txt)
    except ValueError:
        return None


def _detect_distro() -> str:
    os_release = Path("/etc/os-release")
    if os_release.exists():
        for line in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    return platform.system()


def _detect_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or "CPU Linux"


def _discover_hwmon_nodes() -> dict[str, list[Path]]:
    """Locate hwmon directories once for fast sub-millisecond polling."""
    nodes: dict[str, list[Path]] = {"all": [], "cpu_temp": [], "cpu_power": [], "fans": [], "amdgpu": []}
    base = Path("/sys/class/hwmon")
    if not base.exists():
        return nodes
    for hw in sorted(base.iterdir()):
        name = _read_text(hw / "name").lower()
        nodes["all"].append(hw)
        if name in ("k10temp", "zenpower", "coretemp", "acpitz"):
            nodes["cpu_temp"].append(hw)
        if name in ("amdgpu", "zenpower"):
            nodes["cpu_power"].append(hw)
        if name == "amdgpu":
            nodes["amdgpu"].append(hw)
        if any(hw.glob("fan*_input")):
            nodes["fans"].append(hw)
    return nodes


def detect_hardware_info() -> HardwareInfo:
    info = HardwareInfo()
    info.distro = _detect_distro()
    info.kernel = platform.release()
    info.hostname = platform.node()
    info.cpu_model = _detect_cpu_model()
    info.cpu_cores_phys = psutil.cpu_count(logical=False) or os.cpu_count() or 1
    info.cpu_cores_log = psutil.cpu_count(logical=True) or info.cpu_cores_phys
    info.ram_total_gb = psutil.virtual_memory().total / (1024 ** 3)

    # NVIDIA primary query
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=name,driver_version,memory.total,power.default_limit,power.max_limit",
                    "--format=csv,noheader,nounits",
                ],
                text=True,
                timeout=3.0,
                stderr=subprocess.DEVNULL,
            ).strip()
            if out:
                parts = [p.strip() for p in out.splitlines()[0].split(",")]
                info.gpu_name = parts[0]
                info.gpu_vendor = "nvidia"
                info.gpu_driver = f"NVIDIA {parts[1]}" if len(parts) > 1 else "NVIDIA"
                if len(parts) > 2:
                    info.vram_total_mb = int(float(parts[2]))
                if len(parts) > 3 and parts[3] not in ("[N/A]", "N/A", ""):
                    info.gpu_power_default_w = float(parts[3])
                if len(parts) > 4 and parts[4] not in ("[N/A]", "N/A", ""):
                    info.gpu_power_max_w = float(parts[4])
        except Exception:
            pass

    # Inspect DRM / lspci for iGPU or AMD/Intel primary GPU
    if shutil.which("lspci"):
        try:
            lspci_out = subprocess.check_output(["lspci"], text=True, timeout=2.0, stderr=subprocess.DEVNULL)
            for line in lspci_out.splitlines():
                low = line.lower()
                if "vga" in low or "3d controller" in low or "display controller" in low:
                    desc = line.split(": ", 1)[1].strip() if ": " in line else line
                    if "nvidia" in low:
                        if info.gpu_vendor == "unknown":
                            info.gpu_name = desc
                            info.gpu_vendor = "nvidia"
                    elif "amd" in low or "ati" in low or "radeon" in low or "intel" in low:
                        # Simplify PCI branding if helpful
                        clean_desc = re.sub(r"\s*\(rev [^)]+\)$", "", desc)
                        if info.gpu_vendor == "unknown":
                            info.gpu_name = clean_desc
                            info.gpu_vendor = "amd" if ("amd" in low or "radeon" in low) else "intel"
                        else:
                            info.igpu_name = clean_desc
        except Exception:
            pass

    # DRM sysfs fallback for AMD/Intel GPU VRAM if no NVIDIA
    if info.gpu_vendor != "nvidia":
        for card in sorted(Path("/sys/class/drm").glob("card[0-9]*/device")):
            vram_tot = _read_float(card / "mem_info_vram_total")
            if vram_tot and vram_tot > 0:
                info.vram_total_mb = int(vram_tot / (1024 * 1024))
                break

    # Fan & power controllers
    nitro_fan = Path("/sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/nitro_sense/fan_speed")
    if nitro_fan.exists():
        info.fan_controller = "Acer Linuwu-Sense (Nitro)"
    else:
        for hw in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
            if any(hw.glob("pwm[0-9]")):
                info.fan_controller = f"hwmon ({_read_text(hw / 'name') or hw.name})"
                break

    ctrls = []
    if Path("/sys/firmware/acpi/platform_profile").exists():
        ctrls.append("ACPI platform_profile")
    if shutil.which("powerprofilesctl"):
        ctrls.append("powerprofilesctl")
    if ctrls:
        info.power_controller = " + ".join(ctrls)

    return info


class TelemetryMonitor:
    """Thread-safe 1 Hz system monitor."""

    def __init__(self) -> None:
        self.hw_info = detect_hardware_info()
        self._hwmon = _discover_hwmon_nodes()
        self._has_nvidia = bool(shutil.which("nvidia-smi"))
        self._rapl_path = self._find_readable_rapl()
        self._last_rapl_uj: Optional[float] = None
        self._last_rapl_ts: Optional[float] = None
        self._latest = TelemetrySample()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._listeners: list[Callable[[TelemetrySample], None]] = []
        self._active_fan_label = "Auto"
        self._tracked_games: list[Any] = []
        self._pid_cpu_prev: dict[int, tuple[float, float]] = {}
        self._uid = os.getuid()
        self._cpu_logical = psutil.cpu_count(logical=True) or 1
        self._watch_paths: list[Path] = [Path("/")]
        self._last_net: Optional[tuple[int, int, float]] = None
        self._last_disk: Optional[tuple[int, int, float]] = None

    def set_tracked_games(self, games: list[Any]) -> None:
        mounts: list[Path] = [Path("/")]
        seen_sizes: set[int] = set()
        try:
            seen_sizes.add(psutil.disk_usage("/").total)
        except OSError:
            pass
        for g in games:
            lp = getattr(g, "library_path", None)
            if lp and Path(lp).exists():
                try:
                    tot = psutil.disk_usage(str(lp)).total
                    if tot not in seen_sizes:
                        seen_sizes.add(tot)
                        mounts.append(Path(lp))
                except OSError:
                    pass
        with self._lock:
            self._tracked_games = list(games)
            self._watch_paths = mounts

    def _find_readable_rapl(self) -> Optional[Path]:
        cand = Path("/sys/class/powercap/intel-rapl:0/energy_uj")
        if cand.exists() and os.access(cand, os.R_OK):
            return cand
        return None

    def set_active_fan_label(self, label: str) -> None:
        with self._lock:
            self._active_fan_label = label

    def add_listener(self, cb: Callable[[TelemetrySample], None]) -> None:
        self._listeners.append(cb)

    def get_latest(self) -> TelemetrySample:
        with self._lock:
            return self._latest

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        psutil.cpu_percent(interval=None)
        self._thread = threading.Thread(target=self._run_loop, name="ModSenseTelemetry", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _read_cpu_temp(self) -> Optional[float]:
        # Prefer k10temp / zenpower / coretemp over generic acpitz
        priority = {"k10temp": 0, "zenpower": 0, "coretemp": 1, "acpitz": 3}
        candidates: list[tuple[int, float]] = []
        for hw in self._hwmon["cpu_temp"]:
            name = _read_text(hw / "name").lower()
            prio = priority.get(name, 2)
            for tf in sorted(hw.glob("temp*_input")):
                val = _read_float(tf)
                if val is not None and 0 < val < 150000:
                    candidates.append((prio, val / 1000.0))
                    break
        if candidates:
            candidates.sort(key=lambda x: x[0])
            return candidates[0][1]
        return None

    def _read_cpu_power_w(self, now: float) -> Optional[float]:
        # 1) Direct RAPL if readable
        if self._rapl_path:
            uj = _read_float(self._rapl_path)
            if uj is not None:
                if self._last_rapl_uj is not None and self._last_rapl_ts is not None:
                    dt = now - self._last_rapl_ts
                    if dt > 0.1 and uj >= self._last_rapl_uj:
                        watts = (uj - self._last_rapl_uj) / (dt * 1_000_000.0)
                        self._last_rapl_uj = uj
                        self._last_rapl_ts = now
                        return watts
                self._last_rapl_uj = uj
                self._last_rapl_ts = now

        # 2) AMD APU PPT / Zenpower package power via hwmon (microWatts)
        for hw in self._hwmon["cpu_power"]:
            for pf in (hw / "power1_average", hw / "power1_input"):
                uw = _read_float(pf)
                if uw is not None and uw > 0:
                    return uw / 1_000_000.0
        return None

    def _read_fans_rpm(self) -> list[tuple[str, int]]:
        fans: list[tuple[str, int]] = []
        idx = 1
        for hw in self._hwmon["fans"]:
            hw_name = _read_text(hw / "name") or hw.name
            for ff in sorted(hw.glob("fan*_input")):
                val = _read_float(ff)
                if val is not None:
                    lbl_file = hw / ff.name.replace("_input", "_label")
                    lbl = _read_text(lbl_file) or f"Fan {idx}"
                    if hw_name == "acer" and idx <= 2 and not lbl_file.exists():
                        lbl = "Fan CPU" if idx == 1 else "Fan GPU"
                    fans.append((lbl, int(val)))
                    idx += 1
        return fans

    def _read_nvidia(self, sample: TelemetrySample) -> bool:
        if not self._has_nvidia:
            return False
        try:
            out = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw,power.limit,clocks.gr,clocks_throttle_reasons.hw_thermal_slowdown,clocks_throttle_reasons.sw_thermal_slowdown,clocks_throttle_reasons.sw_power_cap,clocks.mem,fan.speed",
                    "--format=csv,noheader,nounits",
                ],
                text=True,
                timeout=1.5,
                stderr=subprocess.DEVNULL,
            ).strip()
            if not out:
                return False
            parts = [p.strip() for p in out.splitlines()[0].split(",")]

            def pflt(i: int) -> Optional[float]:
                if i >= len(parts) or parts[i] in ("", "N/A", "[N/A]"):
                    return None
                try:
                    return float(parts[i])
                except ValueError:
                    return None

            sample.gpu_pct = pflt(0)
            sample.gpu_temp_c = pflt(1)
            sample.vram_used_mb = pflt(2)
            sample.vram_total_mb = pflt(3)
            if sample.vram_used_mb is not None and sample.vram_total_mb and sample.vram_total_mb > 0:
                sample.vram_pct = 100.0 * sample.vram_used_mb / sample.vram_total_mb
            sample.gpu_power_w = pflt(4)
            sample.gpu_power_limit_w = pflt(5)
            sample.gpu_clock_mhz = pflt(6)
            sample.gpu_mem_clock_mhz = pflt(10)
            sample.gpu_fan_pct = pflt(11)

            flags: list[str] = []
            if len(parts) > 8 and (parts[7].strip().lower() == "active" or parts[8].strip().lower() == "active"):
                flags.append("Thermal Throttling")
            if len(parts) > 9 and parts[9].strip().lower() == "active":
                flags.append("Power Cap")
            sample.gpu_throttle_flags = flags
            return True
        except Exception:
            return False

    def _read_drm_sysfs_card(self, card: Path) -> Optional[dict[str, Optional[float]]]:
        """Read GPU metrics from a single /sys/class/drm/card*/device node."""
        vendor = _read_text(card / "vendor").lower()
        if vendor == "0x10de":  # Skip NVIDIA DRM stub; nvidia-smi provides full telemetry
            return None
        busy = _read_float(card / "gpu_busy_percent")
        vram_u = _read_float(card / "mem_info_vram_used")
        vram_t = _read_float(card / "mem_info_vram_total")
        if vram_t is None or vram_t <= 0:
            vram_u = _read_float(card / "mem_info_gtt_used")
            vram_t = _read_float(card / "mem_info_gtt_total")

        temp_c: Optional[float] = None
        power_w: Optional[float] = None
        clock_mhz = _read_float(card / "gt_cur_freq_mhz")  # Intel i915 fallback
        for hw in (card / "hwmon").glob("hwmon*"):
            t = _read_float(hw / "temp1_input")
            p = _read_float(hw / "power1_average") or _read_float(hw / "power1_input")
            f = _read_float(hw / "freq1_input")
            if t is not None:
                temp_c = t / 1000.0
            if p is not None:
                power_w = p / 1_000_000.0
            if f is not None and f > 0:
                clock_mhz = f / 1_000_000.0

        if busy is None and vram_t is None and clock_mhz is None and temp_c is None:
            return None

        used_mb = (vram_u / (1024 * 1024)) if vram_u is not None else None
        tot_mb = (vram_t / (1024 * 1024)) if (vram_t and vram_t > 0) else None
        pct_vram = (100.0 * vram_u / vram_t) if (vram_u is not None and vram_t and vram_t > 0) else None
        return {
            "busy": busy,
            "used_mb": used_mb,
            "tot_mb": tot_mb,
            "pct_vram": pct_vram,
            "temp_c": temp_c,
            "power_w": power_w,
            "clock_mhz": clock_mhz,
        }

    def _read_drm_gpu(self, sample: TelemetrySample) -> Optional[Path]:
        for card in sorted(Path("/sys/class/drm").glob("card[0-9]*/device")):
            data = self._read_drm_sysfs_card(card)
            if not data:
                continue
            sample.gpu_pct = data["busy"]
            sample.vram_used_mb = data["used_mb"]
            sample.vram_total_mb = data["tot_mb"]
            sample.vram_pct = data["pct_vram"]
            sample.gpu_temp_c = data["temp_c"]
            sample.gpu_power_w = data["power_w"]
            sample.gpu_clock_mhz = data["clock_mhz"]
            return card
        return None

    def _read_drm_igpu(self, sample: TelemetrySample, exclude_card: Optional[Path] = None) -> None:
        for card in sorted(Path("/sys/class/drm").glob("card[0-9]*/device")):
            if exclude_card is not None and card == exclude_card:
                continue
            data = self._read_drm_sysfs_card(card)
            if not data:
                continue
            sample.igpu_pct = data["busy"]
            sample.igpu_vram_used_mb = data["used_mb"]
            sample.igpu_vram_total_mb = data["tot_mb"]
            sample.igpu_vram_pct = data["pct_vram"]
            sample.igpu_temp_c = data["temp_c"]
            sample.igpu_power_w = data["power_w"]
            sample.igpu_clock_mhz = data["clock_mhz"]
            break

    def _query_nvidia_pmon(self, target_pids: set[int]) -> tuple[Optional[float], Optional[float]]:
        """Query per-PID VRAM (MB) and SM% from nvidia-smi pmon for active game PIDs."""
        if not self._has_nvidia or not target_pids:
            return None, None
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "pmon", "-c", "1", "-s", "um"],
                text=True,
                timeout=1.5,
                stderr=subprocess.DEVNULL,
            )
            vram_sum = 0.0
            vram_found = False
            sm_max: Optional[float] = None
            for line in out.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                cols = line.split()
                if len(cols) < 11:
                    continue
                try:
                    pid = int(cols[1])
                except ValueError:
                    continue
                if pid not in target_pids:
                    continue
                sm_str = cols[3]
                fb_str = cols[9]
                if fb_str not in ("-", "N/A"):
                    try:
                        vram_sum += float(fb_str)
                        vram_found = True
                    except ValueError:
                        pass
                if sm_str not in ("-", "N/A"):
                    try:
                        sm_val = float(sm_str)
                        sm_max = sm_val if sm_max is None else max(sm_max, sm_val)
                    except ValueError:
                        pass
            return (vram_sum if vram_found else None), sm_max
        except Exception:
            return None, None

    def _detect_active_game(self, now: float, total_ram_mb: float) -> Optional[ActiveGameUsage]:
        with self._lock:
            games = list(self._tracked_games)
        if not games:
            return None

        by_appid = {str(g.appid): g for g in games}
        install_markers: list[tuple[str, Any]] = []
        for g in games:
            idir = str(g.install_dir).rstrip("/")
            if idir and len(idir) > 4:
                install_markers.append((idir + "/", g))
                install_markers.append((idir.replace("/", "\\") + "\\", g))

        children: dict[int, list[int]] = {}
        procs: dict[int, dict[str, Any]] = {}
        reaper_roots: list[tuple[int, str]] = []
        matched_seeds: dict[str, list[int]] = {}

        for p in psutil.process_iter(["pid", "ppid", "name", "cmdline", "cwd", "uids", "create_time"]):
            try:
                info = p.info
                uids = info.get("uids")
                if uids and uids.real != self._uid:
                    continue
                pid = int(info["pid"])
                if pid == os.getpid():
                    continue
                ppid = int(info.get("ppid") or 0)
                children.setdefault(ppid, []).append(pid)
                procs[pid] = {"proc": p, "info": info}

                name = (info.get("name") or "").lower()
                cmdline_list = info.get("cmdline") or []
                cmdline = " ".join(cmdline_list)
                cwd = info.get("cwd") or ""

                # 1) Match Steam's reaper wrapper: "reaper SteamLaunch AppId=<id> -- ..."
                if "reaper" in name and "AppId=" in cmdline:
                    m = re.search(r"AppId=(\d+)", cmdline)
                    if m and m.group(1) in by_appid:
                        reaper_roots.append((pid, m.group(1)))
                        continue

                # Skip Steam client helper processes unless inside a game directory
                if name in ("steam", "steamwebhelper", "steam-runtime-l", "srt-bwrap"):
                    continue

                # 2) Direct path match in cmdline or cwd
                matched = False
                for marker, g in install_markers:
                    if marker in cmdline or (cwd and (cwd + "/").startswith(marker)):
                        matched_seeds.setdefault(str(g.appid), []).append(pid)
                        matched = True
                        break
                # 3) Fallback: check SteamAppId in /proc/<pid>/environ for wine/game executables
                if not matched and (".exe" in cmdline.lower() or "wine" in name):
                    try:
                        env_bytes = Path(f"/proc/{pid}/environ").read_bytes()
                        m = re.search(rb"(?:SteamAppId|SteamGameId)=(\d+)", env_bytes)
                        if m:
                            aid = m.group(1).decode("ascii", errors="ignore")
                            if aid in by_appid:
                                matched_seeds.setdefault(aid, []).append(pid)
                    except OSError:
                        pass
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        # Expand reaper subtrees first, otherwise matched game seeds
        target_appid: Optional[str] = None
        seed_pids: list[int] = []
        if reaper_roots:
            target_pid, target_appid = reaper_roots[0]
            seed_pids = [target_pid]
        elif matched_seeds:
            # Prefer a match that isn't only a generic helper
            target_appid, seed_pids = next(iter(matched_seeds.items()))

        if not target_appid or target_appid not in by_appid:
            self._pid_cpu_prev.clear()
            return None

        # BFS to collect entire process tree of the running game
        game_pids: set[int] = set()
        queue = list(seed_pids)
        while queue:
            cur = queue.pop()
            if cur in game_pids:
                continue
            game_pids.add(cur)
            for ch in children.get(cur, []):
                queue.append(ch)
        # Also include any other direct path matches for the same appid
        for extra in matched_seeds.get(target_appid, []):
            if extra not in game_pids:
                game_pids.add(extra)
                for ch in children.get(extra, []):
                    game_pids.add(ch)

        total_rss = 0
        total_threads = 0
        total_cpu_pct = 0.0
        min_ctime: Optional[float] = None
        best_pid = 0
        best_score = -1
        best_exe = ""
        new_cpu_prev: dict[int, tuple[float, float]] = {}

        for pid in game_pids:
            entry = procs.get(pid)
            if not entry:
                continue
            p: psutil.Process = entry["proc"]
            info = entry["info"]
            try:
                mem = p.memory_info().rss
                total_rss += mem
                total_threads += p.num_threads()
                ct = p.cpu_times()
                ct_sum = float(ct.user + ct.system)
                new_cpu_prev[pid] = (ct_sum, now)
                if pid in self._pid_cpu_prev:
                    prev_sum, prev_ts = self._pid_cpu_prev[pid]
                    dt = now - prev_ts
                    if dt > 0.05 and ct_sum >= prev_sum:
                        total_cpu_pct += ((ct_sum - prev_sum) / dt) * 100.0 / self._cpu_logical

                ctime = float(info.get("create_time") or now)
                if min_ctime is None or ctime < min_ctime:
                    min_ctime = ctime

                pname = info.get("name") or ""
                cmd0 = (info.get("cmdline") or [pname])[0]
                is_helper = any(h in pname.lower() for h in ("reaper", "pressure-vessel", "srt-", "wine", "wineserver"))
                score = mem if not is_helper else int(mem * 0.05)
                if ".exe" in cmd0.lower():
                    score += 10**11
                if score > best_score:
                    best_score = score
                    best_pid = pid
                    best_exe = Path(cmd0.replace("\\", "/")).name or pname
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        self._pid_cpu_prev = new_cpu_prev
        if total_rss == 0 and not best_pid:
            return None

        game = by_appid[target_appid]
        vram_mb, gpu_sm = self._query_nvidia_pmon(game_pids)
        ram_mb = total_rss / (1024 * 1024)
        return ActiveGameUsage(
            appid=target_appid,
            name=game.name,
            engine=getattr(game, "engine", ""),
            main_pid=best_pid,
            exe_name=best_exe,
            process_count=len(game_pids),
            threads=total_threads,
            cpu_pct=min(100.0, total_cpu_pct),
            ram_mb=ram_mb,
            ram_pct=(100.0 * ram_mb / total_ram_mb) if total_ram_mb > 0 else 0.0,
            vram_mb=vram_mb,
            gpu_pct=gpu_sm,
            uptime_s=max(0.0, now - (min_ctime or now)),
        )

    def collect_once(self) -> TelemetrySample:
        now = time.time()
        s = TelemetrySample(ts=now)
        s.cpu_pct = float(psutil.cpu_percent(interval=None))
        freq = psutil.cpu_freq()
        if freq:
            s.cpu_clock_mhz = float(freq.current)
        vm = psutil.virtual_memory()
        s.ram_pct = float(vm.percent)
        s.ram_used_gb = vm.used / (1024 ** 3)
        s.ram_total_gb = vm.total / (1024 ** 3)
        s.cpu_temp_c = self._read_cpu_temp()
        s.cpu_high_temp_warn = bool(s.cpu_temp_c is not None and s.cpu_temp_c >= 90.0)
        s.cpu_power_w = self._read_cpu_power_w(now)
        s.fans_rpm = self._read_fans_rpm()

        if self._read_nvidia(s):
            self._read_drm_igpu(s)
        else:
            primary_card = self._read_drm_gpu(s)
            if primary_card is not None:
                self._read_drm_igpu(s, exclude_card=primary_card)

        # Network & Disk I/O rates
        try:
            nio = psutil.net_io_counters()
            if nio:
                if self._last_net is not None:
                    prx, ptx, pts = self._last_net
                    dt = now - pts
                    if dt > 0.1 and nio.bytes_recv >= prx and nio.bytes_sent >= ptx:
                        s.net_rx_kbs = (nio.bytes_recv - prx) / (dt * 1024.0)
                        s.net_tx_kbs = (nio.bytes_sent - ptx) / (dt * 1024.0)
                self._last_net = (nio.bytes_recv, nio.bytes_sent, now)
        except Exception:
            pass

        try:
            dio = psutil.disk_io_counters()
            if dio:
                if self._last_disk is not None:
                    prd, pwr, pts = self._last_disk
                    dt = now - pts
                    if dt > 0.1 and dio.read_bytes >= prd and dio.write_bytes >= pwr:
                        s.disk_read_mbs = (dio.read_bytes - prd) / (dt * 1024.0 * 1024.0)
                        s.disk_write_mbs = (dio.write_bytes - pwr) / (dt * 1024.0 * 1024.0)
                self._last_disk = (dio.read_bytes, dio.write_bytes, now)
        except Exception:
            pass

        # Disk free space on / and library mount points
        with self._lock:
            wpaths = list(self._watch_paths)
        mounts_info: list[tuple[str, float, float, float]] = []
        for mp in wpaths:
            try:
                du = psutil.disk_usage(str(mp))
                used_gb = du.used / (1024 ** 3)
                tot_gb = du.total / (1024 ** 3)
                free_pct = 100.0 * du.free / du.total if du.total > 0 else 0.0
                mounts_info.append((str(mp), used_gb, tot_gb, free_pct))
            except OSError:
                pass
        s.mounts = mounts_info

        s.active_game = self._detect_active_game(now, vm.total / (1024 * 1024))
        if s.active_game is not None and self.hw_info.igpu_name:
            igpu_busy = s.igpu_pct if s.igpu_pct is not None else 0.0
            dgpu_game = s.active_game.gpu_pct if s.active_game.gpu_pct is not None else 0.0
            dgpu_sys = s.gpu_pct if s.gpu_pct is not None else 0.0
            if igpu_busy >= 35.0 and dgpu_game <= 5.0 and dgpu_sys <= 15.0:
                s.active_game.likely_using_igpu = True

        with self._lock:
            s.active_fan_target = self._active_fan_label
            self._latest = s
        return s

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            sample = self.collect_once()
            for cb in list(self._listeners):
                try:
                    cb(sample)
                except Exception:
                    pass
            self._stop.wait(1.0)
