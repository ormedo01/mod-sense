"""Game mod manager: HumanitZ PerfOpt Pack, Universal UE4/5 Anti-Stutter, and custom ZIP/folder mods."""

from __future__ import annotations

import configparser
import datetime as dt
import json
import os
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from mod_sense.config import BACKUPS_DIR, MANIFESTS_DIR, PACKS_DIR, ensure_dirs
from mod_sense.core.steam_library import SteamGame

UE4_UNIVERSAL_ENGINE_CVARS = {
    "/Script/Engine.RendererSettings": {
        "r.CreateShadersOnLoad": "1",
        "r.ShaderPipelineCache.Enabled": "1",
        "r.ShaderPipelineCache.SaveUserCache": "1",
        "r.ShaderPipelineCache.StartupMode": "1",
        "r.ShaderPipelineCache.BatchSize": "50",
        "r.ShaderPipelineCache.BatchTime": "4.0",
    },
    "/Script/Engine.StreamingSettings": {
        "s.AsyncLoadingThreadEnabled": "1",
        "s.EventDrivenLoaderEnabled": "1",
        "s.AsyncLoadingTimeLimit": "2.0",
        "s.AsyncLoadingUseFullTimeLimit": "0",
        "s.PriorityAsyncLoadingExtraTime": "2.0",
        "s.LevelStreamingActorsUpdateTimeLimit": "1.5",
        "s.PriorityLevelStreamingActorsUpdateExtraTime": "1.5",
        "s.UnregisterComponentsTimeLimit": "1.5",
        "s.LevelStreamingComponentsRegistrationGranularity": "1",
        "s.LevelStreamingComponentsUnregistrationGranularity": "1",
        "s.UseBackgroundLevelStreaming": "1",
        "s.ForceGCAfterLevelStreamedOut": "0",
    },
    "/Script/Engine.GarbageCollectionSettings": {
        "gc.AllowParallelGC": "1",
        "gc.IncrementalBeginDestroyEnabled": "1",
        "gc.MultithreadedDestructionEnabled": "1",
        "gc.IncrementalGCTimePerFrame": "0.0015",
        "gc.TimeBetweenPurgingPendingKillObjects": "45",
        "gc.FlushStreamingOnGC": "0",
    },
    "SystemSettings": {
        "r.Streaming.AmortizeCPUToGPUCopy": "1",
        "r.Streaming.AllowParallelStreamingRenderAssets": "1",
        "r.Streaming.UseBackgroundThreadPool": "1",
        "r.Streaming.DefragDynamicBounds": "1",
        "a.ParallelAnimEvaluation": "1",
        "a.ParallelAnimUpdate": "1",
        "a.ParallelAnimInterpolation": "1",
        "a.URO.Enable": "1",
        "FX.AllowAsyncTick": "1",
        "FX.BatchAsync": "1",
        "FX.EarlyScheduleAsync": "1",
        "n.GNavmeshSynchronousTileGeneration": "0",
    },
}

SAFE_DXVK_CONF = """# Mod Sense — DXVK Anti-Stutter Não-Visual (preserva gráficos/VRAM vanilla)
dxgi.enableUe4Workarounds = True
dxvk.hideIntegratedGraphics = True
dxgi.hideAmdGpu = True
dxvk.enableGraphicsPipelineLibrary = True
dxvk.numCompilerThreads = 6
dxvk.enableMemoryDefrag = True
d3d11.relaxedBarriers = True
d3d11.relaxedGraphicsBarriers = True
dxgi.maxFrameLatency = 2
dxvk.enableNvLowLatency2 = True
"""


@dataclass
class InstalledModRecord:
    mod_id: str
    name: str
    appid: str
    installed_at: str
    files: list[dict[str, str]]  # [{"target": str, "backup": str}]


def _manifest_file(appid: str) -> Path:
    ensure_dirs()
    return MANIFESTS_DIR / f"{appid}.json"


def list_installed_mods(appid: str) -> list[InstalledModRecord]:
    mf = _manifest_file(appid)
    if not mf.exists():
        return []
    try:
        raw = json.loads(mf.read_text(encoding="utf-8"))
        out: list[InstalledModRecord] = []
        for item in raw.get("mods", []):
            out.append(
                InstalledModRecord(
                    mod_id=item["mod_id"],
                    name=item["name"],
                    appid=str(item["appid"]),
                    installed_at=item.get("installed_at", ""),
                    files=item.get("files", []),
                )
            )
        return out
    except Exception:
        return []


def _save_manifest(appid: str, records: list[InstalledModRecord]) -> None:
    mf = _manifest_file(appid)
    payload = {
        "appid": appid,
        "mods": [
            {
                "mod_id": r.mod_id,
                "name": r.name,
                "appid": r.appid,
                "installed_at": r.installed_at,
                "files": r.files,
            }
            for r in records
        ],
    }
    mf.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _backup_and_copy(src: Path, dst: Path, backup_root: Path) -> dict[str, str]:
    dst.parent.mkdir(parents=True, exist_ok=True)
    backup_path = ""
    if dst.exists():
        rel = dst.name if len(dst.parts) < 2 else "_".join(dst.parts[-3:])
        bk = backup_root / rel
        bk.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dst, bk)
        backup_path = str(bk)
    shutil.copy2(src, dst)
    return {"target": str(dst), "backup": backup_path}


def _backup_and_write_text(content: str, dst: Path, backup_root: Path) -> dict[str, str]:
    dst.parent.mkdir(parents=True, exist_ok=True)
    backup_path = ""
    if dst.exists():
        rel = "_".join(dst.parts[-3:])
        bk = backup_root / rel
        bk.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dst, bk)
        backup_path = str(bk)
    dst.write_text(content, encoding="utf-8")
    return {"target": str(dst), "backup": backup_path}


def _upsert_ini(ini_path: Path, sections: dict[str, dict[str, str]]) -> str:
    """Cleanly merge key=value pairs into an Unreal INI without duplicating keys."""
    cp = configparser.RawConfigParser(strict=False)
    cp.optionxform = str  # preserve case for UE4/5 CVars
    if ini_path.exists():
        try:
            cp.read_string(ini_path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            pass
    for sec, kv in sections.items():
        if not cp.has_section(sec):
            cp.add_section(sec)
        for k, v in kv.items():
            cp.set(sec, k, str(v))
    from io import StringIO

    buf = StringIO()
    cp.write(buf, space_around_delimiters=False)
    return buf.getvalue()


def uninstall_mod(appid: str, mod_id: str) -> tuple[bool, str]:
    records = list_installed_mods(appid)
    target_rec = next((r for r in records if r.mod_id == mod_id), None)
    if not target_rec:
        return False, "Mod não encontrado no manifesto."

    restored = 0
    removed = 0
    for f in reversed(target_rec.files):
        t = Path(f["target"])
        bk = Path(f["backup"]) if f.get("backup") else None
        if bk and bk.exists():
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bk, t)
            restored += 1
        elif t.exists():
            try:
                t.unlink()
                removed += 1
            except OSError:
                pass

    remaining = [r for r in records if r.mod_id != mod_id]
    _save_manifest(appid, remaining)
    return True, f"Mod '{target_rec.name}' removido ({removed} removidos, {restored} backups restaurados)."


def install_humanitz_perfopt_pack(game: SteamGame) -> tuple[bool, str]:
    """Install the complete HumanitZ PerfOpt Pack (nostutter_vanilla + DXVK + UE4SS v4 + HumanitZ_PerfOpt v1.2)."""
    pack_dir = PACKS_DIR / "humanitz_perfopt"
    if not pack_dir.exists():
        return False, f"Pacote não encontrado em {pack_dir}"

    # Remove previous installation of same pack cleanly first
    if any(m.mod_id == "humanitz_perfopt" for m in list_installed_mods(game.appid)):
        uninstall_mod(game.appid, "humanitz_perfopt")

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    bk_root = BACKUPS_DIR / game.appid / f"humanitz_perfopt_{stamp}"
    tracked: list[dict[str, str]] = []

    # 1) dxvk.conf in game root & Binaries/Win64
    dxvk_src = pack_dir / "dxvk.conf"
    if dxvk_src.exists():
        for dst in {game.install_dir / "dxvk.conf", (game.binaries_dir or game.install_dir) / "dxvk.conf"}:
            tracked.append(_backup_and_copy(dxvk_src, dst, bk_root))

    # 2) Engine.ini anti-stutter (100% vanilla visuals)
    profile_json = pack_dir / "nostutter_vanilla.json"
    if profile_json.exists() and game.ue_saved_config_dir:
        pdata = json.loads(profile_json.read_text(encoding="utf-8"))
        sys_kv = pdata.get("system_settings", {})
        eng_path = game.ue_saved_config_dir / "Engine.ini"
        content = _upsert_ini(eng_path, {"SystemSettings": sys_kv})
        tracked.append(_backup_and_write_text(content, eng_path, bk_root))

    # 3) UE4SS v4.0.0 runtime + HumanitZ_PerfOpt v1.2
    win64 = game.binaries_dir or (game.install_dir / "HumanitZ/Binaries/Win64")
    ue4ss_zip = pack_dir / "UE4SS_v4.0.0.zip"
    if ue4ss_zip.exists():
        with zipfile.ZipFile(ue4ss_zip, "r") as zf:
            for member in zf.namelist():
                if member.endswith("/") or member.startswith("__MACOSX"):
                    continue
                if (
                    "MemberVariableLayout" in member
                    or "Mods/" in member
                    or member.endswith("UE4SS-settings.ini")
                ):
                    continue
                out_path = win64 / member
                out_path.parent.mkdir(parents=True, exist_ok=True)
                bk_path = ""
                if out_path.exists():
                    bk_f = bk_root / member
                    bk_f.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(out_path, bk_f)
                    bk_path = str(bk_f)
                with zf.open(member) as src_f, open(out_path, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                tracked.append({"target": str(out_path), "backup": bk_path})

    # Copy our curated UE4SS settings + HumanitZ_PerfOpt v1.2 script
    ue4ss_custom = pack_dir / "ue4ss_custom"
    if ue4ss_custom.exists():
        for f in ue4ss_custom.rglob("*"):
            if f.is_file():
                rel = f.relative_to(ue4ss_custom)
                dst = win64 / "ue4ss" / rel
                tracked.append(_backup_and_copy(f, dst, bk_root))

    recs = list_installed_mods(game.appid)
    recs.append(
        InstalledModRecord(
            mod_id="humanitz_perfopt",
            name="HumanitZ PerfOpt Pack v1.2 (UE4SS + nostutter_vanilla + DXVK)",
            appid=game.appid,
            installed_at=stamp,
            files=tracked,
        )
    )
    _save_manifest(game.appid, recs)
    return True, f"HumanitZ PerfOpt Pack v1.2 instalado com sucesso ({len(tracked)} arquivos gerenciados com backup)!"


def install_universal_ue4_stutter_mod(game: SteamGame) -> tuple[bool, str]:
    """Apply safe non-visual UE4/UE5 anti-stutter Engine.ini + dxvk.conf to any Unreal Engine game."""
    if not game.ue_saved_config_dir:
        return False, "Pasta Saved/Config/WindowsNoEditor do jogo não encontrada (abra o jogo 1 vez pelo menos)."

    if any(m.mod_id == "ue4_antistutter" for m in list_installed_mods(game.appid)):
        uninstall_mod(game.appid, "ue4_antistutter")

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    bk_root = BACKUPS_DIR / game.appid / f"ue4_antistutter_{stamp}"
    tracked: list[dict[str, str]] = []

    eng_path = game.ue_saved_config_dir / "Engine.ini"
    merged = _upsert_ini(eng_path, UE4_UNIVERSAL_ENGINE_CVARS)
    tracked.append(_backup_and_write_text(merged, eng_path, bk_root))

    for dst in {game.install_dir / "dxvk.conf", (game.binaries_dir or game.install_dir) / "dxvk.conf"}:
        tracked.append(_backup_and_write_text(SAFE_DXVK_CONF, dst, bk_root))

    recs = list_installed_mods(game.appid)
    recs.append(
        InstalledModRecord(
            mod_id="ue4_antistutter",
            name="Mod Universal Anti-Stutter UE4/UE5 (100% Visual Vanilla + DXVK)",
            appid=game.appid,
            installed_at=stamp,
            files=tracked,
        )
    )
    _save_manifest(game.appid, recs)
    return True, f"Mod Universal UE4/UE5 aplicado em {eng_path.parent} ({len(tracked)} arquivos com backup)!"


def install_custom_mod_archive_or_dir(
    game: SteamGame,
    source_path: Path,
    mod_name: str,
    dest_mode: str = "root",
) -> tuple[bool, str]:
    """Install a custom mod (.zip or folder) into game root, binaries, or Unreal ~mods with full backup."""
    if not source_path.exists():
        return False, f"Origem não encontrada: {source_path}"

    if dest_mode == "binaries" and game.binaries_dir:
        target_base = game.binaries_dir
    elif dest_mode == "paks":
        paks = list(game.install_dir.glob("*/Content/Paks"))
        target_base = (paks[0] / "~mods") if paks else (game.install_dir / "~mods")
    elif dest_mode == "ue_config" and game.ue_saved_config_dir:
        target_base = game.ue_saved_config_dir
    else:
        target_base = game.install_dir

    target_base.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in mod_name.lower()).strip("_") or "custom_mod"
    mod_id = f"custom_{slug}_{stamp}"
    bk_root = BACKUPS_DIR / game.appid / mod_id
    tracked: list[dict[str, str]] = []

    if source_path.is_file() and source_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(source_path, "r") as zf:
            for member in zf.namelist():
                if member.endswith("/") or member.startswith("__MACOSX"):
                    continue
                safe_rel = Path(*[p for p in Path(member).parts if p not in ("..", "/", "\\")])
                if not safe_rel.parts:
                    continue
                out_path = target_base / safe_rel
                out_path.parent.mkdir(parents=True, exist_ok=True)
                bk_path = ""
                if out_path.exists():
                    bk_f = bk_root / safe_rel
                    bk_f.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(out_path, bk_f)
                    bk_path = str(bk_f)
                with zf.open(member) as sf, open(out_path, "wb") as df:
                    shutil.copyfileobj(sf, df)
                tracked.append({"target": str(out_path), "backup": bk_path})
    elif source_path.is_dir():
        for src_file in source_path.rglob("*"):
            if src_file.is_file():
                rel = src_file.relative_to(source_path)
                dst = target_base / rel
                tracked.append(_backup_and_copy(src_file, dst, bk_root))
    else:
        dst = target_base / source_path.name
        tracked.append(_backup_and_copy(source_path, dst, bk_root))

    recs = list_installed_mods(game.appid)
    recs.append(
        InstalledModRecord(
            mod_id=mod_id,
            name=mod_name,
            appid=game.appid,
            installed_at=stamp,
            files=tracked,
        )
    )
    _save_manifest(game.appid, recs)
    return True, f"Mod '{mod_name}' instalado em {target_base} ({len(tracked)} arquivos)."


def export_mod_pack_zip(game: SteamGame, output_zip: Path) -> tuple[bool, str]:
    """Export all tracked installed mods for a game into a portable .zip modpack."""
    records = list_installed_mods(game.appid)
    if not records:
        return False, "Nenhum mod instalado neste jogo para exportar."

    try:
        output_zip.parent.mkdir(parents=True, exist_ok=True)
        exported_files = 0
        manifest_data = {
            "game_name": game.name,
            "appid": game.appid,
            "engine": game.engine,
            "exported_at": dt.datetime.now().isoformat(),
            "mods": [],
        }
        seen_paths: set[str] = set()
        with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rec in records:
                rec_files: list[str] = []
                for f in rec.files:
                    src = Path(f["target"])
                    if not src.is_file():
                        continue
                    try:
                        arc = str(src.relative_to(game.install_dir))
                    except ValueError:
                        if game.ue_saved_config_dir and str(src).startswith(str(game.ue_saved_config_dir)):
                            arc = f"_SavedConfig/{src.name}"
                        else:
                            arc = f"_External/{src.name}"
                    if arc not in seen_paths:
                        zf.write(src, arcname=arc)
                        seen_paths.add(arc)
                        exported_files += 1
                    rec_files.append(arc)
                manifest_data["mods"].append(
                    {"mod_id": rec.mod_id, "name": rec.name, "installed_at": rec.installed_at, "files": rec_files}
                )
            zf.writestr("modpack_manifest.json", json.dumps(manifest_data, indent=2, ensure_ascii=False))
        return True, f"Mod Pack exportado em {output_zip.name} ({exported_files} arquivos)."
    except Exception as exc:
        return False, str(exc)


def import_mod_pack_zip(game: SteamGame, pack_zip: Path) -> tuple[bool, str]:
    """Import a .zip Mod Pack created by export_mod_pack_zip into the selected game."""
    if not pack_zip.is_file():
        return False, f"Arquivo não encontrado: {pack_zip}"

    try:
        with zipfile.ZipFile(pack_zip, "r") as zf:
            names = zf.namelist()
            pack_name = pack_zip.stem
            if "modpack_manifest.json" in names:
                meta = json.loads(zf.read("modpack_manifest.json").decode("utf-8", errors="ignore"))
                pack_name = str(meta.get("game_name") or pack_zip.stem) + " ModPack"
            else:
                return False, "Este .zip não contém modpack_manifest.json (use 'Adicionar Mod Personalizado' para mods comuns)."

            stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            mod_id = f"modpack_{stamp}"
            bk_root = BACKUPS_DIR / game.appid / mod_id
            tracked: list[dict[str, str]] = []

            for member in names:
                if member.endswith("/") or member == "modpack_manifest.json" or member.startswith("__MACOSX"):
                    continue
                safe_parts = [p for p in Path(member).parts if p not in ("..", "/", "\\")]
                if not safe_parts:
                    continue
                if safe_parts[0] == "_SavedConfig":
                    if not game.ue_saved_config_dir or len(safe_parts) < 2:
                        continue
                    dst = game.ue_saved_config_dir / Path(*safe_parts[1:])
                elif safe_parts[0] == "_External":
                    dst = game.install_dir / Path(*safe_parts[1:])
                else:
                    dst = game.install_dir / Path(*safe_parts)

                dst.parent.mkdir(parents=True, exist_ok=True)
                bk_path = ""
                if dst.exists():
                    bk_f = bk_root / Path(*safe_parts)
                    bk_f.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst, bk_f)
                    bk_path = str(bk_f)
                with zf.open(member) as sf, open(dst, "wb") as df:
                    shutil.copyfileobj(sf, df)
                tracked.append({"target": str(dst), "backup": bk_path})

        recs = list_installed_mods(game.appid)
        recs.append(
            InstalledModRecord(
                mod_id=mod_id,
                name=f"ModPack Importado: {pack_name}",
                appid=game.appid,
                installed_at=stamp,
                files=tracked,
            )
        )
        _save_manifest(game.appid, recs)
        return True, f"Mod Pack '{pack_name}' importado ({len(tracked)} arquivos restaurados com backup)."
    except Exception as exc:
        return False, str(exc)


def resolve_game_config_path(game: SteamGame, kind: str) -> Optional[Path]:
    """Return path to game's dxvk.conf or Unreal Engine.ini."""
    if kind == "dxvk":
        b_conf = (game.binaries_dir or game.install_dir) / "dxvk.conf"
        r_conf = game.install_dir / "dxvk.conf"
        return b_conf if b_conf.exists() else r_conf
    if kind == "engine" and game.ue_saved_config_dir:
        return game.ue_saved_config_dir / "Engine.ini"
    return None


def read_game_config_text(game: SteamGame, kind: str) -> tuple[Optional[Path], str]:
    p = resolve_game_config_path(game, kind)
    if p is None:
        return None, ""
    if p.exists():
        return p, p.read_text(encoding="utf-8", errors="ignore")
    return p, (SAFE_DXVK_CONF if kind == "dxvk" else "[SystemSettings]\n")


def save_game_config_text(game: SteamGame, kind: str, content: str) -> tuple[bool, str]:
    p = resolve_game_config_path(game, kind)
    if p is None:
        return False, "Caminho de configuração não encontrado para este jogo."
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    bk_root = BACKUPS_DIR / game.appid / f"editor_{kind}_{stamp}"
    _backup_and_write_text(content, p, bk_root)
    if kind == "dxvk" and game.binaries_dir and game.binaries_dir != game.install_dir:
        # Mirror dxvk.conf to root as well so Proton finds it regardless of cwd
        _backup_and_write_text(content, game.install_dir / "dxvk.conf", bk_root)
    return True, f"Salvo em {p} (backup automático criado)."
