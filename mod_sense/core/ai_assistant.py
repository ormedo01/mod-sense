"""Hybrid AI assistant backend: OpenCode CLI harness + direct OpenRouter / OpenAI-compatible APIs."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from mod_sense.core.steam_library import SteamGame
from mod_sense.core.telemetry import HardwareInfo, TelemetrySample

ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def find_opencode_bin(custom_path: str = "") -> Optional[str]:
    if custom_path and Path(custom_path).is_file() and os.access(custom_path, os.X_OK):
        return custom_path
    found = shutil.which("opencode")
    if found:
        return found
    for cand in (
        Path.home() / ".opencode/bin/opencode",
        Path.home() / ".local/bin/opencode",
        Path("/usr/local/bin/opencode"),
    ):
        if cand.exists() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def is_llm_configured(cfg: dict[str, Any], secrets: dict[str, str]) -> tuple[bool, str]:
    """Return True only when an LLM API key or authenticated OpenCode/local LLM provider is configured."""
    ai_cfg = cfg.get("ai", {})
    backend = ai_cfg.get("backend", "opencode")

    if backend == "openrouter":
        if secrets.get("openrouter_api_key", "").strip():
            return True, f"OpenRouter ({ai_cfg.get('openrouter_model', 'modelo')})"
        return False, "OpenRouter selecionado sem API Key configurada."

    if backend == "custom_api":
        url = ai_cfg.get("custom_base_url", "").strip()
        key = secrets.get("custom_api_key", "").strip()
        if not url:
            return False, "URL base da API não configurada."
        is_local = ("127.0.0.1" in url) or ("localhost" in url)
        if key or is_local:
            return True, f"API Custom ({ai_cfg.get('custom_model', url)})"
        return False, "API externa selecionada sem API Key configurada."

    # OpenCode CLI: requires binary + configured auth/provider (or fallback to saved OpenRouter key)
    oc_bin = find_opencode_bin(ai_cfg.get("opencode_path", ""))
    if oc_bin:
        auth_file = Path.home() / ".local/share/opencode/auth.json"
        if auth_file.exists():
            try:
                data = json.loads(auth_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and len(data) > 0:
                    return True, "OpenCode CLI autenticado"
            except Exception:
                pass
        for oc_cfg in (
            Path.home() / ".config/opencode/opencode.json",
            Path.home() / ".config/opencode/opencode.jsonc",
        ):
            if oc_cfg.exists() and oc_cfg.stat().st_size > 20:
                txt = oc_cfg.read_text(encoding="utf-8", errors="ignore")
                if "provider" in txt or "apiKey" in txt or "model" in txt:
                    return True, "OpenCode CLI configurado"

    # Also allow if user saved a direct OpenRouter key even while backend is opencode
    if secrets.get("openrouter_api_key", "").strip():
        return True, "OpenRouter API Key configurada"

    return False, "Nenhuma API de LLM configurada (configure OpenRouter, API ou OpenCode autenticado)."


def build_context_preamble(
    hw: HardwareInfo,
    sample: Optional[TelemetrySample],
    game: Optional[SteamGame],
) -> str:
    lines = [
        "Você é o assistente técnico especialista do Mod Sense (Linux Gaming, DXVK/Proton, UE4/UE5, UE4SS Lua, otimização sem degradar nitidez/sombras).",
        "Responda em português, de forma clara e objetiva. Quando sugerir alterações de configuração (.ini, .conf, .lua), entregue o bloco completo pronto para aplicar.",
        "",
        "### Hardware do Usuário",
        f"- Distro: {hw.distro} (Kernel {hw.kernel})",
        f"- CPU: {hw.cpu_model} ({hw.cpu_cores_phys}C/{hw.cpu_cores_log}T)",
        f"- GPU: {hw.gpu_name} ({hw.gpu_driver}, VRAM {hw.vram_total_mb} MB, TGP {hw.gpu_power_default_w:.0f}-{hw.gpu_power_max_w:.0f}W)",
        f"- RAM: {hw.ram_total_gb:.1f} GB",
        f"- Controlador: {hw.power_controller} | Fans: {hw.fan_controller}",
    ]
    if sample:
        lines.append(
            f"- Telemetria atual: CPU {sample.cpu_pct:.0f}% ({sample.cpu_temp_c or '?'}°C, {sample.cpu_power_w or '?'}W) | "
            f"GPU {sample.gpu_pct or '?'}% ({sample.gpu_temp_c or '?'}°C, {sample.gpu_power_w or '?'}W) | "
            f"VRAM {sample.vram_used_mb or '?'} MB | RAM {sample.ram_used_gb:.1f}/{sample.ram_total_gb:.1f} GB"
        )
    if game:
        lines.extend(
            [
                "",
                "### Jogo Selecionado",
                f"- Nome: {game.name} (AppID {game.appid})",
                f"- Engine detectada: {game.engine}",
                f"- Pasta do jogo: {game.install_dir}",
                f"- Binaries: {game.binaries_dir or 'N/D'}",
                f"- UE Config Proton: {game.ue_saved_config_dir or 'N/D'}",
            ]
        )
    return "\n".join(lines)


def run_opencode_prompt(
    prompt: str,
    cwd: Optional[Path] = None,
    model: str = "",
    opencode_bin: Optional[str] = None,
    timeout_s: float = 180.0,
) -> tuple[bool, str]:
    """Execute a prompt through local OpenCode CLI harness (which can read game files and use OpenRouter/providers)."""
    bin_path = find_opencode_bin(opencode_bin or "")
    if not bin_path:
        return False, "OpenCode não encontrado. Instale em https://opencode.ai ou configure uma API Key OpenRouter."

    cmd = [bin_path, "run"]
    if model.strip():
        cmd.extend(["--model", model.strip()])
    cmd.append(prompt)

    work_dir = str(cwd) if (cwd and cwd.exists()) else str(Path.home())
    try:
        res = subprocess.run(
            cmd,
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        out = ANSI_RE.sub("", res.stdout or "").strip()
        err = ANSI_RE.sub("", res.stderr or "").strip()
        if res.returncode == 0 and out:
            return True, out
        if out:
            return True, out
        return False, err or f"OpenCode retornou código {res.returncode}."
    except subprocess.TimeoutExpired:
        return False, "Tempo limite esgotado aguardando resposta do OpenCode."
    except Exception as exc:
        return False, str(exc)


def call_openai_compatible_api(
    messages: list[dict[str, str]],
    base_url: str,
    api_key: str,
    model: str,
    is_openrouter: bool = True,
    timeout_s: float = 90.0,
) -> tuple[bool, str]:
    """Call OpenRouter or any OpenAI-compatible chat/completions endpoint via stdlib urllib."""
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"

    payload = {
        "model": model.strip(),
        "messages": messages,
        "temperature": 0.3,
    }
    headers = {
        "Content-Type": "application/json",
    }
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    if is_openrouter:
        headers["HTTP-Referer"] = "https://github.com/modsense/mod-sense"
        headers["X-Title"] = "Mod Sense Linux"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message", {})
            content = msg.get("content", "")
            if content:
                return True, str(content).strip()
        return False, f"Resposta inesperada da API: {data}"
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        return False, f"HTTP {exc.code}: {body[:400]}"
    except Exception as exc:
        return False, str(exc)
