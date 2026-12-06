"""Integrated Stutter Profiler for active game sessions (gated on configured LLM API)."""

from __future__ import annotations

import datetime as dt
import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from mod_sense.config import LOGS_DIR, ensure_dirs
from mod_sense.core.telemetry import TelemetrySample


@dataclass
class StutterDip:
    ts_str: str
    gpu_pct: float
    gpu_baseline: float
    gpu_power_w: float
    vram_pct: float
    cpu_pct: float
    cpu_temp_c: float
    gpu_temp_c: float
    cause: str


@dataclass
class ProfilerReport:
    game_name: str
    appid: str
    engine: str
    started_at: str
    ended_at: str
    duration_s: float
    samples_count: int
    gpu_avg_pct: float
    tgp_avg_w: float
    vram_p95_pct: float
    cpu_p95_pct: float
    dips: list[StutterDip] = field(default_factory=list)
    cause_counts: dict[str, int] = field(default_factory=dict)
    markdown_path: Optional[Path] = None
    json_path: Optional[Path] = None
    markdown_text: str = ""


class StutterProfiler:
    """Records active game telemetry and classifies GPU/TGP stutter episodes."""

    def __init__(self) -> None:
        self._active_appid: Optional[str] = None
        self._active_name: str = ""
        self._active_engine: str = ""
        self._started_ts: float = 0.0
        self._samples: list[dict[str, Any]] = []
        self._gpu_hist: list[float] = []
        self._dips: list[StutterDip] = []
        self._last_report: Optional[ProfilerReport] = None

    @property
    def is_recording(self) -> bool:
        return self._active_appid is not None

    @property
    def last_report(self) -> Optional[ProfilerReport]:
        return self._last_report

    def get_live_status(self) -> tuple[bool, str]:
        if self._active_appid is None:
            return False, "Aguardando jogo ativo"
        return True, f"Gravando {self._active_name}: {len(self._samples)}s • {len(self._dips)} queda(s)"

    def on_sample(self, s: TelemetrySample, enabled: bool) -> Optional[ProfilerReport]:
        """Process one 1 Hz sample. Returns ProfilerReport when a recorded game session ends."""
        if not enabled:
            if self._active_appid is not None:
                return self._finalize(s.ts)
            return None

        ag = s.active_game
        if ag is None:
            if self._active_appid is not None:
                return self._finalize(s.ts)
            return None

        # Switched or newly started game
        finished_report: Optional[ProfilerReport] = None
        if self._active_appid is not None and ag.appid != self._active_appid:
            finished_report = self._finalize(s.ts)

        if self._active_appid is None:
            self._active_appid = ag.appid
            self._active_name = ag.name
            self._active_engine = ag.engine
            self._started_ts = s.ts
            self._samples = []
            self._gpu_hist = []
            self._dips = []

        gpu_pct = float(s.gpu_pct) if s.gpu_pct is not None else 0.0
        gpu_w = float(s.gpu_power_w) if s.gpu_power_w is not None else 0.0
        vram_pct = float(s.vram_pct) if s.vram_pct is not None else 0.0
        cpu_temp = float(s.cpu_temp_c) if s.cpu_temp_c is not None else 0.0
        gpu_temp = float(s.gpu_temp_c) if s.gpu_temp_c is not None else 0.0

        self._samples.append(
            {
                "ts": s.ts,
                "gpu_pct": gpu_pct,
                "gpu_w": gpu_w,
                "vram_pct": vram_pct,
                "cpu_pct": float(s.cpu_pct),
                "game_cpu_pct": float(ag.cpu_pct),
                "game_ram_mb": float(ag.ram_mb),
                "game_vram_mb": float(ag.vram_mb or 0.0),
                "cpu_temp": cpu_temp,
                "gpu_temp": gpu_temp,
            }
        )

        # Skip initial 20s startup/menu warmup when classifying dips
        if len(self._samples) > 20 and len(self._gpu_hist) >= 5:
            baseline = statistics.mean(self._gpu_hist[-5:])
            if baseline >= 55.0 and (gpu_pct <= baseline * 0.55 or gpu_pct < 35.0):
                cause = self._classify_dip(vram_pct, s.cpu_pct, cpu_temp, gpu_temp)
                self._dips.append(
                    StutterDip(
                        ts_str=dt.datetime.fromtimestamp(s.ts).strftime("%H:%M:%S"),
                        gpu_pct=gpu_pct,
                        gpu_baseline=baseline,
                        gpu_power_w=gpu_w,
                        vram_pct=vram_pct,
                        cpu_pct=float(s.cpu_pct),
                        cpu_temp_c=cpu_temp,
                        gpu_temp_c=gpu_temp,
                        cause=cause,
                    )
                )

        self._gpu_hist.append(gpu_pct)
        return finished_report

    @staticmethod
    def _classify_dip(vram_pct: float, cpu_pct: float, cpu_temp: float, gpu_temp: float) -> str:
        if cpu_temp >= 91.0 or gpu_temp >= 85.0:
            return "THERMAL_THROTTLE"
        if vram_pct >= 88.0:
            return "VRAM_THRASH_PCIE"
        if cpu_pct >= 82.0:
            return "CPU_MAINTHREAD_OR_AI"
        return "SHADER_PSO_OR_UE4_SYNC"

    def _finalize(self, end_ts: float) -> Optional[ProfilerReport]:
        appid = self._active_appid
        name = self._active_name
        engine = self._active_engine
        samples = self._samples
        dips = self._dips
        started = self._started_ts

        self._active_appid = None
        self._active_name = ""
        self._active_engine = ""
        self._samples = []
        self._gpu_hist = []
        self._dips = []

        if not appid or len(samples) < 10:
            return None

        gpu_vals = sorted(x["gpu_pct"] for x in samples)
        tgp_vals = sorted(x["gpu_w"] for x in samples)
        vram_vals = sorted(x["vram_pct"] for x in samples)
        cpu_vals = sorted(x["cpu_pct"] for x in samples)
        n = len(samples)

        cause_counts: dict[str, int] = {}
        for d in dips:
            cause_counts[d.cause] = cause_counts.get(d.cause, 0) + 1

        started_str = dt.datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M:%S")
        ended_str = dt.datetime.fromtimestamp(end_ts).strftime("%Y-%m-%d %H:%M:%S")
        dur_s = max(1.0, end_ts - started)

        lines = [
            f"# Relatório Stutter Profiler — {name} (AppID {appid})",
            f"- **Engine**: {engine}",
            f"- **Duração**: {dur_s:.0f} s ({n} amostras)",
            f"- **GPU média**: {statistics.mean(gpu_vals):.1f}% | **TGP médio**: {statistics.mean(tgp_vals):.1f} W",
            f"- **VRAM p95**: {vram_vals[int(n * 0.95)]:.1f}% | **CPU p95**: {cpu_vals[int(n * 0.95)]:.1f}%",
            f"- **Quedas GPU/TGP detectadas**: {len(dips)} ({len(dips) * 60.0 / dur_s:.2f}/min)",
            "",
            "## Distribuição das Causas",
        ]
        if cause_counts:
            for k, v in sorted(cause_counts.items(), key=lambda kv: -kv[1]):
                lines.append(f"- `{k}`: **{v}** episódio(s)")
        else:
            lines.append("- Nenhuma queda severa detectada nesta sessão.")

        if dips:
            lines.extend(["", "## Piores Episódios", "| Hora | GPU% (antes) | TGP | VRAM% | CPU% | Temp C/G | Causa |", "|---|---:|---:|---:|---:|---|---|"])
            for d in sorted(dips, key=lambda x: x.gpu_pct)[:10]:
                lines.append(
                    f"| {d.ts_str} | {d.gpu_pct:.0f}% ({d.gpu_baseline:.0f}%) | {d.gpu_power_w:.0f}W | {d.vram_pct:.1f}% | {d.cpu_pct:.0f}% | {d.cpu_temp_c:.0f}/{d.gpu_temp_c:.0f}°C | `{d.cause}` |"
                )

        md_text = "\n".join(lines)
        ensure_dirs()
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        md_path = LOGS_DIR / f"profiler-{appid}-{stamp}.report.md"
        json_path = LOGS_DIR / f"profiler-{appid}-{stamp}.report.json"
        md_path.write_text(md_text, encoding="utf-8")
        json_path.write_text(
            json.dumps(
                {
                    "appid": appid,
                    "name": name,
                    "engine": engine,
                    "started_at": started_str,
                    "ended_at": ended_str,
                    "duration_s": dur_s,
                    "samples": n,
                    "gpu_avg_pct": statistics.mean(gpu_vals),
                    "tgp_avg_w": statistics.mean(tgp_vals),
                    "vram_p95_pct": vram_vals[int(n * 0.95)],
                    "cpu_p95_pct": cpu_vals[int(n * 0.95)],
                    "cause_counts": cause_counts,
                    "dips": [d.__dict__ for d in dips],
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        rep = ProfilerReport(
            game_name=name,
            appid=appid,
            engine=engine,
            started_at=started_str,
            ended_at=ended_str,
            duration_s=dur_s,
            samples_count=n,
            gpu_avg_pct=statistics.mean(gpu_vals),
            tgp_avg_w=statistics.mean(tgp_vals),
            vram_p95_pct=vram_vals[int(n * 0.95)],
            cpu_p95_pct=cpu_vals[int(n * 0.95)],
            dips=dips,
            cause_counts=cause_counts,
            markdown_path=md_path,
            json_path=json_path,
            markdown_text=md_text,
        )
        self._last_report = rep
        return rep


def list_profiler_reports() -> list[dict[str, Any]]:
    """Return saved Stutter Profiler JSON reports sorted newest-first."""
    ensure_dirs()
    out: list[dict[str, Any]] = []
    for jf in sorted(LOGS_DIR.glob("profiler-*.report.json"), reverse=True):
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data["_file"] = str(jf)
                out.append(data)
        except Exception:
            continue
    return out


def compare_reports(rep_a: dict[str, Any], rep_b: dict[str, Any]) -> dict[str, Any]:
    """Compare Session A (Before) vs Session B (After) metrics."""
    dur_a = max(1.0, float(rep_a.get("duration_s", 1.0)))
    dur_b = max(1.0, float(rep_b.get("duration_s", 1.0)))
    dips_a = len(rep_a.get("dips", []))
    dips_b = len(rep_b.get("dips", []))
    dips_pm_a = dips_a * 60.0 / dur_a
    dips_pm_b = dips_b * 60.0 / dur_b

    gpu_a = float(rep_a.get("gpu_avg_pct", 0.0))
    gpu_b = float(rep_b.get("gpu_avg_pct", 0.0))
    tgp_a = float(rep_a.get("tgp_avg_w", 0.0))
    tgp_b = float(rep_b.get("tgp_avg_w", 0.0))
    vram_a = float(rep_a.get("vram_p95_pct", 0.0))
    vram_b = float(rep_b.get("vram_p95_pct", 0.0))

    return {
        "name_a": f"{rep_a.get('name', '?')} ({rep_a.get('started_at', '')})",
        "name_b": f"{rep_b.get('name', '?')} ({rep_b.get('started_at', '')})",
        "gpu_a": gpu_a,
        "gpu_b": gpu_b,
        "gpu_delta": gpu_b - gpu_a,
        "tgp_a": tgp_a,
        "tgp_b": tgp_b,
        "tgp_delta": tgp_b - tgp_a,
        "vram_a": vram_a,
        "vram_b": vram_b,
        "vram_delta": vram_b - vram_a,
        "dips_pm_a": dips_pm_a,
        "dips_pm_b": dips_pm_b,
        "dips_pm_delta": dips_pm_b - dips_pm_a,
        "dips_a": dips_a,
        "dips_b": dips_b,
    }
