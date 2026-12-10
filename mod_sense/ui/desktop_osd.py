"""Real-time Afterburner/RTSS-style Benchmark OSD window (--osd) with live font & glass controls."""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell  # type: ignore # noqa: E402
except Exception:
    Gtk4LayerShell = None  # type: ignore

try:
    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11  # type: ignore # noqa: E402
except Exception:
    GdkX11 = None  # type: ignore

from mod_sense.config import load_config, save_config  # noqa: E402
from mod_sense.core.gamer_extras import apply_mangohud_preset  # noqa: E402
from mod_sense.core.preflight import detect_desktop_env, detect_distro_family  # noqa: E402
from mod_sense.core.steam_library import scan_all_games  # noqa: E402
from mod_sense.core.telemetry import TelemetryMonitor  # noqa: E402
from mod_sense.core.widget_bridge import build_widget_payload, read_widget_state  # noqa: E402


def is_wayland_session() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"


def is_layer_shell_available() -> bool:
    if Gtk4LayerShell is None:
        return False
    try:
        return bool(Gtk4LayerShell.is_supported())
    except Exception:
        return False


def apply_kwin_keep_above(title: str = "Mod Sense Benchmark OSD", above: bool = True) -> bool:
    """Ask KWin via D-Bus Scripting to keep the Benchmark OSD above other windows across desktops."""
    qdbus = shutil.which("qdbus6") or shutil.which("qdbus")
    if not qdbus:
        return False
    val_js = "true" if above else "false"
    title_js = json.dumps(title)
    script_src = (
        f"for (const w of workspace.windowList()) {{\n"
        f"  if (w && w.caption === {title_js}) {{\n"
        f"    w.keepAbove = {val_js};\n"
        f"    w.onAllDesktops = {val_js};\n"
        f"    w.skipTaskbar = {val_js};\n"
        f"    w.skipPager = {val_js};\n"
        f"    w.skipSwitcher = {val_js};\n"
        f"  }}\n"
        f"}}\n"
    )
    script_name = "modsense_osd_above"
    tmp_path: Optional[Path] = None
    try:
        subprocess.run(
            [qdbus, "org.kde.KWin", "/Scripting", "unloadScript", script_name],
            capture_output=True,
            timeout=1.5,
        )
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(script_src)
            tmp_path = Path(tf.name)
        res = subprocess.run(
            [qdbus, "org.kde.KWin", "/Scripting", "loadScript", str(tmp_path), script_name],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if res.returncode != 0:
            return False
        subprocess.run([qdbus, "org.kde.KWin", "/Scripting", "start"], capture_output=True, timeout=1.5)
        subprocess.run(
            [qdbus, "org.kde.KWin", "/Scripting", "unloadScript", script_name],
            capture_output=True,
            timeout=1.5,
        )
        return True
    except Exception:
        return False
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def apply_x11_window_above(surface: Any, above: bool = True) -> bool:
    """Send _NET_WM_STATE_ABOVE + STICKY EWMH ClientMessage on X11/XWayland surfaces."""
    if GdkX11 is None or surface is None:
        return False
    try:
        if not isinstance(surface, GdkX11.X11Surface):
            return False
        xid = int(surface.get_xid())
    except Exception:
        return False
    if not xid:
        return False

    lib_name = ctypes.util.find_library("X11") or "libX11.so.6"
    try:
        x11 = ctypes.CDLL(lib_name)
    except OSError:
        return False

    class _XClientMessageData(ctypes.Union):
        _fields_ = [("l", ctypes.c_long * 5)]

    class _XClientMessageEvent(ctypes.Structure):
        _fields_ = [
            ("type", ctypes.c_int),
            ("serial", ctypes.c_ulong),
            ("send_event", ctypes.c_int),
            ("display", ctypes.c_void_p),
            ("window", ctypes.c_ulong),
            ("message_type", ctypes.c_ulong),
            ("format", ctypes.c_int),
            ("data", _XClientMessageData),
        ]

    try:
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x11.XInternAtom.restype = ctypes.c_ulong
        x11.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]

        dpy = x11.XOpenDisplay(None)
        if not dpy:
            return False
        try:
            root = x11.XDefaultRootWindow(dpy)
            wm_state = x11.XInternAtom(dpy, b"_NET_WM_STATE", 0)
            atom_above = x11.XInternAtom(dpy, b"_NET_WM_STATE_ABOVE", 0)
            atom_sticky = x11.XInternAtom(dpy, b"_NET_WM_STATE_STICKY", 0)
            atom_skip_tb = x11.XInternAtom(dpy, b"_NET_WM_STATE_SKIP_TASKBAR", 0)

            action = 1 if above else 0  # _NET_WM_STATE_ADD / _NET_WM_STATE_REMOVE
            mask = (1 << 20) | (1 << 19)  # SubstructureRedirectMask | SubstructureNotifyMask
            for a1, a2 in ((atom_above, atom_sticky), (atom_skip_tb, 0)):
                ev = _XClientMessageEvent()
                ev.type = 33  # ClientMessage
                ev.send_event = 1
                ev.display = dpy
                ev.window = xid
                ev.message_type = wm_state
                ev.format = 32
                ev.data.l[0] = action
                ev.data.l[1] = a1
                ev.data.l[2] = a2
                ev.data.l[3] = 1
                ev.data.l[4] = 0
                x11.XSendEvent(dpy, root, 0, mask, ctypes.byref(ev))
            x11.XFlush(dpy)
            return True
        finally:
            x11.XCloseDisplay(dpy)
    except Exception:
        return False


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
        self._fps_manual_reset = False
        self.reset()

    def reset(self, manual: bool = False) -> None:
        self.samples = 0
        self.started_ts = time.time()
        self.cpu_w: list[float] = []
        self.cpu_t: list[float] = []
        self.gpu_p: list[float] = []
        self.gpu_w: list[float] = []
        self.gpu_t: list[float] = []
        self.fps_vals: list[float] = []
        self.fps_cur: Optional[float] = None
        self.fps_avg: Optional[float] = None
        self.fps_low1: Optional[float] = None
        self._fps_manual_reset = bool(manual)

    def push(self, data: dict[str, Any]) -> None:
        self.samples += 1
        cpu = data.get("cpu", {})
        gpu = data.get("gpu", {})
        fps = data.get("fps") or {}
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
        if isinstance(fps, dict) and fps.get("cur") is not None:
            cur = float(fps["cur"])
            self.fps_cur = cur
            self.fps_vals.append(cur)
            if self._fps_manual_reset and self.fps_vals:
                self.fps_avg = sum(self.fps_vals) / len(self.fps_vals)
                s = sorted(self.fps_vals)
                k = max(1, len(s) // 100)
                self.fps_low1 = sum(s[:k]) / k
            else:
                self.fps_avg = float(fps["avg"]) if fps.get("avg") is not None else cur
                self.fps_low1 = float(fps["low1"]) if fps.get("low1") is not None else cur

    def summary_text(self) -> str:
        elapsed = int(time.time() - self.started_ts)
        mm, ss = divmod(elapsed, 60)
        parts = [f"BENCH {mm:02d}:{ss:02d}"]
        if self.fps_cur is not None and self.fps_avg is not None and self.fps_low1 is not None:
            parts.append(f"FPS {self.fps_cur:.0f} (Méd {self.fps_avg:.0f} / -1% {self.fps_low1:.0f})")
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
        self._using_layer_shell = False
        self._osd_x = max(0, int(self.cfg.get("osd_pos_x", 18) or 18))
        self._osd_y = max(0, int(self.cfg.get("osd_pos_y", 18) or 18))
        self._drag_start_x = self._osd_x
        self._drag_start_y = self._osd_y
        self._drag_applied_dx = 0
        self._drag_applied_dy = 0

        always_on_top = bool(self.cfg.get("osd_always_on_top", True))
        if is_layer_shell_available():
            try:
                Gtk4LayerShell.init_for_window(self)
                Gtk4LayerShell.set_namespace(self, "mod-sense-osd")
                Gtk4LayerShell.set_layer(
                    self,
                    Gtk4LayerShell.Layer.OVERLAY if always_on_top else Gtk4LayerShell.Layer.TOP,
                )
                Gtk4LayerShell.set_keyboard_mode(self, Gtk4LayerShell.KeyboardMode.NONE)
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.TOP, True)
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.LEFT, True)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.LEFT, self._osd_x)
                Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.TOP, self._osd_y)
                self._using_layer_shell = True
            except Exception:
                self._using_layer_shell = False

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        outer.set_margin_top(8)
        outer.set_margin_bottom(8)
        outer.set_margin_start(11)
        outer.set_margin_end(11)

        if self._using_layer_shell:
            drag = Gtk.GestureDrag()
            drag.connect("drag-begin", self._on_layer_drag_begin)
            drag.connect("drag-update", self._on_layer_drag_update)
            drag.connect("drag-end", self._on_layer_drag_end)
            outer.add_controller(drag)
            self.set_child(outer)
        else:
            handle = Gtk.WindowHandle()
            handle.set_child(outer)
            self.set_child(handle)
            self.connect("map", self._on_window_mapped)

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

        # Row 4: FPS | Atual | Média | -1% Low
        self.fps_lbl = mk_lbl("FPS", "osd-lbl-api")
        self.grid.attach(self.fps_lbl, 0, 4, 1, 1)

        b, self.fps_cur_v, self.fps_cur_u = mk_val_unit("osd-val-fps")
        self.fps_cur_u.set_text("FPS")
        self.grid.attach(b, 1, 4, 1, 1)

        b, self.fps_avg_v, self.fps_avg_u = mk_val_unit("osd-val-fps")
        self.fps_avg_u.set_text("Méd")
        self.grid.attach(b, 2, 4, 1, 1)

        b, self.fps_low_v, self.fps_low_u = mk_val_unit("osd-val-fps")
        self.fps_low_u.set_text("-1% Low")
        self.grid.attach(b, 3, 4, 2, 1)

        # Row 5: MODE / GAME | Status / Mode
        self.api_lbl = mk_lbl("MODO", "osd-lbl-api")
        self.grid.attach(self.api_lbl, 0, 5, 1, 1)
        b, self.mode_v, self.mode_u = mk_val_unit("osd-val")
        self.mode_u.set_text("")
        self.grid.attach(b, 1, 5, 4, 1)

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

        # Background FPS capture switch (invisible MangoHud CSV logging when launched via mod-sense-launch)
        fps_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        fps_lbl = Gtk.Label(label="Capturar FPS (Atual/Méd/-1%)", xalign=0, hexpand=True)
        fps_lbl.set_tooltip_text("Coleta FPS em segundo plano no mod-sense-launch para exibir no OSD sem precisar ativar o HUD do MangoHud")
        self.fps_collect_sw = Gtk.Switch()
        self.fps_collect_sw.set_active(bool(self.cfg.get("osd_collect_fps_hidden", True)))
        self.fps_collect_sw.connect("notify::active", self._on_collect_fps_toggled)
        fps_row.append(fps_lbl)
        fps_row.append(self.fps_collect_sw)
        box.append(fps_row)

        # Always on top / Overlay Fullscreen switch
        top_sw_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top_sw_lbl = Gtk.Label(label="Sempre acima de tudo (Overlay)", xalign=0, hexpand=True)
        self.always_top_sw = Gtk.Switch()
        self.always_top_sw.set_active(bool(self.cfg.get("osd_always_on_top", True)))
        self.always_top_sw.connect("notify::active", self._on_always_top_toggled)
        top_sw_row.append(top_sw_lbl)
        top_sw_row.append(self.always_top_sw)
        box.append(top_sw_row)

        self.overlay_status_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        self.overlay_status_lbl.add_css_class("dim-label")
        box.append(self.overlay_status_lbl)

        self.install_layer_btn = Gtk.Button(label="Ativar Overlay sobre Tela Cheia")
        self.install_layer_btn.connect("clicked", self._on_install_layer_shell)
        box.append(self.install_layer_btn)
        self._refresh_overlay_status()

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

    def _on_collect_fps_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        self.cfg["osd_collect_fps_hidden"] = sw.get_active()
        save_config(self.cfg)

    def _on_layer_drag_begin(self, _gesture: Gtk.GestureDrag, _sx: float, _sy: float) -> None:
        self._drag_start_x = self._osd_x
        self._drag_start_y = self._osd_y
        self._drag_applied_dx = 0
        self._drag_applied_dy = 0

    def _on_layer_drag_update(self, _gesture: Gtk.GestureDrag, ox: float, oy: float) -> None:
        if not self._using_layer_shell or Gtk4LayerShell is None:
            return
        nx = max(0, self._drag_start_x + int(round(ox)) + self._drag_applied_dx)
        ny = max(0, self._drag_start_y + int(round(oy)) + self._drag_applied_dy)
        self._drag_applied_dx = nx - self._drag_start_x
        self._drag_applied_dy = ny - self._drag_start_y
        self._osd_x = nx
        self._osd_y = ny
        Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.LEFT, nx)
        Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.TOP, ny)

    def _on_layer_drag_end(self, _gesture: Gtk.GestureDrag, _ox: float, _oy: float) -> None:
        self.cfg["osd_pos_x"] = self._osd_x
        self.cfg["osd_pos_y"] = self._osd_y
        save_config(self.cfg)

    def _apply_always_on_top_state(self, above: bool) -> None:
        if self._using_layer_shell and Gtk4LayerShell is not None:
            Gtk4LayerShell.set_layer(
                self,
                Gtk4LayerShell.Layer.OVERLAY if above else Gtk4LayerShell.Layer.TOP,
            )
            return

        surface = self.get_surface()
        if surface is not None:
            apply_x11_window_above(surface, above)

        def run_kwin() -> None:
            apply_kwin_keep_above("Mod Sense Benchmark OSD", above)

        threading.Thread(target=run_kwin, daemon=True).start()

    def _on_window_mapped(self, *_args: Any) -> None:
        above = bool(self.cfg.get("osd_always_on_top", True))
        if above:
            GLib.timeout_add(160, lambda: (self._apply_always_on_top_state(True), False)[1])
            GLib.timeout_add(650, lambda: (self._apply_always_on_top_state(True), False)[1])

    def _on_always_top_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        above = sw.get_active()
        self.cfg["osd_always_on_top"] = above
        save_config(self.cfg)
        self._apply_always_on_top_state(above)
        self._refresh_overlay_status()

    def _refresh_overlay_status(self) -> None:
        if self._using_layer_shell:
            if bool(self.cfg.get("osd_always_on_top", True)):
                self.overlay_status_lbl.set_text("🟢 Overlay Wayland Fullscreen ativo (Layer.OVERLAY).")
            else:
                self.overlay_status_lbl.set_text("🔵 Camada normal Wayland (Layer.TOP).")
            self.install_layer_btn.set_visible(False)
            return

        if is_wayland_session():
            de = detect_desktop_env()
            if de == "gnome":
                self.overlay_status_lbl.set_text(
                    "ℹ GNOME Wayland (Mutter) não usa Layer Shell; para sobrepor tela cheia exclusiva, use 'Aplicar no MangoHud In-Game'."
                )
                self.install_layer_btn.set_visible(False)
            elif de == "cosmic":
                self.overlay_status_lbl.set_text(
                    "🟡 COSMIC Wayland sem gtk4-layer-shell. Instale 'gtk4-layer-shell' para ativar Layer.OVERLAY acima de tela cheia."
                )
                self.install_layer_btn.set_visible(True)
            else:
                kwin_ok = bool(shutil.which("qdbus6") or shutil.which("qdbus"))
                prefix = "🟡 KWin Keep-Above ativo." if kwin_ok else "🟡 Wayland sem gtk4-layer-shell."
                self.overlay_status_lbl.set_text(
                    f"{prefix} Para ficar acima de jogos em tela cheia exclusiva, instale 'gtk4-layer-shell'."
                )
                self.install_layer_btn.set_visible(True)
        else:
            self.overlay_status_lbl.set_text("🟢 Modo X11 Always-On-Top ativo (_NET_WM_STATE_ABOVE).")
            self.install_layer_btn.set_visible(False)

    def _on_install_layer_shell(self, btn: Gtk.Button) -> None:
        distro = detect_distro_family()
        if distro == "arch" and shutil.which("pkexec") and shutil.which("pacman"):
            btn.set_sensitive(False)
            self.overlay_status_lbl.set_text("⏳ Instalando 'gtk4-layer-shell' (57 KiB)...")

            def worker() -> None:
                res = subprocess.run(
                    ["pkexec", "pacman", "-S", "--needed", "--noconfirm", "gtk4-layer-shell"],
                    capture_output=True,
                    text=True,
                )

                def done() -> bool:
                    btn.set_sensitive(True)
                    if res.returncode == 0:
                        self.overlay_status_lbl.set_text("✅ 'gtk4-layer-shell' instalado! Reabra o Benchmark OSD para ativar Layer.OVERLAY.")
                        btn.set_label("Reiniciar OSD em Layer.OVERLAY")
                        btn.disconnect_by_func(self._on_install_layer_shell)
                        btn.connect("clicked", lambda *_: self._restart_self())
                    else:
                        self.overlay_status_lbl.set_text("❌ Instalação cancelada ou falhou. Use: sudo pacman -S gtk4-layer-shell")
                    return False

                GLib.idle_add(done)

            threading.Thread(target=worker, daemon=True).start()
            return

        cmd_map = {
            "arch": "sudo pacman -S gtk4-layer-shell",
            "fedora": "sudo dnf install gtk4-layer-shell",
            "debian": "sudo apt install gir1.2-gtk4layershell-1.0",
            "opensuse": "sudo zypper install gtk4-layer-shell",
        }
        cmd = cmd_map.get(distro, "sudo pacman -S gtk4-layer-shell")
        disp = Gdk.Display.get_default()
        if disp:
            disp.get_clipboard().set(cmd)
        self.overlay_status_lbl.set_text(f"Comando copiado: {cmd}")

    def _restart_self(self) -> None:
        ms_bin = shutil.which("mod-sense")
        if ms_bin:
            subprocess.Popen(
                [ms_bin, "--osd"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.close()

    def _on_sync_mangohud(self, _btn: Gtk.Button) -> None:
        fs = int(round(self.font_scale.get_value() * 1.4))
        op = int(round(self.glass_scale.get_value()))
        self.cfg["mangohud_preset"] = "afterburner"
        save_config(self.cfg)
        ok, msg = apply_mangohud_preset("afterburner", font_size=fs, glass_opacity_pct=op)
        self.sync_status_lbl.set_text(msg if ok else f"Erro: {msg}")
        self.sync_status_lbl.set_visible(True)

    def _reset_benchmark(self) -> None:
        self._bench.reset(manual=True)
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

        fps_data = data.get("fps") or {}
        if self._bench.fps_cur is not None:
            self.fps_cur_v.set_text(f"{self._bench.fps_cur:.0f}")
            avg_val = self._bench.fps_avg if self._bench.fps_avg is not None else self._bench.fps_cur
            low_val = self._bench.fps_low1 if self._bench.fps_low1 is not None else self._bench.fps_cur
            self.fps_avg_v.set_text(f"{avg_val:.0f}")
            self.fps_low_v.set_text(f"{low_val:.0f}")
        elif isinstance(fps_data, dict) and fps_data.get("cur") is not None:
            self.fps_cur_v.set_text(f"{float(fps_data['cur']):.0f}")
            self.fps_avg_v.set_text(f"{float(fps_data.get('avg', fps_data['cur'])):.0f}")
            self.fps_low_v.set_text(f"{float(fps_data.get('low1', fps_data['cur'])):.0f}")
        else:
            self.fps_cur_v.set_text("--")
            self.fps_avg_v.set_text("--")
            self.fps_low_v.set_text("--")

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
