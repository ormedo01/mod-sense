"""Power mode selector (Eco / Balanced / Performance) & safety-enforced Fan Curve editor."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, Gtk

from mod_sense.config import (
    DEFAULT_CPU_POWER,
    DEFAULT_CURVES,
    FAILSAFE_MAX_CPU_C,
    FAILSAFE_MAX_GPU_C,
    FAILSAFE_MIN_CPU_C,
    FAILSAFE_MIN_GPU_C,
    FAN_CURVE_STEPS,
    POWER_MODES,
    clamp_fan_curve,
    export_profile_bundle,
    import_profile_bundle,
)
from mod_sense.core.cpu_power import (
    EPP_LABELS,
    CpuPowerController,
    clamp_cpu_power_cfg,
)
from mod_sense.core.power_fan import (
    FanCurveController,
    apply_power_mode,
    get_battery_health_state,
    get_current_platform_profile,
    get_dynamic_boost_state,
    install_passwordless_permissions,
    recover_dynamic_boost,
    set_battery_limiter,
    set_usb_charging,
)
from mod_sense.core.tray import is_autostart_enabled, set_autostart_enabled
from mod_sense.core.widget_bridge import install_gnome_extension, install_kde_plasmoid
from mod_sense.ui.charts import FanCurveChartWidget


class PowerFanPage(Gtk.ScrolledWindow):
    def __init__(
        self,
        cfg: dict[str, Any],
        on_save_cfg: Callable[[], None],
        fan_controller: FanCurveController,
        toast_fn: Callable[[str], None],
        on_quit_app: Callable[[], None] | None = None,
        on_mode_changed: Callable[[str], None] | None = None,
        on_autostart_changed: Callable[[bool], None] | None = None,
        cpu_power_ctrl: CpuPowerController | None = None,
        on_profile_imported: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.on_save_cfg = on_save_cfg
        self.fan_ctrl = fan_controller
        self.cpu_power_ctrl = cpu_power_ctrl or CpuPowerController()
        self.toast = toast_fn
        self.on_quit_app = on_quit_app
        self.on_mode_changed = on_mode_changed
        self.on_autostart_changed = on_autostart_changed
        self.on_profile_imported = on_profile_imported
        self._editing_mode = cfg.get("power_mode", "balanced")
        self._suppress_signals = False
        self._step_scales: dict[str, Gtk.Scale] = {}
        self._step_val_labels: dict[str, Gtk.Label] = {}
        self._mode_buttons: dict[str, Gtk.ToggleButton] = {}
        self._mode_checks: dict[str, Gtk.Label] = {}
        self._curve_tab_buttons: dict[str, Gtk.ToggleButton] = {}

        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        root.set_margin_top(18)
        root.set_margin_bottom(24)
        root.set_margin_start(20)
        root.set_margin_end(20)
        self.set_child(root)

        # Header + permissions status
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        t_lbl = Gtk.Label(label="Modos de Energia & Curva Segura de Fans", xalign=0)
        t_lbl.add_css_class("ms-title")
        self.sys_status_lbl = Gtk.Label(label="Carregando estado...", xalign=0)
        self.sys_status_lbl.add_css_class("ms-muted")
        tbox.append(t_lbl)
        tbox.append(self.sys_status_lbl)
        tbox.set_hexpand(True)
        hdr.append(tbox)

        self.perm_btn = Gtk.Button(label="Ativar Controle Sem Senha")
        self.perm_btn.add_css_class("suggested-action")
        self.perm_btn.connect("clicked", self._on_enable_perms)
        hdr.append(self.perm_btn)
        root.append(hdr)

        # Power Mode Cards
        mode_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        mode_card.add_css_class("ms-card")
        m_title = Gtk.Label(label="Modo de Energia do Sistema", xalign=0)
        m_title.add_css_class("ms-section-title")
        mode_card.append(m_title)

        modes_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        modes_row.set_homogeneous(True)
        first_btn = None
        for mkey, spec in POWER_MODES.items():
            btn = Gtk.ToggleButton()
            btn.add_css_class("ms-card")
            btn.add_css_class("ms-mode-btn")
            if first_btn is not None:
                btn.set_group(first_btn)
            else:
                first_btn = btn
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lbl = Gtk.Label(label=spec["label"], xalign=0)
            lbl.add_css_class("ms-section-title")
            lbl.set_hexpand(True)
            is_cur = self.cfg.get("power_mode") == mkey
            chk = Gtk.Label(label="✓ Ativo")
            chk.add_css_class("ms-pill")
            chk.add_css_class("ms-pill-ok")
            chk.set_visible(is_cur)
            title_row.append(lbl)
            title_row.append(chk)
            sub = Gtk.Label(label=spec["subtitle"], xalign=0)
            sub.add_css_class("ms-muted")
            sub.set_wrap(True)
            inner.append(title_row)
            inner.append(sub)
            btn.set_child(inner)
            btn.set_active(is_cur)
            btn.connect("toggled", self._on_power_mode_toggled, mkey)
            modes_row.append(btn)
            self._mode_buttons[mkey] = btn
            self._mode_checks[mkey] = chk

        mode_card.append(modes_row)

        # NVIDIA Dynamic Boost Status & 1-Click Recovery row
        self.db_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.db_row.add_css_class("ms-game-row")
        self.db_status_lbl = Gtk.Label(label="Dynamic Boost GPU: verificando...", xalign=0)
        self.db_status_lbl.add_css_class("ms-muted")
        self.db_status_lbl.set_wrap(True)
        self.db_status_lbl.set_hexpand(True)
        self.db_recover_btn = Gtk.Button(label="Reativar Dynamic Boost")
        self.db_recover_btn.add_css_class("suggested-action")
        self.db_recover_btn.set_valign(Gtk.Align.CENTER)
        self.db_recover_btn.connect("clicked", self._on_recover_dynamic_boost)
        self.db_row.append(self.db_status_lbl)
        self.db_row.append(self.db_recover_btn)
        mode_card.append(self.db_row)

        root.append(mode_card)

        # Fan Curve Editor Card
        fan_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        fan_card.add_css_class("ms-card")

        top_fan = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        ft_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        ft_lbl = Gtk.Label(label="Curva de Velocidade das Ventoinhas (Piso Seguro Travado)", xalign=0)
        ft_lbl.add_css_class("ms-section-title")
        fs_lbl = Gtk.Label(
            label="Você pode ajustar cada faixa de temperatura por modo, mas o Mod Sense impede reduzir abaixo do mínimo recomendado para evitar superaquecimento.",
            xalign=0,
        )
        fs_lbl.add_css_class("ms-muted")
        fs_lbl.set_wrap(True)
        ft_box.append(ft_lbl)
        ft_box.append(fs_lbl)
        ft_box.set_hexpand(True)
        top_fan.append(ft_box)

        self.daemon_switch = Gtk.Switch()
        self.daemon_switch.set_valign(Gtk.Align.CENTER)
        self.daemon_switch.set_active(bool(self.cfg.get("fan_daemon_active", False)))
        self.daemon_switch.connect("notify::active", self._on_daemon_toggled)
        sw_lbl = Gtk.Label(label="Curva Ativa Agora")
        sw_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sw_box.append(sw_lbl)
        sw_box.append(self.daemon_switch)
        top_fan.append(sw_box)
        fan_card.append(top_fan)

        hyst_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        hyst_lbl = Gtk.Label(
            label="Histerese de fans (aguarda ~5s ao subir e 3°C de folga ao baixar para evitar aceleração brusca)",
            xalign=0,
        )
        hyst_lbl.add_css_class("ms-muted")
        hyst_lbl.set_wrap(True)
        hyst_lbl.set_hexpand(True)
        self.hyst_switch = Gtk.Switch()
        self.hyst_switch.set_valign(Gtk.Align.CENTER)
        self.hyst_switch.set_active(bool(self.cfg.get("fan_hysteresis", True)))
        self.hyst_switch.connect("notify::active", self._on_hysteresis_toggled)
        hyst_row.append(hyst_lbl)
        hyst_row.append(self.hyst_switch)
        fan_card.append(hyst_row)

        sensor_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        sensor_lbl = Gtk.Label(
            label="Sensor da Curva (suavizado evita picos momentâneos de 1s; máximo reage instantaneamente)",
            xalign=0,
        )
        sensor_lbl.add_css_class("ms-muted")
        sensor_lbl.set_wrap(True)
        sensor_lbl.set_hexpand(True)
        self._sensor_keys = ["smoothed", "max", "gpu_priority"]
        self.fan_sensor_combo = Gtk.DropDown.new_from_strings(
            [
                "Média suavizada 6s (Menos ruído)",
                "Máximo instantâneo (CPU/GPU)",
                "Priorizar GPU (CPU >=84°C)",
            ]
        )
        cur_sm = str(self.cfg.get("fan_sensor_mode", "smoothed"))
        self.fan_sensor_combo.set_selected(
            self._sensor_keys.index(cur_sm) if cur_sm in self._sensor_keys else 0
        )
        self.fan_sensor_combo.connect("notify::selected", self._on_sensor_mode_changed)
        sensor_row.append(sensor_lbl)
        sensor_row.append(self.fan_sensor_combo)
        fan_card.append(sensor_row)

        # Mode selector for editing per-mode curve
        tab_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        edit_lbl = Gtk.Label(label="Editando curva do modo:", xalign=0)
        edit_lbl.add_css_class("ms-muted")
        tab_box.append(edit_lbl)
        first_tab = None
        for mkey, spec in POWER_MODES.items():
            tb = Gtk.ToggleButton(label=spec["label"])
            if first_tab is not None:
                tb.set_group(first_tab)
            else:
                first_tab = tb
            tb.set_active(self._editing_mode == mkey)
            tb.connect("toggled", self._on_edit_curve_tab, mkey)
            tab_box.append(tb)
            self._curve_tab_buttons[mkey] = tb

        restore_btn = Gtk.Button(label="Restaurar Padrão Recomendado")
        restore_btn.set_halign(Gtk.Align.END)
        restore_btn.set_hexpand(True)
        restore_btn.connect("clicked", self._on_restore_default_curve)
        tab_box.append(restore_btn)
        fan_card.append(tab_box)

        # Curve Plot
        self.curve_chart = FanCurveChartWidget()
        fan_card.append(self.curve_chart)

        # Sliders per temperature range
        sliders_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for step in FAN_CURVE_STEPS:
            sid = step["id"]
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            lbl = Gtk.Label(label=step["label"], xalign=0)
            lbl.set_size_request(210, -1)

            min_badge = Gtk.Label(label=f"Mín: {step['min_pct']}%")
            min_badge.add_css_class("ms-pill")
            min_badge.add_css_class("ms-pill-ok")
            min_badge.set_size_request(78, -1)

            adj = Gtk.Adjustment(value=step["min_pct"], lower=step["min_pct"], upper=step["max_pct"], step_increment=1, page_increment=5)
            scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj)
            scale.set_digits(0)
            scale.set_hexpand(True)
            # Remove GTK4 internal scroll controller so mouse-wheel scrolling the page never drags fan sliders to 99%
            ctrls = scale.observe_controllers()
            for idx_c in range(ctrls.get_n_items()):
                ctrl = ctrls.get_item(idx_c)
                if isinstance(ctrl, Gtk.EventControllerScroll):
                    scale.remove_controller(ctrl)
            scale.connect("value-changed", self._on_step_changed, sid)

            v_lbl = Gtk.Label(label=f"{step['min_pct']}%", xalign=1)
            v_lbl.set_size_request(52, -1)
            v_lbl.add_css_class("ms-kpi")

            row.append(lbl)
            row.append(min_badge)
            row.append(scale)
            row.append(v_lbl)
            sliders_box.append(row)
            self._step_scales[sid] = scale
            self._step_val_labels[sid] = v_lbl

        fan_card.append(sliders_box)

        # Failsafe thermal thresholds
        fs_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        fs_info = Gtk.Label(
            label="Fail-safe automático (entrega para EC Auto 0,0 acima destes tetos):",
            xalign=0,
        )
        fs_info.add_css_class("ms-muted")
        fs_info.set_hexpand(True)

        self.fs_cpu_spin = Gtk.SpinButton.new_with_range(FAILSAFE_MIN_CPU_C, FAILSAFE_MAX_CPU_C, 1)
        self.fs_gpu_spin = Gtk.SpinButton.new_with_range(FAILSAFE_MIN_GPU_C, FAILSAFE_MAX_GPU_C, 1)
        self.fs_cpu_spin.connect("value-changed", self._on_failsafe_changed)
        self.fs_gpu_spin.connect("value-changed", self._on_failsafe_changed)

        fs_box.append(fs_info)
        fs_box.append(Gtk.Label(label="CPU máx (°C):"))
        fs_box.append(self.fs_cpu_spin)
        fs_box.append(Gtk.Label(label="GPU máx (°C):"))
        fs_box.append(self.fs_gpu_spin)
        fan_card.append(fs_box)

        root.append(fan_card)

        # CPU TDP (Watts) & Clock / Boost / EPP Control Card
        self._build_cpu_power_card(root)

        # Battery Health & AC/Battery Auto-Profile Card
        bat_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        bat_card.add_css_class("ms-card")
        b_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        b_title = Gtk.Label(label="Saúde da Bateria & Automação Tomada × Bateria", xalign=0)
        b_title.add_css_class("ms-section-title")
        b_title.set_hexpand(True)
        self.ac_bat_pill = Gtk.Label(label="Verificando energia...")
        self.ac_bat_pill.add_css_class("ms-pill")
        b_hdr.append(b_title)
        b_hdr.append(self.ac_bat_pill)
        bat_card.append(b_hdr)

        # Auto Game Mode + Start Always Balanced + Autostart (top of Automation section)
        ag_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        ag_lbl = Gtk.Label(
            label="Auto Game Mode (aplica o modo definido na aba Jogos ao abrir e restaura Balanceado ao fechar)",
            xalign=0,
        )
        ag_lbl.set_wrap(True)
        ag_lbl.set_hexpand(True)
        self.auto_game_sw = Gtk.Switch()
        self.auto_game_sw.set_active(bool(self.cfg.get("auto_game_mode", True)))
        self.auto_game_sw.connect("notify::active", self._on_auto_game_toggled)
        ag_row.append(ag_lbl)
        ag_row.append(self.auto_game_sw)
        bat_card.append(ag_row)

        ab_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        ab_lbl = Gtk.Label(
            label="Iniciar sempre no modo Balanceado ao abrir o Mod Sense",
            xalign=0,
        )
        ab_lbl.set_wrap(True)
        ab_lbl.set_hexpand(True)
        self.always_balanced_sw = Gtk.Switch()
        self.always_balanced_sw.set_active(bool(self.cfg.get("always_start_balanced", True)))
        self.always_balanced_sw.connect("notify::active", self._on_always_balanced_toggled)
        ab_row.append(ab_lbl)
        ab_row.append(self.always_balanced_sw)
        bat_card.append(ab_row)

        tr_row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        tr_lbl2 = Gtk.Label(label="Iniciar Mod Sense com o sistema (minimizado na bandeja)", xalign=0)
        tr_lbl2.set_hexpand(True)
        self.autostart_sw = Gtk.Switch()
        self.autostart_sw.set_active(is_autostart_enabled())
        self.autostart_sw.connect("notify::active", self._on_autostart_toggled)
        tr_row2.append(tr_lbl2)
        tr_row2.append(self.autostart_sw)
        bat_card.append(tr_row2)

        # Auto AC/BAT switch + mode selectors
        auto_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        auto_lbl = Gtk.Label(label="Trocar modo automaticamente ao conectar/desconectar carregador", xalign=0)
        auto_lbl.set_hexpand(True)
        self.auto_ac_sw = Gtk.Switch()
        self.auto_ac_sw.set_active(bool(self.cfg.get("auto_ac_bat", False)))
        self.auto_ac_sw.connect("notify::active", self._on_ac_bat_changed)
        auto_row.append(auto_lbl)
        auto_row.append(self.auto_ac_sw)
        bat_card.append(auto_row)

        self._mode_keys = list(POWER_MODES.keys())
        ac_bat_pickers = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.ac_combo = Gtk.DropDown.new_from_strings([POWER_MODES[k]["label"] for k in self._mode_keys])
        ac_mode = self.cfg.get("ac_power_mode", "balanced")
        self.ac_combo.set_selected(self._mode_keys.index(ac_mode) if ac_mode in self._mode_keys else 1)
        self.ac_combo.connect("notify::selected", self._on_ac_bat_changed)

        self.bat_combo = Gtk.DropDown.new_from_strings([POWER_MODES[k]["label"] for k in self._mode_keys])
        bat_mode = self.cfg.get("bat_power_mode", "eco")
        self.bat_combo.set_selected(self._mode_keys.index(bat_mode) if bat_mode in self._mode_keys else 0)
        self.bat_combo.connect("notify::selected", self._on_ac_bat_changed)

        ac_bat_pickers.append(Gtk.Label(label="Na Tomada:"))
        ac_bat_pickers.append(self.ac_combo)
        ac_bat_pickers.append(Gtk.Label(label="Na Bateria:"))
        ac_bat_pickers.append(self.bat_combo)
        bat_card.append(ac_bat_pickers)

        # Linuwu-Sense Battery Limiter (80%) & USB Charging
        self.limiter_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lim_lbl = Gtk.Label(label="Limitar carga da bateria em 80% (preserva vida útil da bateria)", xalign=0)
        lim_lbl.set_hexpand(True)
        self.limiter_sw = Gtk.Switch()
        self.limiter_sw.connect("notify::active", self._on_limiter_toggled)
        self.limiter_row.append(lim_lbl)
        self.limiter_row.append(self.limiter_sw)
        bat_card.append(self.limiter_row)

        self.usb_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        usb_lbl = Gtk.Label(label="Carregamento USB com notebook desligado (USB Charging)", xalign=0)
        usb_lbl.set_hexpand(True)
        self._usb_vals = [0, 10, 20, 30]
        self.usb_combo = Gtk.DropDown.new_from_strings(["Desativado (0%)", "Até 10%", "Até 20%", "Até 30%"])
        self.usb_combo.connect("notify::selected", self._on_usb_changed)
        self.usb_row.append(usb_lbl)
        self.usb_row.append(self.usb_combo)
        bat_card.append(self.usb_row)
        root.append(bat_card)

        # System Tray & Autostart Card
        tray_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        tray_card.add_css_class("ms-card")
        tr_hdr = Gtk.Label(label="Segundo Plano, Bandeja (System Tray) & Autostart", xalign=0)
        tr_hdr.add_css_class("ms-section-title")
        tray_card.append(tr_hdr)

        tr_row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        tr_lbl1 = Gtk.Label(label="Minimizar para a bandeja ao fechar a janela (mantém curva de fans ativa)", xalign=0)
        tr_lbl1.set_hexpand(True)
        self.tray_sw = Gtk.Switch()
        self.tray_sw.set_active(bool(self.cfg.get("minimize_to_tray", True)))
        self.tray_sw.connect("notify::active", self._on_tray_toggled)
        tr_row1.append(tr_lbl1)
        tr_row1.append(self.tray_sw)
        tray_card.append(tr_row1)

        inhibit_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        inhibit_lbl = Gtk.Label(
            label="Gaming Focus: impedir suspensão e bloqueio de tela enquanto houver jogo ativo",
            xalign=0,
        )
        inhibit_lbl.set_wrap(True)
        inhibit_lbl.set_hexpand(True)
        self.inhibit_sw = Gtk.Switch()
        self.inhibit_sw.set_active(bool(self.cfg.get("inhibit_suspend_in_game", True)))
        self.inhibit_sw.connect("notify::active", self._on_inhibit_toggled)
        inhibit_row.append(inhibit_lbl)
        inhibit_row.append(self.inhibit_sw)
        tray_card.append(inhibit_row)

        prio_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        prio_lbl = Gtk.Label(
            label="Priorizar processo do jogo automaticamente (CPU nice -4 e I/O Best-Effort)",
            xalign=0,
        )
        prio_lbl.set_wrap(True)
        prio_lbl.set_hexpand(True)
        self.prio_sw = Gtk.Switch()
        self.prio_sw.set_active(bool(self.cfg.get("prioritize_game_process", True)))
        self.prio_sw.connect("notify::active", self._on_prio_toggled)
        prio_row.append(prio_lbl)
        prio_row.append(self.prio_sw)
        tray_card.append(prio_row)

        backup_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        backup_lbl = Gtk.Label(
            label="Backup completo de perfis, curvas de fans, TDP e ajustes por jogo (.json, sem chaves de API):",
            xalign=0,
        )
        backup_lbl.add_css_class("ms-muted")
        backup_lbl.set_wrap(True)
        backup_lbl.set_hexpand(True)
        export_btn = Gtk.Button(label="Exportar Perfil (.json)")
        export_btn.connect("clicked", self._on_export_profile)
        import_btn = Gtk.Button(label="Importar Perfil (.json)")
        import_btn.connect("clicked", self._on_import_profile)
        backup_row.append(backup_lbl)
        backup_row.append(export_btn)
        backup_row.append(import_btn)
        tray_card.append(backup_row)

        widgets_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        widgets_lbl = Gtk.Label(
            label="Widgets para Área de Trabalho (KDE Plasma 6, GNOME e Widget Flutuante para COSMIC/Wayland):",
            xalign=0,
        )
        widgets_lbl.add_css_class("ms-muted")
        widgets_lbl.set_wrap(True)
        widgets_lbl.set_hexpand(True)
        hud_btn = Gtk.Button(label="Abrir Widget Flutuante")
        hud_btn.add_css_class("suggested-action")
        hud_btn.connect("clicked", self._on_open_desktop_widget)
        osd_btn = Gtk.Button(label="Benchmark OSD")
        osd_btn.set_tooltip_text("Abre a janela compacta de benchmark em tempo real (estilo Afterburner/RTSS)")
        osd_btn.connect("clicked", self._on_open_desktop_osd)
        kde_btn = Gtk.Button(label="Instalar KDE Plasma")
        kde_btn.connect("clicked", self._on_install_kde_widget)
        gnome_btn = Gtk.Button(label="Instalar GNOME")
        gnome_btn.connect("clicked", self._on_install_gnome_widget)
        widgets_row.append(widgets_lbl)
        widgets_row.append(hud_btn)
        widgets_row.append(osd_btn)
        widgets_row.append(kde_btn)
        widgets_row.append(gnome_btn)
        tray_card.append(widgets_row)

        quit_btn = Gtk.Button(label="Sair Completamente")
        quit_btn.add_css_class("destructive-action")
        quit_btn.connect("clicked", lambda *_: self.on_quit_app and self.on_quit_app())
        tray_card.append(quit_btn)
        root.append(tray_card)

        self._load_curve_into_widgets()
        self._load_cpu_power_into_widgets()
        self.refresh_status()

    def _strip_scale_scroll(self, scale: Gtk.Scale) -> None:
        ctrls = scale.observe_controllers()
        for idx_c in range(ctrls.get_n_items()):
            ctrl = ctrls.get_item(idx_c)
            if isinstance(ctrl, Gtk.EventControllerScroll):
                scale.remove_controller(ctrl)

    def _build_cpu_power_card(self, root: Gtk.Box) -> None:
        prof = self.cpu_power_ctrl.profile
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.add_css_class("ms-card")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tbox.set_hexpand(True)
        t_lbl = Gtk.Label(label="Limite de Potência (Watts) & Clock da CPU", xalign=0)
        t_lbl.add_css_class("ms-section-title")
        self.cpu_title_lbl = t_lbl
        s_lbl = Gtk.Label(
            label=f"{prof.model_name}  •  Classe: {prof.cpu_class}  •  Faixa segura: {prof.min_w}W–{prof.max_w}W",
            xalign=0,
        )
        s_lbl.add_css_class("ms-muted")
        s_lbl.set_wrap(True)
        self.cpu_sub_lbl = s_lbl
        tbox.append(t_lbl)
        tbox.append(s_lbl)

        self.cpu_backend_pill = Gtk.Label(label=prof.watt_backend_label)
        self.cpu_backend_pill.add_css_class("ms-pill")
        self.cpu_backend_pill.add_css_class("ms-pill-ok" if prof.supports_watts else "ms-pill-warn")
        self.cpu_backend_pill.set_valign(Gtk.Align.CENTER)

        sw_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sw_box.append(Gtk.Label(label="Ativar neste modo"))
        self.cpu_lim_sw = Gtk.Switch()
        self.cpu_lim_sw.set_valign(Gtk.Align.CENTER)
        self.cpu_lim_sw.connect("notify::active", self._on_cpu_power_changed)
        sw_box.append(self.cpu_lim_sw)

        hdr.append(tbox)
        hdr.append(self.cpu_backend_pill)
        hdr.append(sw_box)
        card.append(hdr)

        # Quick presets + Apply button
        preset_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        p_lbl = Gtk.Label(label="Presets rápidos:", xalign=0)
        p_lbl.add_css_class("ms-muted")
        preset_row.append(p_lbl)

        w_quiet = max(prof.min_w, min(prof.max_w, int(round(prof.default_w * 0.65))))
        w_gamer = max(prof.min_w, min(prof.max_w, int(round(prof.default_w * 0.92))))
        w_max = prof.max_w
        for pname, pkey in [
            (f"Silencioso ({w_quiet}W)", "quiet"),
            (f"Gamer Equilibrado ({w_gamer}W)", "gamer"),
            (f"Máximo ({w_max}W)", "max"),
        ]:
            pb = Gtk.Button(label=pname)
            pb.connect("clicked", self._on_cpu_preset_clicked, pkey)
            preset_row.append(pb)

        self.cpu_copy_all_btn = Gtk.Button(label="Copiar p/ Todos os Modos")
        self.cpu_copy_all_btn.set_tooltip_text("Copia estes limites de Watts, Clock, Boost e EPP para Eco, Balanceado e Performance")
        self.cpu_copy_all_btn.set_halign(Gtk.Align.END)
        self.cpu_copy_all_btn.set_hexpand(True)
        self.cpu_copy_all_btn.connect("clicked", self._on_copy_cpu_to_all_modes)
        preset_row.append(self.cpu_copy_all_btn)

        self.cpu_apply_btn = Gtk.Button(label="Aplicar na CPU Agora")
        self.cpu_apply_btn.add_css_class("suggested-action")
        self.cpu_apply_btn.connect("clicked", self._on_apply_cpu_now)
        preset_row.append(self.cpu_apply_btn)
        card.append(preset_row)

        if prof.watt_backend == "ryzenadj_missing":
            hint = Gtk.Label(
                label="Dica AMD Ryzen: instale 'ryzenadj' (ex.: paru -S ryzenadj) para limitar Watts exatos no SMU. Os controles de Teto de Clock, Boost e EPP abaixo já funcionam nativamente agora.",
                xalign=0,
            )
            hint.add_css_class("ms-muted")
            hint.set_wrap(True)
            card.append(hint)

        # Watts slider (Intel RAPL / AMD ryzenadj)
        w_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        w_lbl = Gtk.Label(label="Limite de Potência (TDP)", xalign=0)
        w_lbl.set_size_request(210, -1)
        w_adj = Gtk.Adjustment(value=prof.default_w, lower=prof.min_w, upper=prof.max_w, step_increment=1, page_increment=5)
        self.cpu_watts_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=w_adj)
        self.cpu_watts_scale.set_digits(0)
        self.cpu_watts_scale.set_hexpand(True)
        self.cpu_watts_scale.set_sensitive(prof.supports_watts)
        self._strip_scale_scroll(self.cpu_watts_scale)
        self.cpu_watts_scale.connect("value-changed", self._on_cpu_power_changed)
        self.cpu_watts_val = Gtk.Label(label=f"{prof.default_w} W", xalign=1)
        self.cpu_watts_val.set_size_request(68, -1)
        self.cpu_watts_val.add_css_class("ms-kpi")
        w_row.append(w_lbl)
        w_row.append(self.cpu_watts_scale)
        w_row.append(self.cpu_watts_val)
        card.append(w_row)

        # AMD Tctl Temp Ceiling (only shown when ryzenadj is available)
        self.cpu_tctl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        tctl_lbl = Gtk.Label(label="Teto Térmico SMU (AMD)", xalign=0)
        tctl_lbl.set_size_request(210, -1)
        tctl_adj = Gtk.Adjustment(value=85, lower=70, upper=95, step_increment=1, page_increment=5)
        self.cpu_tctl_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=tctl_adj)
        self.cpu_tctl_scale.set_digits(0)
        self.cpu_tctl_scale.set_hexpand(True)
        self._strip_scale_scroll(self.cpu_tctl_scale)
        self.cpu_tctl_scale.connect("value-changed", self._on_cpu_power_changed)
        self.cpu_tctl_val = Gtk.Label(label="85 °C", xalign=1)
        self.cpu_tctl_val.set_size_request(68, -1)
        self.cpu_tctl_val.add_css_class("ms-kpi")
        self.cpu_tctl_row.append(tctl_lbl)
        self.cpu_tctl_row.append(self.cpu_tctl_scale)
        self.cpu_tctl_row.append(self.cpu_tctl_val)
        self.cpu_tctl_row.set_visible(prof.watt_backend == "ryzenadj")
        card.append(self.cpu_tctl_row)

        # Universal Clock Ceiling slider (0 = Auto/Max, else MHz)
        clk_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        clk_lbl = Gtk.Label(label="Teto de Clock Máx (Universal)", xalign=0)
        clk_lbl.set_size_request(210, -1)
        clk_low = max(1200, int(prof.min_mhz // 100) * 100)
        clk_high = max(clk_low + 400, int((prof.max_mhz + 99) // 100) * 100)
        # Slider uses max value as "Sem limite" (0 in config) so dragging right = unlimited
        self._clk_unlimited_val = clk_high
        clk_adj = Gtk.Adjustment(value=clk_high, lower=clk_low, upper=clk_high, step_increment=100, page_increment=200)
        self.cpu_clk_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=clk_adj)
        self.cpu_clk_scale.set_digits(0)
        self.cpu_clk_scale.set_hexpand(True)
        self._strip_scale_scroll(self.cpu_clk_scale)
        self.cpu_clk_scale.connect("value-changed", self._on_cpu_power_changed)
        self.cpu_clk_val = Gtk.Label(label="Auto", xalign=1)
        self.cpu_clk_val.set_size_request(86, -1)
        self.cpu_clk_val.add_css_class("ms-kpi")
        clk_row.append(clk_lbl)
        clk_row.append(self.cpu_clk_scale)
        clk_row.append(self.cpu_clk_val)
        card.append(clk_row)

        # Boost switch + EPP selector row
        be_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.cpu_boost_sw = Gtk.Switch()
        self.cpu_boost_sw.set_valign(Gtk.Align.CENTER)
        self.cpu_boost_sw.set_active(prof.boost_enabled)
        self.cpu_boost_sw.set_sensitive(prof.has_boost)
        self.cpu_boost_sw.connect("notify::active", self._on_cpu_power_changed)

        self._epp_keys = ["default", *[e for e in prof.available_epps if e != "default"]]
        self.cpu_epp_combo = Gtk.DropDown.new_from_strings([EPP_LABELS.get(k, k) for k in self._epp_keys])
        self.cpu_epp_combo.set_sensitive(len(self._epp_keys) > 1)
        self.cpu_epp_combo.connect("notify::selected", self._on_cpu_power_changed)

        be_row.append(Gtk.Label(label="Turbo Boost da CPU:"))
        be_row.append(self.cpu_boost_sw)
        epp_lbl = Gtk.Label(label="Perfil EPP:")
        epp_lbl.set_margin_start(14)
        be_row.append(epp_lbl)
        be_row.append(self.cpu_epp_combo)
        card.append(be_row)

        root.append(card)

    def _get_mode_cpu_cfg(self, mode_key: str) -> dict[str, Any]:
        all_cpu = self.cfg.setdefault("cpu_power", {})
        raw = all_cpu.get(mode_key) or DEFAULT_CPU_POWER.get(mode_key, {})
        clean = clamp_cpu_power_cfg(raw, self.cpu_power_ctrl.profile)
        all_cpu[mode_key] = clean
        return clean

    def _load_cpu_power_into_widgets(self) -> None:
        self._suppress_signals = True
        mode_lbl = POWER_MODES.get(self._editing_mode, {}).get("label", self._editing_mode)
        self.cpu_title_lbl.set_text(f"Limite de Potência (Watts) & Clock da CPU — Editando: {mode_lbl}")
        c = self._get_mode_cpu_cfg(self._editing_mode)
        self.cpu_lim_sw.set_active(bool(c["enabled"]))
        self.cpu_watts_scale.set_value(c["tdp_watts"])
        self.cpu_watts_val.set_text(f"{c['tdp_watts']} W")
        self.cpu_tctl_scale.set_value(c["tctl_temp_c"])
        self.cpu_tctl_val.set_text(f"{c['tctl_temp_c']} °C")
        clk = int(c["max_clock_mhz"])
        if clk <= 0 or clk >= self._clk_unlimited_val:
            self.cpu_clk_scale.set_value(self._clk_unlimited_val)
            self.cpu_clk_val.set_text("Auto")
        else:
            self.cpu_clk_scale.set_value(clk)
            self.cpu_clk_val.set_text(f"{clk} MHz")
        self.cpu_boost_sw.set_active(bool(c["boost_enabled"]))
        epp = c["epp"]
        self.cpu_epp_combo.set_selected(self._epp_keys.index(epp) if epp in self._epp_keys else 0)
        self._suppress_signals = False

    def _on_cpu_preset_clicked(self, _btn: Gtk.Button, preset_key: str) -> None:
        prof = self.cpu_power_ctrl.profile
        if preset_key == "quiet":
            w = max(prof.min_w, min(prof.max_w, int(round(prof.default_w * 0.65))))
            clk = 0 if prof.supports_watts else max(2200, int((prof.max_mhz * 0.62) // 100) * 100)
            new_c = {"enabled": True, "tdp_watts": w, "tctl_temp_c": 78, "max_clock_mhz": clk, "boost_enabled": False, "epp": "balance_power"}
        elif preset_key == "gamer":
            w = max(prof.min_w, min(prof.max_w, int(round(prof.default_w * 0.92))))
            clk = 0 if prof.supports_watts else max(3000, int((prof.max_mhz * 0.78) // 100) * 100)
            new_c = {"enabled": True, "tdp_watts": w, "tctl_temp_c": 82, "max_clock_mhz": clk, "boost_enabled": True, "epp": "balance_performance"}
        else:
            new_c = {"enabled": True, "tdp_watts": prof.max_w, "tctl_temp_c": 90, "max_clock_mhz": 0, "boost_enabled": True, "epp": "performance"}

        self.cfg.setdefault("cpu_power", {})[self._editing_mode] = clamp_cpu_power_cfg(new_c, prof)
        self._load_cpu_power_into_widgets()
        self.on_save_cfg()
        if self._editing_mode == self.cfg.get("power_mode"):
            ok, msg = self.cpu_power_ctrl.update_settings(self.cfg["cpu_power"][self._editing_mode], apply_now=True, allow_pkexec=True)
            self.toast(msg)
        else:
            self.toast(f"Preset salvo para o modo {POWER_MODES[self._editing_mode]['label']}.")

    def _on_cpu_power_changed(self, *_args: Any) -> None:
        if self._suppress_signals:
            return
        w = int(round(self.cpu_watts_scale.get_value()))
        tctl = int(round(self.cpu_tctl_scale.get_value()))
        raw_clk = int(round(self.cpu_clk_scale.get_value() / 100.0)) * 100
        clk = 0 if raw_clk >= self._clk_unlimited_val else raw_clk
        epp_i = self.cpu_epp_combo.get_selected()
        epp = self._epp_keys[epp_i] if 0 <= epp_i < len(self._epp_keys) else "default"

        self.cpu_watts_val.set_text(f"{w} W")
        self.cpu_tctl_val.set_text(f"{tctl} °C")
        self.cpu_clk_val.set_text("Auto" if clk == 0 else f"{clk} MHz")

        new_c = clamp_cpu_power_cfg(
            {
                "enabled": self.cpu_lim_sw.get_active(),
                "tdp_watts": w,
                "tctl_temp_c": tctl,
                "max_clock_mhz": clk,
                "boost_enabled": self.cpu_boost_sw.get_active(),
                "epp": epp,
            },
            self.cpu_power_ctrl.profile,
        )
        self.cfg.setdefault("cpu_power", {})[self._editing_mode] = new_c
        self.on_save_cfg()
        if self._editing_mode == self.cfg.get("power_mode"):
            self.cpu_power_ctrl.update_settings(new_c, apply_now=True, allow_pkexec=False)

    def _on_apply_cpu_now(self, _btn: Gtk.Button) -> None:
        c = self._get_mode_cpu_cfg(self._editing_mode)
        c["enabled"] = True
        self._load_cpu_power_into_widgets()
        self.on_save_cfg()
        ok, msg = self.cpu_power_ctrl.update_settings(c, apply_now=True, allow_pkexec=True)
        self.toast(msg)

    def _on_copy_cpu_to_all_modes(self, _btn: Gtk.Button) -> None:
        cur = self._get_mode_cpu_cfg(self._editing_mode)
        all_cpu = self.cfg.setdefault("cpu_power", {})
        for mkey in POWER_MODES:
            all_cpu[mkey] = clamp_cpu_power_cfg(dict(cur), self.cpu_power_ctrl.profile)
        self._load_cpu_power_into_widgets()
        self.on_save_cfg()
        active_mode = self.cfg.get("power_mode", "balanced")
        self.cpu_power_ctrl.update_settings(all_cpu[active_mode], apply_now=True, allow_pkexec=True)
        self.toast("Configuração de CPU replicada para Eco, Balanceado e Performance.")

    def refresh_status(self) -> None:
        backend = self.fan_ctrl.refresh_backend()
        prof = get_current_platform_profile()
        writable = backend.get("writable", False)
        self.sys_status_lbl.set_text(
            f"Perfil ACPI atual: {prof}  •  Controlador de fans: {backend['label']} "
            f"({'gravável' if writable else 'somente leitura / requer permissão'})"
        )
        self.perm_btn.set_visible(not writable or backend["kind"] == "linuwu_sense")

        db = get_dynamic_boost_state()
        if db.get("has_nvidia") and db.get("service_exists"):
            self.db_row.set_visible(True)
            en_w = db.get("enforced_w")
            max_w = db.get("max_w")
            def_w = db.get("default_w")
            tgp_str = (
                f"{en_w:.0f} W (máx {max_w:.0f} W)"
                if (en_w is not None and max_w is not None)
                else (f"{def_w:.0f} W" if def_w is not None else "N/D")
            )
            if db.get("active"):
                self.db_status_lbl.set_text(
                    f"Dynamic Boost (nvidia-powerd): Ativo • TGP atual: {tgp_str} • Perfil ACPI: {db.get('platform_profile')}"
                )
                self.db_recover_btn.set_label("Reiniciar")
                self.db_recover_btn.remove_css_class("suggested-action")
            else:
                reason = "start-limit-hit / falhou" if db.get("failed") else "parado"
                self.db_status_lbl.set_text(
                    f"Dynamic Boost (nvidia-powerd): Inativo ({reason}) — TGP travado em {tgp_str}. Clique para liberar até {max_w or 75:.0f} W."
                )
                self.db_recover_btn.set_label("Reativar Dynamic Boost")
                self.db_recover_btn.add_css_class("suggested-action")
        else:
            self.db_row.set_visible(False)

        bh = get_battery_health_state()
        self._suppress_signals = True
        ac = bh["ac_online"]
        bp = bh["battery_pct"]
        if ac is True:
            self.ac_bat_pill.set_text(f"Na Tomada ({bp}%)" if bp is not None else "Na Tomada (AC)")
        elif ac is False:
            self.ac_bat_pill.set_text(f"Na Bateria ({bp}%)" if bp is not None else "Na Bateria")
        else:
            self.ac_bat_pill.set_text("Energia AC/BAT N/D")
        self.limiter_row.set_visible(bh["has_limiter"])
        if bh["has_limiter"]:
            self.limiter_sw.set_active(bool(bh["limiter_enabled"]))
        self.usb_row.set_visible(bh["has_usb_charging"])
        if bh["has_usb_charging"]:
            uv = bh["usb_charging_pct"]
            self.usb_combo.set_selected(self._usb_vals.index(uv) if uv in self._usb_vals else 0)
        self._suppress_signals = False

    def _on_ac_bat_changed(self, *_args: Any) -> None:
        if self._suppress_signals:
            return
        self.cfg["auto_ac_bat"] = self.auto_ac_sw.get_active()
        ac_i = self.ac_combo.get_selected()
        bat_i = self.bat_combo.get_selected()
        if 0 <= ac_i < len(self._mode_keys):
            self.cfg["ac_power_mode"] = self._mode_keys[ac_i]
        if 0 <= bat_i < len(self._mode_keys):
            self.cfg["bat_power_mode"] = self._mode_keys[bat_i]
        self.on_save_cfg()

    def _on_limiter_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        ok, msg = set_battery_limiter(sw.get_active())
        self.toast(msg)
        if not ok:
            self._suppress_signals = True
            sw.set_active(not sw.get_active())
            self._suppress_signals = False

    def _on_usb_changed(self, combo: Gtk.DropDown, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        idx = combo.get_selected()
        if 0 <= idx < len(self._usb_vals):
            ok, msg = set_usb_charging(self._usb_vals[idx])
            self.toast(msg)

    def _on_tray_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        self.cfg["minimize_to_tray"] = sw.get_active()
        self.on_save_cfg()

    def sync_autostart_state(self, enabled: bool) -> None:
        self._suppress_signals = True
        self.autostart_sw.set_active(bool(enabled))
        self._suppress_signals = False

    def _on_autostart_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        ok, msg = set_autostart_enabled(sw.get_active())
        self.cfg["autostart"] = sw.get_active() if ok else not sw.get_active()
        if not ok:
            self._suppress_signals = True
            sw.set_active(not sw.get_active())
            self._suppress_signals = False
        self.on_save_cfg()
        if self.on_autostart_changed:
            self.on_autostart_changed(bool(self.cfg["autostart"]))
        self.toast(msg)

    def _on_always_balanced_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        self.cfg["always_start_balanced"] = sw.get_active()
        self.on_save_cfg()
        self.toast(
            "Mod Sense iniciará sempre em Balanceado."
            if sw.get_active()
            else "Mod Sense manterá o último perfil selecionado."
        )

    def _update_mode_check_badges(self, mode_key: str) -> None:
        for mkey, chk in self._mode_checks.items():
            chk.set_visible(mkey == mode_key)

    def sync_mode_selection(self, mode_key: str) -> None:
        self._suppress_signals = True
        if mode_key in self._mode_buttons:
            self._mode_buttons[mode_key].set_active(True)
        self._update_mode_check_badges(mode_key)
        self._editing_mode = mode_key
        if mode_key in self._curve_tab_buttons:
            self._curve_tab_buttons[mode_key].set_active(True)
        self.daemon_switch.set_active(bool(self.cfg.get("fan_daemon_active", False)))
        self._suppress_signals = False
        self._load_curve_into_widgets()
        self._load_cpu_power_into_widgets()
        self.refresh_status()

    def _on_enable_perms(self, _btn: Gtk.Button) -> None:
        ok, msg = install_passwordless_permissions()
        self.toast(msg)
        if ok:
            self.refresh_status()

    def _on_power_mode_toggled(self, btn: Gtk.ToggleButton, mode_key: str) -> None:
        if not btn.get_active() or self._suppress_signals:
            return
        self.cfg["power_mode"] = mode_key
        self._update_mode_check_badges(mode_key)
        ok, msg = apply_power_mode(mode_key, allow_pkexec=True)
        # Switch fan curve to match selected power mode
        self._editing_mode = mode_key
        self._suppress_signals = True
        if mode_key in self._curve_tab_buttons:
            self._curve_tab_buttons[mode_key].set_active(True)
        self._suppress_signals = False
        self._load_curve_into_widgets()
        self._load_cpu_power_into_widgets()
        self._push_curve_to_daemon()
        self.cpu_power_ctrl.update_settings(self._get_mode_cpu_cfg(mode_key), apply_now=True, allow_pkexec=False)
        self.on_save_cfg()
        self.refresh_status()
        if self.on_mode_changed:
            self.on_mode_changed(mode_key)
        label = POWER_MODES[mode_key]["label"]
        self.toast(f"Modo {label}: {msg}" if ok else f"Modo {label} salvo (aviso: {msg})")

    def _on_recover_dynamic_boost(self, _btn: Gtk.Button) -> None:
        ok, msg = recover_dynamic_boost(allow_pkexec=True)
        self.toast(msg)
        self.refresh_status()

    def _on_hysteresis_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        self.cfg["fan_hysteresis"] = sw.get_active()
        self.on_save_cfg()
        self._push_curve_to_daemon()
        self.toast("Histerese de fans ativada." if sw.get_active() else "Histerese desativada (resposta imediata).")

    def _on_sensor_mode_changed(self, combo: Gtk.DropDown, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        idx = combo.get_selected()
        if 0 <= idx < len(self._sensor_keys):
            self.cfg["fan_sensor_mode"] = self._sensor_keys[idx]
            self.on_save_cfg()
            self._push_curve_to_daemon()
            self.toast(f"Sensor da curva alterado: {self._sensor_keys[idx]}.")

    def _on_inhibit_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        self.cfg["inhibit_suspend_in_game"] = sw.get_active()
        self.on_save_cfg()
        self.toast("Gaming Focus ativado." if sw.get_active() else "Gaming Focus desativado.")

    def _on_prio_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        self.cfg["prioritize_game_process"] = sw.get_active()
        self.on_save_cfg()
        self.toast(
            "Prioridade automática de processo ativada."
            if sw.get_active()
            else "Prioridade automática de processo desativada."
        )

    def _make_json_filters(self) -> Gio.ListStore:
        store = Gio.ListStore.new(Gtk.FileFilter)
        jf = Gtk.FileFilter()
        jf.set_name("Perfis Mod Sense (*.json)")
        jf.add_pattern("*.json")
        store.append(jf)
        return store

    def _on_export_profile(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.FileDialog(title="Exportar Perfil Mod Sense", initial_name="mod-sense-perfil.json")
        dlg.set_filters(self._make_json_filters())
        root = self.get_root()
        dlg.save(root if isinstance(root, Gtk.Window) else None, None, self._on_export_done)

    def _on_export_done(self, dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dlg.save_finish(res)
        except Exception:
            return
        if gfile and gfile.get_path():
            ok, msg = export_profile_bundle(self.cfg, Path(gfile.get_path()))
            self.toast(msg if ok else f"Erro ao exportar: {msg}")

    def _on_import_profile(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.FileDialog(title="Importar Perfil Mod Sense")
        dlg.set_filters(self._make_json_filters())
        root = self.get_root()
        dlg.open(root if isinstance(root, Gtk.Window) else None, None, self._on_import_done)

    def _on_import_done(self, dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dlg.open_finish(res)
        except Exception:
            return
        if not gfile or not gfile.get_path():
            return
        ok, msg, new_cfg = import_profile_bundle(Path(gfile.get_path()), self.cfg)
        self.toast(msg)
        if ok:
            self.cfg.clear()
            self.cfg.update(new_cfg)
            self._suppress_signals = True
            self.hyst_switch.set_active(bool(self.cfg.get("fan_hysteresis", True)))
            sm = str(self.cfg.get("fan_sensor_mode", "smoothed"))
            self.fan_sensor_combo.set_selected(
                self._sensor_keys.index(sm) if sm in self._sensor_keys else 0
            )
            self.inhibit_sw.set_active(bool(self.cfg.get("inhibit_suspend_in_game", True)))
            self.prio_sw.set_active(bool(self.cfg.get("prioritize_game_process", True)))
            self.tray_sw.set_active(bool(self.cfg.get("minimize_to_tray", True)))
            self.always_balanced_sw.set_active(bool(self.cfg.get("always_start_balanced", True)))
            self.auto_game_sw.set_active(bool(self.cfg.get("auto_game_mode", True)))
            self.auto_ac_sw.set_active(bool(self.cfg.get("auto_ac_bat", False)))
            self._suppress_signals = False
            self.sync_mode_selection(self.cfg.get("power_mode", "balanced"))
            self._push_curve_to_daemon()
            self.on_save_cfg()
            if self.on_profile_imported:
                self.on_profile_imported(self.cfg)

    def _on_open_desktop_widget(self, _btn: Gtk.Button) -> None:
        ms_bin = shutil.which("mod-sense") or str(Path(sys.argv[0]).resolve())
        subprocess.Popen(
            [ms_bin, "--widget"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.toast("Widget flutuante do Mod Sense aberto!")

    def _on_open_desktop_osd(self, _btn: Gtk.Button) -> None:
        ms_bin = shutil.which("mod-sense") or str(Path(sys.argv[0]).resolve())
        subprocess.Popen(
            [ms_bin, "--osd"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.toast("Benchmark OSD em tempo real aberto!")

    def _on_install_kde_widget(self, _btn: Gtk.Button) -> None:
        _ok, msg = install_kde_plasmoid()
        self.toast(msg)

    def _on_install_gnome_widget(self, _btn: Gtk.Button) -> None:
        _ok, msg = install_gnome_extension()
        self.toast(msg)

    def _on_auto_game_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        self.cfg["auto_game_mode"] = sw.get_active()
        self.on_save_cfg()
        self.toast("Auto Game Mode ativado." if sw.get_active() else "Auto Game Mode desativado.")

    def _on_daemon_toggled(self, sw: Gtk.Switch, _pspec: Any) -> None:
        if self._suppress_signals:
            return
        self.cfg["fan_daemon_active"] = sw.get_active()
        self.on_save_cfg()
        self._push_curve_to_daemon()
        self.toast("Curva automática de fans ativada." if sw.get_active() else "Fans devolvidas para controle automático (EC).")

    def _on_edit_curve_tab(self, btn: Gtk.ToggleButton, mode_key: str) -> None:
        if not btn.get_active() or self._suppress_signals:
            return
        self._editing_mode = mode_key
        self._load_curve_into_widgets()
        self._load_cpu_power_into_widgets()

    def _on_restore_default_curve(self, _btn: Gtk.Button) -> None:
        self.cfg["fan_curves"][self._editing_mode] = clamp_fan_curve(
            self._editing_mode, DEFAULT_CURVES[self._editing_mode]
        )
        self._load_curve_into_widgets()
        self._push_curve_to_daemon()
        self.on_save_cfg()
        self.toast(f"Curva padrão recomendada restaurada para modo {POWER_MODES[self._editing_mode]['label']}.")

    def _load_curve_into_widgets(self) -> None:
        self._suppress_signals = True
        curve = clamp_fan_curve(self._editing_mode, self.cfg["fan_curves"].get(self._editing_mode, {}))
        self.cfg["fan_curves"][self._editing_mode] = curve
        for step in FAN_CURVE_STEPS:
            sid = step["id"]
            val = curve["steps"][sid]
            self._step_scales[sid].set_value(val)
            self._step_val_labels[sid].set_text("Auto" if val == 0 else f"{val}%")
        self.fs_cpu_spin.set_value(curve["failsafe_cpu_c"])
        self.fs_gpu_spin.set_value(curve["failsafe_gpu_c"])
        self.curve_chart.set_curve(curve)
        self._suppress_signals = False

    def _on_step_changed(self, scale: Gtk.Scale, sid: str) -> None:
        if self._suppress_signals:
            return
        curve = dict(self.cfg["fan_curves"][self._editing_mode])
        steps = dict(curve["steps"])
        steps[sid] = int(round(scale.get_value()))
        curve["steps"] = steps
        clamped = clamp_fan_curve(self._editing_mode, curve)
        self.cfg["fan_curves"][self._editing_mode] = clamped
        self._load_curve_into_widgets()
        self._push_curve_to_daemon()
        self.on_save_cfg()

    def _on_failsafe_changed(self, _spin: Gtk.SpinButton) -> None:
        if self._suppress_signals:
            return
        curve = dict(self.cfg["fan_curves"][self._editing_mode])
        curve["failsafe_cpu_c"] = int(self.fs_cpu_spin.get_value())
        curve["failsafe_gpu_c"] = int(self.fs_gpu_spin.get_value())
        clamped = clamp_fan_curve(self._editing_mode, curve)
        self.cfg["fan_curves"][self._editing_mode] = clamped
        self.curve_chart.set_curve(clamped)
        self._push_curve_to_daemon()
        self.on_save_cfg()

    def _push_curve_to_daemon(self) -> None:
        active_mode = self.cfg.get("power_mode", "balanced")
        active = bool(self.cfg.get("fan_daemon_active", False))
        hyst = bool(self.cfg.get("fan_hysteresis", True))
        sm = str(self.cfg.get("fan_sensor_mode", "smoothed"))
        self.fan_ctrl.update_curve(
            active_mode,
            self.cfg["fan_curves"][active_mode],
            active,
            hysteresis=hyst,
            sensor_mode=sm,
        )
