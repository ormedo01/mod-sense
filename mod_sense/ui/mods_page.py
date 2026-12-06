"""Per-game Mod Manager page: curated packs, Universal UE4/5 Anti-Stutter, and custom mod installer."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk

from mod_sense.core.mod_manager import (
    export_mod_pack_zip,
    import_mod_pack_zip,
    install_custom_mod_archive_or_dir,
    install_humanitz_perfopt_pack,
    install_universal_ue4_stutter_mod,
    list_installed_mods,
    read_game_config_text,
    save_game_config_text,
    uninstall_mod,
)
from mod_sense.core.steam_library import SteamGame, clear_shader_cache, get_dir_size_bytes


class ModsPage(Gtk.ScrolledWindow):
    def __init__(self, toast_fn: Callable[[str], None], on_mods_changed: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.toast = toast_fn
        self.on_mods_changed = on_mods_changed
        self._games: list[SteamGame] = []
        self._selected: SteamGame | None = None
        self._suppress = False
        self._pending_source: Path | None = None

        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        root.set_margin_top(18)
        root.set_margin_bottom(24)
        root.set_margin_start(20)
        root.set_margin_end(20)
        self.set_child(root)

        # Header + Game selector
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        t_lbl = Gtk.Label(label="Gerenciador de Mods por Jogo", xalign=0)
        t_lbl.add_css_class("ms-title")
        t_lbl.set_hexpand(True)
        self.game_dropdown = Gtk.DropDown.new_from_strings(["Nenhum jogo"])
        self.game_dropdown.set_size_request(280, -1)
        self.game_dropdown.connect("notify::selected", self._on_game_selected)
        open_dir_btn = Gtk.Button(label="Abrir Pasta do Jogo")
        open_dir_btn.connect("clicked", self._on_open_folder)
        hdr.append(t_lbl)
        hdr.append(self.game_dropdown)
        hdr.append(open_dir_btn)
        root.append(hdr)

        self.game_info_lbl = Gtk.Label(label="", xalign=0)
        self.game_info_lbl.add_css_class("ms-muted")
        root.append(self.game_info_lbl)

        # Curated Packs Card
        packs_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        packs_card.add_css_class("ms-card")
        p_hdr = Gtk.Label(label="Mods Integrados de Otimização (Backup Automático)", xalign=0)
        p_hdr.add_css_class("ms-section-title")
        packs_card.append(p_hdr)

        # HumanitZ Pack row
        self.hz_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.hz_row.add_css_class("ms-game-row")
        hz_info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hz_info.set_hexpand(True)
        hz_t = Gtk.Label(label="HumanitZ PerfOpt Pack v1.2 (UE4SS v4 + LevelPin + nostutter_vanilla + DXVK)", xalign=0)
        hz_t.add_css_class("ms-section-title")
        hz_d = Gtk.Label(
            label="Mantém 100% os gráficos, nitidez e sombras padrão do jogo; pré-aquece os 16 subníveis, otimiza hordas e elimina congelamentos ao dirigir.",
            xalign=0,
        )
        hz_d.add_css_class("ms-muted")
        hz_d.set_wrap(True)
        hz_info.append(hz_t)
        hz_info.append(hz_d)
        hz_btn = Gtk.Button(label="Instalar Pack")
        hz_btn.add_css_class("suggested-action")
        hz_btn.set_valign(Gtk.Align.CENTER)
        hz_btn.connect("clicked", self._on_install_hz_pack)
        self.hz_btn = hz_btn
        self.hz_row.append(hz_info)
        self.hz_row.append(hz_btn)
        packs_card.append(self.hz_row)

        # Universal UE4/5 Pack row
        self.ue_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.ue_row.add_css_class("ms-game-row")
        ue_info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        ue_info.set_hexpand(True)
        ue_t = Gtk.Label(label="Mod Universal Anti-Stutter UE4 / UE5 (Não-Visual + DXVK)", xalign=0)
        ue_t.add_css_class("ms-section-title")
        ue_d = Gtk.Label(
            label="Aplica CVars seguros de async streaming, GC incremental, shader cache e DXVK em qualquer jogo Unreal Engine sem reduzir qualidade visual.",
            xalign=0,
        )
        ue_d.add_css_class("ms-muted")
        ue_d.set_wrap(True)
        ue_info.append(ue_t)
        ue_info.append(ue_d)
        ue_btn = Gtk.Button(label="Aplicar Anti-Stutter")
        ue_btn.connect("clicked", self._on_install_ue_pack)
        ue_btn.set_valign(Gtk.Align.CENTER)
        self.ue_btn = ue_btn
        self.ue_row.append(ue_info)
        self.ue_row.append(ue_btn)
        packs_card.append(self.ue_row)
        root.append(packs_card)

        # Custom Mod Installer Card
        custom_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        custom_card.add_css_class("ms-card")
        c_hdr = Gtk.Label(label="Adicionar Mod Personalizado (.zip, arquivo ou pasta)", xalign=0)
        c_hdr.add_css_class("ms-section-title")
        custom_card.append(c_hdr)

        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mod_name_entry = Gtk.Entry(placeholder_text="Nome do Mod (ex: Reshade, Texturas HD, Lua Fix)")
        self.mod_name_entry.set_hexpand(True)
        self.dest_keys = ["root", "binaries", "paks", "ue_config"]
        self.dest_combo = Gtk.DropDown.new_from_strings(
            ["Raiz do Jogo", "Binaries/Win64", "Unreal Content/Paks/~mods", "Unreal Saved/Config"]
        )
        row1.append(self.mod_name_entry)
        row1.append(self.dest_combo)
        custom_card.append(row1)

        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.source_lbl = Gtk.Label(label="Nenhum arquivo/pasta selecionado", xalign=0)
        self.source_lbl.add_css_class("ms-muted")
        self.source_lbl.set_hexpand(True)
        self.source_lbl.set_ellipsize(3)
        pick_zip_btn = Gtk.Button(label="Escolher .zip / Arquivo")
        pick_zip_btn.connect("clicked", self._on_pick_file)
        pick_dir_btn = Gtk.Button(label="Escolher Pasta")
        pick_dir_btn.connect("clicked", self._on_pick_folder)
        install_custom_btn = Gtk.Button(label="Instalar Mod")
        install_custom_btn.add_css_class("suggested-action")
        install_custom_btn.connect("clicked", self._on_install_custom)
        row2.append(self.source_lbl)
        row2.append(pick_zip_btn)
        row2.append(pick_dir_btn)
        row2.append(install_custom_btn)
        custom_card.append(row2)
        root.append(custom_card)

        # Installed Mods List Card
        inst_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        inst_card.add_css_class("ms-card")
        i_hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        i_hdr = Gtk.Label(label="Mods Instalados Neste Jogo", xalign=0)
        i_hdr.add_css_class("ms-section-title")
        i_hdr.set_hexpand(True)
        self.import_btn = Gtk.Button(label="Importar Mod Pack (.zip)")
        self.import_btn.connect("clicked", self._on_import_modpack)
        self.export_btn = Gtk.Button(label="Exportar Mod Pack (.zip)")
        self.export_btn.connect("clicked", self._on_export_modpack)
        i_hdr_row.append(i_hdr)
        i_hdr_row.append(self.import_btn)
        i_hdr_row.append(self.export_btn)
        inst_card.append(i_hdr_row)

        self.installed_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        inst_card.append(self.installed_box)
        root.append(inst_card)

        # Quick Visual Editor for dxvk.conf & Engine.ini
        cfg_ed_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        cfg_ed_card.add_css_class("ms-card")
        ed_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ed_t = Gtk.Label(label="Editor Rápido de Configuração (dxvk.conf / Engine.ini)", xalign=0)
        ed_t.add_css_class("ms-section-title")
        ed_t.set_hexpand(True)
        self._cfg_kinds = ["dxvk", "engine"]
        self.cfg_kind_combo = Gtk.DropDown.new_from_strings(["dxvk.conf", "Engine.ini (Unreal)"])
        self.cfg_kind_combo.connect("notify::selected", lambda *_: self._load_config_into_editor())
        reload_cfg_btn = Gtk.Button(label="Recarregar")
        reload_cfg_btn.connect("clicked", lambda *_: self._load_config_into_editor())
        save_cfg_btn = Gtk.Button(label="Salvar com Backup")
        save_cfg_btn.add_css_class("suggested-action")
        save_cfg_btn.connect("clicked", self._on_save_config_editor)
        ed_hdr.append(ed_t)
        ed_hdr.append(self.cfg_kind_combo)
        ed_hdr.append(reload_cfg_btn)
        ed_hdr.append(save_cfg_btn)
        cfg_ed_card.append(ed_hdr)

        self.cfg_path_lbl = Gtk.Label(label="", xalign=0)
        self.cfg_path_lbl.add_css_class("ms-muted")
        cfg_ed_card.append(self.cfg_path_lbl)

        ed_sw = Gtk.ScrolledWindow()
        ed_sw.set_min_content_height(155)
        ed_sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.cfg_textview = Gtk.TextView()
        self.cfg_textview.set_monospace(True)
        self.cfg_textview.add_css_class("ms-code")
        ed_sw.set_child(self.cfg_textview)
        cfg_ed_card.append(ed_sw)
        root.append(cfg_ed_card)

        # Shader Cache & Proton Prefix Card
        self.cache_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.cache_card.add_css_class("ms-card")
        c_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        c_box.set_hexpand(True)
        c_title = Gtk.Label(label="Armazenamento Proton & Shader Cache", xalign=0)
        c_title.add_css_class("ms-section-title")
        self.cache_lbl = Gtk.Label(label="Calculando...", xalign=0)
        self.cache_lbl.add_css_class("ms-muted")
        c_box.append(c_title)
        c_box.append(self.cache_lbl)
        self.clear_cache_btn = Gtk.Button(label="Limpar Shader Cache")
        self.clear_cache_btn.set_valign(Gtk.Align.CENTER)
        self.clear_cache_btn.connect("clicked", self._on_clear_shader_cache)
        self.cache_card.append(c_box)
        self.cache_card.append(self.clear_cache_btn)
        root.append(self.cache_card)

    def set_games(self, games: list[SteamGame]) -> None:
        self._suppress = True
        self._games = games
        names = [f"{g.name} ({g.appid})" for g in games] or ["Nenhum jogo Steam encontrado"]
        self.game_dropdown.set_model(Gtk.StringList.new(names))
        self._suppress = False
        if games:
            self.game_dropdown.set_selected(0)
            self._selected = games[0]
            self._refresh_game_state()

    def select_game_by_appid(self, appid: str) -> None:
        for i, g in enumerate(self._games):
            if g.appid == appid:
                self.game_dropdown.set_selected(i)
                self._selected = g
                self._refresh_game_state()
                break

    def _on_game_selected(self, *_args: object) -> None:
        if self._suppress or not self._games:
            return
        idx = self.game_dropdown.get_selected()
        if 0 <= idx < len(self._games):
            self._selected = self._games[idx]
            self._refresh_game_state()

    def _refresh_game_state(self) -> None:
        g = self._selected
        if not g:
            return
        self.game_info_lbl.set_text(f"Engine: {g.engine}  •  Pasta: {g.install_dir}")
        self.hz_row.set_visible(g.appid == "1766060" or "humanitz" in g.name.lower())
        self.ue_row.set_visible("Unreal" in g.engine)

        # Rebuild installed mods list
        child = self.installed_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.installed_box.remove(child)
            child = nxt

        mods = list_installed_mods(g.appid)
        mod_ids = {m.mod_id for m in mods}
        if "humanitz_perfopt" in mod_ids:
            self.hz_btn.set_label("Reinstalar Pack (Ativo)")
            self.hz_btn.remove_css_class("suggested-action")
        else:
            self.hz_btn.set_label("Instalar Pack")
            self.hz_btn.add_css_class("suggested-action")

        if "ue4_antistutter" in mod_ids:
            self.ue_btn.set_label("Reaplicar Anti-Stutter (Ativo)")
        else:
            self.ue_btn.set_label("Aplicar Anti-Stutter")

        self.export_btn.set_sensitive(len(mods) > 0)
        self._refresh_cache_card(g)
        self._load_config_into_editor()

        if not mods:
            empty = Gtk.Label(label="Nenhum mod gerenciado instalado para este jogo.", xalign=0)
            empty.add_css_class("ms-muted")
            self.installed_box.append(empty)
            return

        for m in mods:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("ms-game-row")
            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            info.set_hexpand(True)
            tl = Gtk.Label(label=m.name, xalign=0)
            tl.add_css_class("ms-section-title")
            dl = Gtk.Label(label=f"Instalado em {m.installed_at}  •  {len(m.files)} arquivo(s) rastreado(s)", xalign=0)
            dl.add_css_class("ms-muted")
            info.append(tl)
            info.append(dl)

            rem_btn = Gtk.Button(label="Desinstalar e Restaurar Backup")
            rem_btn.add_css_class("destructive-action")
            rem_btn.set_valign(Gtk.Align.CENTER)
            rem_btn.connect("clicked", self._on_uninstall_mod, g.appid, m.mod_id)
            row.append(info)
            row.append(rem_btn)
            self.installed_box.append(row)

    def _notify_mods_changed(self) -> None:
        self._refresh_game_state()
        if self.on_mods_changed:
            self.on_mods_changed()

    def _on_install_hz_pack(self, _btn: Gtk.Button) -> None:
        if not self._selected:
            return
        ok, msg = install_humanitz_perfopt_pack(self._selected)
        self.toast(msg)
        self._notify_mods_changed()

    def _on_install_ue_pack(self, _btn: Gtk.Button) -> None:
        if not self._selected:
            return
        ok, msg = install_universal_ue4_stutter_mod(self._selected)
        self.toast(msg)
        self._notify_mods_changed()

    def _on_uninstall_mod(self, _btn: Gtk.Button, appid: str, mod_id: str) -> None:
        ok, msg = uninstall_mod(appid, mod_id)
        self.toast(msg)
        self._notify_mods_changed()

    def _on_pick_file(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.FileDialog(title="Escolher arquivo ou .zip do Mod")
        dlg.open(self.get_root(), None, self._on_file_picked)

    def _on_file_picked(self, dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            f = dlg.open_finish(res)
            if f and f.get_path():
                self._pending_source = Path(f.get_path())
                self.source_lbl.set_text(str(self._pending_source))
                if not self.mod_name_entry.get_text().strip():
                    self.mod_name_entry.set_text(self._pending_source.stem)
        except Exception:
            pass

    def _on_pick_folder(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.FileDialog(title="Escolher pasta do Mod")
        dlg.select_folder(self.get_root(), None, self._on_folder_picked)

    def _on_folder_picked(self, dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            f = dlg.select_folder_finish(res)
            if f and f.get_path():
                self._pending_source = Path(f.get_path())
                self.source_lbl.set_text(str(self._pending_source))
                if not self.mod_name_entry.get_text().strip():
                    self.mod_name_entry.set_text(self._pending_source.name)
        except Exception:
            pass

    def _on_install_custom(self, _btn: Gtk.Button) -> None:
        if not self._selected or not self._pending_source:
            self.toast("Selecione um jogo e o arquivo/pasta do mod primeiro.")
            return
        name = self.mod_name_entry.get_text().strip() or self._pending_source.name
        idx = self.dest_combo.get_selected()
        dest = self.dest_keys[idx] if 0 <= idx < len(self.dest_keys) else "root"
        ok, msg = install_custom_mod_archive_or_dir(self._selected, self._pending_source, name, dest)
        self.toast(msg)
        self._notify_mods_changed()

    def _refresh_cache_card(self, g: SteamGame) -> None:
        has_paths = bool(g.compatdata_dir or g.shadercache_dir)
        self.cache_card.set_visible(has_paths)
        if not has_paths:
            return
        self.cache_lbl.set_text("Calculando tamanho de compatdata e shadercache...")
        self.clear_cache_btn.set_sensitive(bool(g.shadercache_dir and g.shadercache_dir.exists()))
        target_appid = g.appid

        def worker() -> None:
            compat_mb = get_dir_size_bytes(g.compatdata_dir) / (1024 * 1024)
            shader_mb = get_dir_size_bytes(g.shadercache_dir) / (1024 * 1024)
            txt = f"Prefixo Proton (compatdata): {compat_mb:.1f} MB  •  Shader Cache: {shader_mb:.1f} MB"
            GLib.idle_add(lambda: (self._selected and self._selected.appid == target_appid and self.cache_lbl.set_text(txt), False)[-1])

        threading.Thread(target=worker, daemon=True).start()

    def _on_clear_shader_cache(self, _btn: Gtk.Button) -> None:
        if not self._selected:
            return
        ok, msg = clear_shader_cache(self._selected)
        self.toast(msg)
        if ok:
            self._refresh_cache_card(self._selected)

    def _on_export_modpack(self, _btn: Gtk.Button) -> None:
        if not self._selected:
            return
        dlg = Gtk.FileDialog(title="Exportar Mod Pack (.zip)")
        slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in self._selected.name.lower()).strip("_")
        dlg.set_initial_name(f"{slug}_modpack.zip")
        dlg.save(self.get_root(), None, self._on_export_done)

    def _on_export_done(self, dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        if not self._selected:
            return
        try:
            f = dlg.save_finish(res)
            if f and f.get_path():
                ok, msg = export_mod_pack_zip(self._selected, Path(f.get_path()))
                self.toast(msg)
        except Exception:
            pass

    def _on_import_modpack(self, _btn: Gtk.Button) -> None:
        if not self._selected:
            return
        dlg = Gtk.FileDialog(title="Importar Mod Pack (.zip)")
        dlg.open(self.get_root(), None, self._on_import_done)

    def _on_import_done(self, dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        if not self._selected:
            return
        try:
            f = dlg.open_finish(res)
            if f and f.get_path():
                ok, msg = import_mod_pack_zip(self._selected, Path(f.get_path()))
                self.toast(msg)
                self._notify_mods_changed()
        except Exception:
            pass

    def _load_config_into_editor(self) -> None:
        if not self._selected:
            return
        idx = self.cfg_kind_combo.get_selected()
        kind = self._cfg_kinds[idx] if 0 <= idx < len(self._cfg_kinds) else "dxvk"
        p, txt = read_game_config_text(self._selected, kind)
        buf = self.cfg_textview.get_buffer()
        if p is None:
            self.cfg_path_lbl.set_text("Engine.ini indisponível para este jogo (não é Unreal Engine ou prefixo ainda não criado).")
            buf.set_text("")
            self.cfg_textview.set_sensitive(False)
        else:
            status = "existente" if p.exists() else "será criado ao salvar"
            self.cfg_path_lbl.set_text(f"Arquivo ({status}): {p}")
            self.cfg_textview.set_sensitive(True)
            buf.set_text(txt)

    def _on_save_config_editor(self, _btn: Gtk.Button) -> None:
        if not self._selected:
            return
        idx = self.cfg_kind_combo.get_selected()
        kind = self._cfg_kinds[idx] if 0 <= idx < len(self._cfg_kinds) else "dxvk"
        buf = self.cfg_textview.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
        ok, msg = save_game_config_text(self._selected, kind, text)
        self.toast(msg)
        if ok:
            self._load_config_into_editor()

    def _on_open_folder(self, _btn: Gtk.Button) -> None:
        if self._selected and self._selected.install_dir.exists():
            subprocess.Popen(["xdg-open", str(self._selected.install_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
