"""Power mode selector (Eco / Balanced / Performance) & safety-enforced Fan Curve editor."""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk

from mod_sense.config import (
    DEFAULT_CURVES,
    FAILSAFE_MAX_CPU_C,
    FAILSAFE_MAX_GPU_C,
    FAILSAFE_MIN_CPU_C,
    FAILSAFE_MIN_GPU_C,
    FAN_CURVE_STEPS,
    POWER_MODES,
    clamp_fan_curve,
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
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.on_save_cfg = on_save_cfg
        self.fan_ctrl = fan_controller
        self.toast = toast_fn
        self.on_quit_app = on_quit_app
        self.on_mode_changed = on_mode_changed
        self.on_autostart_changed = on_autostart_changed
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

        quit_btn = Gtk.Button(label="Sair Completamente")
        quit_btn.add_css_class("destructive-action")
        quit_btn.connect("clicked", lambda *_: self.on_quit_app and self.on_quit_app())
        tray_card.append(quit_btn)
        root.append(tray_card)

        self._load_curve_into_widgets()
        self.refresh_status()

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
        self._push_curve_to_daemon()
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
        self.fan_ctrl.update_curve(active_mode, self.cfg["fan_curves"][active_mode], active, hysteresis=hyst)
