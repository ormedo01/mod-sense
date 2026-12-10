"""Gamer Extras: Savegame Snapshots, MangoHud Configurator, Kernel Tuning, and Shader/Orphan Cleaner."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import psutil

from mod_sense.config import DATA_DIR, SAVE_BACKUPS_DIR
from mod_sense.core.steam_library import IGNORED_APPIDS, SteamGame, _find_library_paths, find_steam_roots

BENCHMARKS_DIR = DATA_DIR / "benchmarks"

_SKIP_DIR_NAMES = {
    "microsoft",
    "crashdumps",
    "crashreportclient",
    "webcache",
    "webcache_4430",
    "shadercache",
    "dxvk_cache",
    "nvidia",
    "amd",
    "intel",
    "temp",
    "tmp",
    "logs",
    "gpucache",
    "code cache",
}

MANGOHUD_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "MangoHud"
MANGOHUD_CONF = MANGOHUD_DIR / "MangoHud.conf"

MANGOHUD_PRESETS: dict[str, dict[str, str]] = {
    "afterburner": {
        "label": "Benchmark RTSS / Afterburner (GPU/MEM/CPU/RAM/FPS)",
        "desc": "Estilo MSI Afterburner / RivaTuner: GPU (°C/%/MHz/Fan), MEM VRAM+Clock, CPU (°C/%/MHz/W), RAM, API+FPS e benchmark (F2).",
        "config": (
            "# Mod Sense Preset: afterburner\n"
            "legacy_layout=0\n"
            "position=top-left\n"
            "table_columns=5\n"
            "font_size=21\n"
            "background_alpha=0.78\n"
            "background_color=0a0e16\n"
            "round_corners=10\n"
            "gpu_color=57e389\n"
            "vram_color=57e389\n"
            "cpu_color=4ea8ff\n"
            "ram_color=4ea8ff\n"
            "engine_color=ff9c8a\n"
            "text_color=ff8c24\n"
            "fps_color=ffffff\n"
            "gpu_stats\n"
            "gpu_temp\n"
            "gpu_core_clock\n"
            "gpu_fan\n"
            "gpu_power\n"
            "vram\n"
            "gpu_mem_clock\n"
            "cpu_stats\n"
            "cpu_temp\n"
            "cpu_mhz\n"
            "cpu_power\n"
            "ram\n"
            "engine_version\n"
            "fps\n"
            "fps_metrics=avg,0.01\n"
            "frametime=0\n"
            "toggle_logging=F2\n"
            "autostart_log=1\n"
            "log_interval=250\n"
            "benchmark_percentiles=97,AVG,1,0.1\n"
        ),
    },
    "compact": {
        "label": "Compacto (FPS + CPU/GPU Temps)",
        "desc": "Discreto no canto superior esquerdo: FPS, 1% low e temperaturas CPU/GPU.",
        "config": (
            "# Mod Sense Preset: compact\n"
            "legacy_layout=0\n"
            "horizontal\n"
            "position=top-left\n"
            "font_size=20\n"
            "background_alpha=0.38\n"
            "round_corners=8\n"
            "fps\n"
            "frametime=0\n"
            "cpu_temp\n"
            "gpu_temp\n"
            "gpu_power\n"
        ),
    },
    "detailed": {
        "label": "Completo (Frametime + TGP + VRAM + Clocks)",
        "desc": "Ideal para diagnóstico de stutter: gráfico de frametime, VRAM, RAM, TGP e clocks.",
        "config": (
            "# Mod Sense Preset: detailed\n"
            "legacy_layout=0\n"
            "position=top-left\n"
            "font_size=19\n"
            "background_alpha=0.45\n"
            "round_corners=8\n"
            "fps\n"
            "frame_timing\n"
            "cpu_stats\n"
            "cpu_temp\n"
            "cpu_power\n"
            "gpu_stats\n"
            "gpu_temp\n"
            "gpu_power\n"
            "gpu_core_clock\n"
            "vram\n"
            "ram\n"
            "engine_version\n"
            "vulkan_driver\n"
        ),
    },
    "fps_only": {
        "label": "Minimalista (Somente FPS)",
        "desc": "Contador limpo apenas com FPS no canto da tela.",
        "config": (
            "# Mod Sense Preset: fps_only\n"
            "legacy_layout=0\n"
            "fps_only\n"
            "position=top-left\n"
            "font_size=22\n"
            "background_alpha=0.3\n"
            "round_corners=6\n"
        ),
    },
    "off": {
        "label": "Sem Overlay (Desativado por padrão)",
        "desc": "Mantém MANGOHUD desligado até você ativar explicitamente por jogo.",
        "config": (
            "# Mod Sense Preset: off\n"
            "no_display\n"
        ),
    },
}


# ---------------- Savegame Snapshots ---------------- #


@dataclass
class SaveSnapshot:
    appid: str
    game_name: str
    archive_path: Path
    created_at: str
    size_bytes: int
    source_count: int = 0


def _sanitize_slug(text: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")
    return slug[:40] or "game"


def find_game_save_locations(game: SteamGame) -> list[Path]:
    """Locate probable save/config folders for a Steam/Proton or Wine game."""
    candidates: list[Path] = []
    seen_real: set[Path] = set()

    def _add(p: Path) -> None:
        if not p.exists():
            return
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if rp in seen_real:
            return
        seen_real.add(rp)
        candidates.append(p)

    # 1) Proton compatdata user profile
    if game.compatdata_dir and game.compatdata_dir.exists():
        pfx_user = game.compatdata_dir / "pfx/drive_c/users/steamuser"
        if pfx_user.exists():
            for base_rel in (
                "Saved Games",
                "Documents/My Games",
                "AppData/Local",
                "AppData/LocalLow",
                "AppData/Roaming",
            ):
                root = pfx_user / base_rel
                if not root.exists() or not root.is_dir():
                    continue
                if base_rel in ("Saved Games", "Documents/My Games"):
                    _add(root)
                else:
                    for sub in sorted(root.iterdir()):
                        if not sub.is_dir():
                            continue
                        if sub.name.lower() in _SKIP_DIR_NAMES:
                            continue
                        _add(sub)
            # Some games store saves in Public Documents
            pub_docs = game.compatdata_dir / "pfx/drive_c/users/Public/Documents"
            if pub_docs.exists():
                for sub in sorted(pub_docs.iterdir()):
                    if sub.is_dir() and sub.name.lower() not in _SKIP_DIR_NAMES:
                        _add(sub)

    # 2) Unreal Engine Saved folder inside game install or Proton AppData
    if game.ue_saved_config_dir and game.ue_saved_config_dir.exists():
        _add(game.ue_saved_config_dir.parent)

    return candidates


def list_save_snapshots(appid: str) -> list[SaveSnapshot]:
    snap_dir = SAVE_BACKUPS_DIR / appid
    if not snap_dir.exists():
        return []
    out: list[SaveSnapshot] = []
    for arc in sorted(snap_dir.glob("*.tar.gz"), reverse=True):
        meta_path = arc.with_suffix("").with_suffix(".json")
        created = dt.datetime.fromtimestamp(arc.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        game_name = appid
        src_cnt = 0
        if meta_path.exists():
            try:
                m = json.loads(meta_path.read_text(encoding="utf-8"))
                created = str(m.get("created_at") or created)
                game_name = str(m.get("game_name") or appid)
                src_cnt = len(m.get("sources", []))
            except Exception:
                pass
        out.append(
            SaveSnapshot(
                appid=appid,
                game_name=game_name,
                archive_path=arc,
                created_at=created,
                size_bytes=arc.stat().st_size,
                source_count=src_cnt,
            )
        )
    return out


def create_save_snapshot(game: SteamGame, max_mb: int = 300, label_suffix: str = "") -> tuple[bool, str, Optional[SaveSnapshot]]:
    locations = find_game_save_locations(game)
    if not locations:
        return False, "Nenhuma pasta de saves/configs detectada para este jogo ainda.", None

    # Measure total uncompressed size first to avoid accidentally archiving giant game assets
    total_bytes = 0
    for loc in locations:
        for dirpath, dirnames, filenames in os.walk(loc):
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIR_NAMES]
            for fn in filenames:
                fp = Path(dirpath) / fn
                try:
                    if not fp.is_symlink():
                        total_bytes += fp.stat().st_size
                except OSError:
                    pass
                if total_bytes > max_mb * 1024 * 1024:
                    break

    if total_bytes == 0:
        return False, "Pastas de save encontradas, mas ainda sem arquivos salvos.", None
    if total_bytes > max_mb * 1024 * 1024:
        return False, f"Pasta de saves excede o limite de segurança ({max_mb} MB).", None

    snap_dir = SAVE_BACKUPS_DIR / game.appid
    snap_dir.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    stem = f"{_sanitize_slug(game.name)}_{ts}{label_suffix}"
    arc_path = snap_dir / f"{stem}.tar.gz"
    meta_path = snap_dir / f"{stem}.json"
    seq = 1
    while arc_path.exists():
        arc_path = snap_dir / f"{stem}_{seq}.tar.gz"
        meta_path = snap_dir / f"{stem}_{seq}.json"
        seq += 1

    prefix_root = game.compatdata_dir / "pfx" if (game.compatdata_dir and game.compatdata_dir.exists()) else None
    sources_meta: list[dict[str, str]] = []

    try:
        with tarfile.open(arc_path, "w:gz") as tf:
            for idx, loc in enumerate(locations):
                key = f"src_{idx}"
                if prefix_root and str(loc).startswith(str(prefix_root)):
                    rel = os.path.relpath(loc, prefix_root)
                    sources_meta.append({"key": key, "kind": "pfx", "rel": rel, "abs": str(loc)})
                else:
                    sources_meta.append({"key": key, "kind": "abs", "rel": loc.name, "abs": str(loc)})

                for dirpath, dirnames, filenames in os.walk(loc):
                    dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIR_NAMES]
                    for fn in filenames:
                        fp = Path(dirpath) / fn
                        if fp.is_symlink():
                            continue
                        rel_inside = os.path.relpath(fp, loc)
                        tf.add(fp, arcname=f"{key}/{rel_inside}", recursive=False)

        created_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        meta = {
            "appid": game.appid,
            "game_name": game.name,
            "created_at": created_str,
            "sources": sources_meta,
        }
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        snap = SaveSnapshot(
            appid=game.appid,
            game_name=game.name,
            archive_path=arc_path,
            created_at=created_str,
            size_bytes=arc_path.stat().st_size,
            source_count=len(sources_meta),
        )
        mb = snap.size_bytes / (1024 * 1024)
        return True, f"Snapshot criado ({mb:.2f} MB em {len(sources_meta)} pasta(s)).", snap
    except Exception as exc:
        if arc_path.exists():
            arc_path.unlink(missing_ok=True)
        return False, f"Falha ao criar snapshot: {exc}", None


def restore_save_snapshot(snap: SaveSnapshot, game: SteamGame) -> tuple[bool, str]:
    meta_path = snap.archive_path.with_suffix("").with_suffix(".json")
    if not snap.archive_path.exists() or not meta_path.exists():
        return False, "Snapshot ou metadados ausentes."

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        sources = {s["key"]: s for s in meta.get("sources", [])}
        prefix_root = game.compatdata_dir / "pfx" if (game.compatdata_dir and game.compatdata_dir.exists()) else None

        # Safety pre-restore backup before overwriting
        create_save_snapshot(game, label_suffix="_pre_restore")

        restored_files = 0
        with tarfile.open(snap.archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                parts = Path(member.name).parts
                if len(parts) < 2 or parts[0] not in sources:
                    continue
                src_info = sources[parts[0]]
                if src_info.get("kind") == "pfx" and prefix_root:
                    dest_root = (prefix_root / src_info["rel"]).resolve()
                else:
                    dest_root = Path(src_info["abs"]).resolve()
                rel_file = Path(*parts[1:])
                dest = (dest_root / rel_file).resolve()
                if not str(dest).startswith(str(dest_root)):
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                fobj = tf.extractfile(member)
                if fobj is not None:
                    with fobj, open(dest, "wb") as out:
                        shutil.copyfileobj(fobj, out)
                    restored_files += 1
        return True, f"Snapshot restaurado ({restored_files} arquivos recuperados)."
    except Exception as exc:
        return False, f"Falha ao restaurar snapshot: {exc}"


def delete_save_snapshot(snap: SaveSnapshot) -> tuple[bool, str]:
    try:
        snap.archive_path.unlink(missing_ok=True)
        meta_path = snap.archive_path.with_suffix("").with_suffix(".json")
        meta_path.unlink(missing_ok=True)
        return True, "Snapshot removido."
    except OSError as exc:
        return False, str(exc)


# ---------------- MangoHud Visual Configurator ---------------- #


def get_mangohud_state() -> dict[str, Any]:
    installed = bool(shutil.which("mangohud"))
    preset = "custom"
    if not MANGOHUD_CONF.exists():
        preset = "none"
    else:
        try:
            head = MANGOHUD_CONF.read_text(encoding="utf-8", errors="ignore").splitlines()[:3]
            for line in head:
                if line.startswith("# Mod Sense Preset:"):
                    cand = line.split(":", 1)[1].strip()
                    if cand in MANGOHUD_PRESETS:
                        preset = cand
                        break
        except OSError:
            pass
    return {"installed": installed, "config_path": str(MANGOHUD_CONF), "active_preset": preset}


def render_mangohud_config(
    preset_key: str,
    font_size: Optional[int] = None,
    glass_opacity_pct: Optional[int] = None,
) -> str:
    """Render MangoHud.conf applying custom font_size and frosted background_alpha."""
    base = MANGOHUD_PRESETS[preset_key]["config"]
    if preset_key == "off":
        return base
    lines = base.splitlines()
    out: list[str] = []
    has_font = False
    has_alpha = False
    has_out = False
    bench_dir = str(BENCHMARKS_DIR)
    for ln in lines:
        if font_size is not None and ln.startswith("font_size="):
            mh_fs = max(12, min(42, int(round(font_size))))
            out.append(f"font_size={mh_fs}")
            has_font = True
        elif glass_opacity_pct is not None and ln.startswith("background_alpha="):
            alpha = max(0.0, min(0.95, float(glass_opacity_pct) / 100.0))
            out.append(f"background_alpha={alpha:.2f}")
            has_alpha = True
        elif ln.startswith("output_folder="):
            out.append(f"output_folder={bench_dir}")
            has_out = True
        else:
            out.append(ln)
    if font_size is not None and not has_font:
        out.append(f"font_size={max(12, min(42, int(round(font_size))))}")
    if glass_opacity_pct is not None and not has_alpha:
        out.append(f"background_alpha={max(0.0, min(0.95, float(glass_opacity_pct) / 100.0)):.2f}")
    if not has_out:
        out.append(f"output_folder={bench_dir}")
    return "\n".join(out) + "\n"


def apply_mangohud_preset(
    preset_key: str,
    font_size: Optional[int] = None,
    glass_opacity_pct: Optional[int] = None,
) -> tuple[bool, str]:
    if preset_key not in MANGOHUD_PRESETS:
        return False, f"Preset inválido: {preset_key}"
    try:
        MANGOHUD_DIR.mkdir(parents=True, exist_ok=True)
        BENCHMARKS_DIR.mkdir(parents=True, exist_ok=True)
        if MANGOHUD_CONF.exists():
            txt = MANGOHUD_CONF.read_text(encoding="utf-8", errors="ignore")
            if "# Mod Sense Preset:" not in txt:
                bak = MANGOHUD_DIR / "MangoHud.conf.pre-modsense.bak"
                if not bak.exists():
                    bak.write_text(txt, encoding="utf-8")
        rendered = render_mangohud_config(preset_key, font_size=font_size, glass_opacity_pct=glass_opacity_pct)
        MANGOHUD_CONF.write_text(rendered, encoding="utf-8")
        prune_benchmark_logs(BENCHMARKS_DIR, keep=15)
        return True, f"Preset MangoHud '{MANGOHUD_PRESETS[preset_key]['label']}' salvo em {MANGOHUD_CONF}."
    except OSError as exc:
        return False, str(exc)


def prune_benchmark_logs(benchmarks_dir: Path = BENCHMARKS_DIR, keep: int = 15) -> int:
    """Keep only the newest benchmark CSV files so disk usage stays tiny."""
    if not benchmarks_dir.exists():
        return 0
    files = sorted(
        (p for p in benchmarks_dir.glob("*.csv") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = 0
    for old in files[max(1, keep) :]:
        try:
            old.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def read_live_fps_metrics(
    benchmarks_dir: Path = BENCHMARKS_DIR,
    max_age_s: float = 6.0,
) -> Optional[dict[str, Any]]:
    """Read live FPS metrics (cur, avg, -1% low) from the freshest MangoHud CSV log."""
    if not benchmarks_dir.exists():
        return None

    now = time.time()
    candidates: list[tuple[float, Path]] = []
    try:
        for p in benchmarks_dir.glob("*.csv"):
            if p.name.endswith("_summary.csv") or not p.is_file():
                continue
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if (now - mtime) <= max_age_s:
                candidates.append((mtime, p))
    except OSError:
        return None

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    newest = candidates[0][1]

    try:
        raw_lines = newest.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None

    fps_idx = 0
    for ln in raw_lines[:8]:
        cols = [c.strip().lower() for c in ln.split(",")]
        if "fps" in cols and ("frametime" in cols or len(cols) >= 2):
            fps_idx = cols.index("fps")
            break

    # Cap to the most recent 10,000 samples (~40+ min at 250ms interval) to keep polling fast
    fps_vals: list[float] = []
    for ln in raw_lines[-10005:]:
        s = ln.strip()
        if not s or not (s[0].isdigit() or s[0] == "."):
            continue
        parts = s.split(",")
        if fps_idx >= len(parts):
            continue
        try:
            val = float(parts[fps_idx])
        except ValueError:
            continue
        if 0.1 < val < 5000.0:
            fps_vals.append(val)

    if not fps_vals:
        return None

    cur = fps_vals[-1]
    avg = sum(fps_vals) / len(fps_vals)
    sorted_fps = sorted(fps_vals)
    low_count = max(1, len(sorted_fps) // 100)
    low1 = sum(sorted_fps[:low_count]) / low_count

    return {
        "cur": round(cur, 1),
        "avg": round(avg, 1),
        "low1": round(low1, 1),
        "samples": len(fps_vals),
        "source_file": newest.name,
    }


# ---------------- Kernel & Latency Diagnostics ---------------- #


@dataclass
class KernelParamStatus:
    key: str
    title: str
    current: str
    recommended: str
    status: str  # "ok" | "warn"
    detail: str


def _read_first_line(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip().splitlines()[0]
    except Exception:
        return ""


def inspect_kernel_gaming_params() -> list[KernelParamStatus]:
    out: list[KernelParamStatus] = []

    # 1) vm.max_map_count
    mmc_raw = _read_first_line(Path("/proc/sys/vm/max_map_count"))
    try:
        mmc = int(mmc_raw)
    except ValueError:
        mmc = 0
    out.append(
        KernelParamStatus(
            key="vm.max_map_count",
            title="vm.max_map_count (Mapeamentos de Memória Proton/UE5)",
            current=str(mmc or mmc_raw or "N/D"),
            recommended=">= 1048576",
            status="ok" if mmc >= 1048576 else "warn",
            detail="Evita crashes de memória em jogos grandes (SteamOS/CachyOS usam >= 1048576)."
            if mmc < 1048576
            else "Valor ideal para jogos modernos e Proton.",
        )
    )

    # 2) kernel.split_lock_mitigate
    slm_raw = _read_first_line(Path("/proc/sys/kernel/split_lock_mitigate"))
    if slm_raw:
        out.append(
            KernelParamStatus(
                key="kernel.split_lock_mitigate",
                title="kernel.split_lock_mitigate (Penalidade de Split-Lock)",
                current=slm_raw,
                recommended="0",
                status="ok" if slm_raw == "0" else "warn",
                detail="0 evita throttling artificial em engines Windows rodando no Wine/Proton."
                if slm_raw != "0"
                else "Otimizado para zero penalidade em apps/jogos Wine.",
            )
        )

    # 3) zram / Swap
    zram_devs = list(Path("/sys/block").glob("zram*"))
    sw = psutil.swap_memory()
    has_zram = len(zram_devs) > 0 and sw.total > 0
    sw_gb = sw.total / (1024 ** 3)
    out.append(
        KernelParamStatus(
            key="zram",
            title="Swap / ZRAM Compactado",
            current=f"{sw_gb:.1f} GB ({'ZRAM ativo' if has_zram else 'Swap padrão'})" if sw.total > 0 else "Sem Swap",
            recommended="ZRAM ativo (>= 4 GB)",
            status="ok" if (has_zram or sw_gb >= 4.0) else "warn",
            detail="Previne OOM kill quando jogo + navegador consomem muita RAM.",
        )
    )

    # 4) CPU Scheduler / Governor
    scx_state = _read_first_line(Path("/sys/kernel/sched_ext/state"))
    scx_ops = _read_first_line(Path("/sys/kernel/sched_ext/root/ops"))
    gov = _read_first_line(Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")) or "N/D"
    sched_desc = f"sched_ext: {scx_ops}" if (scx_state == "enabled" and scx_ops) else f"Governor: {gov}"
    out.append(
        KernelParamStatus(
            key="scheduler",
            title="Scheduler & Governor de CPU",
            current=sched_desc,
            recommended="schedutil / performance ou scx",
            status="ok" if (scx_state == "enabled" or gov in ("schedutil", "performance", "powersave")) else "warn",
            detail="Controla velocidade de reação dos clocks de CPU durante picos de renderização.",
        )
    )

    # 5) Transparent HugePages
    thp = _read_first_line(Path("/sys/kernel/mm/transparent_hugepage/enabled"))
    out.append(
        KernelParamStatus(
            key="thp",
            title="Transparent HugePages (THP)",
            current=thp or "N/D",
            recommended="[madvise] ou [always]",
            status="ok" if ("[madvise]" in thp or "[always]" in thp) else "warn",
            detail="Melhora alocação de páginas em jogos Unreal Engine e DXVK/VKD3D.",
        )
    )
    return out


def apply_recommended_kernel_params() -> tuple[bool, str]:
    """Persist safe sysctl gaming parameters via pkexec without downgrading system stability."""
    if not shutil.which("pkexec"):
        return False, "pkexec não encontrado nesta distro."

    lines = ["# Mod Sense gaming kernel tuning (revertível removendo este arquivo)"]
    mmc_raw = _read_first_line(Path("/proc/sys/vm/max_map_count"))
    try:
        cur_mmc = int(mmc_raw)
    except ValueError:
        cur_mmc = 0
    if cur_mmc < 1048576:
        lines.append("vm.max_map_count = 1048576")
    slm_raw = _read_first_line(Path("/proc/sys/kernel/split_lock_mitigate"))
    if slm_raw and slm_raw != "0":
        lines.append("kernel.split_lock_mitigate = 0")

    if len(lines) == 1:
        return True, "Todos os parâmetros sysctl recomendados já estão otimizados!"

    content = "\n".join(lines) + "\n"
    script = (
        "set -e\n"
        "cat <<'EOF' > /etc/sysctl.d/99-mod-sense-gaming.conf\n"
        f"{content}"
        "EOF\n"
        "sysctl --system >/dev/null\n"
    )
    res = subprocess.run(["pkexec", "sh", "-c", script], capture_output=True, text=True, timeout=25.0)
    if res.returncode == 0:
        return True, "Tunings de kernel aplicados em /etc/sysctl.d/99-mod-sense-gaming.conf!"
    return False, res.stderr.strip() or "Autenticação cancelada."


# ---------------- Gamer Cleaner (Shader Caches, Logs & Orphan Prefixes) ---------------- #


@dataclass
class GamerCleanTarget:
    key: str
    title: str
    description: str
    paths: list[Path] = field(default_factory=list)
    default_checked: bool = True
    size_bytes: int = 0
    file_count: int = 0
    available: bool = False


def _collect_all_installed_steam_appids() -> set[str]:
    installed: set[str] = set(IGNORED_APPIDS)
    for root in find_steam_roots():
        for lib in _find_library_paths(root):
            sa = lib / "steamapps"
            if not sa.exists():
                continue
            for acf in sa.glob("appmanifest_*.acf"):
                m = re.match(r"appmanifest_(\d+)\.acf", acf.name)
                if m:
                    installed.add(m.group(1))
    return installed


def scan_gamer_junk(games: list[SteamGame] | None = None) -> list[GamerCleanTarget]:
    """Find Steam/Proton logs, driver shader caches, and truly orphan Proton compatdata prefixes."""
    installed_ids = _collect_all_installed_steam_appids()
    if games:
        for g in games:
            if g.appid.isdigit():
                installed_ids.add(g.appid)

    orphan_compat: list[Path] = []
    orphan_shaders: list[Path] = []
    all_shadercaches: list[Path] = []
    steam_logs: list[Path] = []

    for root in find_steam_roots():
        logs_d = root / "logs"
        if logs_d.exists():
            steam_logs.extend(p for p in logs_d.glob("*.log*"))
        for lib in _find_library_paths(root):
            sa = lib / "steamapps"
            cd = sa / "compatdata"
            if cd.exists():
                for sub in sorted(cd.iterdir()):
                    if sub.is_dir() and sub.name.isdigit() and sub.name not in installed_ids:
                        orphan_compat.append(sub)
            sc = sa / "shadercache"
            if sc.exists():
                for sub in sorted(sc.iterdir()):
                    if sub.is_dir():
                        all_shadercaches.append(sub)
                        if sub.name.isdigit() and sub.name not in installed_ids:
                            orphan_shaders.append(sub)

    for p in Path.home().glob("steam-*.log"):
        steam_logs.append(p)

    driver_caches = [
        Path.home() / ".cache/nvidia/GLCache",
        Path.home() / ".nv/ComputeCache",
        Path.home() / ".cache/mesa_shader_cache",
        Path.home() / ".cache/mesa_shader_cache_db",
        Path.home() / ".cache/radv_builtin_shaders",
    ]
    driver_caches = [p for p in driver_caches if p.exists()]

    targets = [
        GamerCleanTarget(
            key="steam_logs",
            title="Logs da Steam / Proton",
            description="Arquivos .log em ~/.local/share/Steam/logs e ~/steam-*.log.",
            paths=steam_logs,
            default_checked=True,
        ),
        GamerCleanTarget(
            key="orphan_shaders",
            title="Shader Caches de Jogos Desinstalados",
            description="Pastas steamapps/shadercache de AppIDs que não estão mais instalados.",
            paths=orphan_shaders,
            default_checked=True,
        ),
        GamerCleanTarget(
            key="driver_shaders",
            title="Cache de Shaders do Driver GPU (NVIDIA/Mesa)",
            description="GLCache / ComputeCache / Mesa shader cache (recriado automaticamente ao abrir jogos).",
            paths=driver_caches,
            default_checked=False,
        ),
        GamerCleanTarget(
            key="orphan_compatdata",
            title="Prefixos Proton Órfãos (compatdata)",
            description="Prefixos Wine/Proton sem appmanifest correspondente (revise antes se tiver jogos non-Steam aqui).",
            paths=orphan_compat,
            default_checked=False,
        ),
        GamerCleanTarget(
            key="all_steam_shaders",
            title="Todo Shader Cache Steam (inclui jogos instalados)",
            description="Força recompilação limpa de Vulkan/DXVK dos jogos Steam; útil apenas se houver corrupção gráfica.",
            paths=all_shadercaches,
            default_checked=False,
        ),
    ]

    for t in targets:
        total = 0
        files = 0
        for p in t.paths:
            if not p.exists():
                continue
            if p.is_file():
                try:
                    total += p.stat().st_size
                    files += 1
                except OSError:
                    pass
                continue
            for dp, _dn, fns in os.walk(p):
                for fn in fns:
                    fp = Path(dp) / fn
                    try:
                        if not fp.is_symlink():
                            total += fp.stat().st_size
                            files += 1
                    except OSError:
                        pass
        t.size_bytes = total
        t.file_count = files
        t.available = len(t.paths) > 0 and (total > 0 or files > 0)
    return targets


def clean_gamer_targets(targets: list[GamerCleanTarget]) -> tuple[int, int, list[str]]:
    freed = 0
    removed = 0
    notes: list[str] = []
    for t in targets:
        for p in t.paths:
            if not p.exists():
                continue
            try:
                if p.is_file():
                    sz = p.stat().st_size
                    p.unlink(missing_ok=True)
                    freed += sz
                    removed += 1
                elif p.is_dir():
                    for dp, _dn, fns in os.walk(p):
                        for fn in fns:
                            fp = Path(dp) / fn
                            try:
                                if not fp.is_symlink():
                                    freed += fp.stat().st_size
                                    removed += 1
                            except OSError:
                                pass
                    shutil.rmtree(p, ignore_errors=True)
            except Exception as exc:
                notes.append(f"{t.title}: {exc}")
    return freed, removed, notes


# ---------------- Gaming Focus (Suspend Inhibitor & Process Priority) ---------------- #


class InhibitController:
    """Hold a lightweight systemd-inhibit lock while a game is running."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen[bytes]] = None

    @property
    def is_active(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def acquire(self, reason: str = "Jogo ativo no Mod Sense") -> bool:
        if self.is_active:
            return True
        inh_bin = shutil.which("systemd-inhibit")
        if not inh_bin:
            return False
        try:
            self._proc = subprocess.Popen(
                [inh_bin, "--what=idle:sleep", "--who=Mod Sense", f"--why={reason}", "--mode=block", "sleep", "infinity"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            self._proc = None
            return False

    def release(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None


def prioritize_game_pid(main_pid: int) -> tuple[bool, str]:
    """Boost CPU nice/I/O priority safely on the active game's main PID."""
    if main_pid <= 1:
        return False, "PID inválido."
    notes: list[str] = []
    ok_any = False
    try:
        proc = psutil.Process(main_pid)
        try:
            proc.nice(-4)
            ok_any = True
            notes.append("nice=-4")
        except (psutil.AccessDenied, PermissionError, OSError):
            try:
                proc.nice(0)
            except Exception:
                pass
        if hasattr(proc, "ionice") and hasattr(psutil, "IOPRIO_CLASS_BE"):
            try:
                proc.ionice(psutil.IOPRIO_CLASS_BE, 0)
                ok_any = True
                notes.append("ionice=BE/0")
            except (psutil.AccessDenied, PermissionError, OSError):
                pass
    except psutil.NoSuchProcess:
        return False, "Processo encerrado."
    return ok_any, (", ".join(notes) if notes else "sem elevação de prioridade")

