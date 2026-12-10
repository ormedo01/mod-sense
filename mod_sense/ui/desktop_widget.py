"""Floating transparent GTK4 + Cairo desktop monitor widget (--widget) for KDE, GNOME & COSMIC."""

from __future__ import annotations

import math
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
import cairo  # noqa: E402
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from mod_sense.config import POWER_MODES, load_config, save_config  # noqa: E402
from mod_sense.core.cpu_power import apply_cpu_power_settings  # noqa: E402
from mod_sense.core.power_fan import apply_power_mode  # noqa: E402
from mod_sense.core.steam_library import scan_all_games  # noqa: E402
from mod_sense.core.telemetry import TelemetryMonitor  # noqa: E402
from mod_sense.core.widget_bridge import (  # noqa: E402
    build_widget_payload,
    read_widget_state,
    write_widget_command,
)

WIDGET_CSS = """
window.ms-desktop-widget {
    background-color: rgba(13, 18, 26, 0.78);
    border-radius: 16px;
    border: 1px solid rgba(56, 224, 244, 0.24);
    color: #e9f2f7;
}
.msw-card {
    background-color: rgba(255, 255, 255, 0.045);
    border: 1px solid rgba(255, 255, 255, 0.07);
    border-radius: 12px;
    padding: 9px 11px;
}
.msw-card-game {
    background-color: rgba(0, 229, 255, 0.09);
    border: 1px solid rgba(0, 229, 255, 0.28);
}
.msw-title {
    font-size: 13px;
    font-weight: 800;
    color: #ffffff;
}
.msw-sec-hdr {
    font-size: 10.5px;
    font-weight: 800;
    letter-spacing: 0.7px;
    color: #38e0f4;
}
.msw-val {
    font-size: 12px;
    font-weight: 700;
    color: #ffffff;
    font-variant-numeric: tabular-nums;
}
.msw-muted {
    font-size: 11px;
    color: rgba(215, 230, 240, 0.72);
    font-variant-numeric: tabular-nums;
}
.msw-pill {
    font-size: 10px;
    font-weight: 700;
    padding: 2px 8px;
    border-radius: 999px;
    background-color: rgba(46, 194, 126, 0.20);
    color: #57e389;
}
.msw-pill-warn {
    background-color: rgba(245, 194, 17, 0.22);
    color: #f8e45c;
}
.msw-pill-crit {
    background-color: rgba(237, 51, 59, 0.25);
    color: #ff7b63;
}
button.msw-mode-btn {
    padding: 3px 8px;
    min-height: 22px;
    font-size: 10.5px;
    font-weight: 700;
    border-radius: 7px;
    background-color: rgba(255, 255, 255, 0.06);
    color: rgba(230, 240, 248, 0.85);
    border: 1px solid rgba(255, 255, 255, 0.08);
}
button.msw-mode-btn:checked {
    background-color: rgba(0, 229, 255, 0.22);
    color: #6df2ff;
    border: 1px solid rgba(0, 229, 255, 0.55);
}
button.msw-icon-btn {
    padding: 2px 6px;
    min-height: 22px;
    min-width: 24px;
    border-radius: 7px;
    background: transparent;
    color: rgba(220, 234, 245, 0.80);
}
button.msw-icon-btn:hover {
    background-color: rgba(255, 255, 255, 0.10);
}
"""


def _fmt_rate(kbs: float) -> str:
    if kbs >= 1024.0:
        return f"{kbs / 1024.0:.1f} MB/s"
    return f"{kbs:.1f} KB/s"


class SparklineArea(Gtk.DrawingArea):
    """Smooth cyan glowing wave sparkline matching System Monitor widget aesthetics."""

    def __init__(self, height: int = 34) -> None:
        super().__init__()
        self._hist: deque[float] = deque([0.0] * 32, maxlen=32)
        self.set_content_height(height)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def push(self, val: float) -> None:
        self._hist.append(max(0.0, float(val)))
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        pts = list(self._hist)
        if w <= 4 or h <= 4 or len(pts) < 2:
            return
        max_v = max(10.0, max(pts) * 1.15)
        dx = w / float(len(pts) - 1)

        def xy(idx: int) -> tuple[float, float]:
            x = idx * dx
            y = h - 3 - (pts[idx] / max_v) * (h - 6)
            return x, y

        cr.set_line_width(1.8)
        cr.set_source_rgba(0.0, 0.90, 1.0, 0.92)
        cr.move_to(*xy(0))
        for i in range(1, len(pts)):
            px, py = xy(i - 1)
            cx, cy = xy(i)
            mx = (px + cx) * 0.5
            cr.curve_to(mx, py, mx, cy, cx, cy)
        cr.stroke_preserve()

        cr.line_to(w, h)
        cr.line_to(0, h)
        cr.close_path()
        grad = cairo.LinearGradient(0, 0, 0, h)
        grad.add_color_stop_rgba(0.0, 0.0, 0.90, 1.0, 0.24)
        grad.add_color_stop_rgba(1.0, 0.0, 0.90, 1.0, 0.02)
        cr.set_source(grad)
        cr.fill()


class SegmentedLedBar(Gtk.DrawingArea):
    """Horizontal cyan LED segmented meter (like System Monitor widget CPU/RAM/GPU/VRAM bars)."""

    def __init__(self, segments: int = 24, height: int = 16) -> None:
        super().__init__()
        self._segments = segments
        self._pct = 0.0
        self.set_content_height(height)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def set_pct(self, pct: Optional[float]) -> None:
        self._pct = max(0.0, min(100.0, float(pct or 0.0)))
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        n = self._segments
        gap = 3.0
        seg_w = max(2.0, (w - gap * (n - 1)) / n)
        lit = int(round((self._pct / 100.0) * n))
        for i in range(n):
            x = i * (seg_w + gap)
            r = min(2.0, seg_w * 0.35)
            cr.new_sub_path()
            cr.arc(x + seg_w - r, r, r, -math.pi / 2, 0)
            cr.arc(x + seg_w - r, h - r, r, 0, math.pi / 2)
            cr.arc(x + r, h - r, r, math.pi / 2, math.pi)
            cr.arc(x + r, r, r, math.pi, 3 * math.pi / 2)
            cr.close_path()
            if i < lit:
                cr.set_source_rgba(0.02, 0.90, 1.0, 0.96)
            else:
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.11)
            cr.fill()


class ThermalBar(Gtk.DrawingArea):
    """Compact cyan -> green -> amber -> red thermal gradient indicator."""

    def __init__(self) -> None:
        super().__init__()
        self._temp = 40.0
        self.set_content_height(5)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def set_temp(self, temp_c: Optional[float]) -> None:
        self._temp = float(temp_c) if temp_c is not None else 0.0
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.12)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        frac = max(0.0, min(1.0, (self._temp - 25.0) / 70.0)) if self._temp > 0 else 0.0
        fill_w = w * frac
        if fill_w <= 1:
            return
        grad = cairo.LinearGradient(0, 0, max(1.0, w), 0)
        grad.add_color_stop_rgba(0.0, 0.02, 0.90, 1.0, 1.0)
        grad.add_color_stop_rgba(0.45, 0.96, 0.78, 0.12, 1.0)
        grad.add_color_stop_rgba(0.82, 0.95, 0.25, 0.25, 1.0)
        cr.set_source(grad)
        cr.rectangle(0, 0, fill_w, h)
        cr.fill()


class DesktopWidgetWindow(Gtk.ApplicationWindow):
    """Standalone translucent desktop widget driven exclusively by Mod Sense telemetry."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="Mod Sense Widget")
        self.add_css_class("ms-desktop-widget")
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_default_size(345, 650)

        self._monitor: Optional[TelemetryMonitor] = None
        self._fetching = False
        self._suppress_mode = False
        self._mode_buttons: dict[str, Gtk.ToggleButton] = {}

        handle = Gtk.WindowHandle()
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_margin_top(12)
        root.set_margin_bottom(12)
        root.set_margin_start(12)
        root.set_margin_end(12)
        handle.set_child(root)
        self.set_child(handle)

        # Header row
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title = Gtk.Label(label="Mod Sense Monitor", xalign=0)
        title.add_css_class("msw-title")
        title.set_hexpand(True)
        self.therm_pill = Gtk.Label(label="Normal")
        self.therm_pill.add_css_class("msw-pill")
        open_btn = Gtk.Button(label="↗")
        open_btn.add_css_class("msw-icon-btn")
        open_btn.set_tooltip_text("Abrir painel completo do Mod Sense")
        open_btn.connect("clicked", self._on_open_full_app)
        close_btn = Gtk.Button(label="✕")
        close_btn.add_css_class("msw-icon-btn")
        close_btn.set_tooltip_text("Fechar widget")
        close_btn.connect("clicked", lambda *_: self.close())
        hdr.append(title)
        hdr.append(self.therm_pill)
        hdr.append(open_btn)
        hdr.append(close_btn)
        root.append(hdr)

        # Quick Power Mode bar
        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        first = None
        for mkey, short in [("eco", "Eco"), ("balanced", "Balanceado"), ("performance", "Performance")]:
            tb = Gtk.ToggleButton(label=short)
            tb.add_css_class("msw-mode-btn")
            tb.set_hexpand(True)
            if first is not None:
                tb.set_group(first)
            else:
                first = tb
            tb.connect("toggled", self._on_mode_toggled, mkey)
            mode_row.append(tb)
            self._mode_buttons[mkey] = tb
        root.append(mode_row)

        # 1) Network Card
        net_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        net_card.add_css_class("msw-card")
        nh = Gtk.Label(label="NETWORK", xalign=0)
        nh.add_css_class("msw-sec-hdr")
        net_card.append(nh)
        dl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        dl_row.append(Gtk.Label(label="Download:", xalign=0))
        self.dl_lbl = Gtk.Label(label="0.0 KB/s", xalign=1)
        self.dl_lbl.add_css_class("msw-val")
        self.dl_lbl.set_hexpand(True)
        dl_row.append(self.dl_lbl)
        net_card.append(dl_row)
        self.dl_spark = SparklineArea(30)
        net_card.append(self.dl_spark)

        ul_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ul_row.append(Gtk.Label(label="Upload:", xalign=0))
        self.ul_lbl = Gtk.Label(label="0.0 KB/s", xalign=1)
        self.ul_lbl.add_css_class("msw-val")
        self.ul_lbl.set_hexpand(True)
        ul_row.append(self.ul_lbl)
        net_card.append(ul_row)
        self.ul_spark = SparklineArea(26)
        net_card.append(self.ul_spark)
        root.append(net_card)

        # 2) CPU Card
        cpu_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        cpu_card.add_css_class("msw-card")
        ch_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ch_lbl = Gtk.Label(label="CPU", xalign=0)
        ch_lbl.add_css_class("msw-sec-hdr")
        self.cpu_meta_lbl = Gtk.Label(label="-- W • -- MHz", xalign=1)
        self.cpu_meta_lbl.add_css_class("msw-muted")
        self.cpu_meta_lbl.set_hexpand(True)
        ch_row.append(ch_lbl)
        ch_row.append(self.cpu_meta_lbl)
        cpu_card.append(ch_row)

        cb_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.cpu_bar = SegmentedLedBar(segments=22, height=16)
        self.cpu_pct_lbl = Gtk.Label(label="--%", xalign=1)
        self.cpu_pct_lbl.add_css_class("msw-val")
        self.cpu_pct_lbl.set_size_request(42, -1)
        cb_row.append(self.cpu_bar)
        cb_row.append(self.cpu_pct_lbl)
        cpu_card.append(cb_row)

        ct_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.cpu_tbar = ThermalBar()
        self.cpu_tbar.set_valign(Gtk.Align.CENTER)
        self.cpu_temp_lbl = Gtk.Label(label="--°C", xalign=1)
        self.cpu_temp_lbl.add_css_class("msw-val")
        self.cpu_temp_lbl.set_size_request(46, -1)
        ct_row.append(self.cpu_tbar)
        ct_row.append(self.cpu_temp_lbl)
        cpu_card.append(ct_row)
        root.append(cpu_card)

        # 3) RAM Card
        ram_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        ram_card.add_css_class("msw-card")
        rh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        r_title = Gtk.Label(label="RAM", xalign=0)
        r_title.add_css_class("msw-sec-hdr")
        self.ram_lbl = Gtk.Label(label="-- / -- GB (--%)", xalign=1)
        self.ram_lbl.add_css_class("msw-val")
        self.ram_lbl.set_hexpand(True)
        rh.append(r_title)
        rh.append(self.ram_lbl)
        ram_card.append(rh)
        self.ram_bar = SegmentedLedBar(segments=26, height=11)
        ram_card.append(self.ram_bar)
        root.append(ram_card)

        # 4) dGPU & VRAM Card
        gpu_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        gpu_card.add_css_class("msw-card")
        gh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.gpu_title = Gtk.Label(label="GPU", xalign=0)
        self.gpu_title.add_css_class("msw-sec-hdr")
        self.gpu_title.set_ellipsize(3)
        self.gpu_meta_lbl = Gtk.Label(label="-- W • -- MHz", xalign=1)
        self.gpu_meta_lbl.add_css_class("msw-muted")
        self.gpu_meta_lbl.set_hexpand(True)
        gh.append(self.gpu_title)
        gh.append(self.gpu_meta_lbl)
        gpu_card.append(gh)

        gb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.gpu_bar = SegmentedLedBar(segments=22, height=16)
        self.gpu_pct_lbl = Gtk.Label(label="--%", xalign=1)
        self.gpu_pct_lbl.add_css_class("msw-val")
        self.gpu_pct_lbl.set_size_request(42, -1)
        gb.append(self.gpu_bar)
        gb.append(self.gpu_pct_lbl)
        gpu_card.append(gb)

        gt = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.gpu_tbar = ThermalBar()
        self.gpu_tbar.set_valign(Gtk.Align.CENTER)
        self.gpu_temp_lbl = Gtk.Label(label="--°C", xalign=1)
        self.gpu_temp_lbl.add_css_class("msw-val")
        self.gpu_temp_lbl.set_size_request(46, -1)
        gt.append(self.gpu_tbar)
        gt.append(self.gpu_temp_lbl)
        gpu_card.append(gt)

        vr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        vr_lbl = Gtk.Label(label="VRAM", xalign=0)
        vr_lbl.add_css_class("msw-muted")
        self.vram_lbl = Gtk.Label(label="-- / -- GB (--%)", xalign=1)
        self.vram_lbl.add_css_class("msw-val")
        self.vram_lbl.set_hexpand(True)
        vr_row.append(vr_lbl)
        vr_row.append(self.vram_lbl)
        gpu_card.append(vr_row)
        self.vram_bar = SegmentedLedBar(segments=26, height=10)
        gpu_card.append(self.vram_bar)
        root.append(gpu_card)

        # 5) Fans & Curve Status + Active Game (Mod Sense Exclusive!)
        ms_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        ms_card.add_css_class("msw-card")
        fan_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        fh = Gtk.Label(label="FANS", xalign=0)
        fh.add_css_class("msw-sec-hdr")
        self.fans_lbl = Gtk.Label(label="Auto EC", xalign=1)
        self.fans_lbl.add_css_class("msw-val")
        self.fans_lbl.set_hexpand(True)
        self.fans_btn = Gtk.Button(label="Auto EC")
        self.fans_btn.add_css_class("msw-mode-btn")
        self.fans_btn.set_tooltip_text("Alternar Curva de Fans Mod Sense / Auto EC")
        self.fans_btn.connect("clicked", self._on_toggle_fans)
        fan_row.append(fh)
        fan_row.append(self.fans_lbl)
        fan_row.append(self.fans_btn)
        ms_card.append(fan_row)

        self.igpu_lbl = Gtk.Label(label="", xalign=0)
        self.igpu_lbl.add_css_class("msw-muted")
        self.igpu_lbl.set_visible(False)
        ms_card.append(self.igpu_lbl)

        self.game_lbl = Gtk.Label(label="🎮 Nenhum jogo ativo • Auto Game Mode pronto", xalign=0)
        self.game_lbl.add_css_class("msw-muted")
        self.game_lbl.set_wrap(True)
        ms_card.append(self.game_lbl)
        self.ms_card = ms_card
        root.append(ms_card)

        self._tick()
        GLib.timeout_add_seconds(1, self._tick)

    def _on_mode_toggled(self, btn: Gtk.ToggleButton, mode_key: str) -> None:
        if self._suppress_mode or not btn.get_active():
            return
        cached = read_widget_state(max_age_s=4.0)
        if cached and cached.get("source") == "daemon":
            write_widget_command("set_mode", mode_key)
        else:
            cfg = load_config()
            cfg["power_mode"] = mode_key
            save_config(cfg)
            apply_power_mode(mode_key, allow_pkexec=False)
            cc = cfg.get("cpu_power", {}).get(mode_key, {})
            if cc.get("enabled"):
                apply_cpu_power_settings(cc, allow_pkexec=False)

    def _on_toggle_fans(self, _btn: Gtk.Button) -> None:
        cached = read_widget_state(max_age_s=4.0)
        if cached and cached.get("source") == "daemon":
            write_widget_command("toggle_fans", "")
        else:
            cfg = load_config()
            cfg["fan_daemon_active"] = not bool(cfg.get("fan_daemon_active", False))
            save_config(cfg)

    def _on_open_full_app(self, _btn: Gtk.Button) -> None:
        cached = read_widget_state(max_age_s=4.0)
        if cached and cached.get("source") == "daemon":
            write_widget_command("present_app", "")
            return
        ms_bin = shutil.which("mod-sense") or str(Path(sys.argv[0]).resolve())
        subprocess.Popen([ms_bin], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def _apply_payload(self, data: dict[str, Any]) -> None:
        pm = data.get("power_mode", "balanced")
        self._suppress_mode = True
        if pm in self._mode_buttons:
            self._mode_buttons[pm].set_active(True)
        self._suppress_mode = False

        self.therm_pill.set_text(str(data.get("thermal_status", "Normal")))
        self.therm_pill.remove_css_class("msw-pill-warn")
        self.therm_pill.remove_css_class("msw-pill-crit")
        lvl = data.get("thermal_level", "ok")
        if lvl == "warn":
            self.therm_pill.add_css_class("msw-pill-warn")
        elif lvl == "crit":
            self.therm_pill.add_css_class("msw-pill-crit")

        net = data.get("network", {})
        rx = float(net.get("rx_kbs", 0.0) or 0.0)
        tx = float(net.get("tx_kbs", 0.0) or 0.0)
        self.dl_lbl.set_text(_fmt_rate(rx))
        self.ul_lbl.set_text(_fmt_rate(tx))
        self.dl_spark.push(rx)
        self.ul_spark.push(tx)

        cpu = data.get("cpu", {})
        cpct = float(cpu.get("pct", 0.0) or 0.0)
        self.cpu_bar.set_pct(cpct)
        self.cpu_pct_lbl.set_text(f"{cpct:.0f}%")
        ct = cpu.get("temp_c")
        self.cpu_tbar.set_temp(ct)
        self.cpu_temp_lbl.set_text(f"{ct:.0f}°C" if ct is not None else "--°C")
        cw = f"{cpu['power_w']:.1f}W" if cpu.get("power_w") is not None else "--W"
        tdp_l = int(cpu.get("tdp_limit_w") or 0)
        tdp_s = f"/{tdp_l}W" if tdp_l > 0 else ""
        cc = f"{cpu['clock_mhz']:.0f}MHz" if cpu.get("clock_mhz") else "--"
        self.cpu_meta_lbl.set_text(f"{cw}{tdp_s} • {cc}")

        ram = data.get("ram", {})
        rpct = float(ram.get("pct", 0.0) or 0.0)
        self.ram_bar.set_pct(rpct)
        self.ram_lbl.set_text(f"{ram.get('used_gb', 0):.1f} / {ram.get('total_gb', 0):.0f} GB ({rpct:.0f}%)")

        gpu = data.get("gpu", {})
        gname = str(gpu.get("name") or "GPU").replace("NVIDIA GeForce ", "").replace(" Laptop GPU", "")
        self.gpu_title.set_text(gname)
        gpct = gpu.get("pct")
        self.gpu_bar.set_pct(gpct)
        self.gpu_pct_lbl.set_text(f"{gpct:.0f}%" if gpct is not None else "--%")
        gt = gpu.get("temp_c")
        self.gpu_tbar.set_temp(gt)
        self.gpu_temp_lbl.set_text(f"{gt:.0f}°C" if gt is not None else "--°C")
        gw = f"{gpu['power_w']:.0f}W" if gpu.get("power_w") is not None else "--W"
        glim = f"/{gpu['power_limit_w']:.0f}W" if gpu.get("power_limit_w") else ""
        gclk = f"{gpu['clock_mhz']:.0f}MHz" if gpu.get("clock_mhz") else "--"
        self.gpu_meta_lbl.set_text(f"{gw}{glim} • {gclk}")

        vpct = gpu.get("vram_pct")
        vused = gpu.get("vram_used_mb")
        vtot = gpu.get("vram_total_mb")
        self.vram_bar.set_pct(vpct)
        if vused is not None and vtot:
            self.vram_lbl.set_text(f"{vused / 1024.0:.2f} / {vtot / 1024.0:.1f} GB ({vpct or 0:.0f}%)")
        else:
            self.vram_lbl.set_text("--")

        fans = data.get("fans", {})
        items = fans.get("items", [])
        if items:
            self.fans_lbl.set_text(" | ".join(f"{it['name'].replace('Fan ', '')}:{it['rpm']}" for it in items))
        else:
            self.fans_lbl.set_text("Auto EC")
        self.fans_btn.set_label(str(fans.get("target") or "Auto"))

        ig = data.get("igpu", {})
        if ig.get("name"):
            ipct = f"{ig['pct']:.0f}%" if ig.get("pct") is not None else "--%"
            iclk = f"{ig['clock_mhz']:.0f}MHz" if ig.get("clock_mhz") else "--"
            self.igpu_lbl.set_text(f"iGPU: {ipct} • {iclk}")
            self.igpu_lbl.set_visible(True)
        else:
            self.igpu_lbl.set_visible(False)

        ag = data.get("active_game")
        fp = data.get("fps") or {}
        if ag:
            self.ms_card.add_css_class("msw-card-game")
            warn = " ⚠ Usando iGPU" if ag.get("likely_using_igpu") else ""
            gp = f" • GPU {ag['gpu_pct']:.0f}%" if ag.get("gpu_pct") is not None else ""
            fps_s = ""
            if isinstance(fp, dict) and fp.get("cur") is not None:
                avg_v = fp.get("avg", fp["cur"])
                low_v = fp.get("low1", fp["cur"])
                fps_s = f"\nFPS: {float(fp['cur']):.0f} • Méd {float(avg_v):.0f} • -1% Low {float(low_v):.0f}"
            self.game_lbl.set_text(
                f"🎮 {ag['name']} (PID {ag['pid']}){warn}\n"
                f"CPU {ag.get('cpu_pct', 0):.0f}% • RAM {ag.get('ram_mb', 0)/1024:.1f}GB{gp}{fps_s}"
            )
        else:
            self.ms_card.remove_css_class("msw-card-game")
            self.game_lbl.set_text("🎮 Nenhum jogo ativo • Auto Game Mode pronto")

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


class DesktopWidgetApplication(Adw.Application):
    """Separate GApplication ID so --widget can run alongside main Mod Sense window/tray."""

    def __init__(self) -> None:
        super().__init__(application_id="dev.modsense.Widget")
        self._win: DesktopWidgetWindow | None = None

    def do_activate(self) -> None:
        if self._win is None:
            sm = Adw.StyleManager.get_default()
            sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            provider = Gtk.CssProvider()
            provider.load_from_data(WIDGET_CSS.encode("utf-8"))
            disp = Gdk.Display.get_default()
            if disp:
                Gtk.StyleContext.add_provider_for_display(disp, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self._win = DesktopWidgetWindow(self)
        self._win.present()
