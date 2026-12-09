"""System & Processes page: live sortable Process Table (CPU/GPU/VRAM/RAM) + Safe Temp Cleaner."""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk, Pango

from mod_sense.config import load_config, save_config
from mod_sense.core.gamer_extras import (
    MANGOHUD_PRESETS,
    GamerCleanTarget,
    apply_mangohud_preset,
    apply_recommended_kernel_params,
    clean_gamer_targets,
    get_mangohud_state,
    inspect_kernel_gaming_params,
    render_mangohud_config,
    scan_gamer_junk,
)
from mod_sense.core.gaming_env import (
    check_gaming_environment,
    fetch_latest_proton_ge_release,
    install_proton_ge_release,
    list_installed_proton_ge,
    remove_proton_ge,
)
from mod_sense.core.system_tools import (
    CleanTarget,
    ProcessEntry,
    ProcessSampler,
    clean_selected_targets,
    get_clean_targets,
    scan_clean_targets,
    terminate_process,
)


def _fmt_size(num_bytes: int) -> str:
    mb = num_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


class SystemPage(Gtk.Box):
    def __init__(
        self,
        toast_fn: Callable[[str], None],
        cfg: Optional[dict[str, Any]] = None,
        on_save_cfg: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.toast = toast_fn
        self.cfg = cfg if cfg is not None else load_config()
        self.on_save_cfg = on_save_cfg
        self._suppress_osd = False
        self._library_paths: list[Path] = []
        self._games: list[object] = []
        self._ge_busy = False
        self.sampler = ProcessSampler()
        self._entries: list[ProcessEntry] = []
        self._sort_key = "cpu"  # "name" | "pid" | "cpu" | "gpu" | "ram"
        self._sort_desc = True
        self._paused = False
        self._selected_pid: Optional[int] = None
        self._page_visible = False
        self._sampling_busy = False

        self._targets: list[CleanTarget] = get_clean_targets()
        self._target_checks: dict[str, Gtk.CheckButton] = {}
        self._target_size_lbls: dict[str, Gtk.Label] = {}
        self._gamer_targets: list[GamerCleanTarget] = []
        self._gamer_checks: dict[str, Gtk.CheckButton] = {}
        self._gamer_size_lbls: dict[str, Gtk.Label] = {}
        self._clean_busy = False

        self.set_margin_top(16)
        self.set_margin_bottom(16)
        self.set_margin_start(20)
        self.set_margin_end(20)

        # Top header + Sub-tab Switcher (Processos | Limpeza de Temporários)
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        t_lbl = Gtk.Label(label="Processos & Limpeza do Sistema", xalign=0)
        t_lbl.add_css_class("ms-title")
        t_lbl.set_hexpand(True)

        self.sub_stack = Gtk.Stack()
        self.sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        sub_sw = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.btn_tab_proc = Gtk.ToggleButton(label="Processos ao Vivo")
        self.btn_tab_clean = Gtk.ToggleButton(label="Limpar Temporários")
        self.btn_tab_env = Gtk.ToggleButton(label="Proton-GE & Saúde Gamer")
        self.btn_tab_clean.set_group(self.btn_tab_proc)
        self.btn_tab_env.set_group(self.btn_tab_proc)
        self.btn_tab_proc.set_active(True)
        self.btn_tab_proc.connect("toggled", self._on_subtab_toggled, "processes")
        self.btn_tab_clean.connect("toggled", self._on_subtab_toggled, "cleaner")
        self.btn_tab_env.connect("toggled", self._on_subtab_toggled, "gaming_env")
        sub_sw.append(self.btn_tab_proc)
        sub_sw.append(self.btn_tab_clean)
        sub_sw.append(self.btn_tab_env)

        hdr.append(t_lbl)
        hdr.append(sub_sw)
        self.append(hdr)

        self.sub_stack.set_vexpand(True)
        self.append(self.sub_stack)

        self._build_processes_view()
        self._build_cleaner_view()
        self._build_gaming_env_view()

        GLib.timeout_add(2000, self._on_timer_tick)

    def set_library_paths(self, paths: list[Path]) -> None:
        self._library_paths = list(paths)

    def set_games(self, games: list[object]) -> None:
        self._games = list(games)

    def set_page_active(self, active: bool) -> None:
        self._page_visible = active
        if active:
            cur = self.sub_stack.get_visible_child_name()
            if cur == "cleaner":
                self.scan_cleaner_async()
            elif cur == "gaming_env":
                self.refresh_gaming_env()
            else:
                self.refresh_processes_async()

    def _on_subtab_toggled(self, btn: Gtk.ToggleButton, name: str) -> None:
        if not btn.get_active():
            return
        self.sub_stack.set_visible_child_name(name)
        if name == "cleaner":
            self.scan_cleaner_async()
        elif name == "gaming_env":
            self.refresh_gaming_env()
        else:
            self.refresh_processes_async()

    # ---------------- Processes Tab ---------------- #

    def _build_processes_view(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        # Toolbar: search + pause + terminate buttons
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.add_css_class("ms-card")

        self.proc_search = Gtk.SearchEntry(placeholder_text="Filtrar por nome, comando ou PID...")
        self.proc_search.set_hexpand(True)
        self.proc_search.connect("search-changed", lambda *_: self._render_table())

        self.proc_count_pill = Gtk.Label(label="0 processos")
        self.proc_count_pill.add_css_class("ms-pill")
        self.proc_count_pill.add_css_class("ms-pill-muted")

        self.pause_btn = Gtk.ToggleButton(label="Pausar Lista")
        self.pause_btn.connect("toggled", self._on_pause_toggled)

        self.kill_btn = Gtk.Button(label="Encerrar (SIGTERM)")
        self.kill_btn.add_css_class("destructive-action")
        self.kill_btn.set_sensitive(False)
        self.kill_btn.connect("clicked", lambda *_: self._kill_selected(False))

        self.force_kill_btn = Gtk.Button(label="Forçar (SIGKILL)")
        self.force_kill_btn.set_sensitive(False)
        self.force_kill_btn.connect("clicked", lambda *_: self._kill_selected(True))

        bar.append(self.proc_search)
        bar.append(self.proc_count_pill)
        bar.append(self.pause_btn)
        bar.append(self.kill_btn)
        bar.append(self.force_kill_btn)
        box.append(bar)

        # Table Container Card
        tbl_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        tbl_card.add_css_class("ms-card")
        tbl_card.set_vexpand(True)

        # Sortable Header Row
        hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hdr_row.set_margin_start(8)
        hdr_row.set_margin_end(8)
        self._sort_buttons: dict[str, Gtk.Button] = {}
        cols = [
            ("name", "Processo", 0, True),
            ("pid", "PID", 80, False),
            ("cpu", "CPU %", 90, False),
            ("gpu", "GPU / VRAM", 135, False),
            ("ram", "RAM", 105, False),
        ]
        for key, label, width, expand in cols:
            b = Gtk.Button(label=label)
            b.add_css_class("flat")
            if expand:
                b.set_hexpand(True)
            else:
                b.set_size_request(width, -1)
            b.connect("clicked", self._on_sort_clicked, key)
            hdr_row.append(b)
            self._sort_buttons[key] = b

        act_lbl = Gtk.Label(label="Ação", xalign=0.5)
        act_lbl.set_size_request(95, -1)
        act_lbl.add_css_class("ms-muted")
        hdr_row.append(act_lbl)
        tbl_card.append(hdr_row)
        tbl_card.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        sw = Gtk.ScrolledWindow()
        sw.set_vexpand(True)
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.proc_list = Gtk.ListBox()
        self.proc_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.proc_list.add_css_class("navigation-sidebar")
        self.proc_list.connect("row-selected", self._on_proc_selected)
        sw.set_child(self.proc_list)
        tbl_card.append(sw)

        box.append(tbl_card)
        self._update_sort_headers()
        self.sub_stack.add_named(box, "processes")

    def _update_sort_headers(self) -> None:
        titles = {"name": "Processo", "pid": "PID", "cpu": "CPU %", "gpu": "GPU / VRAM", "ram": "RAM"}
        for k, b in self._sort_buttons.items():
            arrow = (" ▼" if self._sort_desc else " ▲") if k == self._sort_key else ""
            b.set_label(titles[k] + arrow)

    def _on_sort_clicked(self, _btn: Gtk.Button, key: str) -> None:
        if self._sort_key == key:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_key = key
            self._sort_desc = key != "name"
        self._update_sort_headers()
        self._render_table()

    def _on_pause_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._paused = btn.get_active()
        btn.set_label("Retomar Lista" if self._paused else "Pausar Lista")
        if not self._paused:
            self.refresh_processes_async()

    def _on_timer_tick(self) -> bool:
        if self._page_visible and not self._paused and self.sub_stack.get_visible_child_name() == "processes":
            self.refresh_processes_async()
        return True

    def refresh_processes_async(self) -> None:
        if self._sampling_busy:
            return
        self._sampling_busy = True

        def worker() -> None:
            entries = self.sampler.sample()

            def apply() -> bool:
                self._sampling_busy = False
                self._entries = entries
                self._render_table()
                return False

            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True).start()

    def _sorted_filtered(self) -> list[ProcessEntry]:
        q = self.proc_search.get_text().strip().lower()
        items = self._entries
        if q:
            items = [e for e in items if q in e.name.lower() or q in str(e.pid) or q in e.cmdline.lower()]

        def key_fn(e: ProcessEntry) -> object:
            if self._sort_key == "name":
                return e.name.lower()
            if self._sort_key == "pid":
                return e.pid
            if self._sort_key == "gpu":
                return ((e.vram_mb or -1.0), (e.gpu_pct or -1.0), e.cpu_pct)
            if self._sort_key == "ram":
                return e.ram_mb
            return e.cpu_pct

        return sorted(items, key=key_fn, reverse=self._sort_desc)

    def _render_table(self) -> None:
        items = self._sorted_filtered()
        self.proc_count_pill.set_text(f"{len(items)} processos")
        visible = items[:85]

        child = self.proc_list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.proc_list.remove(child)
            child = nxt

        reselect_row = None
        for e in visible:
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row_box.set_margin_top(4)
            row_box.set_margin_bottom(4)
            row_box.set_margin_start(6)
            row_box.set_margin_end(6)

            name_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            name_col.set_hexpand(True)
            nl = Gtk.Label(label=e.name, xalign=0)
            nl.set_ellipsize(Pango.EllipsizeMode.END)
            nl.add_css_class("ms-section-title")
            cl = Gtk.Label(label=e.cmdline, xalign=0)
            cl.set_ellipsize(Pango.EllipsizeMode.END)
            cl.add_css_class("ms-muted")
            name_col.append(nl)
            name_col.append(cl)
            row_box.append(name_col)

            pid_lbl = Gtk.Label(label=str(e.pid), xalign=0.5)
            pid_lbl.set_size_request(80, -1)
            pid_lbl.add_css_class("ms-muted")

            cpu_lbl = Gtk.Label(label=f"{e.cpu_pct:.1f}%", xalign=0.5)
            cpu_lbl.set_size_request(90, -1)
            if e.cpu_pct >= 25.0:
                cpu_lbl.add_css_class("ms-pill-warn")

            if e.vram_mb is not None or e.gpu_pct is not None:
                v_txt = f"{e.vram_mb:.0f} MB" if e.vram_mb is not None else "--"
                g_txt = f" ({e.gpu_pct:.0f}%)" if e.gpu_pct is not None else ""
                gpu_str = v_txt + g_txt
            else:
                gpu_str = "--"
            gpu_lbl = Gtk.Label(label=gpu_str, xalign=0.5)
            gpu_lbl.set_size_request(135, -1)

            ram_str = f"{e.ram_mb / 1024:.2f} GB" if e.ram_mb >= 1024 else f"{e.ram_mb:.0f} MB"
            ram_lbl = Gtk.Label(label=ram_str, xalign=0.5)
            ram_lbl.set_size_request(105, -1)

            end_btn = Gtk.Button(label="Encerrar")
            end_btn.set_size_request(95, -1)
            end_btn.set_sensitive(not e.protected)
            if e.protected:
                end_btn.set_tooltip_text("Processo protegido do sistema / Mod Sense")
            end_btn.connect("clicked", self._on_row_kill_clicked, e.pid)

            row_box.append(pid_lbl)
            row_box.append(cpu_lbl)
            row_box.append(gpu_lbl)
            row_box.append(ram_lbl)
            row_box.append(end_btn)

            lrow = Gtk.ListBoxRow()
            lrow.set_child(row_box)
            lrow._proc_entry = e  # type: ignore[attr-defined]
            self.proc_list.append(lrow)
            if self._selected_pid == e.pid:
                reselect_row = lrow

        if reselect_row is not None:
            self.proc_list.select_row(reselect_row)
        else:
            self._update_action_buttons(None)

    def _on_proc_selected(self, _lb: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]) -> None:
        if row is None:
            self._selected_pid = None
            self._update_action_buttons(None)
            return
        e: ProcessEntry = getattr(row, "_proc_entry")
        self._selected_pid = e.pid
        self._update_action_buttons(e)

    def _update_action_buttons(self, e: Optional[ProcessEntry]) -> None:
        allow = e is not None and not e.protected
        self.kill_btn.set_sensitive(allow)
        self.force_kill_btn.set_sensitive(allow)

    def _on_row_kill_clicked(self, _btn: Gtk.Button, pid: int) -> None:
        ok, msg = terminate_process(pid, force=False)
        self.toast(msg)
        if ok:
            GLib.timeout_add(400, lambda: (self.refresh_processes_async(), False)[-1])

    def _kill_selected(self, force: bool) -> None:
        if self._selected_pid is None:
            return
        ok, msg = terminate_process(self._selected_pid, force=force)
        self.toast(msg)
        if ok:
            self._selected_pid = None
            GLib.timeout_add(400, lambda: (self.refresh_processes_async(), False)[-1])

    # ---------------- Cleaner Tab ---------------- #

    def _build_cleaner_view(self) -> None:
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_vexpand(True)
        sw.set_child(root)

        top_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        top_card.add_css_class("ms-card")
        t_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        t_box.set_hexpand(True)
        t1 = Gtk.Label(label="Limpeza Segura de Arquivos Temporários", xalign=0)
        t1.add_css_class("ms-section-title")
        self.clean_total_lbl = Gtk.Label(label="Clique em Analisar Espaço para calcular quanto pode ser liberado.", xalign=0)
        self.clean_total_lbl.add_css_class("ms-muted")
        t_box.append(t1)
        t_box.append(self.clean_total_lbl)

        self.scan_clean_btn = Gtk.Button(label="Analisar Espaço")
        self.scan_clean_btn.connect("clicked", lambda *_: self.scan_cleaner_async())
        self.run_clean_btn = Gtk.Button(label="Limpar Selecionados")
        self.run_clean_btn.add_css_class("suggested-action")
        self.run_clean_btn.connect("clicked", self._on_run_clean_clicked)
        top_card.append(t_box)
        top_card.append(self.scan_clean_btn)
        top_card.append(self.run_clean_btn)
        root.append(top_card)

        list_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        list_card.add_css_class("ms-card")
        for t in self._targets:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("ms-game-row")
            chk = Gtk.CheckButton()
            chk.set_active(t.default_checked)
            chk.set_valign(Gtk.Align.CENTER)
            chk.connect("toggled", lambda *_: self._update_clean_summary())

            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            info.set_hexpand(True)
            tl = Gtk.Label(label=t.title, xalign=0)
            tl.add_css_class("ms-section-title")
            dl = Gtk.Label(label=t.description, xalign=0)
            dl.add_css_class("ms-muted")
            dl.set_wrap(True)
            info.append(tl)
            info.append(dl)

            sz_lbl = Gtk.Label(label="-- MB")
            sz_lbl.add_css_class("ms-pill")
            sz_lbl.add_css_class("ms-pill-muted")
            sz_lbl.set_valign(Gtk.Align.CENTER)

            row.append(chk)
            row.append(info)
            row.append(sz_lbl)
            list_card.append(row)
            self._target_checks[t.key] = chk
            self._target_size_lbls[t.key] = sz_lbl

        root.append(list_card)

        # Gamer Junk Cleaner (Shader Caches, Logs & Orphan Compatdata)
        gamer_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        gamer_card.add_css_class("ms-card")
        gt_hdr = Gtk.Label(label="Limpeza Gamer (Shader Caches, Logs Steam & Prefixos Órfãos)", xalign=0)
        gt_hdr.add_css_class("ms-section-title")
        gamer_card.append(gt_hdr)
        self.gamer_clean_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        gamer_card.append(self.gamer_clean_box)
        root.append(gamer_card)

        self.sub_stack.add_named(sw, "cleaner")

    def scan_cleaner_async(self) -> None:
        if self._clean_busy:
            return
        self._clean_busy = True
        self.scan_clean_btn.set_sensitive(False)
        self.clean_total_lbl.set_text("Analisando diretórios temporários e caches gamer...")

        def worker() -> None:
            scanned = scan_clean_targets(self._targets)
            g_scanned = scan_gamer_junk(self._games)  # type: ignore[arg-type]

            def apply() -> bool:
                self._clean_busy = False
                self.scan_clean_btn.set_sensitive(True)
                for t in scanned:
                    lbl = self._target_size_lbls.get(t.key)
                    if lbl:
                        lbl.set_text(f"{_fmt_size(t.size_bytes)} • {t.file_count} arq." if t.available else "Ausente")
                self._render_gamer_cleaner_rows(g_scanned)
                self._update_clean_summary()
                return False

            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True).start()

    def _render_gamer_cleaner_rows(self, targets: list[GamerCleanTarget]) -> None:
        prev_states = {k: chk.get_active() for k, chk in self._gamer_checks.items()}
        self._gamer_targets = targets
        self._gamer_checks.clear()
        self._gamer_size_lbls.clear()

        ch = self.gamer_clean_box.get_first_child()
        while ch is not None:
            nxt = ch.get_next_sibling()
            self.gamer_clean_box.remove(ch)
            ch = nxt

        for gt in targets:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("ms-game-row")
            chk = Gtk.CheckButton()
            chk.set_active(prev_states.get(gt.key, gt.default_checked))
            chk.set_valign(Gtk.Align.CENTER)
            chk.connect("toggled", lambda *_: self._update_clean_summary())

            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            info.set_hexpand(True)
            tl = Gtk.Label(label=gt.title, xalign=0)
            tl.add_css_class("ms-section-title")
            dl = Gtk.Label(label=f"{gt.description} ({len(gt.paths)} item(ns))", xalign=0)
            dl.add_css_class("ms-muted")
            dl.set_wrap(True)
            info.append(tl)
            info.append(dl)

            sz_lbl = Gtk.Label(label=f"{_fmt_size(gt.size_bytes)} • {gt.file_count} arq." if gt.available else "Limpo")
            sz_lbl.add_css_class("ms-pill")
            sz_lbl.add_css_class("ms-pill-muted")
            sz_lbl.set_valign(Gtk.Align.CENTER)

            row.append(chk)
            row.append(info)
            row.append(sz_lbl)
            self.gamer_clean_box.append(row)
            self._gamer_checks[gt.key] = chk
            self._gamer_size_lbls[gt.key] = sz_lbl

    def _update_clean_summary(self) -> None:
        sel_bytes = 0
        sel_files = 0
        for t in self._targets:
            chk = self._target_checks.get(t.key)
            if chk and chk.get_active():
                sel_bytes += t.size_bytes
                sel_files += t.file_count
        for gt in self._gamer_targets:
            chk = self._gamer_checks.get(gt.key)
            if chk and chk.get_active():
                sel_bytes += gt.size_bytes
                sel_files += gt.file_count
        self.clean_total_lbl.set_text(f"Espaço selecionado para limpeza: {_fmt_size(sel_bytes)} ({sel_files} arquivos)")

    def _on_run_clean_clicked(self, _btn: Gtk.Button) -> None:
        if self._clean_busy:
            return
        selected = [t for t in self._targets if self._target_checks[t.key].get_active()]
        g_selected = [gt for gt in self._gamer_targets if self._gamer_checks.get(gt.key) and self._gamer_checks[gt.key].get_active()]
        if not selected and not g_selected:
            self.toast("Marque pelo menos uma categoria para limpar.")
            return
        self._clean_busy = True
        self.run_clean_btn.set_sensitive(False)
        self.clean_total_lbl.set_text("Limpando arquivos selecionados...")

        def worker() -> None:
            freed1, rem1, msgs1 = clean_selected_targets(selected) if selected else (0, 0, [])
            freed2, rem2, msgs2 = clean_gamer_targets(g_selected) if g_selected else (0, 0, [])
            freed = freed1 + freed2
            removed = rem1 + rem2
            msgs = [*msgs1, *msgs2]

            def done() -> bool:
                self._clean_busy = False
                self.run_clean_btn.set_sensitive(True)
                self.toast(f"Limpeza concluída: {_fmt_size(freed)} liberados ({removed} arquivos removidos).")
                if msgs:
                    self.toast(" | ".join(msgs))
                self.scan_cleaner_async()
                return False

            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()

    # ---------------- Proton-GE & Gaming Health Tab ---------------- #

    def _build_gaming_env_view(self) -> None:
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        sw.set_child(root)

        # Proton-GE card
        ge_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        ge_card.add_css_class("ms-card")
        ge_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        ge_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        ge_box.set_hexpand(True)
        ge_t = Gtk.Label(label="Instalador Proton-GE em 1 Clique", xalign=0)
        ge_t.add_css_class("ms-section-title")
        self.ge_status_lbl = Gtk.Label(label="Baixa a versão mais recente do GloriousEggroll direto para sua Steam.", xalign=0)
        self.ge_status_lbl.add_css_class("ms-muted")
        self.ge_status_lbl.set_wrap(True)
        ge_box.append(ge_t)
        ge_box.append(self.ge_status_lbl)

        self.ge_install_btn = Gtk.Button(label="Instalar Último Proton-GE")
        self.ge_install_btn.add_css_class("suggested-action")
        self.ge_install_btn.set_valign(Gtk.Align.CENTER)
        self.ge_install_btn.connect("clicked", self._on_install_proton_ge)
        ge_hdr.append(ge_box)
        ge_hdr.append(self.ge_install_btn)
        ge_card.append(ge_hdr)

        self.ge_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        ge_card.append(self.ge_list_box)
        root.append(ge_card)

        # Environment Health Checklist card
        env_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        env_card.add_css_class("ms-card")
        env_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        env_t = Gtk.Label(label="Diagnóstico do Ambiente Gamer Linux", xalign=0)
        env_t.add_css_class("ms-section-title")
        env_t.set_hexpand(True)
        env_ref = Gtk.Button(label="Reverificar")
        env_ref.connect("clicked", lambda *_: self.refresh_gaming_env())
        env_hdr.append(env_t)
        env_hdr.append(env_ref)
        env_card.append(env_hdr)

        self.env_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        env_card.append(self.env_list_box)
        root.append(env_card)

        # MangoHud Visual Preset Configurator card
        mh_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        mh_card.add_css_class("ms-card")
        mh_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        mh_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        mh_box.set_hexpand(True)
        mh_t = Gtk.Label(label="Configurador Visual do MangoHud (Overlay In-Game)", xalign=0)
        mh_t.add_css_class("ms-section-title")
        self.mh_status_lbl = Gtk.Label(label="Define o layout salvo em ~/.config/MangoHud/MangoHud.conf.", xalign=0)
        self.mh_status_lbl.add_css_class("ms-muted")
        self.mh_status_lbl.set_wrap(True)
        mh_box.append(mh_t)
        mh_box.append(self.mh_status_lbl)

        self._mh_keys = list(MANGOHUD_PRESETS.keys())
        self.mh_combo = Gtk.DropDown.new_from_strings([MANGOHUD_PRESETS[k]["label"] for k in self._mh_keys])
        self.mh_combo.connect("notify::selected", self._on_mh_combo_changed)
        self.mh_apply_btn = Gtk.Button(label="Aplicar Preset")
        self.mh_apply_btn.add_css_class("suggested-action")
        self.mh_apply_btn.connect("clicked", self._on_apply_mangohud)
        self.mh_osd_btn = Gtk.Button(label="Abrir Benchmark OSD")
        self.mh_osd_btn.set_tooltip_text("Abre a janela flutuante em tempo real estilo Afterburner / RTSS")
        self.mh_osd_btn.connect("clicked", self._on_open_osd_window)
        mh_hdr.append(mh_box)
        mh_hdr.append(self.mh_combo)
        mh_hdr.append(self.mh_apply_btn)
        mh_hdr.append(self.mh_osd_btn)
        mh_card.append(mh_hdr)

        osd_cfg_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        osd_fs_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        osd_fs_box.set_hexpand(True)
        osd_fs_box.append(Gtk.Label(label="Fonte do OSD:"))
        fs_adj = Gtk.Adjustment(
            value=max(10, min(28, int(self.cfg.get("osd_font_size", 15)))),
            lower=10,
            upper=28,
            step_increment=1,
            page_increment=2,
        )
        self.mh_font_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=fs_adj)
        self.mh_font_scale.set_digits(0)
        self.mh_font_scale.set_hexpand(True)
        self.mh_font_scale.connect("value-changed", self._on_osd_visual_changed)
        self.mh_font_val = Gtk.Label(label=f"{int(self.cfg.get('osd_font_size', 15))} px")
        osd_fs_box.append(self.mh_font_scale)
        osd_fs_box.append(self.mh_font_val)

        osd_gl_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        osd_gl_box.set_hexpand(True)
        osd_gl_box.append(Gtk.Label(label="Densidade Glass:"))
        gl_adj = Gtk.Adjustment(
            value=max(0, min(95, int(self.cfg.get("osd_glass_opacity", 78)))),
            lower=0,
            upper=95,
            step_increment=5,
            page_increment=10,
        )
        self.mh_glass_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=gl_adj)
        self.mh_glass_scale.set_digits(0)
        self.mh_glass_scale.set_hexpand(True)
        self.mh_glass_scale.connect("value-changed", self._on_osd_visual_changed)
        self.mh_glass_val = Gtk.Label(label=f"{int(self.cfg.get('osd_glass_opacity', 78))}%")
        osd_gl_box.append(self.mh_glass_scale)
        osd_gl_box.append(self.mh_glass_val)

        osd_cfg_row.append(osd_fs_box)
        osd_cfg_row.append(osd_gl_box)
        mh_card.append(osd_cfg_row)

        self.mh_preview_lbl = Gtk.Label(label="", xalign=0)
        self.mh_preview_lbl.add_css_class("ms-code")
        self.mh_preview_lbl.set_wrap(True)
        mh_card.append(self.mh_preview_lbl)
        root.append(mh_card)

        # Kernel & Latency Gamer Tuning card
        kern_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        kern_card.add_css_class("ms-card")
        kn_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        kn_t = Gtk.Label(label="Parâmetros de Kernel & Latência Gamer (Linux)", xalign=0)
        kn_t.add_css_class("ms-section-title")
        kn_t.set_hexpand(True)
        self.kn_apply_btn = Gtk.Button(label="Aplicar Tuning Seguro (sysctl)")
        self.kn_apply_btn.add_css_class("suggested-action")
        self.kn_apply_btn.connect("clicked", self._on_apply_kernel_tuning)
        kn_hdr.append(kn_t)
        kn_hdr.append(self.kn_apply_btn)
        kern_card.append(kn_hdr)

        self.kern_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        kern_card.append(self.kern_list_box)
        root.append(kern_card)

        self.sub_stack.add_named(sw, "gaming_env")

    def refresh_gaming_env(self) -> None:
        # Clear & rebuild Proton-GE installed list, env list, and kernel list
        for box in (self.ge_list_box, self.env_list_box, self.kern_list_box):
            ch = box.get_first_child()
            while ch is not None:
                nxt = ch.get_next_sibling()
                box.remove(ch)
                ch = nxt

        installed = list_installed_proton_ge()
        if not installed:
            lbl = Gtk.Label(label="Nenhum Proton-GE customizado instalado ainda.", xalign=0)
            lbl.add_css_class("ms-muted")
            self.ge_list_box.append(lbl)
        else:
            for name, path in installed:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                row.add_css_class("ms-game-row")
                info = Gtk.Label(label=f"{name}  ({path})", xalign=0)
                info.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
                info.set_hexpand(True)
                rem = Gtk.Button(label="Remover")
                rem.add_css_class("destructive-action")
                rem.connect("clicked", self._on_remove_proton_ge, path)
                row.append(info)
                row.append(rem)
                self.ge_list_box.append(row)

        for item in check_gaming_environment(self._library_paths):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("ms-game-row")
            vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            vb.set_hexpand(True)
            t = Gtk.Label(label=item.name, xalign=0)
            t.add_css_class("ms-section-title")
            d = Gtk.Label(label=item.detail, xalign=0)
            d.add_css_class("ms-muted")
            d.set_wrap(True)
            vb.append(t)
            vb.append(d)

            pill_txt = "OK" if item.status == "ok" else ("Opcional / Aviso" if item.status == "warn" else "Faltando")
            pill = Gtk.Label(label=pill_txt)
            pill.add_css_class("ms-pill")
            pill.add_css_class(
                "ms-pill-ok" if item.status == "ok" else ("ms-pill-warn" if item.status == "warn" else "ms-pill-danger")
            )
            pill.set_valign(Gtk.Align.CENTER)
            row.append(vb)
            row.append(pill)
            self.env_list_box.append(row)

        # MangoHud state & preview
        mhs = get_mangohud_state()
        ap = mhs.get("active_preset", "none")
        if ap in self._mh_keys:
            self.mh_combo.set_selected(self._mh_keys.index(ap))
        self.mh_status_lbl.set_text(
            f"MangoHud: {'instalado' if mhs['installed'] else 'não encontrado'} • Preset atual: {ap} • {mhs['config_path']}"
        )
        self._on_mh_combo_changed()

        # Kernel tuning diagnostics
        has_warn = False
        for kp in inspect_kernel_gaming_params():
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("ms-game-row")
            vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            vb.set_hexpand(True)
            tl = Gtk.Label(label=f"{kp.title}  —  Atual: {kp.current}", xalign=0)
            tl.add_css_class("ms-section-title")
            dl = Gtk.Label(label=f"Recomendado: {kp.recommended} • {kp.detail}", xalign=0)
            dl.add_css_class("ms-muted")
            dl.set_wrap(True)
            vb.append(tl)
            vb.append(dl)

            pill = Gtk.Label(label="OK" if kp.status == "ok" else "Ajustável")
            pill.add_css_class("ms-pill")
            pill.add_css_class("ms-pill-ok" if kp.status == "ok" else "ms-pill-warn")
            pill.set_valign(Gtk.Align.CENTER)
            if kp.status == "warn" and kp.key in ("vm.max_map_count", "kernel.split_lock_mitigate"):
                has_warn = True
            row.append(vb)
            row.append(pill)
            self.kern_list_box.append(row)
        self.kn_apply_btn.set_sensitive(has_warn)

    def _on_osd_visual_changed(self, *_args: object) -> None:
        if self._suppress_osd:
            return
        fs = int(round(self.mh_font_scale.get_value()))
        op = int(round(self.mh_glass_scale.get_value()))
        self.cfg["osd_font_size"] = fs
        self.cfg["osd_glass_opacity"] = op
        self.mh_font_val.set_text(f"{fs} px")
        self.mh_glass_val.set_text(f"{op}%")
        if self.on_save_cfg:
            self.on_save_cfg()
        else:
            save_config(self.cfg)
        self._on_mh_combo_changed()

    def _on_open_osd_window(self, _btn: Gtk.Button) -> None:
        ms_bin = shutil.which("mod-sense") or str(Path(sys.argv[0]).resolve())
        subprocess.Popen(
            [ms_bin, "--osd"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.toast("Janela Benchmark OSD aberta!")

    def _on_mh_combo_changed(self, *_args: object) -> None:
        idx = self.mh_combo.get_selected()
        if 0 <= idx < len(self._mh_keys):
            key = self._mh_keys[idx]
            spec = MANGOHUD_PRESETS[key]
            fs = int(round(self.mh_font_scale.get_value() * 1.4)) if hasattr(self, "mh_font_scale") else None
            op = int(round(self.mh_glass_scale.get_value())) if hasattr(self, "mh_glass_scale") else None
            rendered = render_mangohud_config(key, font_size=fs, glass_opacity_pct=op).strip()
            self.mh_preview_lbl.set_text(f"{spec['desc']}\n\n{rendered}")

    def _on_apply_mangohud(self, _btn: Gtk.Button) -> None:
        idx = self.mh_combo.get_selected()
        if 0 <= idx < len(self._mh_keys):
            key = self._mh_keys[idx]
            fs = int(round(self.mh_font_scale.get_value() * 1.4)) if hasattr(self, "mh_font_scale") else None
            op = int(round(self.mh_glass_scale.get_value())) if hasattr(self, "mh_glass_scale") else None
            self.cfg["mangohud_preset"] = key
            if self.on_save_cfg:
                self.on_save_cfg()
            else:
                save_config(self.cfg)
            ok, msg = apply_mangohud_preset(key, font_size=fs, glass_opacity_pct=op)
            self.toast(msg)
            if ok:
                self.refresh_gaming_env()

    def _on_apply_kernel_tuning(self, _btn: Gtk.Button) -> None:
        ok, msg = apply_recommended_kernel_params()
        self.toast(msg)
        if ok:
            self.refresh_gaming_env()

    def _on_install_proton_ge(self, _btn: Gtk.Button) -> None:
        if self._ge_busy:
            return
        self._ge_busy = True
        self.ge_install_btn.set_sensitive(False)
        self.ge_status_lbl.set_text("Consultando última versão do Proton-GE no GitHub...")

        def worker() -> None:
            ok, res = fetch_latest_proton_ge_release()
            if not ok or not isinstance(res, dict):
                GLib.idle_add(lambda: (self._finish_ge_install(False, str(res)), False)[-1])
                return
            tag = str(res["tag"])
            url = str(res["url"])
            sz = res["size_mb"]
            GLib.idle_add(lambda: (self.ge_status_lbl.set_text(f"Encontrada {tag} ({sz} MB) — iniciando download..."), False)[-1])
            ok2, msg = install_proton_ge_release(
                url,
                tag,
                progress_cb=lambda txt: GLib.idle_add(lambda: (self.ge_status_lbl.set_text(txt), False)[-1]),
            )
            GLib.idle_add(lambda: (self._finish_ge_install(ok2, msg), False)[-1])

        threading.Thread(target=worker, daemon=True).start()

    def _finish_ge_install(self, ok: bool, msg: str) -> None:
        self._ge_busy = False
        self.ge_install_btn.set_sensitive(True)
        self.ge_status_lbl.set_text(msg)
        self.toast(msg)
        self.refresh_gaming_env()

    def _on_remove_proton_ge(self, _btn: Gtk.Button, path: Path) -> None:
        ok, msg = remove_proton_ge(path)
        self.toast(msg)
        if ok:
            self.refresh_gaming_env()
