"""Startup System & AI Preflight Verification Modal."""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk

from mod_sense.core.preflight import PreflightItem, PreflightReport


class PreflightDialog(Adw.Window):
    """Modal glass dialog checking AI configuration and CPU/GPU/permission prerequisites."""

    def __init__(
        self,
        parent: Gtk.Window,
        cfg: dict[str, Any],
        on_recheck: Callable[[], PreflightReport],
        on_action: Callable[[PreflightItem, "PreflightDialog"], None],
        on_ask_ai: Callable[[PreflightReport, "PreflightDialog"], None],
        on_toggle_startup: Callable[[bool], None],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            transient_for=parent,
            modal=True,
            title="Verificação Inicial do Sistema — Mod Sense",
        )
        self.set_default_size(700, 590)
        self._cfg = cfg
        self._on_recheck = on_recheck
        self._on_action = on_action
        self._on_ask_ai = on_ask_ai
        self._on_toggle_startup = on_toggle_startup
        self._on_close = on_close
        self._report: PreflightReport | None = None

        if cfg.get("theme", "dark") == "light":
            self.add_css_class("ms-theme-light")
        else:
            self.add_css_class("ms-theme-dark")

        tv = Adw.ToolbarView()
        self.set_content(tv)
        hb = Adw.HeaderBar()
        tv.add_top_bar(hb)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.set_margin_top(16)
        outer.set_margin_bottom(18)
        outer.set_margin_start(20)
        outer.set_margin_end(20)
        tv.set_content(outer)

        # Header intro + overall badge
        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        t_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        t_col.set_hexpand(True)
        t_lbl = Gtk.Label(label="Verificação Inicial do Sistema & IA", xalign=0)
        t_lbl.add_css_class("ms-title")
        s_lbl = Gtk.Label(
            label="Valida se IA, controles de CPU (AMD/Intel), permissões, Overlay em Tela Cheia e integração Desktop (KDE, COSMIC, GNOME) estão prontos.",
            xalign=0,
        )
        s_lbl.add_css_class("ms-muted")
        s_lbl.set_wrap(True)
        t_col.append(t_lbl)
        t_col.append(s_lbl)

        self.summary_pill = Gtk.Label(label="Verificando...")
        self.summary_pill.add_css_class("ms-pill")
        self.summary_pill.set_valign(Gtk.Align.CENTER)
        top_row.append(t_col)
        top_row.append(self.summary_pill)
        outer.append(top_row)

        # Scrollable checklist
        sw = Gtk.ScrolledWindow()
        sw.set_vexpand(True)
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sw.set_child(self.list_box)
        outer.append(sw)

        # Startup preference checkbox
        self.startup_chk = Gtk.CheckButton(
            label="Exibir verificação automaticamente ao abrir quando houver pendências recomendadas"
        )
        self.startup_chk.set_active(bool(cfg.get("show_preflight_on_startup", True)))
        self.startup_chk.connect("toggled", lambda cb: self._on_toggle_startup(cb.get_active()))
        outer.append(self.startup_chk)

        # Footer buttons
        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.recheck_btn = Gtk.Button(label="Reverificar")
        self.recheck_btn.connect("clicked", lambda *_: self.reload())

        self.ask_ai_btn = Gtk.Button(label="Validar com a IA")
        self.ask_ai_btn.connect("clicked", self._handle_ask_ai)

        close_btn = Gtk.Button(label="Continuar para o App")
        close_btn.add_css_class("suggested-action")
        close_btn.set_halign(Gtk.Align.END)
        close_btn.set_hexpand(True)
        close_btn.connect("clicked", lambda *_: self.close())

        foot.append(self.recheck_btn)
        foot.append(self.ask_ai_btn)
        foot.append(close_btn)
        outer.append(foot)

        self.connect("close-request", self._handle_close)
        self.reload()

    def _handle_close(self, *_args: Any) -> bool:
        if self._on_close:
            self._on_close()
        return False

    def _handle_ask_ai(self, _btn: Gtk.Button) -> None:
        if self._report:
            self._on_ask_ai(self._report, self)

    def reload(self) -> None:
        report = self._on_recheck()
        self._report = report

        for cls in ("ms-pill-ok", "ms-pill-warn", "ms-pill-muted"):
            self.summary_pill.remove_css_class(cls)
        if report.warn_count == 0:
            self.summary_pill.set_text("Sistema Pronto")
            self.summary_pill.add_css_class("ms-pill-ok")
        else:
            self.summary_pill.set_text(f"{report.warn_count} ajuste(s) recomendado(s)")
            self.summary_pill.add_css_class("ms-pill-warn")

        self.ask_ai_btn.set_visible(report.ai_configured)
        self.ask_ai_btn.set_sensitive(report.ai_configured)

        ch = self.list_box.get_first_child()
        while ch is not None:
            nxt = ch.get_next_sibling()
            self.list_box.remove(ch)
            ch = nxt

        for item in report.items:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            row.add_css_class("ms-card")

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            tl = Gtk.Label(label=item.title, xalign=0)
            tl.add_css_class("ms-section-title")
            tl.set_hexpand(True)

            pill_txt = "OK" if item.status == "ok" else ("Recomendado" if item.status == "warn" else "Opcional")
            pill = Gtk.Label(label=pill_txt)
            pill.add_css_class("ms-pill")
            pill.add_css_class(
                "ms-pill-ok" if item.status == "ok" else ("ms-pill-warn" if item.status == "warn" else "ms-pill-muted")
            )
            top.append(tl)
            top.append(pill)

            if item.action_kind and item.action_label:
                act_btn = Gtk.Button(label=item.action_label)
                if item.status == "warn":
                    act_btn.add_css_class("suggested-action")
                act_btn.connect("clicked", self._on_item_action_clicked, item)
                top.append(act_btn)

            desc = Gtk.Label(label=item.summary, xalign=0)
            desc.add_css_class("ms-muted")
            desc.set_wrap(True)

            row.append(top)
            row.append(desc)

            if item.command:
                cmd_lbl = Gtk.Label(label=item.command, xalign=0)
                cmd_lbl.add_css_class("ms-code")
                cmd_lbl.set_selectable(True)
                cmd_lbl.set_wrap(True)
                row.append(cmd_lbl)

            self.list_box.append(row)

    def _on_item_action_clicked(self, _btn: Gtk.Button, item: PreflightItem) -> None:
        if item.action_kind == "copy_cmd" and item.command:
            disp = Gdk.Display.get_default()
            if disp:
                disp.get_clipboard().set(item.command)
        self._on_action(item, self)
