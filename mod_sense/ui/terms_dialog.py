"""Terms of Use, Privacy Policy, and Liability Disclaimer modal dialog."""

from __future__ import annotations

import datetime as dt
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

TERMS_VERSION = "1.0"

TERMS_TEXT = """1. Privacidade e Zero Coleta de Dados
• O Mod Sense funciona 100% localmente no seu computador. Não coletamos, não vendemos, não rastreamos e não enviamos seus dados pessoais, arquivos de jogos, hardware ou telemetria para nenhum servidor nosso.
• Todas as configurações, perfis de energia/fans, relatórios locais e backups de mods ficam gravados exclusivamente na sua máquina (~/.config/mod-sense e ~/.local/share/mod-sense).
• Suas chaves de API (como OpenRouter ou endpoints customizados) são salvas apenas no arquivo local secrets.json com permissão restrita de leitura (chmod 600).
• O único envio de informações para fora do computador ocorre quando você decide manualmente enviar uma pergunta na aba IA Otimizador — nesse caso, apenas o prompt e o contexto técnico exibido são enviados diretamente ao provedor de IA que você configurou.

2. Isenção de Responsabilidade e Uso por Conta e Risco
• O Mod Sense automatiza ajustes locais de arquivos de configuração (.ini, .conf), instalação/remoção de mods (como UE4SS, scripts Lua e arquivos em pastas de jogos), opções de inicialização Proton/DXVK e controles de energia/ventoinhas expostos pelo kernel Linux (platform_profile, powerprofilesctl, linuwu_sense / hwmon).
• Embora o aplicativo crie backups automáticos antes de substituir arquivos de jogos e aplique pisos mínimos de segurança nas curvas de ventoinhas, o uso das ferramentas é de inteira responsabilidade do usuário.
• Os desenvolvedores e colaboradores não se responsabilizam por:
  - Perda de saves, progresso, falhas de carregamento ou instabilidade em jogos;
  - Banimentos, punições ou bloqueios em jogos online/multiplayer com sistemas anti-cheat decorrentes de modificações ou DLLs instaladas;
  - Danos de hardware, superaquecimento ou desgaste decorrentes de perfis de energia, alterações de permissões de sistema, scripts gerados por IA ou modificações feitas pelo usuário.

3. Recomendações de Uso Seguro
• Evite instalar injetores de DLL/mods em jogos multiplayer competitivos com anti-cheat ativo.
• Utilize os backups automáticos ou a função Desinstalar antes de atualizar jogos na Steam/Heroic/Lutris.
• Revise sempre scripts e configurações gerados pela IA antes de aplicá-los no sistema."""


class TermsDialog(Adw.Window):
    """Modal glass dialog presenting privacy notice and liability disclaimer."""

    def __init__(
        self,
        parent: Gtk.Window,
        cfg: dict[str, Any],
        on_accept: Callable[[], None],
        on_decline: Callable[[], None],
        read_only: bool = False,
    ) -> None:
        super().__init__(
            transient_for=parent,
            modal=True,
            title="Termos de Uso & Privacidade — Mod Sense",
        )
        self.set_default_size(640, 560)
        self.set_deletable(read_only)
        self._cfg = cfg
        self._on_accept = on_accept
        self._on_decline = on_decline
        self._read_only = read_only
        self._resolved = False

        if cfg.get("theme", "dark") == "light":
            self.add_css_class("ms-theme-light")
        else:
            self.add_css_class("ms-theme-dark")

        tv = Adw.ToolbarView()
        self.set_content(tv)
        hb = Adw.HeaderBar()
        hb.set_show_end_title_buttons(read_only)
        tv.add_top_bar(hb)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.set_margin_top(16)
        outer.set_margin_bottom(18)
        outer.set_margin_start(20)
        outer.set_margin_end(20)
        tv.set_content(outer)

        # Header intro
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        t_lbl = Gtk.Label(label=f"Termo de Aceite & Privacidade (v{TERMS_VERSION})", xalign=0)
        t_lbl.add_css_class("ms-title")
        t_lbl.set_hexpand(True)
        pill = Gtk.Label(label="100% Local • Sem Telemetria Remota")
        pill.add_css_class("ms-pill")
        pill.add_css_class("ms-pill-ok")
        title_box.append(t_lbl)
        title_box.append(pill)
        outer.append(title_box)

        # Scrollable glass card with terms text
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("ms-card")
        card.set_vexpand(True)

        sw = Gtk.ScrolledWindow()
        sw.set_vexpand(True)
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        body = Gtk.Label(label=TERMS_TEXT, xalign=0, yalign=0)
        body.set_wrap(True)
        body.set_selectable(True)
        sw.set_child(body)
        card.append(sw)
        outer.append(card)

        if read_only:
            accepted_at = cfg.get("terms_accepted_at") or "--"
            foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            st = Gtk.Label(label=f"Aceito em: {accepted_at}", xalign=0)
            st.add_css_class("ms-muted")
            st.set_hexpand(True)
            close_btn = Gtk.Button(label="Fechar")
            close_btn.add_css_class("suggested-action")
            close_btn.connect("clicked", lambda *_: self.close())
            foot.append(st)
            foot.append(close_btn)
            outer.append(foot)
        else:
            self.agree_check = Gtk.CheckButton(
                label="Li e concordo que o Mod Sense não coleta meus dados e assumo responsabilidade pelas alterações aplicadas."
            )
            self.agree_check.connect("toggled", self._on_check_toggled)
            outer.append(self.agree_check)

            btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            btn_row.set_halign(Gtk.Align.END)

            self.decline_btn = Gtk.Button(label="Recusar e Sair")
            self.decline_btn.add_css_class("destructive-action")
            self.decline_btn.connect("clicked", self._on_decline_clicked)

            self.accept_btn = Gtk.Button(label="Aceitar e Continuar")
            self.accept_btn.add_css_class("suggested-action")
            self.accept_btn.set_sensitive(False)
            self.accept_btn.connect("clicked", self._on_accept_clicked)

            btn_row.append(self.decline_btn)
            btn_row.append(self.accept_btn)
            outer.append(btn_row)

        self.connect("close-request", self._on_window_close)

    def _on_check_toggled(self, chk: Gtk.CheckButton) -> None:
        self.accept_btn.set_sensitive(chk.get_active())

    def _on_accept_clicked(self, _btn: Gtk.Button) -> None:
        self._resolved = True
        self._cfg["terms_accepted"] = True
        self._cfg["terms_version"] = TERMS_VERSION
        self._cfg["terms_accepted_at"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.close()
        self._on_accept()

    def _on_decline_clicked(self, _btn: Gtk.Button) -> None:
        self._resolved = True
        self.close()
        self._on_decline()

    def _on_window_close(self, *_args: object) -> bool:
        if not self._read_only and not self._resolved:
            self._on_decline()
        return False
