"""Startup system & AI preflight checks (IA API, AMD ryzenadj / Intel RAPL, sudoers, Dynamic Boost, gaming tools)."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mod_sense.core.ai_assistant import is_llm_configured
from mod_sense.core.cpu_power import RAPL_PL1, CpuPowerProfile
from mod_sense.core.power_fan import PLATFORM_PROFILE_FILE, detect_fan_backend, get_dynamic_boost_state
from mod_sense.core.telemetry import HardwareInfo
from mod_sense.core.widget_bridge import is_gnome_extension_installed, is_kde_plasmoid_installed


@dataclass
class PreflightItem:
    key: str
    title: str
    status: str  # "ok" | "warn" | "info"
    summary: str
    command: str = ""
    action_kind: str = ""  # "open_ai" | "install_perms" | "recover_db" | "copy_cmd" | "ask_ai"
    action_label: str = ""


@dataclass
class PreflightReport:
    distro_family: str
    ai_configured: bool
    ai_detail: str
    items: list[PreflightItem] = field(default_factory=list)

    @property
    def warn_count(self) -> int:
        return sum(1 for i in self.items if i.status == "warn")

    @property
    def info_count(self) -> int:
        return sum(1 for i in self.items if i.status == "info")

    @property
    def summary_text(self) -> str:
        if self.warn_count == 0 and self.info_count == 0:
            return "Todos os componentes e permissões recomendadas estão prontos."
        warns = [i.title for i in self.items if i.status == "warn"]
        if warns:
            return f"{self.warn_count} item(ns) recomendado(s): " + ", ".join(warns[:2])
        return f"{self.info_count} recurso(s) opcional(is) disponível(is) para instalar."


def detect_distro_family() -> str:
    os_rel = Path("/etc/os-release")
    if os_rel.exists():
        txt = os_rel.read_text(encoding="utf-8", errors="ignore").lower()
        if any(k in txt for k in ("arch", "cachyos", "manjaro", "endeavouros")):
            return "arch"
        if any(k in txt for k in ("debian", "ubuntu", "linuxmint", "pop")):
            return "debian"
        if any(k in txt for k in ("fedora", "nobara", "rhel")):
            return "fedora"
        if "suse" in txt:
            return "opensuse"
    return "linux"


def detect_session_type() -> str:
    """Return 'wayland' or 'x11' for the active graphical session."""
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return "wayland"
    return "x11"


def detect_desktop_env() -> str:
    """Normalize current desktop environment: 'kde' | 'cosmic' | 'gnome' | 'wlroots' | 'other'."""
    for env_key in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION"):
        val = os.environ.get(env_key, "").lower()
        if not val:
            continue
        if "cosmic" in val:
            return "cosmic"
        if "kde" in val or "plasma" in val:
            return "kde"
        if "gnome" in val or "ubuntu" in val or "zorin" in val:
            return "gnome"
        if any(k in val for k in ("hyprland", "sway", "wlroots", "niri", "river")):
            return "wlroots"
    return "other"


def has_gtk4_layer_shell() -> bool:
    """Return True if Gtk4LayerShell typelib or shared library is available on this system."""
    try:
        import gi as _gi  # noqa: PLC0415

        _gi.require_version("Gtk4LayerShell", "1.0")
        return True
    except Exception:
        pass
    return bool(ctypes.util.find_library("gtk4-layer-shell"))


def _pkg_cmd(distro: str, arch_pkgs: str, deb_pkgs: str, fed_pkgs: str, suse_pkgs: str) -> str:
    if distro == "arch":
        return f"sudo pacman -S --needed {arch_pkgs}"
    if distro == "debian":
        return f"sudo apt install -y {deb_pkgs}"
    if distro == "fedora":
        return f"sudo dnf install -y {fed_pkgs}"
    if distro == "opensuse":
        return f"sudo zypper install -y {suse_pkgs}"
    return f"Instale via gerenciador de pacotes: {arch_pkgs}"


def run_preflight_checks(
    cfg: dict[str, Any],
    secrets: dict[str, str],
    cpu_profile: CpuPowerProfile,
    hw_info: HardwareInfo,
) -> PreflightReport:
    """Validate AI readiness, CPU Watt-limit tooling, hardware permissions, and gaming utilities."""
    distro = detect_distro_family()
    ai_ok, ai_reason = is_llm_configured(cfg, secrets)
    items: list[PreflightItem] = []

    # 1. AI Assistant & Stutter Profiler readiness
    if ai_ok:
        items.append(
            PreflightItem(
                key="ai",
                title="IA Otimizador & Stutter Profiler",
                status="ok",
                summary=ai_reason,
            )
        )
    else:
        items.append(
            PreflightItem(
                key="ai",
                title="IA Otimizador & Stutter Profiler",
                status="warn",
                summary=f"IA ainda não configurada ({ai_reason}). Configure OpenCode ou OpenRouter/API para habilitar diagnóstico inicial, chat e Profiler.",
                action_kind="open_ai",
                action_label="Configurar IA",
            )
        )

    # 2. CPU Vendor-Specific TDP / Watt Limiting
    if cpu_profile.vendor == "amd":
        if shutil.which("ryzenadj"):
            items.append(
                PreflightItem(
                    key="cpu_tdp",
                    title="Controle de Watts AMD Ryzen (ryzenadj)",
                    status="ok",
                    summary=f"ryzenadj detectado para {cpu_profile.model_name} — limite exato em Watts e Tctl SMU habilitados.",
                )
            )
        else:
            if distro == "arch":
                helper = "paru" if shutil.which("paru") else ("yay" if shutil.which("yay") else "paru")
                cmd = f"{helper} -S ryzenadj"
            else:
                cmd = "# Compile/instale 'ryzenadj' da sua distro (github.com/FlyGoat/RyzenAdj)"
            items.append(
                PreflightItem(
                    key="cpu_tdp",
                    title="Controle de Watts AMD Ryzen (ryzenadj)",
                    status="warn",
                    summary=f"Processador AMD Ryzen detectado ({cpu_profile.model_name}), mas 'ryzenadj' não está instalado. Sem ele, o controle limita Clock/Boost/EPP em MHz, mas não trava Watts exatos no SMU.",
                    command=cmd,
                    action_kind="copy_cmd",
                    action_label="Copiar Comando",
                )
            )
    elif cpu_profile.vendor == "intel":
        has_cpupower = bool(shutil.which("cpupower"))
        if RAPL_PL1.exists() and has_cpupower:
            items.append(
                PreflightItem(
                    key="cpu_tdp",
                    title="Controle de Watts Intel (RAPL PL1/PL2)",
                    status="ok",
                    summary=f"Intel RAPL nativo e cpupower detectados para {cpu_profile.model_name}.",
                )
            )
        elif RAPL_PL1.exists():
            cmd = _pkg_cmd(distro, "cpupower", "linux-tools-common linux-tools-generic", "kernel-tools", "cpupower")
            items.append(
                PreflightItem(
                    key="cpu_tdp",
                    title="Controle de Watts Intel (RAPL PL1/PL2)",
                    status="info",
                    summary="Intel RAPL ativo para Watts, mas 'cpupower' opcional não foi encontrado para ajuste rápido de clock.",
                    command=cmd,
                    action_kind="copy_cmd",
                    action_label="Copiar Comando",
                )
            )
        else:
            cmd = _pkg_cmd(distro, "cpupower", "linux-tools-common linux-tools-generic", "kernel-tools", "cpupower")
            items.append(
                PreflightItem(
                    key="cpu_tdp",
                    title="Controle Térmico/Clock Intel",
                    status="warn",
                    summary="Interface RAPL gravável não exposta por este firmware; instale/use 'cpupower' e EPP para controlar clock e temperatura.",
                    command=cmd,
                    action_kind="copy_cmd",
                    action_label="Copiar Comando",
                )
            )
    else:
        items.append(
            PreflightItem(
                key="cpu_tdp",
                title="Controle de Clock / CPU",
                status="ok",
                summary=f"Modo nativo cpufreq disponível ({cpu_profile.model_name}).",
            )
        )

    # 3. Passwordless System Permissions (sudoers + udev)
    fan_bk = detect_fan_backend()
    has_cpu_sudo = False
    if shutil.which("sudo"):
        res_s = subprocess.run(["sudo", "-n", "-l"], capture_output=True, text=True, timeout=1.5)
        if res_s.returncode == 0 and "platform_profile" in res_s.stdout and "scaling_governor" in res_s.stdout:
            has_cpu_sudo = True
    writable_acpi = os.access(PLATFORM_PROFILE_FILE, os.W_OK) if PLATFORM_PROFILE_FILE.exists() else True
    perms_ok = (writable_acpi and fan_bk.get("writable", False)) or has_cpu_sudo
    if perms_ok:
        items.append(
            PreflightItem(
                key="perms",
                title="Permissões Sem Senha (Energia, Fans & CPU)",
                status="ok",
                summary="Regras sudoers/udev ativas para alterar perfil ACPI, ventoinhas e limites da CPU sem pedir senha.",
            )
        )
    else:
        items.append(
            PreflightItem(
                key="perms",
                title="Permissões Sem Senha (Energia, Fans & CPU)",
                status="warn",
                summary="Permissões ainda pendentes ou desatualizadas (/etc/sudoers.d/mod-sense). Necessário 1 clique para trocar modos, fans e Watts automaticamente.",
                action_kind="install_perms",
                action_label="Ativar Agora",
            )
        )

    # 4. NVIDIA Dynamic Boost (only on NVIDIA GPUs)
    if hw_info.gpu_vendor == "nvidia":
        db = get_dynamic_boost_state()
        if db.get("service_exists"):
            if db.get("active"):
                max_w = db.get("max_w")
                en_w = db.get("enforced_w")
                w_txt = f"{en_w:.0f}W / máx {max_w:.0f}W" if (en_w and max_w) else "ativo"
                items.append(
                    PreflightItem(
                        key="dynamic_boost",
                        title="NVIDIA Dynamic Boost (nvidia-powerd)",
                        status="ok",
                        summary=f"Serviço nvidia-powerd ativo ({w_txt}).",
                    )
                )
            else:
                items.append(
                    PreflightItem(
                        key="dynamic_boost",
                        title="NVIDIA Dynamic Boost (nvidia-powerd)",
                        status="warn",
                        summary="Serviço nvidia-powerd está parado/falho — TGP da GPU fica limitado à potência base (ex.: 60 W).",
                        action_kind="recover_db",
                        action_label="Reativar Agora",
                    )
                )

    # 5. Desktop Environment Overlay & Widget Integration (KDE Plasma, COSMIC, GNOME)
    de = detect_desktop_env()
    sess = detect_session_type()
    layer_ok = has_gtk4_layer_shell()
    can_pkexec_arch = distro == "arch" and bool(shutil.which("pkexec")) and bool(shutil.which("pacman"))
    layer_cmd = _pkg_cmd(
        distro,
        "gtk4-layer-shell",
        "gir1.2-gtk4layershell-1.0",
        "gtk4-layer-shell",
        "gtk4-layer-shell",
    )

    if de == "kde":
        kde_widget_ok = is_kde_plasmoid_installed()
        if sess == "wayland":
            if not layer_ok:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay Fullscreen & Desktop (KDE Plasma Wayland)",
                        status="warn",
                        summary=(
                            "Falta 'gtk4-layer-shell' para o Benchmark OSD operar em Layer.OVERLAY acima de jogos em tela cheia exclusiva. "
                            "Sem ele, o KWin usa apenas Keep-Above."
                        ),
                        command=layer_cmd,
                        action_kind="install_layer_shell" if can_pkexec_arch else "copy_cmd",
                        action_label="Instalar Overlay" if can_pkexec_arch else "Copiar Comando",
                    )
                )
            elif not kde_widget_ok:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay Fullscreen & Desktop (KDE Plasma Wayland)",
                        status="info",
                        summary="Layer.OVERLAY ativo para Benchmark OSD acima de tela cheia. Widget nativo Plasma 6 pronto para instalar.",
                        action_kind="install_kde_widget",
                        action_label="Instalar Widget KDE",
                    )
                )
            else:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay Fullscreen & Desktop (KDE Plasma Wayland)",
                        status="ok",
                        summary="gtk4-layer-shell (Layer.OVERLAY), KWin e Widget KDE Plasma 6 prontos.",
                    )
                )
        else:
            if kde_widget_ok:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay & Desktop (KDE Plasma X11)",
                        status="ok",
                        summary="Always-On-Top (_NET_WM_STATE_ABOVE) e Widget KDE Plasma 6 prontos.",
                    )
                )
            else:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay & Desktop (KDE Plasma X11)",
                        status="info",
                        summary="Always-On-Top X11 ativo para Benchmark OSD. Widget Plasma 6 disponível para instalação rápida.",
                        action_kind="install_kde_widget",
                        action_label="Instalar Widget KDE",
                    )
                )
    elif de == "cosmic":
        if layer_ok:
            items.append(
                PreflightItem(
                    key="desktop_overlay",
                    title="Overlay Fullscreen & Desktop (COSMIC Wayland)",
                    status="ok",
                    summary="gtk4-layer-shell (Layer.OVERLAY) pronto — Benchmark OSD sobrepõe jogos em tela cheia e integra com mod-sense-ctl.",
                )
            )
        else:
            items.append(
                PreflightItem(
                    key="desktop_overlay",
                    title="Overlay Fullscreen & Desktop (COSMIC Wayland)",
                    status="warn",
                    summary=(
                        "Sessão COSMIC detectada, mas falta 'gtk4-layer-shell' para o Benchmark OSD ficar em Layer.OVERLAY acima de jogos em tela cheia."
                    ),
                    command=layer_cmd,
                    action_kind="install_layer_shell" if can_pkexec_arch else "copy_cmd",
                    action_label="Instalar Overlay" if can_pkexec_arch else "Copiar Comando",
                )
            )
    elif de == "gnome":
        gnome_ext_ok = is_gnome_extension_installed()
        has_mangohud = bool(shutil.which("mangohud"))
        if sess == "wayland":
            if has_mangohud and gnome_ext_ok:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay Fullscreen & Desktop (GNOME Wayland)",
                        status="ok",
                        summary="MangoHud (overlay in-game acima de tela cheia no Mutter) e Extensão GNOME Shell prontos.",
                    )
                )
            elif not has_mangohud:
                mh_cmd = _pkg_cmd(distro, "mangohud", "mangohud", "mangohud", "mangohud")
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay Fullscreen & Desktop (GNOME Wayland)",
                        status="warn",
                        summary=(
                            "No GNOME Wayland (Mutter), janelas externas não usam wlr-layer-shell; instale o 'mangohud' para manter FPS/telemetria acima de jogos em tela cheia."
                        ),
                        command=mh_cmd,
                        action_kind="copy_cmd",
                        action_label="Copiar Comando",
                    )
                )
            else:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay Fullscreen & Desktop (GNOME Wayland)",
                        status="warn",
                        summary="MangoHud pronto para tela cheia, mas a Extensão GNOME Shell do Mod Sense ainda não foi instalada no painel.",
                        action_kind="install_gnome_widget",
                        action_label="Instalar Extensão GNOME",
                    )
                )
        else:
            if gnome_ext_ok:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay & Desktop (GNOME X11)",
                        status="ok",
                        summary="Always-On-Top (_NET_WM_STATE_ABOVE) e Extensão GNOME Shell prontos.",
                    )
                )
            else:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay & Desktop (GNOME X11)",
                        status="info",
                        summary="Always-On-Top X11 ativo para Benchmark OSD. Instale a Extensão GNOME Shell para acesso rápido no painel.",
                        action_kind="install_gnome_widget",
                        action_label="Instalar Extensão GNOME",
                    )
                )
    else:
        if sess == "wayland":
            if layer_ok:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay Fullscreen (Wayland)",
                        status="ok",
                        summary="gtk4-layer-shell (Layer.OVERLAY) pronto para sobrepor jogos em tela cheia.",
                    )
                )
            else:
                items.append(
                    PreflightItem(
                        key="desktop_overlay",
                        title="Overlay Fullscreen (Wayland)",
                        status="warn",
                        summary="Sessão Wayland detectada sem 'gtk4-layer-shell'; instale-o para manter o Benchmark OSD em Layer.OVERLAY acima de tela cheia.",
                        command=layer_cmd,
                        action_kind="install_layer_shell" if can_pkexec_arch else "copy_cmd",
                        action_label="Instalar Overlay" if can_pkexec_arch else "Copiar Comando",
                    )
                )
        else:
            items.append(
                PreflightItem(
                    key="desktop_overlay",
                    title="Overlay & Desktop (X11)",
                    status="ok",
                    summary="Always-On-Top X11 (_NET_WM_STATE_ABOVE) ativo para manter o Benchmark OSD acima das janelas.",
                )
            )

    # 6. Optional Gaming Tools (GameMode, MangoHud, lm_sensors)
    missing_pkgs_arch: list[str] = []
    missing_pkgs_deb: list[str] = []
    missing_pkgs_fed: list[str] = []
    missing_names: list[str] = []
    if not shutil.which("gamemoderun"):
        missing_names.append("GameMode")
        missing_pkgs_arch.append("gamemode")
        missing_pkgs_deb.append("gamemode")
        missing_pkgs_fed.append("gamemode")
    if not shutil.which("mangohud"):
        missing_names.append("MangoHud")
        missing_pkgs_arch.append("mangohud")
        missing_pkgs_deb.append("mangohud")
        missing_pkgs_fed.append("mangohud")
    if not shutil.which("sensors"):
        missing_names.append("lm_sensors")
        missing_pkgs_arch.append("lm_sensors")
        missing_pkgs_deb.append("lm-sensors")
        missing_pkgs_fed.append("lm_sensors")

    if not missing_names:
        items.append(
            PreflightItem(
                key="gaming_pkgs",
                title="Utilitários Gamer (GameMode, MangoHud, Sensores)",
                status="ok",
                summary="Todos os utilitários recomendados estão instalados.",
            )
        )
    else:
        cmd = _pkg_cmd(
            distro,
            " ".join(missing_pkgs_arch),
            " ".join(missing_pkgs_deb),
            " ".join(missing_pkgs_fed),
            " ".join(missing_pkgs_arch),
        )
        items.append(
            PreflightItem(
                key="gaming_pkgs",
                title="Utilitários Gamer Opcionais",
                status="info",
                summary=f"Ausentes no sistema: {', '.join(missing_names)}. Recomendados para prioridade de jogo, overlay FPS e leitura completa de sensores.",
                command=cmd,
                action_kind="copy_cmd",
                action_label="Copiar Comando",
            )
        )

    return PreflightReport(
        distro_family=distro,
        ai_configured=ai_ok,
        ai_detail=ai_reason,
        items=items,
    )


def format_preflight_for_ai(report: PreflightReport, hw_info: HardwareInfo, cpu_profile: CpuPowerProfile) -> str:
    """Build a focused prompt asking the configured AI to inspect pending system items safely."""
    lines = [
        f"Hardware: {cpu_profile.model_name} ({cpu_profile.vendor.upper()}, {cpu_profile.cpu_class}) | GPU: {hw_info.gpu_name}",
        f"Distro Linux: {hw_info.distro} (família {report.distro_family})",
        "",
        "Resultado da Verificação Inicial do Mod Sense:",
    ]
    for it in report.items:
        lines.append(f"- [{it.status.upper()}] {it.title}: {it.summary}")
        if it.command:
            lines.append(f"  Comando sugerido: {it.command}")
    lines.append(
        "\nPor favor, valide os itens marcados como WARN/INFO para o meu hardware e me passe os passos exatos, seguros e explicados para deixar o sistema 100% pronto para jogos no Linux."
    )
    return "\n".join(lines)
