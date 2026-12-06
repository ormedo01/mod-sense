"""Custom Cairo donut/pie gauges and interactive safety fan-curve plot."""

from __future__ import annotations

from collections import deque
import math
from typing import Any

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from mod_sense.config import FAN_CURVE_STEPS


class DonutChartWidget(Gtk.DrawingArea):
    """Animated Cairo donut/pie gauge showing percentage, primary label, and subtitle."""

    def __init__(
        self,
        title: str,
        accent_rgb: tuple[float, float, float] = (0.21, 0.52, 0.89),
        size: int = 156,
    ) -> None:
        super().__init__()
        self._title = title
        self._accent = accent_rgb
        self._target_pct = 0.0
        self._display_pct = 0.0
        self._center_text = "0%"
        self._sub_text = "--"
        self.set_content_width(size)
        self.set_content_height(size)
        self.set_draw_func(self._on_draw)
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.queue_draw())

    def set_value(self, pct: float | None, center_text: str | None = None, sub_text: str = "") -> None:
        val = 0.0 if pct is None else max(0.0, min(100.0, float(pct)))
        self._target_pct = val
        self._center_text = center_text if center_text is not None else (f"{val:.0f}%" if pct is not None else "N/D")
        self._sub_text = sub_text
        # Quick smooth catch-up animation
        if abs(self._target_pct - self._display_pct) < 0.8:
            self._display_pct = self._target_pct
            self.queue_draw()
        else:
            GLib.timeout_add(25, self._animate_step)

    def _animate_step(self) -> bool:
        diff = self._target_pct - self._display_pct
        if abs(diff) < 0.6:
            self._display_pct = self._target_pct
            self.queue_draw()
            return False
        self._display_pct += diff * 0.35
        self.queue_draw()
        return True

    def _on_draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, width: int, height: int) -> None:
        is_dark = Adw.StyleManager.get_default().get_dark()
        cx = width / 2.0
        cy = height / 2.0
        radius = min(width, height) * 0.39
        thickness = max(12.0, radius * 0.27)

        # Dynamic thermal color shift if near 90%+
        r, g, b = self._accent
        if self._display_pct >= 90.0:
            r, g, b = (0.88, 0.24, 0.22)
        elif self._display_pct >= 75.0 and self._accent == (0.21, 0.52, 0.89):
            r, g, b = (0.90, 0.62, 0.10)

        # Background pie track
        cr.set_line_width(thickness)
        if is_dark:
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.10)
        else:
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.09)
        cr.arc(cx, cy, radius, 0, 2 * math.pi)
        cr.stroke()

        # Soft inner pie fill for authentic pie/donut look
        cr.set_source_rgba(r, g, b, 0.10 if is_dark else 0.08)
        cr.move_to(cx, cy)
        start_angle = -math.pi / 2.0
        end_angle = start_angle + (self._display_pct / 100.0) * (2 * math.pi)
        if self._display_pct > 0.5:
            cr.arc(cx, cy, radius - thickness / 2.0, start_angle, end_angle)
            cr.close_path()
            cr.fill()

        # Active arc
        if self._display_pct > 0.2:
            cr.set_line_width(thickness)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_source_rgba(r, g, b, 0.95)
            cr.arc(cx, cy, radius, start_angle, end_angle)
            cr.stroke()

        # Center percentage text
        fg = (0.95, 0.96, 0.98, 1.0) if is_dark else (0.12, 0.14, 0.18, 1.0)
        sub_fg = (0.72, 0.75, 0.80, 0.9) if is_dark else (0.35, 0.38, 0.44, 0.9)

        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(max(13.0, radius * 0.40))
        ext = cr.text_extents(self._center_text)
        cr.set_source_rgba(*fg)
        pct_y = cy + (ext.height / 2.0) - (max(5.0, radius * 0.16) if self._sub_text else 0)
        cr.move_to(cx - ext.width / 2.0 - ext.x_bearing, pct_y)
        cr.show_text(self._center_text)

        if self._sub_text:
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            cr.set_font_size(max(9.0, radius * 0.19))
            sext = cr.text_extents(self._sub_text)
            cr.set_source_rgba(*sub_fg)
            cr.move_to(cx - sext.width / 2.0 - sext.x_bearing, pct_y + sext.height + 5)
            cr.show_text(self._sub_text)


class HorizontalBarChartWidget(Gtk.DrawingArea):
    """Animated Cairo horizontal bar gauge for per-game CPU, RAM, VRAM, and GPU usage."""

    def __init__(
        self,
        title: str,
        accent_rgb: tuple[float, float, float] = (0.21, 0.56, 0.94),
    ) -> None:
        super().__init__()
        self._title = title
        self._accent = accent_rgb
        self._target_pct = 0.0
        self._display_pct = 0.0
        self._value_text = "--"
        self._detail_text = ""
        self.set_content_height(64)
        self.set_hexpand(True)
        self.set_draw_func(self._on_draw)
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.queue_draw())

    def set_value(self, pct: float | None, value_text: str, detail_text: str = "") -> None:
        val = 0.0 if pct is None else max(0.0, min(100.0, float(pct)))
        self._target_pct = val
        self._value_text = value_text
        self._detail_text = detail_text
        if abs(self._target_pct - self._display_pct) < 0.8:
            self._display_pct = self._target_pct
            self.queue_draw()
        else:
            GLib.timeout_add(25, self._animate_step)

    def _animate_step(self) -> bool:
        diff = self._target_pct - self._display_pct
        if abs(diff) < 0.6:
            self._display_pct = self._target_pct
            self.queue_draw()
            return False
        self._display_pct += diff * 0.35
        self.queue_draw()
        return True

    @staticmethod
    def _rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
        if w <= 0 or h <= 0:
            return
        r = min(r, w / 2.0, h / 2.0)
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2.0)
        cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
        cr.close_path()

    def _on_draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, width: int, height: int) -> None:
        is_dark = Adw.StyleManager.get_default().get_dark()
        fg = (0.94, 0.96, 0.98, 1.0) if is_dark else (0.12, 0.14, 0.18, 1.0)
        muted = (0.72, 0.75, 0.80, 0.88) if is_dark else (0.36, 0.40, 0.46, 0.90)

        r, g, b = self._accent
        if self._display_pct >= 90.0:
            r, g, b = (0.88, 0.24, 0.22)

        pad_x = 4.0
        bar_w = max(40.0, width - 2 * pad_x)

        # Row 1: Title (left) + Primary Value (right)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(12.5)
        cr.set_source_rgba(*fg)
        cr.move_to(pad_x, 15.0)
        cr.show_text(self._title)

        vext = cr.text_extents(self._value_text)
        cr.set_source_rgba(r, g, b, 1.0)
        cr.move_to(pad_x + bar_w - vext.width - vext.x_bearing, 15.0)
        cr.show_text(self._value_text)

        # Row 2: Horizontal Bar Track + Filled Progress + Soft Glow
        bar_y = 24.0
        bar_h = 13.0
        self._rounded_rect(cr, pad_x, bar_y, bar_w, bar_h, bar_h / 2.0)
        if is_dark:
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.10)
        else:
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.09)
        cr.fill()

        # Subtle tick marks at 25%, 50%, 75%
        cr.set_line_width(1.0)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.12 if is_dark else 0.20)
        for frac in (0.25, 0.50, 0.75):
            tx = pad_x + bar_w * frac
            cr.move_to(tx, bar_y + 2)
            cr.line_to(tx, bar_y + bar_h - 2)
            cr.stroke()

        fill_w = bar_w * (self._display_pct / 100.0)
        if fill_w > 3.0:
            pat = cairo.LinearGradient(pad_x, 0, pad_x + fill_w, 0)
            pat.add_color_stop_rgba(0.0, r, g, b, 0.78)
            pat.add_color_stop_rgba(1.0, min(1.0, r + 0.12), min(1.0, g + 0.12), min(1.0, b + 0.12), 0.98)
            self._rounded_rect(cr, pad_x, bar_y, fill_w, bar_h, bar_h / 2.0)
            cr.set_source(pat)
            cr.fill()

        # Row 3: Detail text below bar
        if self._detail_text:
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            cr.set_font_size(11.0)
            cr.set_source_rgba(*muted)
            cr.move_to(pad_x, 54.0)
            cr.show_text(self._detail_text)


class FanCurveChartWidget(Gtk.DrawingArea):
    """Visual curve showing user fan speeds vs mandatory minimum recommended zone."""

    def __init__(self) -> None:
        super().__init__()
        self._curve: dict[str, Any] = {
            "steps": {"idle": 0, "warm": 38, "load": 46, "hot": 52},
            "failsafe_cpu_c": 92,
            "failsafe_gpu_c": 86,
        }
        self.set_content_height(190)
        self.set_hexpand(True)
        self.set_draw_func(self._on_draw)
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.queue_draw())

    def set_curve(self, curve: dict[str, Any]) -> None:
        self._curve = curve
        self.queue_draw()

    def _on_draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, width: int, height: int) -> None:
        is_dark = Adw.StyleManager.get_default().get_dark()
        pad_l, pad_r, pad_t, pad_b = 44.0, 24.0, 18.0, 32.0
        w = max(40.0, width - pad_l - pad_r)
        h = max(40.0, height - pad_t - pad_b)

        def x_of(temp_c: float) -> float:
            # Map 35C..100C
            return pad_l + ((max(35.0, min(100.0, temp_c)) - 35.0) / 65.0) * w

        def y_of(pct: float) -> float:
            return pad_t + (1.0 - max(0.0, min(100.0, pct)) / 100.0) * h

        grid_col = (1, 1, 1, 0.10) if is_dark else (0, 0, 0, 0.10)
        txt_col = (0.78, 0.80, 0.85, 0.9) if is_dark else (0.28, 0.30, 0.35, 0.9)

        # Grid lines
        cr.set_line_width(1.0)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(10.0)
        for pct in (0, 25, 50, 75, 100):
            yy = y_of(pct)
            cr.set_source_rgba(*grid_col)
            cr.move_to(pad_l, yy)
            cr.line_to(pad_l + w, yy)
            cr.stroke()
            cr.set_source_rgba(*txt_col)
            cr.move_to(6, yy + 3)
            cr.show_text(f"{pct}%")

        for tc in (40, 60, 70, 78, 92):
            xx = x_of(tc)
            cr.set_source_rgba(*grid_col)
            cr.move_to(xx, pad_t)
            cr.line_to(xx, pad_t + h)
            cr.stroke()
            cr.set_source_rgba(*txt_col)
            cr.move_to(xx - 10, pad_t + h + 16)
            cr.show_text(f"{tc}°C")

        # Forbidden zone below recommended floor
        floor_pts = [
            (35, 0),
            (60, 0),
            (60, FAN_CURVE_STEPS[1]["min_pct"]),
            (70, FAN_CURVE_STEPS[1]["min_pct"]),
            (70, FAN_CURVE_STEPS[2]["min_pct"]),
            (78, FAN_CURVE_STEPS[2]["min_pct"]),
            (78, FAN_CURVE_STEPS[3]["min_pct"]),
            (100, FAN_CURVE_STEPS[3]["min_pct"]),
            (100, 0),
        ]
        cr.set_source_rgba(0.88, 0.24, 0.22, 0.16)
        cr.move_to(x_of(floor_pts[0][0]), y_of(floor_pts[0][1]))
        for tx, py in floor_pts[1:]:
            cr.line_to(x_of(tx), y_of(py))
        cr.close_path()
        cr.fill()

        # User curve line
        steps = self._curve.get("steps", {})
        fs = float(self._curve.get("failsafe_cpu_c", 92))
        pts = [
            (35, steps.get("idle", 0)),
            (59.9, steps.get("idle", 0)),
            (60, steps.get("warm", 38)),
            (69.9, steps.get("warm", 38)),
            (70, steps.get("load", 46)),
            (77.9, steps.get("load", 46)),
            (78, steps.get("hot", 52)),
            (fs, steps.get("hot", 52)),
        ]
        cr.set_line_width(3.0)
        cr.set_source_rgba(0.21, 0.56, 0.94, 0.95)
        cr.move_to(x_of(pts[0][0]), y_of(pts[0][1]))
        for tx, py in pts[1:]:
            cr.line_to(x_of(tx), y_of(py))
        cr.stroke()

        # Failsafe line
        cr.set_line_width(2.0)
        cr.set_dash([5.0, 4.0])
        cr.set_source_rgba(0.92, 0.45, 0.15, 0.9)
        cr.move_to(x_of(fs), pad_t)
        cr.line_to(x_of(fs), pad_t + h)
        cr.stroke()
        cr.set_dash([])
        cr.set_source_rgba(0.92, 0.45, 0.15, 0.95)
        cr.move_to(x_of(fs) - 42, pad_t + 12)
        cr.show_text("Auto EC")


class HistoryLineChartWidget(Gtk.DrawingArea):
    """Real-time 60-second multi-series Cairo line chart (GPU%, VRAM%, GPU Temp, CPU Temp)."""

    def __init__(self, max_points: int = 60) -> None:
        super().__init__()
        self._max_points = max_points
        self._gpu_pct: deque[float] = deque(maxlen=max_points)
        self._vram_pct: deque[float] = deque(maxlen=max_points)
        self._gpu_temp: deque[float] = deque(maxlen=max_points)
        self._cpu_temp: deque[float] = deque(maxlen=max_points)
        self.set_content_height(175)
        self.set_hexpand(True)
        self.set_draw_func(self._on_draw)
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.queue_draw())

    def push_sample(
        self,
        gpu_pct: float | None,
        vram_pct: float | None,
        gpu_temp: float | None,
        cpu_temp: float | None,
    ) -> None:
        self._gpu_pct.append(max(0.0, min(100.0, float(gpu_pct or 0.0))))
        self._vram_pct.append(max(0.0, min(100.0, float(vram_pct or 0.0))))
        self._gpu_temp.append(max(0.0, min(105.0, float(gpu_temp or 0.0))))
        self._cpu_temp.append(max(0.0, min(105.0, float(cpu_temp or 0.0))))
        self.queue_draw()

    def _draw_series(
        self,
        cr: cairo.Context,
        vals: deque[float],
        rgb: tuple[float, float, float],
        pad_l: float,
        pad_t: float,
        w: float,
        h: float,
        fill_alpha: float = 0.0,
    ) -> None:
        n = len(vals)
        if n < 2:
            return
        dx = w / max(1, self._max_points - 1)
        x_start = pad_l + (self._max_points - n) * dx

        def y_of(v: float) -> float:
            return pad_t + (1.0 - max(0.0, min(105.0, v)) / 105.0) * h

        pts = [(x_start + i * dx, y_of(v)) for i, v in enumerate(vals)]
        r, g, b = rgb

        if fill_alpha > 0.0:
            pat = cairo.LinearGradient(0, pad_t, 0, pad_t + h)
            pat.add_color_stop_rgba(0.0, r, g, b, fill_alpha)
            pat.add_color_stop_rgba(1.0, r, g, b, 0.01)
            cr.move_to(pts[0][0], pad_t + h)
            for px, py in pts:
                cr.line_to(px, py)
            cr.line_to(pts[-1][0], pad_t + h)
            cr.close_path()
            cr.set_source(pat)
            cr.fill()

        cr.set_line_width(2.2)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_source_rgba(r, g, b, 0.95)
        cr.move_to(pts[0][0], pts[0][1])
        for px, py in pts[1:]:
            cr.line_to(px, py)
        cr.stroke()

    def _on_draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, width: int, height: int) -> None:
        is_dark = Adw.StyleManager.get_default().get_dark()
        pad_l, pad_r, pad_t, pad_b = 38.0, 14.0, 26.0, 22.0
        w = max(60.0, width - pad_l - pad_r)
        h = max(40.0, height - pad_t - pad_b)

        grid_col = (1, 1, 1, 0.09) if is_dark else (0, 0, 0, 0.08)
        txt_col = (0.76, 0.80, 0.86, 0.88) if is_dark else (0.28, 0.32, 0.38, 0.90)

        # Horizontal grid (0, 25, 50, 75, 100)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(10.0)
        cr.set_line_width(1.0)
        for val in (0, 25, 50, 75, 100):
            yy = pad_t + (1.0 - val / 105.0) * h
            cr.set_source_rgba(*grid_col)
            cr.move_to(pad_l, yy)
            cr.line_to(pad_l + w, yy)
            cr.stroke()
            cr.set_source_rgba(*txt_col)
            cr.move_to(6, yy + 3)
            cr.show_text(f"{val}")

        # Legend at top
        legend = [
            ("GPU %", (0.21, 0.56, 0.94), self._gpu_pct[-1] if self._gpu_pct else 0.0, "%"),
            ("VRAM %", (0.18, 0.76, 0.49), self._vram_pct[-1] if self._vram_pct else 0.0, "%"),
            ("GPU °C", (0.92, 0.58, 0.16), self._gpu_temp[-1] if self._gpu_temp else 0.0, "°C"),
            ("CPU °C", (0.62, 0.42, 0.92), self._cpu_temp[-1] if self._cpu_temp else 0.0, "°C"),
        ]
        lx = pad_l
        for label, (r, g, b), cur_v, unit in legend:
            cr.set_source_rgba(r, g, b, 0.95)
            cr.rectangle(lx, 7, 10, 10)
            cr.fill()
            txt = f"{label}: {cur_v:.0f}{unit}"
            cr.set_source_rgba(*txt_col)
            cr.move_to(lx + 14, 15.5)
            cr.show_text(txt)
            lx += max(92.0, cr.text_extents(txt).width + 32.0)

        # Draw curves
        self._draw_series(cr, self._vram_pct, (0.18, 0.76, 0.49), pad_l, pad_t, w, h, fill_alpha=0.10)
        self._draw_series(cr, self._gpu_pct, (0.21, 0.56, 0.94), pad_l, pad_t, w, h, fill_alpha=0.16)
        self._draw_series(cr, self._gpu_temp, (0.92, 0.58, 0.16), pad_l, pad_t, w, h, fill_alpha=0.0)
        self._draw_series(cr, self._cpu_temp, (0.62, 0.42, 0.92), pad_l, pad_t, w, h, fill_alpha=0.0)

        # X axis footer
        cr.set_source_rgba(*txt_col)
        cr.move_to(pad_l, pad_t + h + 14)
        cr.show_text("-60s")
        cr.move_to(pad_l + w - 28, pad_t + h + 14)
        cr.show_text("Agora")
