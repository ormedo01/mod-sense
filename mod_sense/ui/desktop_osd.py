"""Real-time Afterburner/RTSS-style Benchmark OSD window (--osd) with live font & glass controls."""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from mod_sense.config import load_config, save_config  # noqa: E402
from mod_sense.core.gamer_extras import apply_mangohud_preset  # noqa: E402
from mod_sense.core.steam_library import scan_all_games  # noqa: E402
from mod_sense.core.telemetry import TelemetryMonitor  # noqa: E402
from mod_sense.core.widget_bridge import build_widget_payload, read_widget_state  # noqa: E402


def build_osd_css(font_size: int, glass_opacity_pct: int) -> str:
    """Build dynamic CSS for the Benchmark OSD window (configurable font size & glass density)."""
    fs = max(10, min(28, int(font_size)))
    op = max(0, min(95, int(glass_opacity_pct)))
    alpha = op / 100.0
    sheen = min(0.14, alpha * 0.14)
    border_a = min(0.38, max(0.08, alpha * 0.42))
    unit_fs = max(8, int(round(fs * 0.72)))
    bench_fs = max(9, int(round(fs * 0.76)))
    return f"""
window.ms-osd-win {{
    background-color: rgba(10, 14, 22, {alpha:.2f});
    background-image: linear-gradient(180deg, rgba(255, 255, 255, {sheen:.2f}), rgba(255, 255, 255, 0.0) 58%);
    border-radius: 12px;
    border: 1px solid rgba(120, 225, 255, {border_a:.2f});
    color: #f3f7fa;
}}
.osd-lbl-gpu {{
    color: #57e389;
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: {fs}px;
    font-weight: 800;
}}
.osd-lbl-cpu {{
    color: #4ea8ff;
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: {fs}px;
    font-weight: 800;
}}
.osd-lbl-api {{
    color: #ff9c8a;
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: {fs}px;
    font-weight: 800;
}}
.osd-val {{
    color: #ff8c24;
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: {fs}px;
    font-weight: 800;
    font-variant-numeric: tabular-nums;
}}
.osd-val-fps {{
    color: #ffffff;
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: {fs}px;
    font-weight: 900;
    font-variant-numeric: tabular-nums;
}}
.osd-unit {{
    color: #ffd7b3;
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: {unit_fs}px;
    font-weight: 700;
}}
.osd-bench-line {{
    color: rgba(215, 232, 245, 0.88);
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: {bench_fs}px;
    font-weight: 600;
    padding-top: 4px;
    border-top: 1px solid rgba(255, 255, 255, 0.12);
    font-variant-numeric: tabular-nums;
}}
button.osd-mini-btn {{
    min-width: 20px;
    min-height: 20px;
    padding: 1px 5px;
    border-radius: 6px;
    background: rgba(255, 255, 255, 0.06);
    color: rgba(235, 244, 250, 0.85);
    font-size: 11px;
}}
button.osd-mini-btn:hover {{
    background: rgba(56, 224, 244, 0.22);
}}
"""


class _BenchAccumulator:
    """Tracks lightweight rolling Min / Avg / Max benchmark stats for a running session."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.samples = 0
        self.started_ts = time.time()
        self.cpu_w: list[float] = []
        self.cpu_t: list[float] = []
        self.gpu_p: list[float] = []
        self.gpu_w: list[float] = []
        self.gpu_t: list[float] = []

    def push(self, data: dict[str, Any]) -> None:
        self.samples += 1
        cpu = data.get("cpu", {})
        gpu = data.get("gpu", {})
        if cpu.get("power_w") is not None:
            self.cpu_w.append(float(cpu["power_w"]))
        if cpu.get("temp_c") is not None:
            self.cpu_t.append(float(cpu["temp_c"]))
        if gpu.get("pct") is not None:
            self.gpu_p.append(float(gpu["pct"]))
        if gpu.get("power_w") is not None:
            self.gpu_w.append(float(gpu["power_w"]))
        if gpu.get("temp_c") is not None:
            self.gpu_t.append(float(gpu["temp_c"]))

    def summary_text(self) -> str:
        elapsed = int(time.time() - self.started_ts)
        mm, ss = divmod(elapsed, 60)
        parts = [f"BENCH {mm:02d}:{ss:02d}"]
        if self.gpu_p:
            avg_gp = sum(self.gpu_p) / len(self.gpu_p)
            parts.append(f"GPU {min(self.gpu_p):.0f}/{avg_gp:.0f}/{max(self.gpu_p):.0f}%")
        if self.gpu_w:
            avg_gw = sum(self.gpu_w) / len(self.gpu_w)
            parts.append(f"TGP {avg_gw:.0f}/{max(self.gpu_w):.0f}W")
        if self.cpu_w:
            avg_cw = sum(self.cpu_w) / len(self.cpu_w)
            parts.append(f"CPU {avg_cw:.1f}/{max(self.cpu_w):.1f}W")
        if self.cpu_t:
            parts.append(f"Máx {max(self.cpu_t):.0f}°C")
        return "  •  ".join(parts)


class DesktopOsdWindow(Gtk.ApplicationWindow):
    """Real-time Afterburner-style Benchmark OSD with live font & frosted glass controls."""

    def __init__(self, app: Adw.Application, cfg: Optional[dict[str, Any]] = None) -> None:
        super().__init__(application=app, title="Mod Sense Benchmark OSD")
        self.cfg = cfg if cfg is not None else load_config()
        self.add_css_class("ms-osd-win")
        self.set_decorated(False)
        self.set_resizable(False)

        self._css_provider = Gtk.CssProvider()
        disp = Gdk.Display.get_default()
        if disp:
            Gtk.StyleContext.add_provider_for_display(
                disp, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

        self._monitor: Optional[TelemetryMonitor] = None
        self._fetching = False
        self._suppress = False
        self._bench = _BenchAccumulator()
        self._last_game_id: Optional[str] = None

        handle = Gtk.WindowHandle()
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        outer.set_margin_top(8)
        outer.set_margin_bottom(8)
        outer.set_margin_start(11)
        outer.set_margin_end(11)
        handle.set_child(outer)
        self.set_child(handle)

        # Top row + controls (right-aligned mini toolbar beside grid)
        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.grid = Gtk.Grid(column_spacing=8, row_spacing=2)
        self.grid.set_hexpand(True)

        # Helper to make label + value + unit cell cleanly
        def mk_lbl(txt: str, cls: str, xalign: float = 0.0) -> Gtk.Label:
            lbl = Gtk.Label(label=txt, xalign=xalign)
            lbl.add_css_class(cls)
            return lbl

        def mk_val_unit(val_cls: str = "osd-val") -> tuple[Gtk.Box, Gtk.Label, Gtk.Label]:
            b = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            v = Gtk.Label(label="--", xalign=1.0)
            v.add_css_class(val_cls)
            u = Gtk.Label(label="", xalign=0.0)
            u.add_css_class("osd-unit")
            u.set_valign(Gtk.Align.BASELINE)
            b.append(v)
            b.append(u)
            return b, v, u

        # Row 0: GPU | Temp | % | Core MHz | Fan%/W
        self.grid.attach(mk_lbl("GPU", "osd-lbl-gpu"), 0, 0, 1, 1)
        b, self.gpu_temp_v, self.gpu_temp_u = mk_val_unit()
        self.gpu_temp_u.set_text("°C")
        self.grid.attach(b, 1, 0, 1, 1)

        b, self.gpu_pct_v, self.gpu_pct_u = mk_val_unit()
        self.gpu_pct_u.set_text("%")
        self.grid.attach(b, 2, 0, 1, 1)

        b, self.gpu_clk_v, self.gpu_clk_u = mk_val_unit()
        self.gpu_clk_u.set_text("MHz")
        self.grid.attach(b, 3, 0, 1, 1)

        b, self.gpu_extra_v, self.gpu_extra_u = mk_val_unit()
        self.gpu_extra_u.set_text("W")
        self.grid.attach(b, 4, 0, 1, 1)

        # Row 1: MEM | VRAM MB | Mem Clock MHz | VRAM %
        self.grid.attach(mk_lbl("MEM", "osd-lbl-gpu"), 0, 1, 1, 1)
        b, self.mem_mb_v, self.mem_mb_u = mk_val_unit()
        self.mem_mb_u.set_text("MB")
        self.grid.attach(b, 1, 1, 1, 1)

        b, self.mem_clk_v, self.mem_clk_u = mk_val_unit()
        self.mem_clk_u.set_text("MHz")
        self.grid.attach(b, 2, 1, 1, 1)

        b, self.mem_pct_v, self.mem_pct_u = mk_val_unit()
        self.mem_pct_u.set_text("%")
        self.grid.attach(b, 3, 1, 1, 1)

        # Row 2: CPU | Temp | % | Clock MHz | Watts
        self.grid.attach(mk_lbl("CPU", "osd-lbl-cpu"), 0, 2, 1, 1)
        b, self.cpu_temp_v, self.cpu_temp_u = mk_val_unit()
        self.cpu_temp_u.set_text("°C")
        self.grid.attach(b, 1, 2, 1, 1)

        b, self.cpu_pct_v, self.cpu_pct_u = mk_val_unit()
        self.cpu_pct_u.set_text("%")
        self.grid.attach(b, 2, 2, 1, 1)

        b, self.cpu_clk_v, self.cpu_clk_u = mk_val_unit()
        self.cpu_clk_u.set_text("MHz")
        self.grid.attach(b, 3, 2, 1, 1)

        b, self.cpu_pwr_v, self.cpu_pwr_u = mk_val_unit()
        self.cpu_pwr_u.set_text("W")
        self.grid.attach(b, 4, 2, 1, 1)

        # Row 3: RAM | Used MB | % | Fans Target
        self.grid.attach(mk_lbl("RAM", "osd-lbl-cpu"), 0, 3, 1, 1)
        b, self.ram_mb_v, self.ram_mb_u = mk_val_unit()
        self.ram_mb_u.set_text("MB")
        self.grid.attach(b, 1, 3, 1, 1)

        b, self.ram_pct_v, self.ram_pct_u = mk_val_unit()
        self.ram_pct_u.set_text("%")
        self.grid.attach(b, 2, 3, 1, 1)

        b, self.fan_rpm_v, self.fan_rpm_u = mk_val_unit()
        self.fan_rpm_u.set_text("RPM")
        self.grid.attach(b, 3, 3, 2, 1)

        # Row 4: MODE / GAME | Status / Mode
        self.api_lbl = mk_lbl("MODS", "osd-lbl-api")
        self.grid.attach(self.api_lbl, 0, 4, 1, 1)
        b, self.mode_v, self.mode_u = mk_val_unit("osd-val-fps")
        self.mode_u.set_text("")
        self.grid.attach(b, 1, 4, 4, 1)

        # Mini controls column (Settings Gear, Reset, Close)
        ctrl_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        ctrl_col.set_valign(Gtk.Align.START)

        self.settings_btn = Gtk.MenuButton()
        self.settings_btn.set_label("⚙")
        self.settings_btn.add_css_class("osd-mini-btn")
        self.settings_btn.set_tooltip_text("Configurar Fonte e Densidade do Glass")
        self.settings_btn.set_popover(self._build_settings_popover())

        reset_btn = Gtk.Button(label="↺")
        reset_btn.add_css_class("osd-mini-btn")
        reset_btn.set_tooltip_text("Resetar resumo Min/Méd/Máx do benchmark")
        reset_btn.connect("clicked", lambda *_: self._reset_benchmark())

        close_btn = Gtk.Button(label="✕")
        close_btn.add_css_class("osd-mini-btn")
        close_btn.set_tooltip_text("Fechar Benchmark OSD")
        close_btn.connect("clicked", lambda *_: self.close())

        ctrl_col.append(self.settings_btn)
        ctrl_col.append(reset_btn)
        ctrl_col.append(close_btn)

        top_row.append(self.grid)
        top_row.append(ctrl_col)
        outer.append(top_row)

        self.bench_lbl = Gtk.Label(label="BENCH 00:00", xalign=0.0)
        self.bench_lbl.add_css_class("osd-bench-line")
        self.bench_lbl.set_visible(bool(self.cfg.get("osd_show_bench_summary", True)))
        outer.append(self.bench_lbl)

        self._apply_visual_style()
        self._tick()
        GLib.timeout_add_seconds(1, self._tick)

    def _build_settings_popover(self) -> Gtk.Popover:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.set_size_request(270, -1)

        hdr = Gtk.Label(label="Aparência do Benchmark OSD", xalign=0)
        hdr.add_css_class("ms-section-title")
        box.append(hdr)

        # Font Size Slider
        f_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        f_row.append(Gtk.Label(label="Tamanho da Fonte", xalign=0, hexpand=True))
        self.font_val_lbl = Gtk.Label(label=f"{int(self.cfg.get('osd_font_size', 15))} px")
        f_row.append(self.font_val_lbl)
        box.append(f_row)

        f_adj = Gtk.Adjustment(
            value=max(10, min(28, int(self.cfg.get("osd_font_size", 15)))),
            lower=10,
            upper=28,
            step_increment=1,
            page_increment=2,
        )
        self.font_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=f_adj)
        self.font_scale.set_digits(0)
        self.font_scale.connect("value-changed", self._on_style_changed)
        box.append(self.font_scale)

        # Glass Density / Opacity Slider
        g_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        g_row.append(Gtk.Label(label="Densidade do Fundo (Glass)", xalign=0, hexpand=True))
        self.glass_val_lbl = Gtk.Label(label=f"{int(self.cfg.get('osd_glass_opacity', 78))}%")
        g_row.append(self.glass_val_lbl)
        box.append(g_row)

        g_adj = Gtk.Adjustment(
            value=max(0, min(95, int(self.cfg.get("osd_glass_opacity", 78)))),
            lower=0,
            upper=95,
            step_increment=5,
            page_increment=10,
        )
        self.glass_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=g_adj)
        self.glass_scale.set_digits(0)
        self.glass_scale.connect("value-changed", self._on_style_changed)
        box.append(self.glass_scale)

        # Summary switch
        sum_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sum_lbl = Gtk.Label(label="Resumo Min/Méd/Máx", xalign=0, hexpand=True)
        self.bench_sw = Gtk.Switch()
        self.bench_sw.set_active(bool(self.cfg.get("osd_show_bench_summary", True)))
        self.bench_sw.connect("notify::active", self._on_bench_sw_toggled)
        sum_row.append(sum_lbl)
        sum_row.append(self.bench_sw)
        box.append(sum_row)

        # Sync to MangoHud In-Game RTSS preset button
        sync_btn = Gtk.Button(label="Aplicar no MangoHud In-Game")
        sync_btn.add_css_class("suggested-action")
        sync_btn.connect("clicked", self._on_sync_mangohud)
        self.sync_status_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        self.sync_status_lbl.set_visible(False)
        box.append(sync_btn)
        box.append(self.sync_status_lbl)

        pop.set_child(box)
        return pop

    def _apply_visual_style(self) -> None:
        fs = max(10, min(28, int(self.cfg.get("osd_font_size", 15))))
        op = max(0, min(95, int(self.cfg.get("osd_glass_opacity", 78))))
        css = build_osd_css(fs, op)
        self._css_provider.load_from_data(css.encode("utf-8"))

    def _on_style_changed(self, *_args: Any) -> None:
        if self._suppress:
            return
        fs = int(round(self.font_scale.get_value()))
        op = int(round(self.glass_scale.get_value()))
        self.cfg["osd_font_size"] = fs
        self.cfg["osd_glass_opacity"] = op
        self.font_val_lbl.set_text(f"{fs} px")
        self.glass_val_lbl.set_text(f"{op}%")
        self._apply_visual_style()
        save_config(self.cfg)

    def _on_bench_sw_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        show = sw.get_active()
        self.cfg["osd_show_bench_summary"] = show
        self.bench_lbl.set_visible(show)
        save_config(self.cfg)

    def _on_sync_mangohud(self, _btn: Gtk.Button) -> None:
        fs = int(round(self.font_scale.get_value() * 1.4))
        op = int(round(self.glass_scale.get_value()))
        self.cfg["mangohud_preset"] = "afterburner"
        save_config(self.cfg)
        ok, msg = apply_mangohud_preset("afterburner", font_size=fs, glass_opacity_pct=op)
        self.sync_status_lbl.set_text(msg if ok else f"Erro: {msg}")
        self.sync_status_lbl.set_visible(True)

    def _reset_benchmark(self) -> None:
        self._bench.reset()
        self.bench_lbl.set_text(self._bench.summary_text())

    def _apply_payload(self, data: dict[str, Any]) -> None:
        ag = data.get("active_game")
        gid = str(ag["appid"]) if ag else None
        if gid != self._last_game_id:
            self._last_game_id = gid
            if gid is not None:
                self._bench.reset()

        self._bench.push(data)

        gpu = data.get("gpu", {})
        cpu = data.get("cpu", {})
        ram = data.get("ram", {})
        fans = data.get("fans", {})

        self.gpu_temp_v.set_text(f"{gpu['temp_c']:.0f}" if gpu.get("temp_c") is not None else "--")
        self.gpu_pct_v.set_text(f"{gpu['pct']:.0f}" if gpu.get("pct") is not None else "--")
        self.gpu_clk_v.set_text(f"{gpu['clock_mhz']:.0f}" if gpu.get("clock_mhz") else "--")
        if gpu.get("fan_pct") is not None:
            self.gpu_extra_v.set_text(f"{gpu['fan_pct']:.0f}")
            self.gpu_extra_u.set_text("%")
        elif gpu.get("power_w") is not None:
            self.gpu_extra_v.set_text(f"{gpu['power_w']:.0f}")
            self.gpu_extra_u.set_text("W")
        else:
            self.gpu_extra_v.set_text("--")

        self.mem_mb_v.set_text(f"{gpu['vram_used_mb']:.0f}" if gpu.get("vram_used_mb") is not None else "--")
        self.mem_clk_v.set_text(f"{gpu['mem_clock_mhz']:.0f}" if gpu.get("mem_clock_mhz") else "--")
        self.mem_pct_v.set_text(f"{gpu['vram_pct']:.0f}" if gpu.get("vram_pct") is not None else "--")

        self.cpu_temp_v.set_text(f"{cpu['temp_c']:.0f}" if cpu.get("temp_c") is not None else "--")
        self.cpu_pct_v.set_text(f"{cpu['pct']:.0f}")
        self.cpu_clk_v.set_text(f"{cpu['clock_mhz']:.0f}" if cpu.get("clock_mhz") else "--")
        self.cpu_pwr_v.set_text(f"{cpu['power_w']:.1f}" if cpu.get("power_w") is not None else "--")

        ram_used_mb = float(ram.get("used_gb", 0.0) or 0.0) * 1024.0
        self.ram_mb_v.set_text(f"{ram_used_mb:.0f}")
        self.ram_pct_v.set_text(f"{ram.get('pct', 0):.0f}")
        fan_items = fans.get("items", [])
        if fan_items:
            self.fan_rpm_v.set_text(str(max(it["rpm"] for it in fan_items)))
            self.fan_rpm_u.set_text("RPM")
        else:
            self.fan_rpm_v.set_text(str(fans.get("target", "Auto")))
            self.fan_rpm_u.set_text("")

        pm_lbl = str(data.get("power_mode_label", "Balanceado"))
        if ag:
            self.api_lbl.set_text("GAME")
            warn = " ⚠ iGPU" if ag.get("likely_using_igpu") else ""
            g_gpu = f"  {ag['gpu_pct']:.0f}% GPU" if ag.get("gpu_pct") is not None else ""
            self.mode_v.set_text(f"{ag['name']}{warn} ({pm_lbl}){g_gpu}")
        else:
            self.api_lbl.set_text("MODO")
            self.mode_v.set_text(f"{pm_lbl} • {data.get('thermal_status', 'Normal')}")

        if self.cfg.get("osd_show_bench_summary", True):
            self.bench_lbl.set_text(self._bench.summary_text())

    def _tick(self) -> bool:
        cached = read_widget_state(max_age_s=2.5)
        if cached is not None:
            self._apply_payload(cached)
            return True

        if self._fetching:
            return True
        self._fetching = True

        def worker() -> None:
            try:
                if self._monitor is None:
                    self._monitor = TelemetryMonitor()
                    try:
                        self._monitor.set_tracked_games(scan_all_games())
                    except Exception:
                        pass
                sample = self._monitor.collect_once()
                cfg = load_config()
                pm = cfg.get("power_mode", "balanced")
                payload = build_widget_payload(
                    sample,
                    self._monitor.hw_info,
                    cfg,
                    cpu_cfg=cfg.get("cpu_power", {}).get(pm, {}),
                    source="standalone",
                )
            except Exception:
                payload = None

            def done() -> bool:
                self._fetching = False
                if payload:
                    self._apply_payload(payload)
                return False

            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()
        return True


class DesktopOsdApplication(Adw.Application):
    """Separate GApplication ID so --osd can run concurrently with main Mod Sense window/tray."""

    def __init__(self) -> None:
        super().__init__(application_id="dev.modsense.OSD")
        self._win: DesktopOsdWindow | None = None

    def do_activate(self) -> None:
        if self._win is None:
            sm = Adw.StyleManager.get_default()
            sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            self._win = DesktopOsdWindow(self)
        self._win.present()
