"""Main GTK4 + Libadwaita application window for Mod Sense."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from mod_sense import __app_id__, __app_name__, __version__
from mod_sense.config import CONFIG_FILE, POWER_MODES, load_config, load_secrets, save_config
from mod_sense.core.ai_assistant import is_llm_configured
from mod_sense.core.cpu_power import CpuPowerController
from mod_sense.core.gamer_extras import InhibitController, prioritize_game_pid
from mod_sense.core.power_fan import (
    FanCurveController,
    apply_power_mode,
    install_passwordless_permissions,
    read_ac_online,
    recover_dynamic_boost,
)
from mod_sense.core.preflight import PreflightItem, PreflightReport, format_preflight_for_ai, run_preflight_checks
from mod_sense.core.steam_library import scan_all_games
from mod_sense.core.stutter_profiler import ProfilerReport, StutterProfiler
from mod_sense.core.telemetry import TelemetryMonitor, TelemetrySample
from mod_sense.core.tray import SystemTrayIcon, is_autostart_enabled, set_autostart_enabled
from mod_sense.core.widget_bridge import (
    install_gnome_extension,
    install_kde_plasmoid,
    pop_widget_command,
    publish_widget_state,
)
from mod_sense.ui.ai_page import AIPage
from mod_sense.ui.dashboard_page import DashboardPage
from mod_sense.ui.games_page import GamesPage
from mod_sense.ui.mods_page import ModsPage
from mod_sense.ui.power_fan_page import PowerFanPage
from mod_sense.ui.preflight_dialog import PreflightDialog
from mod_sense.ui.system_page import SystemPage
from mod_sense.ui.terms_dialog import TERMS_VERSION, TermsDialog


class ModSenseWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, cfg: dict[str, Any], enable_tray: bool = True) -> None:
        super().__init__(application=app, title=__app_name__)
        self._app = app
        self.cfg = cfg
        try:
            self._cfg_mtime = CONFIG_FILE.stat().st_mtime if CONFIG_FILE.exists() else 0.0
        except OSError:
            self._cfg_mtime = 0.0
        self._force_quit = False
        self._held = False
        self.set_default_size(1180, 780)

        self.monitor = TelemetryMonitor()
        self.profiler = StutterProfiler()
        self._pending_launch: tuple[str, str, float] | None = None
        self._auto_game_baseline: tuple[str, bool] | None = None
        self._auto_game_appid: str | None = None
        self._auto_game_idle_ticks = 0
        self._prioritized_pids: set[int] = set()
        self.inhibit_ctrl = InhibitController()
        self._last_ac_online: Optional[bool] = read_ac_online()
        self.fan_ctrl = FanCurveController(
            get_sample_fn=self.monitor.get_latest,
            on_target_fn=self.monitor.set_active_fan_label,
        )
        self.cpu_power_ctrl = CpuPowerController()

        # Toast overlay wrapping the main navigation view
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar_view)

        # Header Bar with ViewSwitcher + Light/Dark Theme toggle
        header = Adw.HeaderBar()
        self.stack = Adw.ViewStack()

        switcher = Adw.ViewSwitcher()
        switcher.set_stack(self.stack)
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)

        # App brand icon + label on left
        brand_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        brand_box.set_margin_start(6)
        icon_file = Path(__file__).resolve().parent.parent / "assets/icons/mod-sense-48.png"
        if icon_file.exists():
            brand_pic = Gtk.Picture.new_for_filename(str(icon_file))
            brand_pic.set_size_request(26, 26)
            brand_pic.set_can_shrink(True)
            brand_box.append(brand_pic)
        brand = Gtk.Label(label=f"Mod Sense v{__version__}")
        brand.add_css_class("ms-pill")
        brand.set_valign(Gtk.Align.CENTER)
        brand_box.append(brand)
        header.pack_start(brand_box)

        # Right controls: Preflight Checklist + Terms button + Light/Dark toggle
        self.preflight_btn = Gtk.Button.new_from_icon_name("emblem-default-symbolic")
        self.preflight_btn.set_tooltip_text("Verificação Inicial do Sistema & IA")
        self.preflight_btn.connect("clicked", lambda *_: self.show_preflight_dialog())
        header.pack_end(self.preflight_btn)

        self.terms_btn = Gtk.Button.new_from_icon_name("dialog-information-symbolic")
        self.terms_btn.set_tooltip_text("Termos de Uso & Privacidade")
        self.terms_btn.connect("clicked", lambda *_: self.show_terms_dialog(read_only=True))
        header.pack_end(self.terms_btn)

        self.theme_btn = Gtk.Button()
        self.theme_btn.set_tooltip_text("Alternar Tema Claro / Escuro")
        self.theme_btn.connect("clicked", self._on_toggle_theme)
        header.pack_end(self.theme_btn)
        self._apply_theme(self.cfg.get("theme", "dark"))

        toolbar_view.add_top_bar(header)
        toolbar_view.set_content(self.stack)

        # Always boot/start in Balanced mode if enabled
        if self.cfg.get("always_start_balanced", True):
            self.cfg["power_mode"] = "balanced"
            apply_power_mode("balanced", allow_pkexec=False)
            if enable_tray:
                self._save_cfg()

        active_mode = self.cfg.get("power_mode", "balanced")

        # Build pages
        self.dashboard_page = DashboardPage(
            self.monitor.hw_info,
            on_analyze_report=self._on_analyze_profiler_report,
            on_open_ai_settings=lambda: self.stack.set_visible_child_name("ai"),
            on_toggle_profiler=self._on_toggle_profiler,
            active_mode=active_mode,
            on_select_mode=self._set_mode_external,
            on_open_preflight=self.show_preflight_dialog,
        )
        self.power_fan_page = PowerFanPage(
            cfg=self.cfg,
            on_save_cfg=self._save_cfg,
            fan_controller=self.fan_ctrl,
            toast_fn=self.show_toast,
            on_quit_app=self.quit_completely,
            on_mode_changed=self._on_power_mode_changed_from_page,
            on_autostart_changed=lambda en: self.tray.set_autostart_state(en),
            cpu_power_ctrl=self.cpu_power_ctrl,
            on_profile_imported=self._on_profile_imported,
        )
        self.mods_page = ModsPage(toast_fn=self.show_toast)
        self.games_page = GamesPage(
            cfg=self.cfg,
            on_save_cfg=self._save_cfg,
            fan_ctrl=self.fan_ctrl,
            toast_fn=self.show_toast,
            on_open_mods_for_game=self._open_mods_for_game,
            on_games_reloaded=self._sync_games_across_pages,
            on_game_launching=self._on_game_launching,
        )
        self.mods_page.on_mods_changed = self.games_page.refresh_mods_status
        self.ai_page = AIPage(
            cfg=self.cfg,
            on_save_cfg=self._save_cfg,
            monitor=self.monitor,
            toast_fn=self.show_toast,
            on_llm_config_changed=self._refresh_profiler_gate,
        )
        self.system_page = SystemPage(toast_fn=self.show_toast, cfg=self.cfg, on_save_cfg=self._save_cfg)

        self._add_stack_page(self.dashboard_page, "dashboard", "Monitor", "utilities-system-monitor-symbolic")
        self._add_stack_page(self.power_fan_page, "power_fan", "Energia & Fans", "weather-windy-symbolic")
        self._add_stack_page(self.games_page, "games", "Jogos", "input-gaming-symbolic")
        self._add_stack_page(self.mods_page, "mods", "Mods", "application-x-addon-symbolic")
        self._add_stack_page(self.system_page, "system", "Processos", "view-list-symbolic")
        self._add_stack_page(self.ai_page, "ai", "IA Otimizador", "system-run-symbolic")
        self.stack.connect("notify::visible-child-name", self._on_tab_changed)

        # Initial library scan (Steam + Heroic + Lutris) & start background workers
        games = scan_all_games()
        self._sync_games_across_pages(games)

        active_mode = self.cfg.get("power_mode", "balanced")
        self.fan_ctrl.update_curve(
            active_mode,
            self.cfg["fan_curves"][active_mode],
            bool(self.cfg.get("fan_daemon_active", False)),
            hysteresis=bool(self.cfg.get("fan_hysteresis", True)),
            sensor_mode=str(self.cfg.get("fan_sensor_mode", "smoothed")),
        )
        self.cpu_power_ctrl.update_settings(
            self._effective_cpu_cfg(active_mode),
            apply_now=True,
            allow_pkexec=False,
        )
        self._refresh_profiler_gate()

        # System Tray setup
        icon_theme_dir = str(Path.home() / ".local/share/icons/hicolor")
        self.tray = SystemTrayIcon(
            on_show=self._restore_from_tray,
            on_set_mode=self._set_mode_external,
            on_quit=self.quit_completely,
            icon_theme_path=icon_theme_dir,
            active_mode=active_mode,
            autostart_enabled=is_autostart_enabled(),
            on_toggle_autostart=self._on_toggle_autostart_external,
        )
        self._tray_active = self.tray.start() if enable_tray else False
        if self._tray_active:
            self._app.hold()
            self._held = True

        self.monitor.add_listener(self._on_telemetry_sample)
        self.monitor.start()
        self.fan_ctrl.start()
        self.cpu_power_ctrl.start()

        self.connect("close-request", self._on_close)

    def _add_stack_page(self, widget: Gtk.Widget, name: str, title: str, icon: str) -> None:
        self.stack.add_titled_with_icon(widget, name, title, icon)

    def _on_tab_changed(self, stack: Adw.ViewStack, _pspec: object) -> None:
        self.system_page.set_page_active(stack.get_visible_child_name() == "system")

    def _sync_games_across_pages(self, games: list[Any]) -> None:
        self.monitor.set_tracked_games(games)
        self.games_page.set_games(games)
        self.mods_page.set_games(games)
        self.ai_page.set_games(games)
        lib_paths = list({getattr(g, "library_path", None) for g in games if getattr(g, "library_path", None)})
        self.system_page.set_library_paths(lib_paths)
        self.system_page.set_games(games)

    def _on_game_launching(self, appid: str, name: str) -> None:
        self._pending_launch = (appid, name, time.time())
        self.games_page.update_launch_lock(None, name)
        self._apply_game_profile(appid, name)

    def _effective_cpu_cfg(self, mode_key: str) -> dict[str, Any]:
        base = dict(self.cfg.get("cpu_power", {}).get(mode_key, {}))
        if self._auto_game_appid:
            gcfg = self.cfg.get("games", {}).get(self._auto_game_appid, {})
            try:
                game_tdp = int(gcfg.get("cpu_tdp_watts", 0) or 0)
            except (TypeError, ValueError):
                game_tdp = 0
            if game_tdp > 0:
                base["enabled"] = True
                base["tdp_watts"] = game_tdp
        return base

    def _apply_game_profile(self, appid: str, name: str) -> None:
        if self.cfg.get("inhibit_suspend_in_game", True):
            self.inhibit_ctrl.acquire(reason=f"Jogo em execução: {name}")
        if self._auto_game_appid == appid:
            return
        self._auto_game_appid = appid
        self._auto_game_idle_ticks = 0
        if self._auto_game_baseline is None:
            self._auto_game_baseline = (
                self.cfg.get("power_mode", "balanced"),
                bool(self.cfg.get("fan_daemon_active", False)),
            )
        gcfg = self.cfg.get("games", {}).get(appid, {})
        gm = gcfg.get("power_mode")
        target_mode = gm if gm in POWER_MODES else self.cfg.get("power_mode", "balanced")
        want_fan = bool(gcfg.get("fan_curve", True))
        try:
            game_tdp = int(gcfg.get("cpu_tdp_watts", 0) or 0)
        except (TypeError, ValueError):
            game_tdp = 0
        if target_mode != self.cfg.get("power_mode") or want_fan != bool(self.cfg.get("fan_daemon_active", False)):
            self.cfg["fan_daemon_active"] = want_fan
            self._set_mode_external(target_mode)
            tdp_note = f" • {game_tdp}W" if game_tdp > 0 else ""
            self.show_toast(f"Auto Game Mode: {name} ({POWER_MODES.get(target_mode, {}).get('label', target_mode)}{tdp_note}).")
        elif game_tdp > 0:
            self.cpu_power_ctrl.update_settings(
                self._effective_cpu_cfg(target_mode),
                apply_now=True,
                allow_pkexec=False,
            )
            self.show_toast(f"Limite TDP do jogo aplicado: {name} ({game_tdp}W).")

    def _restore_game_baseline(self) -> None:
        self._auto_game_appid = None
        self._auto_game_idle_ticks = 0
        self._prioritized_pids.clear()
        self.inhibit_ctrl.release()
        if self._auto_game_baseline is not None:
            base_mode, base_fan = self._auto_game_baseline
            self._auto_game_baseline = None
            restore_mode = "balanced" if self.cfg.get("always_start_balanced", True) else base_mode
            if restore_mode != self.cfg.get("power_mode") or base_fan != bool(self.cfg.get("fan_daemon_active", False)):
                self.cfg["fan_daemon_active"] = base_fan
                self._set_mode_external(restore_mode)
                self.show_toast(f"Jogo encerrado — perfil restaurado para {POWER_MODES.get(restore_mode, {}).get('label', restore_mode)}.")
            else:
                self.cpu_power_ctrl.update_settings(
                    self._effective_cpu_cfg(restore_mode),
                    apply_now=True,
                    allow_pkexec=False,
                )

    def _open_mods_for_game(self, appid: str) -> None:
        self.mods_page.select_game_by_appid(appid)
        self.stack.set_visible_child_name("mods")

    def _save_cfg(self) -> None:
        save_config(self.cfg)
        try:
            self._cfg_mtime = CONFIG_FILE.stat().st_mtime
        except OSError:
            pass

    def show_toast(self, msg: str) -> None:
        toast = Adw.Toast.new(msg)
        toast.set_timeout(4)
        self.toast_overlay.add_toast(toast)

    def _apply_theme(self, theme: str) -> None:
        sm = Adw.StyleManager.get_default()
        if theme == "light":
            sm.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
            self.remove_css_class("ms-theme-dark")
            self.add_css_class("ms-theme-light")
            self.theme_btn.set_icon_name("weather-clear-night-symbolic")
            self.theme_btn.set_label("Modo Escuro")
        else:
            sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            self.remove_css_class("ms-theme-light")
            self.add_css_class("ms-theme-dark")
            self.theme_btn.set_icon_name("weather-clear-symbolic")
            self.theme_btn.set_label("Modo Claro")

    def _on_toggle_theme(self, _btn: Gtk.Button) -> None:
        cur = self.cfg.get("theme", "dark")
        nxt = "light" if cur == "dark" else "dark"
        self.cfg["theme"] = nxt
        self._apply_theme(nxt)
        self._save_cfg()

    def _refresh_profiler_gate(self) -> None:
        secrets = load_secrets()
        llm_ok, reason = is_llm_configured(self.cfg, secrets)
        enabled = bool(self.cfg.get("profiler_enabled", True))
        _, live_status = self.profiler.get_live_status()
        self.dashboard_page.update_profiler_ui(
            llm_ok, reason, enabled, live_status, self.profiler.last_report
        )
        self.run_and_refresh_preflight()

    def _on_toggle_profiler(self, active: bool) -> None:
        self.cfg["profiler_enabled"] = active
        self._save_cfg()
        self._refresh_profiler_gate()

    def _on_analyze_profiler_report(self, report: ProfilerReport) -> None:
        self.stack.set_visible_child_name("ai")
        self.ai_page.receive_profiler_report(report.appid, report.markdown_text)

    def _on_power_mode_changed_from_page(self, mode_key: str) -> None:
        self.dashboard_page.set_active_mode(mode_key)
        self.tray.set_active_mode(mode_key)

    def _on_toggle_autostart_external(self, enabled: bool) -> None:
        ok, msg = set_autostart_enabled(enabled)
        actual = is_autostart_enabled()
        self.cfg["autostart"] = actual
        self._save_cfg()
        self.power_fan_page.sync_autostart_state(actual)
        self.tray.set_autostart_state(actual)
        self.show_toast(msg if ok else f"Autostart falhou: {msg}")

    def _on_profile_imported(self, _cfg: dict[str, Any]) -> None:
        self._set_mode_external(self.cfg.get("power_mode", "balanced"))
        self.games_page.reload_from_cfg()

    def _set_mode_external(self, mode_key: str) -> None:
        if mode_key not in POWER_MODES:
            return
        self.cfg["power_mode"] = mode_key
        apply_power_mode(mode_key, allow_pkexec=False)
        self.fan_ctrl.update_curve(
            mode_key,
            self.cfg["fan_curves"][mode_key],
            bool(self.cfg.get("fan_daemon_active", False)),
            hysteresis=bool(self.cfg.get("fan_hysteresis", True)),
            sensor_mode=str(self.cfg.get("fan_sensor_mode", "smoothed")),
        )
        self.cpu_power_ctrl.update_settings(
            self._effective_cpu_cfg(mode_key),
            apply_now=True,
            allow_pkexec=False,
        )
        self._save_cfg()
        self.power_fan_page.sync_mode_selection(mode_key)
        self.dashboard_page.set_active_mode(mode_key)
        self.tray.set_active_mode(mode_key)
        self.show_toast(f"Modo alterado para {POWER_MODES[mode_key]['label']}.")

    def _restore_from_tray(self) -> None:
        self.present()

    def show_terms_dialog(self, read_only: bool = False) -> TermsDialog:
        dlg = TermsDialog(
            parent=self,
            cfg=self.cfg,
            on_accept=self._on_terms_accepted,
            on_decline=self.quit_completely,
            read_only=read_only,
        )
        dlg.present()
        return dlg

    def _on_terms_accepted(self) -> None:
        self._save_cfg()
        self.show_toast("Termos aceitos! Bom uso do Mod Sense.")
        rep = self.run_and_refresh_preflight()
        if self.cfg.get("show_preflight_on_startup", True) and rep.warn_count > 0:
            GLib.idle_add(lambda: (self.show_preflight_dialog(), False)[-1])

    def run_and_refresh_preflight(self) -> PreflightReport:
        self.cpu_power_ctrl.refresh_profile()
        rep = run_preflight_checks(
            self.cfg,
            load_secrets(),
            self.cpu_power_ctrl.profile,
            self.monitor.hw_info,
        )
        self.dashboard_page.update_preflight_banner(rep.warn_count, rep.summary_text)
        return rep

    def show_preflight_dialog(self) -> PreflightDialog:
        dlg = PreflightDialog(
            parent=self,
            cfg=self.cfg,
            on_recheck=self.run_and_refresh_preflight,
            on_action=self._on_preflight_action,
            on_ask_ai=self._on_preflight_ask_ai,
            on_toggle_startup=self._on_preflight_toggle_startup,
            on_close=self.run_and_refresh_preflight,
        )
        dlg.present()
        return dlg

    def _on_preflight_toggle_startup(self, enabled: bool) -> None:
        self.cfg["show_preflight_on_startup"] = bool(enabled)
        self._save_cfg()

    def _on_preflight_action(self, item: PreflightItem, dlg: PreflightDialog) -> None:
        if item.action_kind == "open_ai":
            dlg.close()
            self.stack.set_visible_child_name("ai")
            return
        if item.action_kind == "install_perms":
            ok, msg = install_passwordless_permissions()
            self.show_toast(msg)
            if ok:
                self.power_fan_page.refresh_status()
            dlg.reload()
            return
        if item.action_kind == "recover_db":
            ok, msg = recover_dynamic_boost(allow_pkexec=True)
            self.show_toast(msg)
            self.power_fan_page.refresh_status()
            dlg.reload()
            return
        if item.action_kind == "install_layer_shell":
            res = subprocess.run(
                ["pkexec", "pacman", "-S", "--needed", "--noconfirm", "gtk4-layer-shell"],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                self.show_toast("'gtk4-layer-shell' instalado! O Benchmark OSD agora abre em Layer.OVERLAY acima de tela cheia.")
            else:
                self.show_toast("Instalação cancelada ou falhou. Rode: sudo pacman -S gtk4-layer-shell")
            dlg.reload()
            return
        if item.action_kind == "install_kde_widget":
            _ok, msg = install_kde_plasmoid()
            self.show_toast(msg)
            dlg.reload()
            return
        if item.action_kind == "install_gnome_widget":
            _ok, msg = install_gnome_extension()
            self.show_toast(msg)
            dlg.reload()
            return
        if item.action_kind == "copy_cmd":
            self.show_toast("Comando copiado! Cole no terminal para instalar e depois clique em Reverificar.")

    def _on_preflight_ask_ai(self, report: PreflightReport, dlg: PreflightDialog) -> None:
        prompt = format_preflight_for_ai(report, self.monitor.hw_info, self.cpu_power_ctrl.profile)
        dlg.close()
        self.stack.set_visible_child_name("ai")
        self.ai_page.ask_custom_prompt(prompt)

    def _on_telemetry_sample(self, sample: TelemetrySample) -> None:
        def apply_ui() -> bool:
            pending_name: str | None = None
            if sample.active_game is not None:
                self._pending_launch = None
            elif self._pending_launch is not None:
                _, pname, started_ts = self._pending_launch
                if (time.time() - started_ts) < 25.0:
                    pending_name = pname
                else:
                    self._pending_launch = None

            self.dashboard_page.update_sample(sample)
            self.games_page.update_launch_lock(sample.active_game, pending_name)

            # Stutter Profiler (strictly gated on configured LLM API)
            secrets = load_secrets()
            llm_ok, reason = is_llm_configured(self.cfg, secrets)
            prof_enabled = llm_ok and bool(self.cfg.get("profiler_enabled", True))
            finished_rep = self.profiler.on_sample(sample, prof_enabled)
            _, live_status = self.profiler.get_live_status()
            if finished_rep is not None or self.profiler.is_recording or not llm_ok:
                self.dashboard_page.update_profiler_ui(
                    llm_ok, reason, bool(self.cfg.get("profiler_enabled", True)), live_status, finished_rep
                )
            if finished_rep is not None:
                self.dashboard_page.refresh_session_comparator()
                self.show_toast(
                    f"Stutter Profiler: sessão de {finished_rep.game_name} salva ({len(finished_rep.dips)} quedas)."
                )

            # Runtime gaming focus & process priority
            ag_now = sample.active_game
            if ag_now is not None:
                if self.cfg.get("inhibit_suspend_in_game", True):
                    self.inhibit_ctrl.acquire(reason=f"Jogo em execução: {ag_now.name}")
                if self.cfg.get("prioritize_game_process", True) and ag_now.main_pid not in self._prioritized_pids:
                    self._prioritized_pids.add(ag_now.main_pid)
                    prioritize_game_pid(ag_now.main_pid)
            elif self._pending_launch is None and not self.cfg.get("auto_game_mode", True):
                self._prioritized_pids.clear()
                self.inhibit_ctrl.release()

            # Auto Game Mode: apply the per-game profile selected on Games page, restore Balanced when closed
            if self.cfg.get("auto_game_mode", True):
                ag = sample.active_game
                if ag is not None:
                    self._auto_game_idle_ticks = 0
                    self._apply_game_profile(ag.appid, ag.name)
                elif self._auto_game_appid is not None and self._pending_launch is None:
                    self._auto_game_idle_ticks += 1
                    if self._auto_game_idle_ticks >= 2:
                        self._restore_game_baseline()

            # AC / Battery auto-switching (deferred while a game owns Auto Game Mode)
            if self.cfg.get("auto_ac_bat", False) and self._auto_game_appid is None:
                ac_now = read_ac_online()
                if ac_now is not None and ac_now != self._last_ac_online:
                    self._last_ac_online = ac_now
                    target = self.cfg.get("ac_power_mode", "balanced") if ac_now else self.cfg.get("bat_power_mode", "eco")
                    self._set_mode_external(target)
                    self.power_fan_page.refresh_status()

            if self._tray_active:
                ct = f"{sample.cpu_temp_c:.0f}°C" if sample.cpu_temp_c is not None else "--"
                gt = f"{sample.gpu_temp_c:.0f}°C" if sample.gpu_temp_c is not None else "--"
                self.tray.update_tooltip(f"Mod Sense • CPU {ct} | GPU {gt} | {sample.active_fan_target}")

            # Handle external widget commands & publish live 1 Hz widget telemetry JSON
            wcmd = pop_widget_command()
            if wcmd:
                act = wcmd.get("action")
                val = str(wcmd.get("value", ""))
                if act == "set_mode" and val in POWER_MODES:
                    self._set_mode_external(val)
                elif act == "toggle_fans":
                    new_fan = not bool(self.cfg.get("fan_daemon_active", False))
                    self.cfg["fan_daemon_active"] = new_fan
                    self._save_cfg()
                    self.power_fan_page.sync_mode_selection(self.cfg.get("power_mode", "balanced"))
                    self.fan_ctrl.update_curve(
                        self.cfg.get("power_mode", "balanced"),
                        self.cfg["fan_curves"][self.cfg.get("power_mode", "balanced")],
                        new_fan,
                        hysteresis=bool(self.cfg.get("fan_hysteresis", True)),
                        sensor_mode=str(self.cfg.get("fan_sensor_mode", "smoothed")),
                    )
                    self.show_toast("Curva de fans ativada." if new_fan else "Fans devolvidas para Auto EC.")
                elif act == "present_app":
                    self.present()

            publish_widget_state(
                sample,
                self.monitor.hw_info,
                self.cfg,
                cpu_cfg=self._effective_cpu_cfg(self.cfg.get("power_mode", "balanced")),
                source="daemon",
            )

            return False

        GLib.idle_add(apply_ui)

    def _on_close(self, *_args: object) -> bool:
        if not self._force_quit and self.cfg.get("minimize_to_tray", True) and self._tray_active:
            self.set_visible(False)
            return True
        self._shutdown_workers()
        return False

    def _shutdown_workers(self) -> None:
        self.inhibit_ctrl.release()
        self.tray.stop()
        self.fan_ctrl.stop()
        self.cpu_power_ctrl.stop()
        self.monitor.stop()
        # Avoid clobbering newer external edits to config.json on exit
        try:
            disk_mtime = CONFIG_FILE.stat().st_mtime if CONFIG_FILE.exists() else 0.0
        except OSError:
            disk_mtime = 0.0
        if disk_mtime <= self._cfg_mtime + 0.05:
            self._save_cfg()
        if self._held:
            self._held = False
            self._app.release()

    def quit_completely(self) -> None:
        self._force_quit = True
        self._shutdown_workers()
        self.close()
        self._app.quit()


class ModSenseApplication(Adw.Application):
    def __init__(self, start_minimized: bool = False, enable_tray: bool = True) -> None:
        super().__init__(application_id=__app_id__)
        self._start_minimized = start_minimized
        self._enable_tray = enable_tray
        self._win: ModSenseWindow | None = None

    def do_activate(self) -> None:
        if self._win is None:
            Gtk.Window.set_default_icon_name("mod-sense")
            css_path = Path(__file__).resolve().parent / "ui/style.css"
            if css_path.exists():
                provider = Gtk.CssProvider()
                provider.load_from_path(str(css_path))
                display = Gdk.Display.get_default()
                if display:
                    Gtk.StyleContext.add_provider_for_display(
                        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                    )
            cfg = load_config()
            self._win = ModSenseWindow(self, cfg, enable_tray=self._enable_tray)
            needs_terms = not bool(cfg.get("terms_accepted")) or cfg.get("terms_version") != TERMS_VERSION
            if self._start_minimized and not needs_terms:
                self._start_minimized = False
                return
            self._win.present()
            if needs_terms:
                GLib.idle_add(lambda: (self._win.show_terms_dialog(read_only=False), False)[-1])
            else:
                rep = self._win.run_and_refresh_preflight()
                if cfg.get("show_preflight_on_startup", True) and rep.warn_count > 0:
                    GLib.idle_add(lambda: (self._win.show_preflight_dialog(), False)[-1])
            return
        self._win.present()


def _set_process_name(name: str = "Mod Sense") -> None:
    """Set OS-level /proc/<pid>/comm and GLib app name so monitors show 'Mod Sense'."""
    try:
        GLib.set_prgname("mod-sense")
        GLib.set_application_name(name)
    except Exception:
        pass
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl(15, name.encode("utf-8")[:15], 0, 0, 0)  # PR_SET_NAME = 15
    except Exception:
        pass


def main() -> int:
    if "--osd" in sys.argv:
        _set_process_name("Mod Sense OSD")
        from mod_sense.ui.desktop_osd import DesktopOsdApplication

        clean_args = [a for a in sys.argv if a != "--osd"]
        oapp = DesktopOsdApplication()
        return oapp.run(clean_args)

    if "--widget" in sys.argv:
        _set_process_name("Mod Sense HUD")
        from mod_sense.ui.desktop_widget import DesktopWidgetApplication

        clean_args = [a for a in sys.argv if a != "--widget"]
        wapp = DesktopWidgetApplication()
        return wapp.run(clean_args)

    _set_process_name("Mod Sense")
    start_minimized = "--minimized" in sys.argv
    clean_args = [a for a in sys.argv if a != "--minimized"]
    app = ModSenseApplication(start_minimized=start_minimized, enable_tray=True)
    return app.run(clean_args)


if __name__ == "__main__":
    raise SystemExit(main())
