"""Steam VDF/ACF library scanner, engine detector, and game launcher."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import psutil

STEAM_ROOT_CANDIDATES = [
    Path.home() / ".local/share/Steam",
    Path.home() / ".steam/steam",
    Path.home() / ".var/app/com.valvesoftware.Steam/data/Steam",
]

IGNORED_NAME_PREFIXES = (
    "Proton ",
    "Proton-",
    "Steam Linux Runtime",
    "Steamworks Common Redistributables",
    "SteamVR",
)

IGNORED_APPIDS = {"228980", "1070560", "1391110", "1493710", "1628350", "1826330", "2348590", "2805730", "4183110", "4628710"}


@dataclass
class SteamGame:
    appid: str
    name: str
    install_dir: Path
    library_path: Path
    size_bytes: int = 0
    last_played: int = 0
    compatdata_dir: Optional[Path] = None
    binaries_dir: Optional[Path] = None
    ue_saved_config_dir: Optional[Path] = None
    cover_path: Optional[Path] = None
    engine: str = "Desconhecida"
    is_proton: bool = False
    source: str = "Steam"  # "Steam" | "Heroic" | "Lutris"
    launch_uri: str = ""
    shadercache_dir: Optional[Path] = None
    installed_mods: list[str] = field(default_factory=list)


def find_steam_roots() -> list[Path]:
    roots: list[Path] = []
    seen_real: set[Path] = set()
    for cand in STEAM_ROOT_CANDIDATES:
        if cand.exists():
            real = cand.resolve()
            if real not in seen_real:
                seen_real.add(real)
                roots.append(cand)
    return roots


def parse_vdf_kv(text: str) -> dict[str, Any]:
    """Minimal reliable parser for Valve VDF/ACF text files."""
    tokens = re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"|(\{)|(\})', text)
    stack: list[dict[str, Any]] = [{}]
    key_pending: Optional[str] = None

    for val, open_b, close_b in tokens:
        if open_b:
            new_obj: dict[str, Any] = {}
            target_key = key_pending if key_pending is not None else f"_anon_{len(stack[-1])}"
            stack[-1][target_key] = new_obj
            stack.append(new_obj)
            key_pending = None
        elif close_b:
            if len(stack) > 1:
                stack.pop()
            key_pending = None
        else:
            unesc = val.replace('\\"', '"').replace("\\\\", "\\")
            if key_pending is None:
                key_pending = unesc
            else:
                stack[-1][key_pending] = unesc
                key_pending = None

    return stack[0]


def _find_library_paths(steam_root: Path) -> list[Path]:
    libs: list[Path] = []
    seen: set[Path] = set()
    vdf_path = steam_root / "steamapps/libraryfolders.vdf"
    if vdf_path.exists():
        data = parse_vdf_kv(vdf_path.read_text(encoding="utf-8", errors="ignore"))
        root_dict = data.get("libraryfolders", data)
        if isinstance(root_dict, dict):
            for entry in root_dict.values():
                if isinstance(entry, dict) and "path" in entry:
                    p = Path(entry["path"])
                    if p.exists() and p.resolve() not in seen:
                        seen.add(p.resolve())
                        libs.append(p)
    if steam_root.resolve() not in seen and (steam_root / "steamapps").exists():
        libs.append(steam_root)
    return libs


def _find_cover(steam_roots: list[Path], appid: str) -> Optional[Path]:
    for root in steam_roots:
        cache = root / "appcache/librarycache"
        if not cache.exists():
            continue
        for rel in (
            f"{appid}/header.jpg",
            f"{appid}/library_600x900.jpg",
            f"{appid}_header.jpg",
            f"{appid}_library_600x900.jpg",
        ):
            p = cache / rel
            if p.exists():
                return p
        app_dir = cache / appid
        if app_dir.is_dir():
            for fname in ("library_header.jpg", "header.jpg", "library_capsule.jpg", "library_hero.jpg"):
                matches = list(app_dir.glob(f"*/{fname}"))
                if matches:
                    return matches[0]
    return None


def _detect_engine_and_paths(install_dir: Path, compat_dir: Optional[Path]) -> tuple[str, Optional[Path], Optional[Path]]:
    engine = "Desconhecida"
    binaries_dir: Optional[Path] = None
    ue_saved_dir: Optional[Path] = None

    if not install_dir.exists():
        return engine, None, None

    # Check Unreal Engine 4 / 5 signatures cleanly (shallow walk)
    try:
        for child in install_dir.iterdir():
            if not child.is_dir():
                continue
            win64 = child / "Binaries/Win64"
            linux64 = child / "Binaries/Linux"
            if win64.exists():
                binaries_dir = win64
            elif linux64.exists():
                binaries_dir = linux64
            if (child / "Content/Paks").exists():
                exes = list((binaries_dir or child).glob("*-Shipping.exe")) + list((binaries_dir or child).glob("*.exe"))
                if exes or (child / "Config").exists():
                    engine = "Unreal Engine 4/5"
                    # Guess Saved/Config/WindowsNoEditor inside Proton prefix
                    if compat_dir and compat_dir.exists():
                        local_app = compat_dir / "pfx/drive_c/users/steamuser/AppData/Local"
                        for cand_name in (child.name, install_dir.name):
                            for sub in ("Saved/Config/WindowsNoEditor", "Saved/Config/Windows"):
                                cfg_cand = local_app / cand_name / sub
                                if cfg_cand.exists():
                                    ue_saved_dir = cfg_cand
                                    break
                            if ue_saved_dir:
                                break
                        if not ue_saved_dir and local_app.exists():
                            # fallback: create target path for WindowsNoEditor if engine dir matches child.name
                            ue_saved_dir = local_app / child.name / "Saved/Config/WindowsNoEditor"
                    break
        if engine == "Desconhecida":
            if any(install_dir.glob("*_Data")) or (install_dir / "UnityPlayer.dll").exists():
                engine = "Unity"
            elif (install_dir / "re_chunk_000.pak").exists() or (install_dir / "reengine.exe").exists():
                engine = "RE Engine"
            elif any(install_dir.glob("*.pck")):
                engine = "Godot"
            elif (install_dir / "Engine/Binaries").exists():
                engine = "Unreal Engine"
        if binaries_dir is None:
            binaries_dir = install_dir
    except OSError:
        pass

    return engine, binaries_dir, ue_saved_dir


def scan_steam_games(include_tools: bool = False) -> list[SteamGame]:
    """Scan all local Steam libraries and return installed games sorted by name."""
    roots = find_steam_roots()
    if not roots:
        return []

    libs: list[Path] = []
    seen_libs: set[Path] = set()
    for root in roots:
        for lp in _find_library_paths(root):
            if lp.resolve() not in seen_libs:
                seen_libs.add(lp.resolve())
                libs.append(lp)

    games: list[SteamGame] = []
    seen_appids: set[str] = set()

    for lib in libs:
        steamapps = lib / "steamapps"
        if not steamapps.exists():
            continue
        for acf in sorted(steamapps.glob("appmanifest_*.acf")):
            parsed = parse_vdf_kv(acf.read_text(encoding="utf-8", errors="ignore"))
            state = parsed.get("AppState", parsed)
            if not isinstance(state, dict):
                continue
            appid = str(state.get("appid", "")).strip()
            name = str(state.get("name", "")).strip()
            installdir_name = str(state.get("installdir", "")).strip()
            if not appid or not name or not installdir_name or appid in seen_appids:
                continue
            if not include_tools and (appid in IGNORED_APPIDS or name.startswith(IGNORED_NAME_PREFIXES)):
                continue

            seen_appids.add(appid)
            install_dir = steamapps / "common" / installdir_name

            compat_dir: Optional[Path] = None
            shader_dir: Optional[Path] = None
            for cand_lib in [lib, *roots]:
                c = cand_lib / "steamapps/compatdata" / appid
                if c.exists() and compat_dir is None:
                    compat_dir = c
                sc = cand_lib / "steamapps/shadercache" / appid
                if sc.exists() and shader_dir is None:
                    shader_dir = sc

            engine, binaries_dir, ue_saved = _detect_engine_and_paths(install_dir, compat_dir)
            cover = _find_cover(roots, appid)
            try:
                size_bytes = int(state.get("SizeOnDisk", 0) or 0)
            except ValueError:
                size_bytes = 0
            try:
                last_played = int(state.get("LastPlayed", 0) or 0)
            except ValueError:
                last_played = 0

            games.append(
                SteamGame(
                    appid=appid,
                    name=name,
                    install_dir=install_dir,
                    library_path=lib,
                    size_bytes=size_bytes,
                    last_played=last_played,
                    compatdata_dir=compat_dir,
                    binaries_dir=binaries_dir,
                    ue_saved_config_dir=ue_saved,
                    cover_path=cover,
                    engine=engine,
                    is_proton=compat_dir is not None or any(install_dir.glob("**/*.exe")),
                    source="Steam",
                    shadercache_dir=shader_dir,
                )
            )

    games.sort(key=lambda g: (0 if g.last_played > 0 else 1, -g.last_played, g.name.lower()))
    return games


def scan_heroic_games() -> list[SteamGame]:
    """Scan Heroic Games Launcher (Legendary/Epic & GOG) installed games."""
    heroic_roots = [
        Path.home() / ".config/heroic",
        Path.home() / ".var/app/com.heroicgameslauncher.hgl/config/heroic",
    ]
    games: list[SteamGame] = []
    seen_ids: set[str] = set()

    for hroot in heroic_roots:
        if not hroot.exists():
            continue
        # 1) Legendary (Epic) installed.json
        leg_file = hroot / "legendaryConfig/legendary/installed.json"
        if leg_file.exists():
            try:
                data = json.loads(leg_file.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(data, dict):
                    for app_name, item in data.items():
                        if not isinstance(item, dict) or item.get("is_dlc"):
                            continue
                        ipath = Path(item.get("install_path", ""))
                        if not ipath.exists():
                            continue
                        gid = f"heroic:{app_name}"
                        if gid in seen_ids:
                            continue
                        seen_ids.add(gid)
                        engine, bdir, uecfg = _detect_engine_and_paths(ipath, None)
                        games.append(
                            SteamGame(
                                appid=gid,
                                name=str(item.get("title") or app_name),
                                install_dir=ipath,
                                library_path=ipath.parent,
                                size_bytes=int(item.get("install_size", 0) or 0),
                                binaries_dir=bdir,
                                ue_saved_config_dir=uecfg,
                                engine=engine,
                                is_proton=True,
                                source="Heroic",
                                launch_uri=f"heroic://launch/legendary/{app_name}",
                            )
                        )
            except Exception:
                pass

        # 2) GOG installed.json
        gog_file = hroot / "gog_store/installed.json"
        if gog_file.exists():
            try:
                raw = json.loads(gog_file.read_text(encoding="utf-8", errors="ignore"))
                items = raw.get("installed", raw) if isinstance(raw, dict) else raw
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        app_name = str(item.get("appName") or item.get("appId") or "")
                        ipath = Path(item.get("install_path", ""))
                        if not app_name or not ipath.exists():
                            continue
                        gid = f"heroic:gog:{app_name}"
                        if gid in seen_ids:
                            continue
                        seen_ids.add(gid)
                        engine, bdir, uecfg = _detect_engine_and_paths(ipath, None)
                        games.append(
                            SteamGame(
                                appid=gid,
                                name=str(item.get("title") or app_name),
                                install_dir=ipath,
                                library_path=ipath.parent,
                                binaries_dir=bdir,
                                ue_saved_config_dir=uecfg,
                                engine=engine,
                                is_proton=True,
                                source="Heroic",
                                launch_uri=f"heroic://launch/gog/{app_name}",
                            )
                        )
            except Exception:
                pass
    return games


def scan_lutris_games() -> list[SteamGame]:
    """Scan Lutris SQLite database (pga.db) for installed non-Steam games."""
    db_candidates = [
        Path.home() / ".local/share/lutris/pga.db",
        Path.home() / ".var/app/net.lutris.Lutris/data/lutris/pga.db",
    ]
    games: list[SteamGame] = []
    seen_ids: set[str] = set()

    for db_path in db_candidates:
        if not db_path.exists():
            continue
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            rows = conn.execute(
                "SELECT id, name, slug, runner, directory, installed FROM games WHERE installed = 1"
            ).fetchall()
            conn.close()
            for row_id, name, slug, runner, directory, _ in rows:
                if not name or not directory or runner == "steam":
                    continue
                ipath = Path(directory)
                if not ipath.exists():
                    continue
                gid = f"lutris:{slug or row_id}"
                if gid in seen_ids:
                    continue
                seen_ids.add(gid)
                engine, bdir, uecfg = _detect_engine_and_paths(ipath, None)
                games.append(
                    SteamGame(
                        appid=gid,
                        name=str(name),
                        install_dir=ipath,
                        library_path=ipath.parent,
                        binaries_dir=bdir,
                        ue_saved_config_dir=uecfg,
                        engine=engine,
                        is_proton=(runner or "").lower() in ("wine", "proton"),
                        source="Lutris",
                        launch_uri=f"lutris:rungame/{slug or row_id}",
                    )
                )
        except Exception:
            pass
    return games


def scan_all_games(include_tools: bool = False) -> list[SteamGame]:
    """Scan Steam + Heroic + Lutris games unified into a single list."""
    all_games = scan_steam_games(include_tools=include_tools)
    all_games.extend(scan_heroic_games())
    all_games.extend(scan_lutris_games())
    all_games.sort(key=lambda g: (0 if g.source == "Steam" else 1, 0 if g.last_played > 0 else 1, -g.last_played, g.name.lower()))
    return all_games


def get_dir_size_bytes(path: Optional[Path]) -> int:
    if not path or not path.exists():
        return 0
    total = 0
    try:
        for f in path.rglob("*"):
            if f.is_file():
                try:
                    total += f.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def clear_shader_cache(game: SteamGame) -> tuple[bool, str]:
    sc = game.shadercache_dir
    if not sc or not sc.exists():
        return False, "Nenhum shader cache encontrado para este jogo."
    try:
        freed_mb = get_dir_size_bytes(sc) / (1024 * 1024)
        shutil.rmtree(sc)
        sc.mkdir(parents=True, exist_ok=True)
        return True, f"Shader cache limpo ({freed_mb:.1f} MB liberados)."
    except OSError as exc:
        return False, str(exc)


def get_launch_wrapper_path() -> str:
    """Resolve mod-sense-launch binary for Steam launch options."""
    in_path = shutil.which("mod-sense-launch")
    if in_path:
        return in_path
    local_bin = Path.home() / ".local/bin/mod-sense-launch"
    if local_bin.exists():
        return str(local_bin)
    proj_bin = Path(__file__).resolve().parent.parent.parent / "bin/mod-sense-launch"
    return str(proj_bin)


def format_steam_launch_options(appid: str) -> str:
    return f"{get_launch_wrapper_path()} {appid} %command%"


def is_steam_running() -> bool:
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info.get("name") or "").lower() == "steam":
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def _patch_localconfig_launch_options(text: str, appid: str, launch_cmd: str) -> tuple[str, bool]:
    """Safely insert or update LaunchOptions under Software->Valve->Steam->apps-><appid> in localconfig.vdf."""
    lines = text.splitlines(keepends=True)
    escaped = launch_cmd.replace("\\", "\\\\").replace('"', '\\"')
    # Locate `"apps"` block, then `"<appid>"` block inside it
    in_apps = False
    apps_depth = -1
    depth = 0
    app_start_idx = -1
    app_depth = -1

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not in_apps and stripped == '"apps"':
            in_apps = True
            apps_depth = depth
        elif in_apps and app_start_idx == -1 and depth == apps_depth + 1 and stripped == f'"{appid}"':
            app_start_idx = idx
            app_depth = depth

        opens = line.count("{") - line.count("\\{")
        closes = line.count("}") - line.count("\\}")
        # Check inside app block
        if app_start_idx != -1 and idx > app_start_idx:
            if depth == app_depth + 1 and stripped.startswith('"LaunchOptions"'):
                indent = line[: len(line) - len(line.lstrip())]
                nl = "\r\n" if line.endswith("\r\n") else "\n"
                lines[idx] = f'{indent}"LaunchOptions"\t\t"{escaped}"{nl}'
                return "".join(lines), True
            if depth + opens - closes <= app_depth and stripped == "}":
                # Reached closing brace of appid block without finding LaunchOptions
                indent = line[: len(line) - len(line.lstrip())] + "\t"
                nl = "\r\n" if line.endswith("\r\n") else "\n"
                lines.insert(idx, f'{indent}"LaunchOptions"\t\t"{escaped}"{nl}')
                return "".join(lines), True

        depth += opens - closes
        if in_apps and depth <= apps_depth and idx > 0 and stripped == "}":
            # Left apps block without seeing appid; insert a new appid block right before closing apps }
            if app_start_idx == -1:
                indent = line[: len(line) - len(line.lstrip())] + "\t"
                nl = "\r\n" if line.endswith("\r\n") else "\n"
                block = (
                    f'{indent}"{appid}"{nl}'
                    f'{indent}{{{nl}'
                    f'{indent}\t"LaunchOptions"\t\t"{escaped}"{nl}'
                    f'{indent}}}{nl}'
                )
                lines.insert(idx, block)
                return "".join(lines), True
            in_apps = False

    return text, False


def apply_steam_launch_options(appid: str) -> tuple[bool, str]:
    """Write LaunchOptions directly into Steam localconfig.vdf when Steam is closed (with backup)."""
    if is_steam_running():
        return False, "Feche a Steam primeiro para gravar com segurança no localconfig.vdf (a Steam sobrescreve ao fechar)."

    cmd = format_steam_launch_options(appid)
    configs: list[Path] = []
    for root in find_steam_roots():
        configs.extend(root.glob("userdata/*/config/localconfig.vdf"))
    if not configs:
        return False, "Arquivo localconfig.vdf da Steam não encontrado."

    backup_dir = Path.home() / ".local/share/mod-sense/backups/steam"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    updated = 0

    for cfg_path in configs:
        raw = cfg_path.read_text(encoding="utf-8", errors="ignore")
        new_txt, ok = _patch_localconfig_launch_options(raw, appid, cmd)
        if ok:
            bk = backup_dir / f"{cfg_path.parent.parent.name}_localconfig_{stamp}.vdf"
            shutil.copy2(cfg_path, bk)
            cfg_path.write_text(new_txt, encoding="utf-8")
            updated += 1

    if updated == 0:
        return False, f"Seção 'apps' não encontrada no localconfig.vdf para AppID {appid}."
    return True, f"Opções aplicadas diretamente na Steam ({updated} perfil(is) com backup)! Pode abrir a Steam."


def launch_steam_game(appid: str) -> tuple[bool, str]:
    steam_bin = shutil.which("steam")
    if not steam_bin:
        return False, "Binário 'steam' não encontrado no PATH."
    try:
        subprocess.Popen(
            [steam_bin, "-applaunch", str(appid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, f"Iniciando AppID {appid} via Steam..."
    except Exception as exc:
        return False, str(exc)


def launch_game(game: SteamGame) -> tuple[bool, str]:
    """Launch Steam, Heroic, or Lutris game."""
    if game.source == "Steam":
        return launch_steam_game(game.appid)
    if game.source == "Heroic" and game.launch_uri:
        try:
            subprocess.Popen(["xdg-open", game.launch_uri], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return True, f"Iniciando {game.name} via Heroic..."
        except Exception as exc:
            return False, str(exc)
    if game.source == "Lutris" and game.launch_uri:
        lutris_bin = shutil.which("lutris")
        cmd = [lutris_bin, game.launch_uri] if lutris_bin else ["xdg-open", game.launch_uri]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return True, f"Iniciando {game.name} via Lutris..."
        except Exception as exc:
            return False, str(exc)
    return False, f"Launcher não suportado para {game.source}."
