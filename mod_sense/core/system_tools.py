"""System Process Manager (CPU/GPU/VRAM/RAM) and Safe Temporary File Cleaner."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import psutil

PROTECTED_PROCESS_NAMES = {
    "systemd",
    "init",
    "kwin_wayland",
    "kwin_x11",
    "gnome-shell",
    "plasmashell",
    "xorg",
    "xwayland",
    "dbus-daemon",
    "dbus-broker",
    "pipewire",
    "wireplumber",
}


@dataclass
class ProcessEntry:
    pid: int
    name: str
    username: str
    cpu_pct: float
    ram_mb: float
    gpu_pct: Optional[float] = None
    vram_mb: Optional[float] = None
    threads: int = 1
    cmdline: str = ""
    protected: bool = False


@dataclass
class CleanTarget:
    key: str
    title: str
    description: str
    paths: list[Path]
    default_checked: bool = True
    requires_root: bool = False
    min_age_sec: float = 0.0
    size_bytes: int = 0
    file_count: int = 0
    available: bool = True


class ProcessSampler:
    """Computes live per-process CPU%, RAM, GPU%, and VRAM across ticks."""

    def __init__(self) -> None:
        self._prev_cpu: dict[int, tuple[float, float]] = {}
        self._cpu_cores = psutil.cpu_count(logical=True) or 1
        self._has_nvidia = bool(shutil.which("nvidia-smi"))
        self._my_pid = os.getpid()

    def _query_gpu_pmon(self) -> dict[int, tuple[Optional[float], Optional[float]]]:
        """Return {pid: (gpu_sm_pct, vram_mb)} via nvidia-smi pmon."""
        out_map: dict[int, tuple[Optional[float], Optional[float]]] = {}
        if not self._has_nvidia:
            return out_map
        try:
            raw = subprocess.check_output(
                ["nvidia-smi", "pmon", "-c", "1", "-s", "um"],
                text=True,
                timeout=1.5,
                stderr=subprocess.DEVNULL,
            )
            for line in raw.splitlines():
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                cols = s.split()
                if len(cols) < 11:
                    continue
                try:
                    pid = int(cols[1])
                except ValueError:
                    continue
                sm: Optional[float] = None
                fb: Optional[float] = None
                if cols[3] not in ("-", "N/A"):
                    try:
                        sm = float(cols[3])
                    except ValueError:
                        pass
                if cols[9] not in ("-", "N/A"):
                    try:
                        fb = float(cols[9])
                    except ValueError:
                        pass
                if pid in out_map:
                    psm, pfb = out_map[pid]
                    sm = max(psm or 0.0, sm or 0.0) if (psm is not None or sm is not None) else None
                    fb = (pfb or 0.0) + (fb or 0.0) if (pfb is not None or fb is not None) else None
                out_map[pid] = (sm, fb)
        except Exception:
            pass
        return out_map

    def sample(self) -> list[ProcessEntry]:
        now = time.time()
        gpu_map = self._query_gpu_pmon()
        new_cpu: dict[int, tuple[float, float]] = {}
        entries: list[ProcessEntry] = []

        for p in psutil.process_iter(["pid", "name", "username", "memory_info", "cpu_times", "num_threads", "cmdline"]):
            try:
                info = p.info
                pid = int(info["pid"])
                name = str(info.get("name") or f"pid-{pid}")
                mem = info.get("memory_info")
                ram_mb = (mem.rss / (1024 * 1024)) if mem else 0.0
                ct = info.get("cpu_times")
                cpu_pct = 0.0
                if ct:
                    ct_sum = float(ct.user + ct.system)
                    new_cpu[pid] = (ct_sum, now)
                    if pid in self._prev_cpu:
                        prev_sum, prev_ts = self._prev_cpu[pid]
                        dt = now - prev_ts
                        if dt > 0.05 and ct_sum >= prev_sum:
                            cpu_pct = min(100.0, ((ct_sum - prev_sum) / dt) * 100.0 / self._cpu_cores)

                gpu_pct, vram_mb = gpu_map.get(pid, (None, None))
                cmd_list = info.get("cmdline") or []
                cmdline = " ".join(cmd_list[:8]) if cmd_list else name
                if pid == self._my_pid or ("/mod-sense" in cmdline and "mod-sense-launch" not in cmdline):
                    name = "Mod Sense"
                elif "mod-sense-launch" in cmdline:
                    name = "Mod Sense Launch"
                is_prot = pid <= 1 or pid == self._my_pid or name.lower() in PROTECTED_PROCESS_NAMES

                entries.append(
                    ProcessEntry(
                        pid=pid,
                        name=name,
                        username=str(info.get("username") or ""),
                        cpu_pct=cpu_pct,
                        ram_mb=ram_mb,
                        gpu_pct=gpu_pct,
                        vram_mb=vram_mb,
                        threads=int(info.get("num_threads") or 1),
                        cmdline=cmdline,
                        protected=is_prot,
                    )
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        self._prev_cpu = new_cpu
        return entries


def terminate_process(pid: int, force: bool = False) -> tuple[bool, str]:
    """Safely send SIGTERM or SIGKILL to a process (blocking self-kill)."""
    if pid <= 1 or pid == os.getpid():
        return False, "Processo protegido do sistema / Mod Sense."
    try:
        proc = psutil.Process(pid)
        pname = proc.name()
        if pname.lower() in PROTECTED_PROCESS_NAMES and not force:
            return False, f"'{pname}' é um processo essencial do ambiente gráfico."
        sig = signal.SIGKILL if force else signal.SIGTERM
        os.kill(pid, sig)
        return True, f"Sinal {'SIGKILL' if force else 'SIGTERM'} enviado para {pname} (PID {pid})."
    except ProcessLookupError:
        return False, f"PID {pid} já foi encerrado."
    except PermissionError:
        if shutil.which("pkexec"):
            sig_flag = "-9" if force else "-15"
            res = subprocess.run(["pkexec", "kill", sig_flag, str(pid)], capture_output=True, text=True, timeout=20.0)
            if res.returncode == 0:
                return True, f"Processo PID {pid} encerrado via elevação."
            return False, res.stderr.strip() or "Permissão negada."
        return False, "Sem permissão para encerrar processo de outro usuário."
    except Exception as exc:
        return False, str(exc)


def get_clean_targets() -> list[CleanTarget]:
    """Define safe system/user temporary and cache cleanup categories."""
    home = Path.home()
    cache = Path(os.environ.get("XDG_CACHE_HOME", home / ".cache"))
    data = Path(os.environ.get("XDG_DATA_HOME", home / ".local/share"))

    targets = [
        CleanTarget(
            key="user_tmp",
            title="Arquivos Temporários do Usuário (/tmp)",
            description="Remove apenas seus arquivos temporários em /tmp com mais de 1 hora (ignora sockets ativos).",
            paths=[Path("/tmp")],
            default_checked=True,
            min_age_sec=3600.0,
        ),
        CleanTarget(
            key="thumbnails",
            title="Cache de Miniaturas (~/.cache/thumbnails)",
            description="Miniaturas de imagens e vídeos geradas pelo sistema.",
            paths=[cache / "thumbnails"],
            default_checked=True,
        ),
        CleanTarget(
            key="trash",
            title="Lixeira do Usuário (~/.local/share/Trash)",
            description="Arquivos já enviados para a lixeira aguardando remoção definitiva.",
            paths=[data / "Trash/files", data / "Trash/info"],
            default_checked=False,
        ),
        CleanTarget(
            key="pip_npm_cache",
            title="Caches de Ferramentas & Browsers (~/.cache/pip, npm, fontconfig)",
            description="Caches temporários de pacotes Python/Node e fontes regeneráveis.",
            paths=[cache / "pip", cache / "npm", cache / "fontconfig"],
            default_checked=True,
        ),
        CleanTarget(
            key="gpu_shader_cache",
            title="Cache Global de Shaders GPU (Mesa / NVIDIA GLCache)",
            description="Limpa caches de shaders compilados da GPU (útil se houver glitches; serão recompilados ao abrir jogos).",
            paths=[cache / "mesa_shader_cache", cache / "mesa_shader_cache_db", cache / "nvidia/GLCache", home / ".nv/ComputeCache"],
            default_checked=False,
        ),
        CleanTarget(
            key="modsense_logs",
            title="Logs Antigos do Stutter Profiler (~/.local/share/mod-sense/logs)",
            description="Relatórios antigos de sessões de telemetria gravados pelo Mod Sense.",
            paths=[data / "mod-sense/logs"],
            default_checked=False,
        ),
    ]

    # Distro package manager caches (root via pkexec)
    if Path("/var/cache/pacman/pkg").exists():
        targets.append(
            CleanTarget(
                key="pkg_cache",
                title="Cache de Pacotes Arch/CachyOS (/var/cache/pacman/pkg)",
                description="Mantém apenas versões instaladas/recentes (via paccache ou pacman -Sc com senha).",
                paths=[Path("/var/cache/pacman/pkg")],
                default_checked=False,
                requires_root=True,
            )
        )
    elif Path("/var/cache/apt/archives").exists():
        targets.append(
            CleanTarget(
                key="pkg_cache",
                title="Cache de Pacotes Debian/Ubuntu (/var/cache/apt/archives)",
                description="Remove instaladores .deb em cache (apt-get clean com senha).",
                paths=[Path("/var/cache/apt/archives")],
                default_checked=False,
                requires_root=True,
            )
        )

    return targets


def scan_clean_targets(targets: list[CleanTarget]) -> list[CleanTarget]:
    """Measure exact reclaimable size and file count for each target safely."""
    uid = os.getuid()
    now = time.time()

    for t in targets:
        total_bytes = 0
        count = 0
        any_exists = False
        for base in t.paths:
            if not base.exists():
                continue
            any_exists = True
            try:
                for root, _dirs, files in os.walk(base, followlinks=False):
                    root_p = Path(root)
                    # Skip runtime IPC directories inside /tmp
                    if t.key == "user_tmp" and root_p != base and any(
                        part.startswith((".", "systemd-", "wayland-", "pulse-", "ssh-", "tmux-", "agy-"))
                        for part in root_p.relative_to(base).parts
                    ):
                        continue
                    for fn in files:
                        fp = root_p / fn
                        try:
                            st = fp.lstat()
                            if t.key == "user_tmp":
                                if st.st_uid != uid:
                                    continue
                                if (now - st.st_mtime) < t.min_age_sec:
                                    continue
                            if os.path.isfile(fp):
                                total_bytes += st.st_size
                                count += 1
                        except OSError:
                            continue
            except OSError:
                continue

        t.available = any_exists
        t.size_bytes = total_bytes
        t.file_count = count
    return targets


def clean_selected_targets(targets: list[CleanTarget]) -> tuple[int, int, list[str]]:
    """Clean checked targets safely and return (freed_bytes, removed_files, messages)."""
    uid = os.getuid()
    now = time.time()
    freed = 0
    removed = 0
    msgs: list[str] = []

    for t in targets:
        if t.requires_root:
            if shutil.which("pkexec"):
                if Path("/var/cache/pacman/pkg").exists():
                    cmd = "paccache -rk1 2>/dev/null || yes | pacman -Sc >/dev/null"
                else:
                    cmd = "apt-get clean"
                res = subprocess.run(["pkexec", "sh", "-c", cmd], capture_output=True, text=True, timeout=60.0)
                if res.returncode == 0:
                    freed += t.size_bytes
                    removed += t.file_count
                    msgs.append(f"{t.title}: limpo")
                else:
                    msgs.append(f"{t.title}: cancelado/erro")
            continue

        for base in t.paths:
            if not base.exists():
                continue
            for root, dirs, files in os.walk(base, topdown=False, followlinks=False):
                root_p = Path(root)
                if t.key == "user_tmp" and root_p != base and any(
                    part.startswith((".", "systemd-", "wayland-", "pulse-", "ssh-", "tmux-", "agy-"))
                    for part in root_p.relative_to(base).parts
                ):
                    continue
                for fn in files:
                    fp = root_p / fn
                    try:
                        st = fp.lstat()
                        if t.key == "user_tmp":
                            if st.st_uid != uid or (now - st.st_mtime) < t.min_age_sec:
                                continue
                        sz = st.st_size
                        fp.unlink()
                        freed += sz
                        removed += 1
                    except OSError:
                        continue
                # Remove empty subdirs inside cache/trash (never remove base or /tmp itself)
                if root_p != base and t.key != "user_tmp":
                    try:
                        root_p.rmdir()
                    except OSError:
                        pass

    return freed, removed, msgs
