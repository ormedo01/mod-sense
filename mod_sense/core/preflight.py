"""Startup system & AI preflight checks (IA API, AMD ryzenadj / Intel RAPL, sudoers, Dynamic Boost, gaming tools)."""

from __future__ import annotations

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

    # 5. Optional Gaming Tools (GameMode, MangoHud, lm_sensors)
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
