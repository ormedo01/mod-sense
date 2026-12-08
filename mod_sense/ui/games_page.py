"""Steam games library, per-game launch options, and direct launcher."""

from __future__ import annotations

import subprocess
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk, Gtk, Pango

from mod_sense.config import POWER_MODES
from mod_sense.core.cpu_power import detect_cpu_power_profile
from mod_sense.core.gamer_extras import (
    SaveSnapshot,
    create_save_snapshot,
    delete_save_snapshot,
    find_game_save_locations,
    list_save_snapshots,
    restore_save_snapshot,
)
from mod_sense.core.mod_manager import list_installed_mods
from mod_sense.core.power_fan import FanCurveController
from mod_sense.core.steam_library import (
    SteamGame,
    apply_steam_launch_options,
    format_steam_launch_options,
    launch_game,
    scan_all_games,
)


class GamesPage(Gtk.Box):
    def __init__(
        self,
        cfg: dict[str, Any],
        on_save_cfg: Callable[[], None],
        fan_ctrl: FanCurveController,
        toast_fn: Callable[[str], None],
        on_open_mods_for_game: Callable[[str], None],
        on_games_reloaded: Callable[[list[SteamGame]], None],
        on_game_launching: Callable[[str, str], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.cfg = cfg
        self.on_save_cfg = on_save_cfg
        self.fan_ctrl = fan_ctrl
        self.toast = toast_fn
        self.on_open_mods_for_game = on_open_mods_for_game
        self.on_games_reloaded = on_games_reloaded
        self.on_game_launching = on_game_launching

        self._games: list[SteamGame] = []
        self._selected: SteamGame | None = None
        self._suppress = False
        self._launch_locked = False

        # Left pane: search + game list
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left.set_size_request(370, -1)
        left.set_margin_top(16)
        left.set_margin_bottom(16)
        left.set_margin_start(16)
        left.set_margin_end(10)

        top_l = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label="Jogos Instalados", xalign=0)
        lbl.add_css_class("ms-title")
        lbl.set_hexpand(True)
        refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_btn.set_tooltip_text("Reescanear bibliotecas Steam / Heroic / Lutris")
        refresh_btn.connect("clicked", lambda *_: self.reload_games())
        top_l.append(lbl)
        top_l.append(refresh_btn)
        left.append(top_l)

        self.search_entry = Gtk.SearchEntry(placeholder_text="Filtrar jogo...")
        self.search_entry.connect("search-changed", lambda *_: self._render_list())
        left.append(self.search_entry)

        sw = Gtk.ScrolledWindow()
        sw.set_vexpand(True)
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.add_css_class("navigation-sidebar")
        self.listbox.connect("row-selected", self._on_row_selected)
        sw.set_child(self.listbox)
        left.append(sw)
        self.append(left)

        self.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        # Right pane: selected game config & launch
        right_sw = Gtk.ScrolledWindow()
        right_sw.set_hexpand(True)
        right_sw.set_vexpand(True)
        right_sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.detail_box.set_margin_top(18)
        self.detail_box.set_margin_bottom(24)
        self.detail_box.set_margin_start(20)
        self.detail_box.set_margin_end(20)
        right_sw.set_child(self.detail_box)
        self.append(right_sw)

        self._build_detail_widgets()

    def _build_detail_widgets(self) -> None:
        # Banner card
        banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        banner.add_css_class("ms-card")

        self.cover_pic = Gtk.Picture()
        self.cover_pic.set_size_request(214, 100)
        self.cover_pic.set_can_shrink(True)
        self.cover_pic.set_content_fit(Gtk.ContentFit.COVER)
        self.cover_pic.set_valign(Gtk.Align.CENTER)
        self.cover_pic.set_overflow(Gtk.Overflow.HIDDEN)
        self.cover_pic.add_css_class("ms-cover")
        banner.append(self.cover_pic)

        info_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        info_col.set_hexpand(True)
        info_col.set_valign(Gtk.Align.CENTER)

        # Row 1: Title + Mod status badge
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.game_title_lbl = Gtk.Label(label="Selecione um jogo", xalign=0)
        self.game_title_lbl.add_css_class("ms-title")
        self.game_title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.game_title_lbl.set_hexpand(True)

        self.mods_badge = Gtk.Label(label="0 mods")
        self.mods_badge.add_css_class("ms-pill")
        self.mods_badge.add_css_class("ms-pill-muted")
        self.mods_badge.set_valign(Gtk.Align.CENTER)
        title_row.append(self.game_title_lbl)
        title_row.append(self.mods_badge)

        # Row 2: Clean non-breaking metadata chips (Origem • AppID • Engine • Tamanho)
        chips_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.source_chip = Gtk.Label(label="Steam")
        self.source_chip.add_css_class("ms-pill")
        self.appid_chip = Gtk.Label(label="AppID --")
        self.appid_chip.add_css_class("ms-pill")
        self.appid_chip.add_css_class("ms-pill-muted")
        self.engine_chip = Gtk.Label(label="Engine")
        self.engine_chip.add_css_class("ms-pill")
        self.size_chip = Gtk.Label(label="0.0 GB")
        self.size_chip.add_css_class("ms-pill")
        self.size_chip.add_css_class("ms-pill-muted")
        chips_row.append(self.source_chip)
        chips_row.append(self.appid_chip)
        chips_row.append(self.engine_chip)
        chips_row.append(self.size_chip)

        # Row 3: Single-line ellipsized path + Open Folder button
        path_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.path_lbl = Gtk.Label(label="", xalign=0)
        self.path_lbl.add_css_class("ms-code")
        self.path_lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.path_lbl.set_selectable(True)
        self.path_lbl.set_hexpand(True)
        open_dir_btn = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        open_dir_btn.set_tooltip_text("Abrir pasta de instalação do jogo")
        open_dir_btn.connect("clicked", self._on_open_game_folder)
        path_row.append(self.path_lbl)
        path_row.append(open_dir_btn)

        # Row 4: Actions
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.play_btn = Gtk.Button(label="Jogar pelo Mod Sense")
        self.play_btn.add_css_class("suggested-action")
        self.play_btn.connect("clicked", self._on_play_clicked)
        self.mods_btn = Gtk.Button(label="Gerenciar Mods")
        self.mods_btn.connect("clicked", self._on_open_mods_clicked)
        self.protondb_btn = Gtk.Button(label="ProtonDB")
        self.protondb_btn.set_tooltip_text("Abrir relatório de compatibilidade no ProtonDB")
        self.protondb_btn.connect("clicked", self._on_open_protondb)
        self.running_pill = Gtk.Label(label="")
        self.running_pill.add_css_class("ms-pill")
        self.running_pill.add_css_class("ms-pill-warn")
        self.running_pill.set_visible(False)
        btn_row.append(self.play_btn)
        btn_row.append(self.mods_btn)
        btn_row.append(self.protondb_btn)
        btn_row.append(self.running_pill)

        info_col.append(title_row)
        info_col.append(chips_row)
        info_col.append(path_row)
        info_col.append(btn_row)
        banner.append(info_col)
        self.detail_box.append(banner)

        # Profile config card
        cfg_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        cfg_card.add_css_class("ms-card")
        c_title = Gtk.Label(label="Configurações de Execução do Jogo", xalign=0)
        c_title.add_css_class("ms-section-title")
        cfg_card.append(c_title)

        # Power mode dropdown
        pm_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        pm_lbl = Gtk.Label(label="Modo de Energia ao jogar", xalign=0)
        pm_lbl.set_hexpand(True)
        self.pm_keys = list(POWER_MODES.keys())
        self.pm_combo = Gtk.DropDown.new_from_strings([POWER_MODES[k]["label"] for k in self.pm_keys])
        self.pm_combo.connect("notify::selected", self._on_cfg_changed)
        pm_row.append(pm_lbl)
        pm_row.append(self.pm_combo)
        cfg_card.append(pm_row)

        # Switches
        self.fan_sw = self._add_switch_row(cfg_card, "Ativar curva segura de fans do Mod Sense", self._on_cfg_changed)
        self.dgpu_sw = self._add_switch_row(cfg_card, "Isolar placa de vídeo dedicada (evitar probing iGPU)", self._on_cfg_changed)
        self.dxvk_sw = self._add_switch_row(cfg_card, "Ativar DXVK_STATE_CACHE=1 (menos shader stutter)", self._on_cfg_changed)
        self.ue4ss_sw = self._add_switch_row(cfg_card, "Auto-injetar dwmapi.dll (UE4SS/Mods) se presente", self._on_cfg_changed)
        self.mangohud_sw = self._add_switch_row(cfg_card, "Ativar HUD MangoHud na tela (MANGOHUD=1)", self._on_cfg_changed)
        self.gamemode_sw = self._add_switch_row(cfg_card, "Ativar Feral GameMode (gamemoderun / prioridade CPU+I/O)", self._on_cfg_changed)
        self.ntsync_sw = self._add_switch_row(cfg_card, "Ativar PROTON_USE_NTSYNC=1 (sincronização moderna / menos latência)", self._on_cfg_changed)
        self.nvapi_sw = self._add_switch_row(cfg_card, "Ativar PROTON_ENABLE_NVAPI=1 (DLSS / NVIDIA Reflex no Proton)", self._on_cfg_changed)
        self.nvcache_sw = self._add_switch_row(cfg_card, "Cache estendido de Shaders NVIDIA (10 GB, evita re-compilação)", self._on_cfg_changed)

        # Per-game CPU TDP limit (W)
        self._cpu_prof = detect_cpu_power_profile()
        tdp_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        tdp_lbl = Gtk.Label(
            label=f"Limite TDP CPU exclusivo do jogo (W) — 0 usa padrão do modo ({self._cpu_prof.min_w}–{self._cpu_prof.max_w}W)",
            xalign=0,
        )
        tdp_lbl.set_wrap(True)
        tdp_lbl.set_hexpand(True)
        self.cpu_tdp_spin = Gtk.SpinButton.new_with_range(0, max(15, self._cpu_prof.max_w), 1)
        self.cpu_tdp_spin.set_value(0)
        self.cpu_tdp_spin.set_tooltip_text(
            f"0 = usa o TDP do modo de energia selecionado. Faixa segura do {self._cpu_prof.model_name}: {self._cpu_prof.min_w}W–{self._cpu_prof.max_w}W."
        )
        self.cpu_tdp_spin.connect("value-changed", self._on_cfg_changed)
        tdp_row.append(tdp_lbl)
        tdp_row.append(self.cpu_tdp_spin)
        cfg_card.append(tdp_row)

        # FPS Limit (DXVK_FRAME_RATE)
        fps_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        fps_lbl = Gtk.Label(label="Trava de FPS via DXVK (sem editar arquivos do jogo)", xalign=0)
        fps_lbl.set_hexpand(True)
        self._fps_values = [0, 30, 45, 60, 75, 90, 120, 144]
        self.fps_combo = Gtk.DropDown.new_from_strings(
            ["Sem trava" if v == 0 else f"{v} FPS" for v in self._fps_values]
        )
        self.fps_combo.connect("notify::selected", self._on_cfg_changed)
        fps_row.append(fps_lbl)
        fps_row.append(self.fps_combo)
        cfg_card.append(fps_row)

        # Extra args
        args_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        args_box.append(Gtk.Label(label="Argumentos extras:", xalign=0))
        self.extra_args_entry = Gtk.Entry(placeholder_text="ex: -USEALLAVAILABLECORES -dx11")
        self.extra_args_entry.set_hexpand(True)
        self.extra_args_entry.connect("changed", self._on_cfg_changed)
        args_box.append(self.extra_args_entry)
        cfg_card.append(args_box)
        self.detail_box.append(cfg_card)

        # Steam launch options card
        self.steam_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.steam_card.add_css_class("ms-card")
        st_hdr = Gtk.Label(label="Opções de Inicialização na Steam (integração completa Proton/Env)", xalign=0)
        st_hdr.add_css_class("ms-section-title")
        st_desc = Gtk.Label(
            label="Cole esta linha 1 única vez nas Propriedades do jogo na Steam para que o wrapper aplique energia, curva de fans e variáveis GPU/DXVK sempre que iniciar pela Steam ou pelo botão Jogar acima:",
            xalign=0,
        )
        st_desc.add_css_class("ms-muted")
        st_desc.set_wrap(True)

        cmd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.launch_cmd_lbl = Gtk.Label(label="", xalign=0)
        self.launch_cmd_lbl.add_css_class("ms-code")
        self.launch_cmd_lbl.set_selectable(True)
        self.launch_cmd_lbl.set_hexpand(True)
        self.launch_cmd_lbl.set_ellipsize(3)
        copy_btn = Gtk.Button(label="Copiar Opções")
        copy_btn.connect("clicked", self._on_copy_launch)
        apply_steam_btn = Gtk.Button(label="Aplicar Direto na Steam")
        apply_steam_btn.add_css_class("suggested-action")
        apply_steam_btn.set_tooltip_text("Grava no localconfig.vdf automaticamente (Steam precisa estar fechada)")
        apply_steam_btn.connect("clicked", self._on_apply_steam_launch)
        cmd_row.append(self.launch_cmd_lbl)
        cmd_row.append(copy_btn)
        cmd_row.append(apply_steam_btn)

        self.steam_card.append(st_hdr)
        self.steam_card.append(st_desc)
        self.steam_card.append(cmd_row)
        self.detail_box.append(self.steam_card)

        # Savegame Snapshot / Backup card
        save_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        save_card.add_css_class("ms-card")
        sv_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        sv_tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sv_tbox.set_hexpand(True)
        sv_t = Gtk.Label(label="Snapshots de Savegames & Configs (Backup Rápido)", xalign=0)
        sv_t.add_css_class("ms-section-title")
        self.save_loc_lbl = Gtk.Label(label="Detectando pastas de save do jogo...", xalign=0)
        self.save_loc_lbl.add_css_class("ms-muted")
        self.save_loc_lbl.set_wrap(True)
        sv_tbox.append(sv_t)
        sv_tbox.append(self.save_loc_lbl)
        self.create_snap_btn = Gtk.Button(label="Criar Snapshot Agora")
        self.create_snap_btn.add_css_class("suggested-action")
        self.create_snap_btn.set_valign(Gtk.Align.CENTER)
        self.create_snap_btn.connect("clicked", self._on_create_snapshot)
        sv_hdr.append(sv_tbox)
        sv_hdr.append(self.create_snap_btn)
        save_card.append(sv_hdr)

        self.save_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        save_card.append(self.save_list_box)
        self.detail_box.append(save_card)

    def _add_switch_row(self, parent: Gtk.Box, text: str, cb: Callable[..., None]) -> Gtk.Switch:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        lbl = Gtk.Label(label=text, xalign=0)
        lbl.set_hexpand(True)
        sw = Gtk.Switch()
        sw.connect("notify::active", cb)
        row.append(lbl)
        row.append(sw)
        parent.append(row)
        return sw

    def set_games(self, games: list[SteamGame]) -> None:
        self._games = games
        self._render_list()

    def refresh_mods_status(self) -> None:
        """Refresh active mod counters in the game list and selected game details."""
        selected_appid = self._selected.appid if self._selected else None
        self._render_list()
        if selected_appid:
            row = self.listbox.get_first_child()
            while row is not None:
                g = getattr(row, "_game", None)
                if g and g.appid == selected_appid:
                    self.listbox.select_row(row)
                    self._populate_detail(g)
                    break
                row = row.get_next_sibling()

    def reload_games(self) -> None:
        self._games = scan_all_games()
        self.on_games_reloaded(self._games)
        self._render_list()
        self.toast(f"{len(self._games)} jogo(s) encontrados (Steam / Heroic / Lutris).")

    def _render_list(self) -> None:
        child = self.listbox.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt

        q = self.search_entry.get_text().strip().lower()
        first_row = None
        for g in self._games:
            if q and q not in g.name.lower() and q not in g.appid:
                continue
            row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            row_box.set_margin_top(6)
            row_box.set_margin_bottom(6)
            row_box.set_margin_start(8)
            row_box.set_margin_end(8)

            name_lbl = Gtk.Label(label=g.name, xalign=0)
            name_lbl.add_css_class("ms-section-title")
            name_lbl.set_ellipsize(3)
            mods_n = len(list_installed_mods(g.appid))
            sz_gb = g.size_bytes / (1024 ** 3) if g.size_bytes else 0.0
            meta_txt = f"{g.source} • {g.engine} • {sz_gb:.1f} GB"
            if mods_n > 0:
                meta_txt += f" • {mods_n} mod(s)"
            sub_lbl = Gtk.Label(label=meta_txt, xalign=0)
            sub_lbl.add_css_class("ms-muted")
            sub_lbl.set_ellipsize(3)
            row_box.append(name_lbl)
            row_box.append(sub_lbl)

            row = Gtk.ListBoxRow()
            row.set_child(row_box)
            row._game = g  # type: ignore[attr-defined]
            self.listbox.append(row)
            if first_row is None:
                first_row = row

        if first_row is not None:
            self.listbox.select_row(first_row)

    def _on_row_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        g: SteamGame = getattr(row, "_game")
        self._selected = g
        self._populate_detail(g)

    def _get_game_cfg(self, appid: str) -> dict[str, Any]:
        games_cfg = self.cfg.setdefault("games", {})
        if appid not in games_cfg:
            games_cfg[appid] = {
                "power_mode": self.cfg.get("power_mode", "balanced"),
                "fan_curve": True,
                "isolate_dgpu": True,
                "dxvk_state_cache": True,
                "auto_dwmapi": True,
                "mangohud": False,
                "gamemode": False,
                "ntsync": True,
                "nvapi": True,
                "nv_shader_cache": True,
                "cpu_tdp_watts": 0,
                "fps_limit": 0,
                "extra_args": "",
            }
        return games_cfg[appid]

    def _populate_detail(self, g: SteamGame) -> None:
        self._suppress = True
        self.game_title_lbl.set_text(g.name)
        sz_gb = g.size_bytes / (1024 ** 3) if g.size_bytes else 0.0
        mods = list_installed_mods(g.appid)
        n_mods = len(mods)
        self.source_chip.set_text(g.source)
        self.appid_chip.set_text(f"AppID {g.appid}" if g.source == "Steam" else g.appid)
        self.engine_chip.set_text(g.engine)
        self.size_chip.set_text(f"{sz_gb:.1f} GB" if sz_gb > 0 else "N/D")
        self.steam_card.set_visible(g.source == "Steam")
        self.protondb_btn.set_visible(g.source == "Steam")
        if n_mods > 0:
            self.mods_badge.set_text(f"{n_mods} mod ativo" if n_mods == 1 else f"{n_mods} mods ativos")
            self.mods_badge.remove_css_class("ms-pill-muted")
            self.mods_badge.add_css_class("ms-pill-ok")
        else:
            self.mods_badge.set_text("Sem mods ativos")
            self.mods_badge.remove_css_class("ms-pill-ok")
            self.mods_badge.add_css_class("ms-pill-muted")
        self.path_lbl.set_text(str(g.install_dir))
        self.path_lbl.set_tooltip_text(str(g.install_dir))
        if g.cover_path and g.cover_path.exists():
            try:
                self.cover_pic.set_filename(str(g.cover_path))
                self.cover_pic.set_visible(True)
            except Exception:
                self.cover_pic.set_visible(False)
        else:
            self.cover_pic.set_visible(False)

        gc = self._get_game_cfg(g.appid)
        pm = gc.get("power_mode", self.cfg.get("power_mode", "balanced"))
        self.pm_combo.set_selected(self.pm_keys.index(pm) if pm in self.pm_keys else 1)
        self.fan_sw.set_active(bool(gc.get("fan_curve", True)))
        self.dgpu_sw.set_active(bool(gc.get("isolate_dgpu", True)))
        self.dxvk_sw.set_active(bool(gc.get("dxvk_state_cache", True)))
        self.ue4ss_sw.set_active(bool(gc.get("auto_dwmapi", True)))
        self.mangohud_sw.set_active(bool(gc.get("mangohud", False)))
        self.gamemode_sw.set_active(bool(gc.get("gamemode", False)))
        self.ntsync_sw.set_active(bool(gc.get("ntsync", True)))
        self.nvapi_sw.set_active(bool(gc.get("nvapi", True)))
        self.nvcache_sw.set_active(bool(gc.get("nv_shader_cache", True)))
        raw_tdp = int(gc.get("cpu_tdp_watts", 0) or 0)
        self.cpu_tdp_spin.set_value(max(0, min(self._cpu_prof.max_w, raw_tdp)))
        fps_val = int(gc.get("fps_limit", 0) or 0)
        self.fps_combo.set_selected(self._fps_values.index(fps_val) if fps_val in self._fps_values else 0)
        self.extra_args_entry.set_text(str(gc.get("extra_args", "")))
        self.launch_cmd_lbl.set_text(format_steam_launch_options(g.appid))
        self._refresh_save_snapshots(g)
        self._suppress = False

    def _refresh_save_snapshots(self, g: SteamGame) -> None:
        ch = self.save_list_box.get_first_child()
        while ch is not None:
            nxt = ch.get_next_sibling()
            self.save_list_box.remove(ch)
            ch = nxt

        locs = find_game_save_locations(g)
        self.save_loc_lbl.set_text(
            f"{len(locs)} pasta(s) de save/config mapeadas para snapshot."
            if locs
            else "Nenhuma pasta de save localizada no prefixo deste jogo."
        )
        self.create_snap_btn.set_sensitive(bool(locs))

        snaps = list_save_snapshots(g.appid)
        if not snaps:
            empty = Gtk.Label(label="Nenhum snapshot salvo para este jogo ainda.", xalign=0)
            empty.add_css_class("ms-muted")
            self.save_list_box.append(empty)
            return

        for snap in snaps:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("ms-game-row")
            mb = snap.size_bytes / (1024 * 1024)
            lbl = Gtk.Label(label=f"{snap.created_at}  •  {mb:.2f} MB ({snap.source_count} pasta(s))", xalign=0)
            lbl.set_hexpand(True)
            rest_btn = Gtk.Button(label="Restaurar")
            rest_btn.connect("clicked", self._on_restore_snapshot, snap)
            del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            del_btn.add_css_class("destructive-action")
            del_btn.set_tooltip_text("Excluir snapshot")
            del_btn.connect("clicked", self._on_delete_snapshot, snap)
            row.append(lbl)
            row.append(rest_btn)
            row.append(del_btn)
            self.save_list_box.append(row)

    def _on_create_snapshot(self, _btn: Gtk.Button) -> None:
        if not self._selected:
            return
        ok, msg, _ = create_save_snapshot(self._selected)
        self.toast(msg)
        self._refresh_save_snapshots(self._selected)

    def _on_restore_snapshot(self, _btn: Gtk.Button, snap: SaveSnapshot) -> None:
        if not self._selected:
            return
        ok, msg = restore_save_snapshot(snap, self._selected)
        self.toast(msg)
        if ok:
            self._refresh_save_snapshots(self._selected)

    def _on_delete_snapshot(self, _btn: Gtk.Button, snap: SaveSnapshot) -> None:
        ok, msg = delete_save_snapshot(snap)
        self.toast(msg)
        if self._selected:
            self._refresh_save_snapshots(self._selected)

    def _on_cfg_changed(self, *_args: Any) -> None:
        if self._suppress or self._selected is None:
            return
        gc = self._get_game_cfg(self._selected.appid)
        idx = self.pm_combo.get_selected()
        if 0 <= idx < len(self.pm_keys):
            gc["power_mode"] = self.pm_keys[idx]
        gc["fan_curve"] = self.fan_sw.get_active()
        gc["isolate_dgpu"] = self.dgpu_sw.get_active()
        gc["dxvk_state_cache"] = self.dxvk_sw.get_active()
        gc["auto_dwmapi"] = self.ue4ss_sw.get_active()
        gc["mangohud"] = self.mangohud_sw.get_active()
        gc["gamemode"] = self.gamemode_sw.get_active()
        gc["ntsync"] = self.ntsync_sw.get_active()
        gc["nvapi"] = self.nvapi_sw.get_active()
        gc["nv_shader_cache"] = self.nvcache_sw.get_active()
        tdp_val = int(self.cpu_tdp_spin.get_value())
        if tdp_val > 0:
            tdp_val = max(self._cpu_prof.min_w, min(self._cpu_prof.max_w, tdp_val))
        gc["cpu_tdp_watts"] = tdp_val
        fps_i = self.fps_combo.get_selected()
        if 0 <= fps_i < len(self._fps_values):
            gc["fps_limit"] = self._fps_values[fps_i]
        gc["extra_args"] = self.extra_args_entry.get_text().strip()
        self.on_save_cfg()

    def _on_copy_launch(self, _btn: Gtk.Button) -> None:
        if not self._selected:
            return
        cmd = format_steam_launch_options(self._selected.appid)
        disp = Gdk.Display.get_default()
        if disp:
            disp.get_clipboard().set(cmd)
        self.toast("Opções de inicialização copiadas! Cole nas Propriedades do jogo na Steam.")

    def _on_apply_steam_launch(self, _btn: Gtk.Button) -> None:
        if not self._selected or self._selected.source != "Steam":
            return
        ok, msg = apply_steam_launch_options(self._selected.appid)
        self.toast(msg)

    def _on_open_mods_clicked(self, _btn: Gtk.Button) -> None:
        if self._selected:
            self.on_open_mods_for_game(self._selected.appid)

    def _on_open_game_folder(self, _btn: Gtk.Button) -> None:
        if self._selected and self._selected.install_dir.exists():
            subprocess.Popen(["xdg-open", str(self._selected.install_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _on_open_protondb(self, _btn: Gtk.Button) -> None:
        if self._selected and self._selected.source == "Steam":
            url = f"https://www.protondb.com/app/{self._selected.appid}"
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def reload_from_cfg(self) -> None:
        """Refresh detail widgets after an external configuration import."""
        if self._selected is not None:
            self._populate_detail(self._selected)

    def update_launch_lock(self, active_game: Any, pending_name: str | None) -> None:
        """Block starting another game while a game is starting or currently running."""
        if active_game is not None:
            self._launch_locked = True
            self.play_btn.set_sensitive(False)
            if self._selected and str(active_game.appid) == str(self._selected.appid):
                self.play_btn.set_label("Jogo em Execução")
            else:
                self.play_btn.set_label("Outro Jogo em Execução")
            self.running_pill.set_text(f"Rodando: {active_game.name} (PID {active_game.main_pid})")
            self.running_pill.set_visible(True)
        elif pending_name:
            self._launch_locked = True
            self.play_btn.set_sensitive(False)
            self.play_btn.set_label("Iniciando Jogo...")
            self.running_pill.set_text(f"Iniciando {pending_name}...")
            self.running_pill.set_visible(True)
        else:
            self._launch_locked = False
            self.play_btn.set_sensitive(self._selected is not None)
            self.play_btn.set_label("Jogar pelo Mod Sense")
            self.running_pill.set_visible(False)

    def _on_play_clicked(self, _btn: Gtk.Button) -> None:
        if not self._selected or self._launch_locked:
            return
        self.on_game_launching(self._selected.appid, self._selected.name)
        ok, msg = launch_game(self._selected)
        if not ok:
            self.update_launch_lock(None, None)
        self.toast(f"{self._selected.name}: {msg}" if ok else msg)
