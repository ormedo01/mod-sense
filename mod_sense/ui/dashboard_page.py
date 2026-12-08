"""Dashboard page: live pie/donut gauges (GPU, VRAM, CPU, RAM, Watts, Temps, Fans) + Hardware Info."""

from __future__ import annotations

from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk

from mod_sense.config import POWER_MODES
from mod_sense.core.stutter_profiler import ProfilerReport, compare_reports, list_profiler_reports
from mod_sense.core.telemetry import HardwareInfo, TelemetrySample
from mod_sense.ui.charts import DonutChartWidget, HistoryLineChartWidget, HorizontalBarChartWidget


class DashboardPage(Gtk.ScrolledWindow):
    def __init__(
        self,
        hw_info: HardwareInfo,
        on_analyze_report: Optional[Callable[[ProfilerReport], None]] = None,
        on_open_ai_settings: Optional[Callable[[], None]] = None,
        on_toggle_profiler: Optional[Callable[[bool], None]] = None,
        active_mode: str = "balanced",
        on_select_mode: Optional[Callable[[str], None]] = None,
        on_open_preflight: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__()
        self._on_analyze_report = on_analyze_report
        self._on_open_ai_settings = on_open_ai_settings
        self._on_toggle_profiler = on_toggle_profiler
        self._on_select_mode = on_select_mode
        self._on_open_preflight = on_open_preflight
        self._preflight_dismissed = False
        self._active_mode = active_mode if active_mode in POWER_MODES else "balanced"
        self._has_hybrid_igpu = bool(hw_info.igpu_name)
        self._is_igpu_only = hw_info.gpu_vendor in ("amd", "intel") and not self._has_hybrid_igpu
        self._mode_pop_checks: dict[str, Gtk.Label] = {}
        self._last_report: Optional[ProfilerReport] = None
        self._suppress_prof = False
        self._saved_reports: list[dict[str, Any]] = []
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        root.set_margin_top(18)
        root.set_margin_bottom(24)
        root.set_margin_start(20)
        root.set_margin_end(20)
        self.set_child(root)

        # Top header
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        t_lbl = Gtk.Label(label="Monitoramento em Tempo Real", xalign=0)
        t_lbl.add_css_class("ms-title")
        s_lbl = Gtk.Label(label=f"{hw_info.gpu_name}  •  {hw_info.cpu_model}", xalign=0)
        s_lbl.add_css_class("ms-muted")
        s_lbl.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        title_box.append(t_lbl)
        title_box.append(s_lbl)
        title_box.set_hexpand(True)
        hdr.append(title_box)

        self.health_pill = Gtk.Label(label="GPU/CPU: Estável")
        self.health_pill.add_css_class("ms-pill")
        self.health_pill.add_css_class("ms-pill-ok")
        self.health_pill.set_valign(Gtk.Align.CENTER)
        hdr.append(self.health_pill)

        self.mode_menu_btn = Gtk.MenuButton()
        self.mode_menu_btn.add_css_class("ms-mode-pill")
        self.mode_menu_btn.set_always_show_arrow(True)
        self.mode_menu_btn.set_valign(Gtk.Align.CENTER)
        self.mode_menu_btn.set_tooltip_text("Modo de energia ativo (clique para trocar)")
        self._mode_popover = self._build_mode_popover()
        self.mode_menu_btn.set_popover(self._mode_popover)
        hdr.append(self.mode_menu_btn)

        self.fan_pill = Gtk.Label(label="Fans: -- RPM")
        self.fan_pill.add_css_class("ms-pill")
        self.fan_pill.set_valign(Gtk.Align.CENTER)
        hdr.append(self.fan_pill)
        root.append(hdr)
        self.set_active_mode(self._active_mode)

        # Collapsible Startup Verification Banner (shown only when recommended checks are pending)
        self.preflight_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.preflight_banner.add_css_class("ms-card")
        self.preflight_banner.set_visible(False)
        self.preflight_banner_pill = Gtk.Label(label="Verificação Inicial")
        self.preflight_banner_pill.add_css_class("ms-pill")
        self.preflight_banner_pill.add_css_class("ms-pill-warn")
        self.preflight_banner_lbl = Gtk.Label(label="", xalign=0)
        self.preflight_banner_lbl.set_hexpand(True)
        self.preflight_banner_lbl.set_wrap(True)
        open_pf_btn = Gtk.Button(label="Abrir Verificação")
        open_pf_btn.add_css_class("suggested-action")
        open_pf_btn.connect("clicked", lambda *_: self._on_open_preflight and self._on_open_preflight())
        dismiss_pf_btn = Gtk.Button(label="Ocultar")
        dismiss_pf_btn.connect("clicked", self._on_dismiss_preflight_banner)
        self.preflight_banner.append(self.preflight_banner_pill)
        self.preflight_banner.append(self.preflight_banner_lbl)
        self.preflight_banner.append(open_pf_btn)
        self.preflight_banner.append(dismiss_pf_btn)
        root.append(self.preflight_banner)

        # 4 Pie/Donut Chart Cards (Responsive Grid via FlowBox)
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_column_spacing(14)
        flow.set_row_spacing(14)
        flow.set_min_children_per_line(2)
        flow.set_max_children_per_line(4)
        flow.set_homogeneous(True)
        root.append(flow)

        # Card 1: CPU
        self.cpu_chart = DonutChartWidget("CPU", (0.62, 0.42, 0.92))
        self.cpu_meta_1 = Gtk.Label(label="Temperatura: -- °C", xalign=0)
        self.cpu_meta_2 = Gtk.Label(label="Consumo: -- W", xalign=0)
        self.cpu_meta_3 = Gtk.Label(label="Clock Médio: -- MHz", xalign=0)
        flow.append(self._make_gauge_card("Processador (Uso)", self.cpu_chart, [self.cpu_meta_1, self.cpu_meta_2, self.cpu_meta_3]))

        # Card 2: RAM
        self.ram_chart = DonutChartWidget("RAM", (0.92, 0.58, 0.16))
        self.ram_meta_1 = Gtk.Label(label="Em uso: -- GB", xalign=0)
        self.ram_meta_2 = Gtk.Label(label=f"Total: {hw_info.ram_total_gb:.1f} GB", xalign=0)
        self.ram_meta_3 = Gtk.Label(label="Livre: -- GB", xalign=0)
        flow.append(self._make_gauge_card("Memória RAM", self.ram_chart, [self.ram_meta_1, self.ram_meta_2, self.ram_meta_3]))

        # Card 3: Dedicated GPU (or Primary Integrated GPU on iGPU-only hardware)
        card3_title = "Placa de Vídeo Integrada" if self._is_igpu_only else "Placa de Vídeo Dedicada"
        card3_unit = "iGPU" if self._is_igpu_only else "dGPU"
        self.gpu_chart = DonutChartWidget(card3_unit, (0.21, 0.56, 0.94))
        self.gpu_meta_1 = Gtk.Label(label="Temp: -- °C", xalign=0)
        self.gpu_meta_2 = Gtk.Label(label="Consumo: -- W", xalign=0)
        self.gpu_meta_3 = Gtk.Label(label="VRAM: -- MB" if self._has_hybrid_igpu else "Clock Core: -- MHz", xalign=0)
        flow.append(self._make_gauge_card(card3_title, self.gpu_chart, [self.gpu_meta_1, self.gpu_meta_2, self.gpu_meta_3]))

        # Card 4: Integrated GPU (hybrid laptops) OR VRAM (single-GPU / desktop)
        if self._has_hybrid_igpu:
            self.slot4_chart = DonutChartWidget("iGPU", (0.18, 0.76, 0.49))
            self.slot4_meta_1 = Gtk.Label(label="Temperatura: -- °C", xalign=0)
            self.slot4_meta_2 = Gtk.Label(label="Clock Core: -- MHz", xalign=0)
            self.slot4_meta_3 = Gtk.Label(label="Memória iGPU: -- MB", xalign=0)
            flow.append(
                self._make_gauge_card(
                    "Placa de Vídeo Integrada",
                    self.slot4_chart,
                    [self.slot4_meta_1, self.slot4_meta_2, self.slot4_meta_3],
                )
            )
        else:
            self.slot4_chart = DonutChartWidget("VRAM", (0.18, 0.76, 0.49))
            self.slot4_meta_1 = Gtk.Label(label="Em uso: -- MB", xalign=0)
            self.slot4_meta_2 = Gtk.Label(label=f"Total: {hw_info.vram_total_mb or '--'} MB", xalign=0)
            self.slot4_meta_3 = Gtk.Label(
                label="Barramento: Compartilhada" if self._is_igpu_only else "Barramento: Dedicada", xalign=0
            )
            flow.append(
                self._make_gauge_card(
                    "VRAM Compartilhada" if self._is_igpu_only else "Memória VRAM",
                    self.slot4_chart,
                    [self.slot4_meta_1, self.slot4_meta_2, self.slot4_meta_3],
                )
            )
        self.vram_chart = self.slot4_chart

        # Unified Middle Row: [Refrigeração (Fans Pie)] | [SSD & Rede] | [Jogo em Execução]
        mid_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        root.append(mid_row)

        # Col 1: Cooling Fans Pie/Donut Card
        fans_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        fans_card.add_css_class("ms-card")
        fans_card.set_size_request(255, -1)
        f_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        f_title = Gtk.Label(label="Refrigeração", xalign=0)
        f_title.add_css_class("ms-section-title")
        f_title.set_hexpand(True)
        self.fans_curve_pill = Gtk.Label(label="Auto")
        self.fans_curve_pill.add_css_class("ms-pill")
        f_hdr.append(f_title)
        f_hdr.append(self.fans_curve_pill)
        fans_card.append(f_hdr)

        fans_pies = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        fans_pies.set_homogeneous(True)
        fans_pies.set_vexpand(True)
        fans_pies.set_valign(Gtk.Align.CENTER)
        self.fan1_chart = DonutChartWidget("Fan 1", (0.20, 0.78, 0.72), size=104)
        self.fan2_chart = DonutChartWidget("Fan 2", (0.24, 0.60, 0.95), size=104)
        self.fan1_chart.set_halign(Gtk.Align.CENTER)
        self.fan2_chart.set_halign(Gtk.Align.CENTER)
        fans_pies.append(self.fan1_chart)
        fans_pies.append(self.fan2_chart)
        fans_card.append(fans_pies)

        self.fans_detail_lbl = Gtk.Label(label="Detectando RPM...", xalign=0.5)
        self.fans_detail_lbl.add_css_class("ms-muted")
        fans_card.append(self.fans_detail_lbl)
        mid_row.append(fans_card)

        # Col 2: SSD Horizontal Bars & Network/Disk I/O Card
        dn_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        dn_card.add_css_class("ms-card")
        dn_card.set_size_request(300, -1)
        dn_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        dn_title = Gtk.Label(label="SSD & Rede", xalign=0)
        dn_title.add_css_class("ms-section-title")
        dn_title.set_hexpand(True)
        self.net_pill = Gtk.Label(label="↓ 0 • ↑ 0 KB/s")
        self.net_pill.add_css_class("ms-pill")
        dn_hdr.append(dn_title)
        dn_hdr.append(self.net_pill)
        dn_card.append(dn_hdr)

        self.ssd_bars_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.ssd_bars_box.set_vexpand(True)
        self.ssd_bars_box.set_valign(Gtk.Align.CENTER)
        self._ssd_bars: list[HorizontalBarChartWidget] = []
        for idx in range(2):
            bar = HorizontalBarChartWidget(f"SSD {idx + 1}", (0.21, 0.70, 0.62) if idx == 0 else (0.45, 0.56, 0.94))
            bar.set_visible(False)
            self.ssd_bars_box.append(self._wrap_bar_box(bar))
            self._ssd_bars.append(bar)
        dn_card.append(self.ssd_bars_box)

        self.disk_io_pill = Gtk.Label(label="Disco I/O: R 0.0 • W 0.0 MB/s", xalign=0.5)
        self.disk_io_pill.add_css_class("ms-muted")
        dn_card.append(self.disk_io_pill)
        mid_row.append(dn_card)

        # Col 3: Active Game Resource Usage Card
        self.game_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.game_card.add_css_class("ms-card")
        self.game_card.set_hexpand(True)
        g_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.game_card_title = Gtk.Label(label="Jogo em Execução", xalign=0)
        self.game_card_title.add_css_class("ms-section-title")
        self.game_card_title.set_ellipsize(3)
        self.game_card_title.set_hexpand(True)
        self.game_status_pill = Gtk.Label(label="Nenhum ativo")
        self.game_status_pill.add_css_class("ms-pill")
        g_hdr.append(self.game_card_title)
        g_hdr.append(self.game_status_pill)
        self.game_card.append(g_hdr)

        self.game_idle_lbl = Gtk.Label(
            label="Nenhum jogo em execução no momento.\nQuando um jogo estiver aberto, CPU, RAM, VRAM e GPU dele aparecem aqui.",
            xalign=0,
        )
        self.game_idle_lbl.add_css_class("ms-muted")
        self.game_idle_lbl.set_wrap(True)
        self.game_idle_lbl.set_vexpand(True)
        self.game_idle_lbl.set_valign(Gtk.Align.CENTER)
        self.game_card.append(self.game_idle_lbl)

        self.game_metrics_grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        self.game_metrics_grid.set_column_homogeneous(True)
        self.game_metrics_grid.set_vexpand(True)
        self.game_metrics_grid.set_valign(Gtk.Align.CENTER)

        self.game_cpu_bar = HorizontalBarChartWidget("CPU do Jogo", (0.62, 0.42, 0.92))
        self.game_ram_bar = HorizontalBarChartWidget("RAM do Jogo", (0.92, 0.58, 0.16))
        self.game_vram_bar = HorizontalBarChartWidget("VRAM do Jogo", (0.18, 0.76, 0.49))
        self.game_gpu_bar = HorizontalBarChartWidget("GPU & Processo", (0.21, 0.56, 0.94))

        self.game_metrics_grid.attach(self._wrap_bar_box(self.game_cpu_bar), 0, 0, 1, 1)
        self.game_metrics_grid.attach(self._wrap_bar_box(self.game_ram_bar), 1, 0, 1, 1)
        self.game_metrics_grid.attach(self._wrap_bar_box(self.game_vram_bar), 0, 1, 1, 1)
        self.game_metrics_grid.attach(self._wrap_bar_box(self.game_gpu_bar), 1, 1, 1, 1)

        self.game_metrics_grid.set_visible(False)
        self.game_card.append(self.game_metrics_grid)
        mid_row.append(self.game_card)

        # 60s History Line Chart Card
        hist_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hist_card.add_css_class("ms-card")
        h_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        h_title = Gtk.Label(label="Histórico em Tempo Real (Últimos 60 segundos)", xalign=0)
        h_title.add_css_class("ms-section-title")
        h_title.set_hexpand(True)
        h_sub = Gtk.Label(label="GPU% • VRAM% • Temperatura GPU/CPU", xalign=1)
        h_sub.add_css_class("ms-muted")
        h_hdr.append(h_title)
        h_hdr.append(h_sub)
        hist_card.append(h_hdr)
        self.history_chart = HistoryLineChartWidget(max_points=60)
        hist_card.append(self.history_chart)
        root.append(hist_card)

        # Stutter Profiler Card (enabled ONLY when an LLM API is configured)
        self.prof_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.prof_card.add_css_class("ms-card")
        p_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        p_title = Gtk.Label(label="Stutter Profiler Integrado (IA)", xalign=0)
        p_title.add_css_class("ms-section-title")
        p_title.set_hexpand(True)
        self.prof_pill = Gtk.Label(label="Requer API LLM")
        self.prof_pill.add_css_class("ms-pill")
        self.prof_pill.add_css_class("ms-pill-warn")
        self.prof_switch = Gtk.Switch()
        self.prof_switch.set_valign(Gtk.Align.CENTER)
        self.prof_switch.connect("notify::active", self._on_profiler_switch)
        p_hdr.append(p_title)
        p_hdr.append(self.prof_pill)
        p_hdr.append(self.prof_switch)
        self.prof_card.append(p_hdr)

        p_body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.prof_desc_lbl = Gtk.Label(
            label="Configure uma API de LLM (OpenRouter, API compatível ou OpenCode autenticado) na aba IA Otimizador para habilitar a detecção de travamentos.",
            xalign=0,
        )
        self.prof_desc_lbl.add_css_class("ms-muted")
        self.prof_desc_lbl.set_wrap(True)
        self.prof_desc_lbl.set_hexpand(True)

        self.prof_config_btn = Gtk.Button(label="Configurar IA")
        self.prof_config_btn.connect("clicked", lambda *_: self._on_open_ai_settings and self._on_open_ai_settings())
        self.prof_analyze_btn = Gtk.Button(label="Analisar com a IA")
        self.prof_analyze_btn.add_css_class("suggested-action")
        self.prof_analyze_btn.set_visible(False)
        self.prof_analyze_btn.connect("clicked", self._on_analyze_clicked)
        p_body.append(self.prof_desc_lbl)
        p_body.append(self.prof_config_btn)
        p_body.append(self.prof_analyze_btn)
        self.prof_card.append(p_body)

        # Session Comparator (Before vs After) inside Profiler card
        self.comp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.comp_box.add_css_class("ms-game-row")
        comp_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        comp_t = Gtk.Label(label="Comparador de Sessões (Antes × Depois)", xalign=0)
        comp_t.add_css_class("ms-section-title")
        comp_t.set_hexpand(True)
        comp_ref_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        comp_ref_btn.set_tooltip_text("Atualizar lista de sessões gravadas")
        comp_ref_btn.connect("clicked", lambda *_: self.refresh_session_comparator())
        comp_hdr.append(comp_t)
        comp_hdr.append(comp_ref_btn)
        self.comp_box.append(comp_hdr)

        comp_pick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.comp_a = Gtk.DropDown.new_from_strings(["Sessão A (Antes)"])
        self.comp_b = Gtk.DropDown.new_from_strings(["Sessão B (Depois)"])
        self.comp_a.set_hexpand(True)
        self.comp_b.set_hexpand(True)
        self.comp_a.connect("notify::selected", lambda *_: self._render_comparison())
        self.comp_b.connect("notify::selected", lambda *_: self._render_comparison())
        comp_pick.append(Gtk.Label(label="Antes:"))
        comp_pick.append(self.comp_a)
        comp_pick.append(Gtk.Label(label="Depois:"))
        comp_pick.append(self.comp_b)
        self.comp_box.append(comp_pick)

        self.comp_result_lbl = Gtk.Label(
            label="Grave pelo menos 2 sessões no Stutter Profiler para comparar métricas Antes × Depois.",
            xalign=0,
        )
        self.comp_result_lbl.add_css_class("ms-muted")
        self.comp_result_lbl.set_wrap(True)
        self.comp_box.append(self.comp_result_lbl)
        self.prof_card.append(self.comp_box)

        root.append(self.prof_card)
        self.refresh_session_comparator()

        # Hardware specifications card
        hw_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        hw_card.add_css_class("ms-card")
        hw_hdr = Gtk.Label(label="Informações do Hardware & Sistema", xalign=0)
        hw_hdr.add_css_class("ms-section-title")
        hw_card.append(hw_hdr)

        grid = Gtk.Grid(column_spacing=24, row_spacing=8)
        tgp_str = (
            f"{hw_info.gpu_power_default_w:.0f}W (máx {hw_info.gpu_power_max_w:.0f}W)"
            if hw_info.gpu_power_default_w > 0
            else "N/D"
        )
        rows = [
            ("Processador (CPU)", f"{hw_info.cpu_model} ({hw_info.cpu_cores_phys} núcleos / {hw_info.cpu_cores_log} threads)"),
            ("Placa de Vídeo (dGPU)", f"{hw_info.gpu_name}  •  {hw_info.gpu_driver or hw_info.gpu_vendor.upper()}"),
            ("VRAM & TGP", f"{hw_info.vram_total_mb} MB  •  Limite TGP: {tgp_str}"),
            ("GPU Integrada (iGPU)", hw_info.igpu_name or "Não detectada / Desativada"),
            ("Memória RAM", f"{hw_info.ram_total_gb:.1f} GB"),
            ("Sistema Linux", f"{hw_info.distro}  •  Kernel {hw_info.kernel}"),
            ("Controlador Energia / Fans", f"{hw_info.power_controller}  |  {hw_info.fan_controller}"),
        ]
        for idx, (k, v) in enumerate(rows):
            kl = Gtk.Label(label=k, xalign=0)
            kl.add_css_class("ms-muted")
            vl = Gtk.Label(label=v, xalign=0)
            vl.set_selectable(True)
            vl.set_hexpand(True)
            vl.set_wrap(True)
            grid.attach(kl, 0, idx, 1, 1)
            grid.attach(vl, 1, idx, 1, 1)

        hw_card.append(grid)
        root.append(hw_card)

    def _wrap_bar_box(self, bar: HorizontalBarChartWidget) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("ms-game-row")
        box.append(bar)
        return box

    def _build_mode_popover(self) -> Gtk.Popover:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        for mkey, spec in POWER_MODES.items():
            btn = Gtk.Button()
            btn.add_css_class("flat")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            chk = Gtk.Label(label="✓")
            chk.set_width_chars(2)
            row.append(chk)
            lbl = Gtk.Label(label=spec["label"], xalign=0)
            lbl.set_hexpand(True)
            row.append(lbl)
            btn.set_child(row)
            btn.connect("clicked", self._on_popover_mode_clicked, mkey)
            box.append(btn)
            self._mode_pop_checks[mkey] = chk
        pop.set_child(box)
        return pop

    def _on_popover_mode_clicked(self, _btn: Gtk.Button, mode_key: str) -> None:
        self._mode_popover.popdown()
        if self._on_select_mode:
            self._on_select_mode(mode_key)

    def set_active_mode(self, mode_key: str) -> None:
        if mode_key not in POWER_MODES:
            return
        self._active_mode = mode_key
        self.mode_menu_btn.set_label(f"✓ Modo: {POWER_MODES[mode_key]['label']}")
        for mkey, chk in self._mode_pop_checks.items():
            chk.set_text("✓" if mkey == mode_key else "")

    def _on_dismiss_preflight_banner(self, _btn: Gtk.Button) -> None:
        self._preflight_dismissed = True
        self.preflight_banner.set_visible(False)

    def update_preflight_banner(self, warn_count: int, summary_text: str) -> None:
        if self._preflight_dismissed or warn_count <= 0:
            self.preflight_banner.set_visible(False)
            return
        self.preflight_banner_lbl.set_text(summary_text)
        self.preflight_banner.set_visible(True)

    def _make_gauge_card(self, title: str, chart: DonutChartWidget, meta_labels: list[Gtk.Label]) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("ms-card")
        lbl = Gtk.Label(label=title, xalign=0.5)
        lbl.add_css_class("ms-section-title")
        card.append(lbl)
        chart.set_halign(Gtk.Align.CENTER)
        card.append(chart)
        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        card.append(sep)
        for ml in meta_labels:
            ml.add_css_class("ms-muted")
            ml.set_halign(Gtk.Align.CENTER)
            card.append(ml)
        return card

    def update_sample(self, s: TelemetrySample) -> None:
        # Card 1: CPU
        cpu_sub = f"{s.cpu_temp_c:.0f}°C" if s.cpu_temp_c is not None else "--°C"
        if s.cpu_power_w is not None:
            cpu_sub += f" • {s.cpu_power_w:.0f}W"
        self.cpu_chart.set_value(s.cpu_pct, sub_text=cpu_sub)
        self.cpu_meta_1.set_text(f"Temperatura: {s.cpu_temp_c:.1f} °C" if s.cpu_temp_c is not None else "Temperatura: N/D")
        self.cpu_meta_2.set_text(
            f"Consumo: {s.cpu_power_w:.1f} W" if s.cpu_power_w is not None else "Consumo: N/D (requer RAPL/PPT)"
        )
        self.cpu_meta_3.set_text(f"Clock Médio: {s.cpu_clock_mhz:.0f} MHz" if s.cpu_clock_mhz else "Clock Médio: --")

        # Card 2: RAM
        self.ram_chart.set_value(s.ram_pct, sub_text=f"{s.ram_used_gb:.1f} GB")
        self.ram_meta_1.set_text(f"Em uso: {s.ram_used_gb:.1f} GB")
        self.ram_meta_2.set_text(f"Total: {s.ram_total_gb:.1f} GB")
        self.ram_meta_3.set_text(f"Livre: {max(0.0, s.ram_total_gb - s.ram_used_gb):.1f} GB")

        # Card 3: Dedicated GPU (with VRAM integrated in hybrid mode) or Primary iGPU
        gpu_sub = f"{s.gpu_temp_c:.0f}°C" if s.gpu_temp_c is not None else "--°C"
        if s.gpu_power_w is not None:
            gpu_sub += f" • {s.gpu_power_w:.0f}W"
        elif s.gpu_clock_mhz:
            gpu_sub += f" • {s.gpu_clock_mhz:.0f}MHz"
        self.gpu_chart.set_value(s.gpu_pct, sub_text=gpu_sub)

        if self._has_hybrid_igpu:
            t_str = f"{s.gpu_temp_c:.1f} °C" if s.gpu_temp_c is not None else "N/D"
            clk_str = f"{s.gpu_clock_mhz:.0f} MHz" if s.gpu_clock_mhz else "--"
            self.gpu_meta_1.set_text(f"Temp: {t_str} • {clk_str}")
            if s.gpu_power_w is not None:
                lim = f" / {s.gpu_power_limit_w:.0f}W" if s.gpu_power_limit_w else ""
                self.gpu_meta_2.set_text(f"Consumo: {s.gpu_power_w:.1f} W{lim}")
            else:
                self.gpu_meta_2.set_text("Consumo: N/D")
            if s.vram_used_mb is not None and s.vram_total_mb:
                vp = s.vram_pct if s.vram_pct is not None else (100.0 * s.vram_used_mb / s.vram_total_mb)
                self.gpu_meta_3.set_text(f"VRAM: {s.vram_used_mb:.0f} / {s.vram_total_mb:.0f} MB ({vp:.0f}%)")
            else:
                self.gpu_meta_3.set_text("VRAM: N/D")
        else:
            self.gpu_meta_1.set_text(f"Temperatura: {s.gpu_temp_c:.1f} °C" if s.gpu_temp_c is not None else "Temperatura: N/D")
            if s.gpu_power_w is not None:
                lim = f" / {s.gpu_power_limit_w:.0f}W" if s.gpu_power_limit_w else ""
                self.gpu_meta_2.set_text(f"Consumo: {s.gpu_power_w:.1f} W{lim}")
            else:
                self.gpu_meta_2.set_text("Consumo: N/D")
            self.gpu_meta_3.set_text(f"Clock Core: {s.gpu_clock_mhz:.0f} MHz" if s.gpu_clock_mhz else "Clock Core: --")

        # Card 4: Integrated GPU (hybrid laptops) OR VRAM (single-GPU)
        if self._has_hybrid_igpu:
            ig_sub = f"{s.igpu_temp_c:.0f}°C" if s.igpu_temp_c is not None else "--°C"
            if s.igpu_clock_mhz:
                ig_sub += f" • {s.igpu_clock_mhz:.0f}MHz"
            self.slot4_chart.set_value(s.igpu_pct, sub_text=ig_sub)
            self.slot4_meta_1.set_text(
                f"Temperatura: {s.igpu_temp_c:.1f} °C" if s.igpu_temp_c is not None else "Temperatura: N/D"
            )
            self.slot4_meta_2.set_text(f"Clock Core: {s.igpu_clock_mhz:.0f} MHz" if s.igpu_clock_mhz else "Clock Core: --")
            if s.igpu_vram_used_mb is not None and s.igpu_vram_total_mb:
                self.slot4_meta_3.set_text(f"Memória iGPU: {s.igpu_vram_used_mb:.0f} / {s.igpu_vram_total_mb:.0f} MB")
            else:
                self.slot4_meta_3.set_text("Memória iGPU: Compartilhada")
        else:
            v_sub = f"{s.vram_used_mb:.0f} MB" if s.vram_used_mb is not None else "N/D"
            self.slot4_chart.set_value(s.vram_pct, sub_text=v_sub)
            self.slot4_meta_1.set_text(f"Em uso: {s.vram_used_mb:.0f} MB" if s.vram_used_mb is not None else "Em uso: N/D")
            if s.vram_total_mb:
                self.slot4_meta_2.set_text(f"Total: {s.vram_total_mb:.0f} MB")

        # Fans (Header pill + Pie/Donut charts)
        self.fans_curve_pill.set_text(s.active_fan_target)
        if s.fans_rpm:
            rpm_str = "  |  ".join(f"{name}: {rpm} RPM" for name, rpm in s.fans_rpm)
            self.fan_pill.set_text(f"{rpm_str}  •  Alvo: {s.active_fan_target}")
            self.fans_detail_lbl.set_text(f"Total: {len(s.fans_rpm)} ventoinha(s) ativas")

            n1, r1 = s.fans_rpm[0]
            self.fan1_chart.set_visible(True)
            self.fan1_chart.set_value(min(100.0, r1 / 60.0), center_text=f"{r1}", sub_text=f"{n1} (RPM)")
            if len(s.fans_rpm) >= 2:
                n2, r2 = s.fans_rpm[1]
                self.fan2_chart.set_visible(True)
                self.fan2_chart.set_value(min(100.0, r2 / 60.0), center_text=f"{r2}", sub_text=f"{n2} (RPM)")
            else:
                self.fan2_chart.set_visible(False)
        else:
            self.fan_pill.set_text(f"Fans: Auto EC  •  {s.active_fan_target}")
            self.fans_detail_lbl.set_text("Sem tacômetro RPM exposto")
            self.fan1_chart.set_value(0.0, center_text="Auto", sub_text="EC")
            self.fan2_chart.set_visible(False)

        # Active Game Resource Usage
        ag = s.active_game
        if ag is None:
            self.game_card.remove_css_class("ms-card-accent")
            self.game_card_title.set_text("Jogo em Execução")
            self.game_status_pill.set_text("Nenhum ativo")
            self.game_status_pill.remove_css_class("ms-pill-ok")
            self.game_status_pill.remove_css_class("ms-pill-warn")
            self.game_idle_lbl.set_visible(True)
            self.game_metrics_grid.set_visible(False)
        else:
            self.game_card.add_css_class("ms-card-accent")
            up = int(ag.uptime_s)
            hh, rem = divmod(up, 3600)
            mm, ss = divmod(rem, 60)
            self.game_card_title.set_text(f"Em Execução: {ag.name}")
            if getattr(ag, "likely_using_igpu", False):
                self.game_status_pill.set_text(f"⚠ Usando iGPU • PID {ag.main_pid} • {hh:02d}:{mm:02d}:{ss:02d}")
                self.game_status_pill.remove_css_class("ms-pill-ok")
                self.game_status_pill.add_css_class("ms-pill-warn")
            else:
                self.game_status_pill.set_text(f"PID {ag.main_pid} • {hh:02d}:{mm:02d}:{ss:02d}")
                self.game_status_pill.remove_css_class("ms-pill-warn")
                self.game_status_pill.add_css_class("ms-pill-ok")
            self.game_idle_lbl.set_visible(False)
            self.game_metrics_grid.set_visible(True)

            self.game_cpu_bar.set_value(
                ag.cpu_pct,
                f"{ag.cpu_pct:.1f}%",
                f"{ag.threads} threads • {ag.process_count} proc",
            )
            ram_gb = ag.ram_mb / 1024.0
            self.game_ram_bar.set_value(
                ag.ram_pct,
                f"{ram_gb:.2f} GB ({ag.ram_pct:.1f}%)",
                f"{ag.ram_mb:.0f} MB / {s.ram_total_gb:.1f} GB",
            )
            if ag.vram_mb is not None and s.vram_total_mb:
                v_pct = 100.0 * ag.vram_mb / s.vram_total_mb
                self.game_vram_bar.set_value(
                    v_pct,
                    f"{ag.vram_mb:.0f} MB ({v_pct:.1f}%)",
                    f"de {s.vram_total_mb:.0f} MB totais",
                )
            else:
                self.game_vram_bar.set_value(0.0, "N/D", "VRAM compartilhada")

            gpu_pct_val = ag.gpu_pct if ag.gpu_pct is not None else (s.gpu_pct or 0.0)
            gpu_val_txt = f"{ag.gpu_pct:.0f}%" if ag.gpu_pct is not None else (f"{s.gpu_pct:.0f}%" if s.gpu_pct is not None else "Ativa")
            self.game_gpu_bar.set_value(
                gpu_pct_val,
                gpu_val_txt,
                f"{ag.exe_name or 'Processo'}",
            )

        # CPU / GPU Throttling & Power Cap badge
        for cls in ("ms-pill-ok", "ms-pill-warn", "ms-pill-danger"):
            self.health_pill.remove_css_class(cls)
        if "Thermal Throttling" in s.gpu_throttle_flags or s.cpu_high_temp_warn:
            parts = []
            if "Thermal Throttling" in s.gpu_throttle_flags:
                parts.append("GPU Thermal Throttle")
            if s.cpu_high_temp_warn:
                parts.append(f"CPU {s.cpu_temp_c:.0f}°C")
            self.health_pill.set_text("⚠ " + " • ".join(parts))
            self.health_pill.add_css_class("ms-pill-danger")
        elif "Power Cap" in s.gpu_throttle_flags and (s.gpu_pct or 0) >= 80.0:
            lim_w = f" ({s.gpu_power_limit_w:.0f}W)" if s.gpu_power_limit_w else ""
            self.health_pill.set_text(f"Power Cap GPU{lim_w}")
            self.health_pill.add_css_class("ms-pill-warn")
        else:
            self.health_pill.set_text("Térmico: Normal")
            self.health_pill.add_css_class("ms-pill-ok")

        # 60s History chart
        self.history_chart.push_sample(s.gpu_pct, s.vram_pct, s.gpu_temp_c, s.cpu_temp_c)

        # SSD Horizontal Bars & Network/Disk I/O
        self.net_pill.set_text(f"↓ {s.net_rx_kbs:.0f} • ↑ {s.net_tx_kbs:.0f} KB/s")
        self.disk_io_pill.set_text(f"Disco I/O: R {s.disk_read_mbs:.1f} MB/s  •  W {s.disk_write_mbs:.1f} MB/s")
        for idx, bar in enumerate(self._ssd_bars):
            parent_box = bar.get_parent()
            if idx < len(s.mounts):
                mp, used_gb, tot_gb, free_pct = s.mounts[idx]
                used_pct = max(0.0, min(100.0, 100.0 - free_pct))
                free_gb = max(0.0, tot_gb - used_gb)
                short_mp = "Sistema (/)" if mp == "/" else f"Jogos ({mp.split('/')[-1] or mp})"
                bar._title = short_mp
                bar.set_visible(True)
                if parent_box:
                    parent_box.set_visible(True)
                bar.set_value(
                    used_pct,
                    f"{used_pct:.0f}% usado",
                    f"{free_gb:.0f} GB livres de {tot_gb:.0f} GB ({free_pct:.0f}%)",
                )
            else:
                bar.set_visible(False)
                if parent_box:
                    parent_box.set_visible(False)

    def refresh_session_comparator(self) -> None:
        self._saved_reports = list_profiler_reports()
        if len(self._saved_reports) < 2:
            self.comp_a.set_model(Gtk.StringList.new(["Menos de 2 sessões gravadas"]))
            self.comp_b.set_model(Gtk.StringList.new(["Menos de 2 sessões gravadas"]))
            self.comp_result_lbl.set_text("Grave pelo menos 2 sessões no Stutter Profiler para comparar Antes × Depois.")
            return
        labels = [
            f"{r.get('name', '?')} • {r.get('started_at', '')} ({len(r.get('dips', []))} quedas)"
            for r in self._saved_reports
        ]
        self.comp_a.set_model(Gtk.StringList.new(labels))
        self.comp_b.set_model(Gtk.StringList.new(labels))
        self.comp_a.set_selected(min(1, len(labels) - 1))
        self.comp_b.set_selected(0)
        self._render_comparison()

    def _render_comparison(self) -> None:
        if len(self._saved_reports) < 2:
            return
        ia = self.comp_a.get_selected()
        ib = self.comp_b.get_selected()
        if ia >= len(self._saved_reports) or ib >= len(self._saved_reports):
            return
        c = compare_reports(self._saved_reports[ia], self._saved_reports[ib])
        self.comp_result_lbl.set_text(
            f"GPU média: {c['gpu_a']:.1f}% → {c['gpu_b']:.1f}% ({c['gpu_delta']:+.1f}%)  •  "
            f"TGP: {c['tgp_a']:.1f}W → {c['tgp_b']:.1f}W ({c['tgp_delta']:+.1f}W)  •  "
            f"VRAM p95: {c['vram_a']:.1f}% → {c['vram_b']:.1f}% ({c['vram_delta']:+.1f}%)  •  "
            f"Quedas/min: {c['dips_pm_a']:.2f} → {c['dips_pm_b']:.2f} ({c['dips_pm_delta']:+.2f}/min)"
        )

    def _on_profiler_switch(self, sw: Gtk.Switch, _pspec: Any) -> None:
        if not self._suppress_prof and self._on_toggle_profiler:
            self._on_toggle_profiler(sw.get_active())

    def _on_analyze_clicked(self, _btn: Gtk.Button) -> None:
        if self._last_report and self._on_analyze_report:
            self._on_analyze_report(self._last_report)

    def update_profiler_ui(
        self,
        llm_ready: bool,
        llm_reason: str,
        enabled: bool,
        live_status: str,
        report: Optional[ProfilerReport],
    ) -> None:
        self._suppress_prof = True
        self.prof_switch.set_sensitive(llm_ready)
        self.prof_switch.set_active(enabled if llm_ready else False)
        self._suppress_prof = False

        if not llm_ready:
            self.prof_pill.set_text("Bloqueado (sem API LLM)")
            self.prof_pill.remove_css_class("ms-pill-ok")
            self.prof_pill.add_css_class("ms-pill-warn")
            self.prof_desc_lbl.set_text(
                f"Funcionalidade desativada: {llm_reason} Configure na aba IA Otimizador para liberar o Stutter Profiler."
            )
            self.prof_config_btn.set_visible(True)
            self.prof_analyze_btn.set_visible(False)
            return

        self.prof_config_btn.set_visible(False)
        if report is not None:
            self._last_report = report
        if self._last_report is not None:
            r = self._last_report
            top_cause = max(r.cause_counts.items(), key=lambda kv: kv[1])[0] if r.cause_counts else "Estável"
            self.prof_pill.set_text(f"Relatório pronto • {len(r.dips)} queda(s)")
            self.prof_pill.remove_css_class("ms-pill-warn")
            self.prof_pill.add_css_class("ms-pill-ok")
            self.prof_desc_lbl.set_text(
                f"Última sessão ({r.game_name}, {r.duration_s:.0f}s): GPU média {r.gpu_avg_pct:.1f}% • "
                f"TGP {r.tgp_avg_w:.1f}W • VRAM p95 {r.vram_p95_pct:.1f}% • Principal causa: {top_cause}."
            )
            self.prof_analyze_btn.set_visible(True)
        else:
            self.prof_pill.set_text(f"Pronto ({llm_reason})" if enabled else "Desligado")
            self.prof_pill.remove_css_class("ms-pill-warn")
            self.prof_pill.add_css_class("ms-pill-ok" if enabled else "ms-pill-muted")
            self.prof_desc_lbl.set_text(
                f"{live_status}. Ao jogar e fechar o jogo, o Mod Sense classifica quedas GPU/VRAM/CPU para análise na IA."
                if enabled
                else "Stutter Profiler desligado pelo usuário."
            )
            self.prof_analyze_btn.set_visible(False)
