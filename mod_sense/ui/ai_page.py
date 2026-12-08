"""Hybrid AI Optimizer page: OpenCode CLI + OpenRouter / OpenAI-compatible LLM integration."""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk, GLib, Gtk

from mod_sense.config import load_secrets, save_secrets
from mod_sense.core.ai_assistant import (
    build_context_preamble,
    call_openai_compatible_api,
    find_opencode_bin,
    run_opencode_prompt,
)
from mod_sense.core.steam_library import SteamGame
from mod_sense.core.telemetry import TelemetryMonitor

CODE_BLOCK_RE = re.compile(r"```(?:[a-zA-Z0-9_-]*)\n(.*?)```", re.DOTALL)


class AIPage(Gtk.Box):
    def __init__(
        self,
        cfg: dict[str, Any],
        on_save_cfg: Callable[[], None],
        monitor: TelemetryMonitor,
        toast_fn: Callable[[str], None],
        on_llm_config_changed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.cfg = cfg
        self.on_save_cfg = on_save_cfg
        self.monitor = monitor
        self.toast = toast_fn
        self.on_llm_config_changed = on_llm_config_changed
        self.secrets = load_secrets()
        self._games: list[SteamGame] = []
        self._history: list[dict[str, str]] = []
        self._busy = False
        self._last_code_block = ""

        self.set_margin_top(16)
        self.set_margin_bottom(16)
        self.set_margin_start(20)
        self.set_margin_end(20)

        # Header
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        t_lbl = Gtk.Label(label="Assistente IA (OpenCode & OpenRouter)", xalign=0)
        t_lbl.add_css_class("ms-title")
        t_lbl.set_hexpand(True)

        opencode_bin = find_opencode_bin(self.cfg["ai"].get("opencode_path", ""))
        self.oc_pill = Gtk.Label(label="OpenCode: Detectado" if opencode_bin else "OpenCode: Não instalado")
        self.oc_pill.add_css_class("ms-pill")
        self.oc_pill.add_css_class("ms-pill-ok" if opencode_bin else "ms-pill-warn")

        term_btn = Gtk.Button(label="Abrir OpenCode na Pasta do Jogo")
        term_btn.connect("clicked", self._on_open_opencode_terminal)
        term_btn.set_sensitive(bool(opencode_bin))

        hdr.append(t_lbl)
        hdr.append(self.oc_pill)
        hdr.append(term_btn)
        self.append(hdr)

        # Provider / Connection Card
        conn_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        conn_card.add_css_class("ms-card")

        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.backend_keys = ["opencode", "openrouter", "custom_api"]
        self.backend_combo = Gtk.DropDown.new_from_strings(
            ["OpenCode CLI (agente local)", "OpenRouter API (direta)", "API OpenAI-Compatível / Ollama"]
        )
        cur_bk = self.cfg["ai"].get("backend", "opencode")
        self.backend_combo.set_selected(self.backend_keys.index(cur_bk) if cur_bk in self.backend_keys else 0)
        self.backend_combo.connect("notify::selected", self._on_settings_changed)

        self.game_combo = Gtk.DropDown.new_from_strings(["Sem jogo selecionado (apenas hardware)"])
        self.game_combo.set_hexpand(True)

        row1.append(Gtk.Label(label="Motor IA:"))
        row1.append(self.backend_combo)
        row1.append(Gtk.Label(label="Contexto do Jogo:"))
        row1.append(self.game_combo)
        conn_card.append(row1)

        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.url_entry = Gtk.Entry(placeholder_text="URL base (ex: http://127.0.0.1:11434/v1)")
        self.url_entry.set_text(self.cfg["ai"].get("custom_base_url", ""))
        self.url_entry.set_hexpand(True)
        self.url_entry.connect("changed", self._on_settings_changed)

        self.model_entry = Gtk.Entry(placeholder_text="Modelo (ex: google/gemini-2.5-flash ou deixe vazio no OpenCode)")
        self.model_entry.set_hexpand(True)
        self.model_entry.connect("changed", self._on_settings_changed)

        self.key_entry = Gtk.PasswordEntry()
        self.key_entry.set_show_peek_icon(True)
        self.key_entry.set_property("placeholder-text", "API Key (salva local em chmod 600)")
        self.key_entry.set_hexpand(True)
        self.key_entry.connect("changed", self._on_key_changed)

        row2.append(self.url_entry)
        row2.append(self.model_entry)
        row2.append(self.key_entry)
        conn_card.append(row2)
        self.append(conn_card)

        # Quick Prompt Buttons
        quick_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for title, prompt in [
            (
                "Diagnosticar travamentos",
                "Analise meu hardware e o jogo selecionado e liste as prováveis causas de travamentos/stutter (GPU/VRAM, CPU, shader, streaming) e o que ajustar.",
            ),
            (
                "Gerar Engine.ini + dxvk.conf",
                "Gere configurações seguras de Engine.ini e dxvk.conf para o jogo selecionado eliminando stutters sem piorar nitidez, resolução ou sombras originais.",
            ),
            (
                "Criar script Lua UE4SS",
                "Crie um script Lua UE4SS seguro para o jogo selecionado focado em reduzir hitches de streaming/GC/NavMesh em tempo de execução.",
            ),
        ]:
            b = Gtk.Button(label=title)
            b.connect("clicked", self._on_quick_prompt, prompt)
            quick_box.append(b)

        self.save_code_btn = Gtk.Button(label="Salvar Último Código no Jogo")
        self.save_code_btn.set_halign(Gtk.Align.END)
        self.save_code_btn.set_hexpand(True)
        self.save_code_btn.set_sensitive(False)
        self.save_code_btn.connect("clicked", self._on_save_last_code)
        quick_box.append(self.save_code_btn)
        self.append(quick_box)

        # Chat messages area
        chat_sw = Gtk.ScrolledWindow()
        chat_sw.set_vexpand(True)
        chat_sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.chat_sw = chat_sw
        self.chat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        chat_sw.set_child(self.chat_box)
        self.append(chat_sw)

        self._append_message(
            "bot",
            "Pronto! Selecione o motor (**OpenCode CLI** ou **OpenRouter API**), escolha o jogo acima e descreva o problema de desempenho ou o mod que deseja criar.",
        )

        # Prompt input bar
        inp_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.prompt_entry = Gtk.Entry(placeholder_text="Pergunte algo ou peça uma otimização/mod para o jogo selecionado...")
        self.prompt_entry.set_hexpand(True)
        self.prompt_entry.connect("activate", lambda *_: self._on_send_clicked())
        self.send_btn = Gtk.Button(label="Enviar")
        self.send_btn.add_css_class("suggested-action")
        self.send_btn.connect("clicked", lambda *_: self._on_send_clicked())
        inp_box.append(self.prompt_entry)
        inp_box.append(self.send_btn)
        self.append(inp_box)

        self._sync_backend_fields()

    def set_games(self, games: list[SteamGame]) -> None:
        self._games = games
        items = ["Sem jogo selecionado (apenas hardware)"] + [f"{g.name} ({g.appid})" for g in games]
        self.game_combo.set_model(Gtk.StringList.new(items))
        self.game_combo.set_selected(1 if games else 0)

    def _selected_game(self) -> SteamGame | None:
        idx = self.game_combo.get_selected()
        if idx > 0 and (idx - 1) < len(self._games):
            return self._games[idx - 1]
        return None

    def _sync_backend_fields(self) -> None:
        idx = self.backend_combo.get_selected()
        bk = self.backend_keys[idx] if 0 <= idx < len(self.backend_keys) else "opencode"
        self.url_entry.set_visible(bk == "custom_api")
        self.key_entry.set_visible(bk != "opencode")
        if bk == "openrouter":
            self.model_entry.set_text(self.cfg["ai"].get("openrouter_model", "google/gemini-2.5-flash"))
            self.key_entry.set_text(self.secrets.get("openrouter_api_key", ""))
        elif bk == "custom_api":
            self.model_entry.set_text(self.cfg["ai"].get("custom_model", ""))
            self.key_entry.set_text(self.secrets.get("custom_api_key", ""))
        else:
            self.model_entry.set_text(self.cfg["ai"].get("opencode_model", ""))

    def _on_settings_changed(self, *_args: object) -> None:
        idx = self.backend_combo.get_selected()
        bk = self.backend_keys[idx] if 0 <= idx < len(self.backend_keys) else "opencode"
        prev_bk = self.cfg["ai"].get("backend", "opencode")
        self.cfg["ai"]["backend"] = bk
        if bk != prev_bk:
            self._sync_backend_fields()
        else:
            if bk == "openrouter":
                self.cfg["ai"]["openrouter_model"] = self.model_entry.get_text().strip()
            elif bk == "custom_api":
                self.cfg["ai"]["custom_base_url"] = self.url_entry.get_text().strip()
                self.cfg["ai"]["custom_model"] = self.model_entry.get_text().strip()
            else:
                self.cfg["ai"]["opencode_model"] = self.model_entry.get_text().strip()
        self.on_save_cfg()
        if self.on_llm_config_changed:
            self.on_llm_config_changed()

    def _on_key_changed(self, *_args: object) -> None:
        bk = self.cfg["ai"].get("backend", "opencode")
        if bk == "openrouter":
            self.secrets["openrouter_api_key"] = self.key_entry.get_text().strip()
        elif bk == "custom_api":
            self.secrets["custom_api_key"] = self.key_entry.get_text().strip()
        save_secrets(self.secrets)
        if self.on_llm_config_changed:
            self.on_llm_config_changed()

    def receive_profiler_report(self, appid: str, report_md: str) -> None:
        """Select the profiled game and run LLM diagnosis on the stutter report."""
        for i, g in enumerate(self._games):
            if g.appid == appid:
                self.game_combo.set_selected(i + 1)
                break
        self.prompt_entry.set_text(
            "Analise este relatório do Stutter Profiler e sugira ajustes precisos (sem degradar nitidez/sombras):\n\n"
            + report_md
        )
        self._on_send_clicked()

    def ask_custom_prompt(self, prompt: str) -> None:
        """Populate and submit a diagnostic or optimization prompt directly."""
        self.prompt_entry.set_text(prompt)
        self._on_send_clicked()

    def _append_message(self, role: str, text: str) -> None:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("ms-ai-user" if role == "user" else "ms-ai-bot")
        who = Gtk.Label(label="Você" if role == "user" else "Mod Sense IA", xalign=0)
        who.add_css_class("ms-section-title")
        body = Gtk.Label(label=text, xalign=0)
        body.set_wrap(True)
        body.set_selectable(True)
        card.append(who)
        card.append(body)

        if role == "bot":
            blocks = CODE_BLOCK_RE.findall(text)
            if blocks:
                self._last_code_block = blocks[-1].strip()
                self.save_code_btn.set_sensitive(True)
                copy_btn = Gtk.Button(label="Copiar Código")
                copy_btn.set_halign(Gtk.Align.END)
                copy_btn.connect("clicked", self._copy_text, self._last_code_block)
                card.append(copy_btn)

        self.chat_box.append(card)
        GLib.idle_add(self._scroll_bottom)

    def _scroll_bottom(self) -> bool:
        adj = self.chat_sw.get_vadjustment()
        adj.set_value(adj.get_upper())
        return False

    def _copy_text(self, _btn: Gtk.Button, txt: str) -> None:
        disp = Gdk.Display.get_default()
        if disp:
            disp.get_clipboard().set(txt)
        self.toast("Código copiado para a área de transferência.")

    def _on_quick_prompt(self, _btn: Gtk.Button, prompt: str) -> None:
        self.prompt_entry.set_text(prompt)
        self._on_send_clicked()

    def _on_send_clicked(self) -> None:
        if self._busy:
            return
        user_msg = self.prompt_entry.get_text().strip()
        if not user_msg:
            return
        self.prompt_entry.set_text("")
        self._append_message("user", user_msg)
        self._busy = True
        self.send_btn.set_sensitive(False)
        self.send_btn.set_label("Pensando...")

        game = self._selected_game()
        preamble = build_context_preamble(self.monitor.hw_info, self.monitor.get_latest(), game)
        bk = self.cfg["ai"].get("backend", "opencode")

        def worker() -> None:
            if bk == "opencode":
                full_prompt = f"{preamble}\n\n### Solicitação do usuário\n{user_msg}"
                cwd = game.install_dir if game else None
                ok, reply = run_opencode_prompt(
                    full_prompt,
                    cwd=cwd,
                    model=self.cfg["ai"].get("opencode_model", ""),
                    opencode_bin=self.cfg["ai"].get("opencode_path", ""),
                )
            elif bk == "openrouter":
                key = self.secrets.get("openrouter_api_key", "")
                if not key:
                    ok, reply = False, "Informe sua OpenRouter API Key acima (ou use o OpenCode CLI)."
                else:
                    msgs = [{"role": "system", "content": preamble}, *self._history[-6:], {"role": "user", "content": user_msg}]
                    ok, reply = call_openai_compatible_api(
                        msgs,
                        base_url="https://openrouter.ai/api/v1",
                        api_key=key,
                        model=self.cfg["ai"].get("openrouter_model", "google/gemini-2.5-flash"),
                        is_openrouter=True,
                    )
            else:
                msgs = [{"role": "system", "content": preamble}, *self._history[-6:], {"role": "user", "content": user_msg}]
                ok, reply = call_openai_compatible_api(
                    msgs,
                    base_url=self.cfg["ai"].get("custom_base_url", "http://127.0.0.1:11434/v1"),
                    api_key=self.secrets.get("custom_api_key", ""),
                    model=self.cfg["ai"].get("custom_model", "qwen2.5-coder:14b"),
                    is_openrouter=False,
                )

            def finish() -> bool:
                self._busy = False
                self.send_btn.set_sensitive(True)
                self.send_btn.set_label("Enviar")
                if ok:
                    self._history.append({"role": "user", "content": user_msg})
                    self._history.append({"role": "assistant", "content": reply})
                    self._append_message("bot", reply)
                else:
                    self._append_message("bot", f"Erro: {reply}")
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _on_save_last_code(self, _btn: Gtk.Button) -> None:
        if not self._last_code_block:
            return
        game = self._selected_game()
        dlg = Gtk.FileDialog(title="Salvar código sugerido")
        if game and game.install_dir.exists():
            from gi.repository import Gio

            dlg.set_initial_folder(Gio.File.new_for_path(str(game.install_dir)))
        dlg.set_initial_name("mod_sense_custom.txt")
        dlg.save(self.get_root(), None, self._on_save_done)

    def _on_save_done(self, dlg: Gtk.FileDialog, res: object) -> None:
        try:
            f = dlg.save_finish(res)  # type: ignore[arg-type]
            if f and f.get_path():
                p = Path(f.get_path())
                p.write_text(self._last_code_block + "\n", encoding="utf-8")
                self.toast(f"Arquivo salvo em {p}")
        except Exception:
            pass

    def _on_open_opencode_terminal(self, _btn: Gtk.Button) -> None:
        oc = find_opencode_bin(self.cfg["ai"].get("opencode_path", ""))
        if not oc:
            self.toast("OpenCode não encontrado.")
            return
        game = self._selected_game()
        cwd = str(game.install_dir if game and game.install_dir.exists() else Path.home())
        for term, args in [
            ("konsole", ["konsole", "--workdir", cwd, "-e", oc]),
            ("gnome-terminal", ["gnome-terminal", "--working-directory", cwd, "--", oc]),
            ("kitty", ["kitty", "--directory", cwd, oc]),
            ("alacritty", ["alacritty", "--working-directory", cwd, "-e", oc]),
            ("xfce4-terminal", ["xfce4-terminal", "--working-directory", cwd, "-e", oc]),
        ]:
            if shutil.which(term):
                subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                self.toast(f"OpenCode aberto em {term} ({cwd}).")
                return
        self.toast("Nenhum emulador de terminal gráfico padrão encontrado (konsole/gnome-terminal/kitty/alacritty).")
