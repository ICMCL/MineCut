"""Unattended Minecraft + Flashback Director MCP lifecycle manager."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil

from .config import (
    EXIT_TIMEOUT,
    MC_SESSION_STATE_PATH,
    MineCutError,
    active_mc_session_path,
    resolve_effective_mc_config,
    save_json,
)


DISABLED_SUFFIXES = (".jar.disabled", ".jar.disable")


def _matches_mod(name: str, prefix: str) -> bool:
    if prefix == "flashback":
        # The historical default must not opt in to unrelated add-ons such as Flashback Extras.
        return bool(re.match(r"flashback(?:-director-mcp)?(?:\.jar[.]|[-_ ]v?\d)", name))
    return name.startswith(prefix)


# ==================== options.txt 读写 ====================

def read_options(path: Path) -> list[str]:
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def write_options(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "\r\n".join(lines) + ("\r\n" if lines else "")
    path.write_text(content, encoding="utf-8")


def get_option(lines: list[str], key: str) -> str | None:
    prefix = f"{key}:"
    for line in lines:
        if line.startswith(prefix):
            return line[len(prefix):]
    return None


def set_option(lines: list[str], key: str, value: str) -> list[str]:
    prefix = f"{key}:"
    out: list[str] = []
    replaced = False
    for line in lines:
        if not replaced and line.startswith(prefix):
            out.append(f"{prefix}{value}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(f"{prefix}{value}")
    return out


def remove_option(lines: list[str], key: str) -> list[str]:
    prefix = f"{key}:"
    return [line for line in lines if not line.startswith(prefix)]


# ==================== 进程与 Bridge 检测 ====================

def is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        proc = psutil.Process(pid)
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def stop_pid(pid: int, timeout_sec: int = 20) -> bool:
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return True
    try:
        proc.terminate()
        try:
            proc.wait(timeout=timeout_sec)
            return True
        except psutil.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
            return True
    except psutil.NoSuchProcess:
        return True
    except psutil.Error:
        return not is_pid_running(pid)


def bridge_file_path(cfg: dict[str, Any]) -> Path:
    custom = cfg.get("bridgeFile") or os.environ.get("FLASHBACK_DIRECTOR_BRIDGE_FILE")
    if custom:
        return Path(custom)
    return Path.home() / ".flashback-director-mcp" / "bridge.json"


def query_bridge(bridge_path: Path, call_status: bool = False) -> dict[str, Any] | None:
    if not bridge_path.exists():
        return None
    import requests

    try:
        info = json.loads(bridge_path.read_text(encoding="utf-8"))
        port = int(info["port"])
        token = str(info["token"])
    except Exception:
        return None

    headers = {"Authorization": f"Bearer {token}"}
    try:
        if call_status:
            resp = requests.post(
                f"http://127.0.0.1:{port}/call",
                json={"tool": "status", "args": {}},
                headers=headers,
                timeout=3,
            )
        else:
            resp = requests.get(f"http://127.0.0.1:{port}/health", headers=headers, timeout=3)
        if resp.status_code != 200:
            return None
        return resp.json()
    except Exception:
        return None


def call_director_tool(
    bridge_path: Path,
    tool: str,
    args: dict[str, Any] | None = None,
    timeout: float = 120.0,
) -> Any:
    """Invoke a Flashback Director mod tool over the authenticated local 127.0.0.1 HTTP bridge."""
    import requests

    if not bridge_path.exists():
        raise MineCutError(
            "Flashback Director MCP 未连接（bridge.json 不存在）。",
            hint="请先运行 mcut mc start，或在 mcut prepare 时保持自动启动 Minecraft 开启。",
        )
    try:
        info = json.loads(bridge_path.read_text(encoding="utf-8"))
        port = int(info["port"])
        token = str(info["token"])
    except Exception as exc:
        raise MineCutError(f"无法解析 Flashback Director bridge 文件: {bridge_path}: {exc}") from exc

    short_name = tool[len("director_"):] if tool.startswith("director_") else tool
    headers = {"Authorization": f"Bearer {token}"}
    try:
        resp = requests.post(
            f"http://127.0.0.1:{port}/call",
            json={"tool": short_name, "args": args or {}},
            headers=headers,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise MineCutError(f"调用 Flashback Director `{short_name}` 失败: {exc}") from exc

    if resp.status_code == 401:
        raise MineCutError("Flashback Director Bridge 鉴权失效（游戏可能已重启），请重试。")
    try:
        data = resp.json()
    except Exception as exc:
        raise MineCutError(f"Flashback Director `{short_name}` 返回非 JSON 响应 (HTTP {resp.status_code})") from exc
    if not data.get("ok"):
        code = f"[{data['code']}] " if data.get("code") else ""
        raise MineCutError(f"Flashback Director `{short_name}` 错误: {code}{data.get('error', resp.status_code)}")
    return data.get("result")


def _same_game_dir(a: str | Path, b: str | Path) -> bool:
    sa, sb = str(a or "").strip(), str(b or "").strip()
    if not sa or not sb:
        return False
    try:
        return str(Path(sa).expanduser().resolve()).lower() == str(Path(sb).expanduser().resolve()).lower()
    except Exception:
        return sa.lower() == sb.lower()


def get_mc_status(
    config_path: str | Path | None = None,
    project_dir: str | Path | None = None,
) -> dict[str, Any]:
    cfg, mc_meta = resolve_effective_mc_config(config_path, project_dir or ".", required=False)
    b_path = bridge_file_path(cfg)
    state_path = active_mc_session_path()
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else None
    pid = state.get("pid") if state else None
    pid_running = is_pid_running(int(pid)) if pid else False
    managed_gd = str(state.get("gameDir") or "") if isinstance(state, dict) else ""
    eff_gd = str(cfg.get("gameDir") or "")
    live = query_bridge(b_path, call_status=True)
    bridge_online = bool(live and live.get("ok"))
    instance_mismatch = bool(
        (pid_running or bridge_online)
        and managed_gd
        and eff_gd
        and not _same_game_dir(managed_gd, eff_gd)
    )
    return {
        "managed_pid": pid,
        "managed_pid_running": pid_running,
        "managed_game_dir": managed_gd,
        "effective_game_dir": eff_gd,
        "instance_mismatch": instance_mismatch,
        "game_dir_source": mc_meta.get("source", ""),
        "mc_version": mc_meta.get("mc_version", ""),
        "bridge_file": str(b_path),
        "bridge_exists": b_path.exists(),
        "director_status": live.get("result") if live and bridge_online else None,
    }


# ==================== HMCL 版本 JSON 解析与直启 ====================

def detect_runtime_major_version(exe: Path) -> int | None:
    try:
        proc = subprocess.run(
            [str(exe), "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        text = (proc.stderr or "") + "\n" + (proc.stdout or "")
        for line in text.splitlines():
            if "version" in line and '"' in line:
                ver_str = line.split('"')[1]
                first = ver_str.split(".")[0]
                return int(ver_str.split(".")[1]) if first == "1" else int(first)
    except Exception:
        return None
    return None


def find_matching_runtime(required_major: int, configured_path: str = "") -> Path:
    if configured_path:
        p = Path(configured_path)
        if p.exists():
            return p

    search_roots = [
        Path(os.environ.get("APPDATA", "")) / ".hmcl" / "java",
        Path(r"C:\code\Java"),
        Path(r"C:\Program Files\Java"),
        Path(r"C:\Program Files\Eclipse Adoptium"),
        Path(r"C:\Program Files\Zulu"),
        Path(r"C:\Program Files\Microsoft"),
        Path.home() / ".jdks",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Packages" / "Microsoft.4297127D64EC6_8wekyb3d8bbwe" / "LocalCache" / "Local" / "runtime",
    ]
    candidates: list[tuple[int, Path]] = []
    seen: set[str] = set()

    for root in search_roots:
        if not root.exists():
            continue
        for exe_name in ("javaw.exe", "java.exe"):
            for exe in root.rglob(exe_name):
                key = str(exe.parent).lower()
                if key in seen:
                    continue
                seen.add(key)
                ver = detect_runtime_major_version(exe)
                if ver is not None and ver >= required_major:
                    candidates.append((ver, exe))

    if not candidates:
        which_exe = shutil.which("javaw") or shutil.which("java")
        if which_exe:
            ver = detect_runtime_major_version(Path(which_exe))
            if ver is not None and ver >= required_major:
                return Path(which_exe)
        raise RuntimeError(f"未找到满足版本 >= {required_major} 的运行时，请在当前项目 config.json（或本机全局模板）中配置 runtimePath。")

    candidates.sort(key=lambda item: (item[0] != required_major, item[0]))
    return candidates[0][1]


def rule_matches_windows_x64(rules: list[dict[str, Any]] | None, features: dict[str, bool] | None = None) -> bool:
    if not rules:
        return True
    features = features or {}
    allowed = False
    for rule in rules:
        matched = True
        os_rule = rule.get("os")
        if os_rule:
            name = os_rule.get("name")
            arch = os_rule.get("arch")
            if name and name not in ("windows", "universal"):
                matched = False
            if arch and arch in ("x86", "arm64", "aarch64"):
                matched = False
        feat_rule = rule.get("features")
        if feat_rule:
            for fk, fv in feat_rule.items():
                if bool(features.get(fk, False)) != bool(fv):
                    matched = False
                    break
        if matched:
            allowed = rule.get("action") == "allow"
    return allowed


def resolve_library_jar(libs_root: Path, lib: dict[str, Any]) -> Path:
    dl = lib.get("downloads", {})
    artifact = dl.get("artifact")
    if artifact and artifact.get("path"):
        return libs_root / artifact["path"]
    parts = lib["name"].split(":")
    group, name, version = parts[0], parts[1], parts[2]
    classifier = f"-{parts[3]}" if len(parts) > 3 else ""
    return libs_root / Path(*group.split(".")) / name / version / f"{name}-{version}{classifier}.jar"


def _library_identity(lib: dict[str, Any]) -> str:
    """Coordinate identity (group:artifact[:classifier]) so child/patch overrides parent version."""
    name = str(lib.get("name") or "")
    parts = name.split(":")
    if len(parts) >= 4:
        return f"{parts[0]}:{parts[1]}:{parts[3]}".lower()
    if len(parts) >= 2:
        return f"{parts[0]}:{parts[1]}".lower()
    artifact_path = str((lib.get("downloads") or {}).get("artifact", {}).get("path") or "")
    return artifact_path.lower() or name.lower()


def resolve_minecraft_root(version_dir: Path, cfg: dict[str, Any]) -> Path:
    if cfg.get("minecraftDir"):
        return Path(cfg["minecraftDir"])
    if version_dir.parent.name.lower() == "versions":
        return version_dir.parent.parent
    return version_dir


def resolve_runtime_dirs(cfg: dict[str, Any]) -> tuple[Path, Path, Path, Path]:
    """
    Resolve (version_dir, mc_root, runtime_game_dir, mods_dir).
    Supports both HMCL version-isolated dirs (.minecraft/versions/<id>) and
    non-isolated dirs (version json under versions/<id>, options.txt & mods under .minecraft).
    """
    raw_game_dir = str(cfg.get("gameDir") or "").strip()
    if not raw_game_dir:
        raise MineCutError(
            "配置中未设置 gameDir",
            hint="请运行 mcut doctor 查看本机 HMCL 实例列表，并直接编辑当前项目的 config.json 填入 gameDir。",
        )
    version_dir = Path(raw_game_dir).expanduser().resolve()
    if not version_dir.exists():
        raise MineCutError(
            f"配置的 gameDir 不存在: {version_dir}",
            hint="请运行 mcut doctor 查看本机 HMCL 实例列表，并直接编辑当前项目的 config.json 更新 gameDir。",
        )
    mc_root = resolve_minecraft_root(version_dir, cfg).resolve()

    explicit_isolation = cfg.get("versionIsolation")
    if explicit_isolation is False:
        runtime_game_dir = mc_root
    elif explicit_isolation is True:
        runtime_game_dir = version_dir
    else:
        # Auto-detect: if version_dir has options.txt or mods/ or equals mc_root, it is isolated
        if version_dir == mc_root or (version_dir / "options.txt").exists() or (version_dir / "mods").exists():
            runtime_game_dir = version_dir
        elif (mc_root / "options.txt").exists() or (mc_root / "mods").exists():
            runtime_game_dir = mc_root
        else:
            runtime_game_dir = version_dir

    mods_dir = Path(str(cfg["modsDir"])).expanduser().resolve() if cfg.get("modsDir") else (runtime_game_dir / "mods")
    return version_dir, mc_root, runtime_game_dir, mods_dir


def resolve_version_json(version_dir: Path, cfg: dict[str, Any]) -> tuple[Path, Path]:
    version_name = cfg.get("versionName") or version_dir.name
    v_json = version_dir / f"{version_name}.json"
    v_jar = version_dir / f"{version_name}.jar"
    if not v_json.exists():
        for candidate in version_dir.glob("*.json"):
            try:
                d = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(d, dict) and (
                    ("mainClass" in d and "libraries" in d) or ("patches" in d) or ("inheritsFrom" in d)
                ):
                    v_json = candidate
                    v_jar = version_dir / f"{candidate.stem}.jar"
                    break
            except Exception:
                continue
    if not v_json.exists():
        raise MineCutError(
            f"未在 {version_dir} 中找到版本元数据 JSON（如 {version_name}.json）",
            hint="请确认 gameDir 指向 HMCL 具体的版本目录（如 .minecraft\\versions\\26.3 ...）。",
        )
    return v_json, v_jar


def _merge_version_layer(base: dict[str, Any], layer: dict[str, Any]) -> dict[str, Any]:
    """Merge a child/patch Minecraft version JSON layer onto base."""
    merged = dict(base)
    for key in ("id", "jar", "mainClass", "assets", "assetIndex", "javaVersion", "minecraftArguments", "type"):
        if layer.get(key):
            merged[key] = layer[key]

    # Merge libraries with coordinate deduplication (later/child overrides earlier/parent)
    lib_order: list[str] = []
    lib_map: dict[str, dict[str, Any]] = {}
    for lib in list(base.get("libraries") or []) + list(layer.get("libraries") or []):
        if not isinstance(lib, dict):
            continue
        ident = _library_identity(lib)
        if ident not in lib_map:
            lib_order.append(ident)
        lib_map[ident] = lib
    merged["libraries"] = [lib_map[k] for k in lib_order]

    # Merge arguments.jvm & arguments.game
    base_args = base.get("arguments") or {}
    layer_args = layer.get("arguments") or {}
    merged["arguments"] = {
        "jvm": list(base_args.get("jvm") or []) + list(layer_args.get("jvm") or []),
        "game": list(base_args.get("game") or []) + list(layer_args.get("game") or []),
    }
    return merged


def load_resolved_version_meta(
    version_dir: Path,
    mc_root: Path,
    cfg: dict[str, Any],
    _visited: set[str] | None = None,
) -> tuple[dict[str, Any], Path | None]:
    """
    Load version metadata JSON with full support for:
    1) Fabric / Forge `inheritsFrom` parent chains
    2) HMCL `patches` arrays (sorted by priority when present)
    """
    visited = set(_visited or ())
    v_json_path, v_jar_path = resolve_version_json(version_dir, cfg)
    key = str(v_json_path.resolve()).lower()
    if key in visited:
        raise MineCutError(f"检测到版本 JSON 循环继承: {v_json_path}")
    visited.add(key)

    raw = json.loads(v_json_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise MineCutError(f"版本元数据 JSON 格式无效: {v_json_path}")

    resolved: dict[str, Any] = {}
    resolved_jar: Path | None = v_jar_path if v_jar_path.exists() else None

    parent_id = str(raw.get("inheritsFrom") or "").strip()
    if parent_id:
        parent_dir = mc_root / "versions" / parent_id
        parent_cfg = {**cfg, "versionName": parent_id}
        parent_meta, parent_jar = load_resolved_version_meta(parent_dir, mc_root, parent_cfg, visited)
        resolved = parent_meta
        if resolved_jar is None:
            resolved_jar = parent_jar

    patches = raw.get("patches")
    if isinstance(patches, list) and patches:
        indexed = list(enumerate(p for p in patches if isinstance(p, dict)))
        indexed.sort(key=lambda item: (item[1].get("priority", 0), item[0]))
        for _, patch in indexed:
            resolved = _merge_version_layer(resolved, patch)

    top_without_patches = {k: v for k, v in raw.items() if k != "patches"}
    # If patches already set a non-vanilla mainClass (e.g. KnotClient), don't let vanilla top-level overwrite it
    if (
        resolved.get("mainClass")
        and top_without_patches.get("mainClass") == "net.minecraft.client.main.Main"
        and resolved.get("mainClass") != "net.minecraft.client.main.Main"
    ):
        top_without_patches.pop("mainClass", None)
    resolved = _merge_version_layer(resolved, top_without_patches)

    if resolved_jar is None and resolved.get("jar"):
        cand = mc_root / "versions" / str(resolved["jar"]) / f"{resolved['jar']}.jar"
        if cand.exists():
            resolved_jar = cand

    return resolved, resolved_jar


def substitute_vars(template: str, mapping: dict[str, str]) -> str:
    result = template
    for k, v in mapping.items():
        result = result.replace("${" + k + "}", v)
    return result


def format_java_argfile(args_list: list[str]) -> str:
    """Format arguments for OpenJDK @argfile (double-quoted with \\\\ and \\\" escaping)."""
    lines: list[str] = []
    for a in args_list:
        escaped = a.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'"{escaped}"')
    return "\n".join(lines) + "\n"


def build_direct_launch_command(
    cfg: dict[str, Any],
    *,
    write_argfile: bool = True,
) -> tuple[list[str], Path, dict[str, Any]]:
    version_dir, mc_root, runtime_game_dir, _ = resolve_runtime_dirs(cfg)
    meta, v_jar_path = load_resolved_version_meta(version_dir, mc_root, cfg)

    main_class = str(meta.get("mainClass") or "").strip()
    if not main_class:
        raise MineCutError(f"版本元数据中缺少 mainClass: {version_dir}")

    required_major = int((meta.get("javaVersion") or {}).get("majorVersion") or 21)
    runtime_exe = find_matching_runtime(required_major, str(cfg.get("runtimePath") or ""))

    libs_root = mc_root / "libraries"
    cp_entries: list[str] = []
    seen_cp: set[str] = set()
    for lib in meta.get("libraries", []):
        if not rule_matches_windows_x64(lib.get("rules")):
            continue
        jar = resolve_library_jar(libs_root, lib)
        if not jar.exists():
            raise MineCutError(
                f"缺少依赖库文件: {jar}",
                hint="请先在 HMCL 中补全该版本依赖库（启动一次或点补全资源）。",
            )
        key = str(jar).lower()
        if key not in seen_cp:
            seen_cp.add(key)
            cp_entries.append(str(jar))

    if v_jar_path and v_jar_path.exists():
        cp_entries.append(str(v_jar_path))

    natives_dir = version_dir / "natives-windows-x86_64"
    max_mem = str(cfg.get("maxMemory") or "4G")
    win_w = int(cfg.get("windowWidth") or 1280)
    win_h = int(cfg.get("windowHeight") or 720)
    player_name = str(cfg.get("playerName") or "MineCutAgent")
    player_uuid = str(cfg.get("playerUuid") or "00000000000000000000000000000000")

    vars_map = {
        "natives_directory": str(natives_dir),
        "launcher_name": "MineCut-Agent",
        "launcher_version": "0.1",
        "classpath": os.pathsep.join(cp_entries),
        "auth_player_name": player_name,
        "version_name": str(meta.get("id") or version_dir.name),
        "game_directory": str(runtime_game_dir),
        "assets_root": str(mc_root / "assets"),
        "assets_index_name": str(meta.get("assets") or (meta.get("assetIndex") or {}).get("id") or ""),
        "auth_uuid": player_uuid,
        "auth_access_token": "0",
        "clientid": "0",
        "auth_xuid": "0",
        "user_type": "legacy",
        "version_type": "MineCut",
        "resolution_width": str(win_w),
        "resolution_height": str(win_h),
    }
    features = {"has_custom_resolution": True}

    def expand_args(raw_args: list[Any]) -> list[str]:
        out: list[str] = []
        for item in raw_args:
            if isinstance(item, str):
                out.append(substitute_vars(item, vars_map))
            elif isinstance(item, dict) and rule_matches_windows_x64(item.get("rules"), features):
                val = item.get("value")
                if isinstance(val, list):
                    out.extend(substitute_vars(str(v), vars_map) for v in val)
                elif isinstance(val, str):
                    out.append(substitute_vars(val, vars_map))
        return out

    arguments = meta.get("arguments", {})
    jvm_args = [f"-Xmx{max_mem}", "-XX:+UseG1GC"]
    expanded_jvm = expand_args(arguments.get("jvm", []))
    if not any(a in ("-cp", "-classpath") for a in expanded_jvm):
        expanded_jvm.extend(["-cp", vars_map["classpath"]])
    jvm_args.extend(expanded_jvm)

    game_args = expand_args(arguments.get("game", []))
    if not game_args and meta.get("minecraftArguments"):
        game_args = [substitute_vars(tok, vars_map) for tok in str(meta["minecraftArguments"]).split()]

    full_args = jvm_args + [main_class] + game_args
    info = {
        "runtime": str(runtime_exe),
        "required_java_major": required_major,
        "main_class": main_class,
        "version_dir": str(version_dir),
        "game_dir": str(runtime_game_dir),
        "libraries_count": len(cp_entries),
        "args_count": len(full_args),
    }

    if write_argfile:
        argfile = Path(tempfile.gettempdir()) / f"minecut_mc_args_{os.getpid()}.txt"
        argfile.write_text(format_java_argfile(full_args), encoding="utf-8")
        info["argfile"] = str(argfile)
        return [str(runtime_exe), f"@{argfile}"], runtime_game_dir, info

    return [str(runtime_exe)] + full_args, runtime_game_dir, info


def preflight_mc_launch(cfg: dict[str, Any]) -> dict[str, Any]:
    """Non-destructive check used by `mcut doctor` to validate gameDir, Java, JSON & libraries."""
    try:
        _, _, info = build_direct_launch_command(cfg, write_argfile=False)
        return {"ok": True, **info}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ==================== 环境准备与还原 ====================

def prepare_environment(cfg: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
    _, _, game_dir, mods_dir = resolve_runtime_dirs(cfg)
    options_path = game_dir / "options.txt"
    mod_cfg_path = game_dir / "config" / "flashback-director-mcp.json"

    state_path = active_mc_session_path()
    existing_state = (
        json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else None
    )

    target_lang = str(cfg.get("language") or "en_us")
    force_windowed = bool(cfg.get("forceWindowed", True))
    prefixes = [str(p).lower() for p in (cfg.get("modPrefixes") or ["flashback"]) if str(p).strip()]

    lines = read_options(options_path)
    if existing_state and "originalOptions" in existing_state:
        original_options = existing_state["originalOptions"]
    else:
        original_options = options_path.read_bytes().decode("utf-8") if options_path.exists() else None
    cur_lang = get_option(lines, "lang")
    cur_fullscreen = get_option(lines, "fullscreen")

    orig_lang = existing_state["originalLang"] if existing_state else cur_lang
    lang_was_added = existing_state["langWasAdded"] if existing_state else (cur_lang is None)
    orig_fullscreen = existing_state["originalFullscreen"] if existing_state else cur_fullscreen
    fullscreen_was_added = existing_state["fullscreenWasAdded"] if existing_state else (cur_fullscreen is None)
    fullscreen_modified = existing_state["fullscreenModified"] if existing_state else False

    opts_changed = False
    if cur_lang != target_lang:
        lines = set_option(lines, "lang", target_lang)
        opts_changed = True
    if force_windowed and cur_fullscreen != "false":
        lines = set_option(lines, "fullscreen", "false")
        opts_changed = True
        fullscreen_modified = True
    if opts_changed and not dry_run:
        write_options(options_path, lines)

    enabled_mods: list[dict[str, str]] = list(existing_state.get("enabledMods", [])) if existing_state else []
    if mods_dir.exists():
        for entry in sorted(mods_dir.iterdir()):
            if not entry.is_file():
                continue
            name_low = entry.name.lower()
            if not any(_matches_mod(name_low, p) for p in prefixes):
                continue
            matched_suf = next((s for s in DISABLED_SUFFIXES if name_low.endswith(s)), None)
            if matched_suf:
                new_name = entry.name[: len(entry.name) - (len(matched_suf) - 4)]
                dest = mods_dir / new_name
                if not dest.exists():
                    if not dry_run:
                        entry.rename(dest)
                    enabled_mods.append({"originalPath": str(entry), "activePath": str(dest)})

    if existing_state and "modConfigBackup" in existing_state:
        mod_cfg_backup = existing_state["modConfigBackup"]
    elif mod_cfg_path.exists():
        mod_cfg_backup = {"existed": True, "content": mod_cfg_path.read_text(encoding="utf-8")}
    else:
        mod_cfg_backup = {"existed": False, "content": None}

    if not dry_run:
        save_json(mod_cfg_path, {"autoStart": True})

    state = {
        "savedAt": datetime.now(timezone.utc).isoformat(),
        "gameDir": str(game_dir),
        "modsDir": str(mods_dir),
        "pid": existing_state.get("pid") if existing_state else None,
        "originalLang": orig_lang,
        "originalOptions": original_options,
        "langWasAdded": lang_was_added,
        "originalFullscreen": orig_fullscreen,
        "fullscreenWasAdded": fullscreen_was_added,
        "fullscreenModified": fullscreen_modified,
        "enabledMods": enabled_mods,
        "modConfigPath": str(mod_cfg_path),
        "modConfigBackup": mod_cfg_backup,
    }
    if not dry_run:
        save_json(MC_SESSION_STATE_PATH, state)
    return state


def restore_environment(cfg: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
    state_path = active_mc_session_path()
    if not state_path.exists():
        return {"restored": False, "reason": "no_saved_state"}

    state = json.loads(state_path.read_text(encoding="utf-8"))
    game_dir = Path(state["gameDir"])
    options_path = game_dir / "options.txt"

    if "originalOptions" in state:
        # Minecraft also rewrites key bindings and other settings when temporary mods load.
        if not dry_run:
            if state["originalOptions"] is None:
                options_path.unlink(missing_ok=True)
            else:
                options_path.write_bytes(state["originalOptions"].encode("utf-8"))
    elif options_path.exists():
        lines = read_options(options_path)
        if state.get("originalLang") is not None:
            lines = set_option(lines, "lang", str(state["originalLang"]))
        elif state.get("langWasAdded"):
            lines = remove_option(lines, "lang")

        if state.get("fullscreenModified"):
            if state.get("originalFullscreen") is not None:
                lines = set_option(lines, "fullscreen", str(state["originalFullscreen"]))
            elif state.get("fullscreenWasAdded"):
                lines = remove_option(lines, "fullscreen")
        if not dry_run:
            write_options(options_path, lines)

    re_disabled: list[str] = []
    for item in state.get("enabledMods", []):
        active = Path(item["activePath"])
        original = Path(item["originalPath"])
        if active.exists() and not original.exists():
            if not dry_run:
                active.rename(original)
            re_disabled.append(original.name)

    mod_cfg_path = Path(state["modConfigPath"])
    backup = state.get("modConfigBackup", {})
    if not dry_run:
        if backup.get("existed") and backup.get("content") is not None:
            mod_cfg_path.parent.mkdir(parents=True, exist_ok=True)
            mod_cfg_path.write_text(str(backup["content"]), encoding="utf-8")
        else:
            mod_cfg_path.unlink(missing_ok=True)
        state_path.unlink(missing_ok=True)
        MC_SESSION_STATE_PATH.unlink(missing_ok=True)

    return {
        "restored": True,
        "lang": state.get("originalLang"),
        "re_disabled_mods": re_disabled,
        "mod_config_restored": True,
    }


# ==================== CLI 子命令 ====================

def cmd_start(args: argparse.Namespace) -> None:
    proj_dir = getattr(args, "project", ".") or "."
    cfg, _ = resolve_effective_mc_config(args.config or None, proj_dir, required=True)
    b_path = bridge_file_path(cfg)

    if not args.dry_run:
        state_path = active_mc_session_path()
        prev_state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else None
        prev_gd = str(prev_state.get("gameDir") or "") if isinstance(prev_state, dict) else ""
        prev_pid = prev_state.get("pid") if isinstance(prev_state, dict) else None
        target_gd = str(cfg.get("gameDir") or "")
        mismatch = bool(prev_gd and target_gd and not _same_game_dir(prev_gd, target_gd))

        live = query_bridge(b_path, call_status=True)
        if live and live.get("ok"):
            if not mismatch:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "status": "already_running",
                            "game_dir": target_gd,
                            "director_status": live.get("result"),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return
            # Managed Minecraft is running a different version/instance -> stop & restore old instance first
            print(
                f"[mc] 检测到已运行的托管实例 ({prev_gd}) 与当前项目目标实例 ({target_gd}) 不一致，自动关闭旧实例并切换...",
                file=sys.stderr,
                flush=True,
            )
            if prev_pid and is_pid_running(int(prev_pid)):
                stop_pid(int(prev_pid), timeout_sec=20)
                time.sleep(1.0)
            if b_path.exists() and not query_bridge(b_path, call_status=False):
                b_path.unlink(missing_ok=True)
            restore_environment({**cfg, "gameDir": prev_gd}, dry_run=False)
        elif prev_pid and is_pid_running(int(prev_pid)):
            if mismatch:
                stop_pid(int(prev_pid), timeout_sec=20)
                time.sleep(1.0)
                restore_environment({**cfg, "gameDir": prev_gd}, dry_run=False)
            else:
                raise MineCutError(
                    f"已有托管中的 Minecraft 进程在运行 (PID={prev_pid})，但 MCP 尚未响应。",
                    hint="请先执行 mcut mc stop 清理旧进程并还原环境，再重新 mcut mc start。",
                )

    # Validate runtime, version JSON, inheritsFrom/patches, and libraries BEFORE touching options.txt/mods
    _, cwd_preview, launch_info = build_direct_launch_command(cfg, write_argfile=False)

    if args.dry_run:
        state = prepare_environment(cfg, dry_run=True)
        print(
            json.dumps(
                {
                    "ok": True,
                    "dry_run": True,
                    **launch_info,
                    "cwd": str(cwd_preview),
                    "enabled_mods": [Path(m["activePath"]).name for m in state["enabledMods"]],
                    "auto_start_mcp_file": state["modConfigPath"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    state = prepare_environment(cfg, dry_run=False)
    proc: subprocess.Popen[Any] | None = None
    argfile_path: Path | None = None
    try:
        cmd, cwd, launch_info = build_direct_launch_command(cfg, write_argfile=True)
        argfile_path = Path(launch_info["argfile"]) if launch_info.get("argfile") else None

        if b_path.exists() and not query_bridge(b_path, call_status=False):
            b_path.unlink(missing_ok=True)

        log_path = Path(tempfile.gettempdir()) / "minecut_mc_launch.log"
        creationflags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0

        with log_path.open("w", encoding="utf-8") as log_f:
            proc = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdout=log_f,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
                close_fds=True,
            )

        state["pid"] = proc.pid
        save_json(MC_SESSION_STATE_PATH, state)

        deadline = time.time() + args.timeout
        last_health: dict[str, Any] | None = None
        while time.time() < deadline:
            if not is_pid_running(proc.pid):
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
                raise MineCutError(
                    f"Minecraft 进程 (PID={proc.pid}) 启动后提前退出。日志末尾：\n{tail}",
                    hint="已自动还原你的中文与模组环境；请检查日志或运行 mcut doctor 排查。",
                )

            res = query_bridge(b_path, call_status=True)
            if res and res.get("ok"):
                result = res.get("result", {})
                if result.get("state"):
                    print(
                        json.dumps(
                            {
                                "ok": True,
                                "status": "ready",
                                "pid": proc.pid,
                                "bridge_file": str(b_path),
                                "log_file": str(log_path),
                                "director_status": result,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    return
            else:
                h = query_bridge(b_path, call_status=False)
                if h:
                    last_health = h
            time.sleep(1.5)

        raise MineCutError(
            f"等待 Minecraft + Flashback Director MCP 就绪超时 ({args.timeout}s)，PID={proc.pid}，"
            f"last_health={last_health}，日志: {log_path}",
            hint="已自动关闭超时残留进程并还原你的日常环境；请查看启动日志确认是否缺少前置模组。",
            exit_code=EXIT_TIMEOUT,
        )
    except BaseException:
        if proc is not None and is_pid_running(proc.pid):
            stop_pid(proc.pid, timeout_sec=10)
            time.sleep(0.5)
        try:
            restore_environment(cfg, dry_run=False)
        except Exception:
            pass
        if argfile_path is not None:
            argfile_path.unlink(missing_ok=True)
        raise


def cmd_stop(args: argparse.Namespace) -> None:
    proj_dir = getattr(args, "project", ".") or "."
    cfg, _ = resolve_effective_mc_config(args.config or None, proj_dir, required=False)
    b_path = bridge_file_path(cfg)
    pid_stopped = False
    pid = None

    state_path = active_mc_session_path()
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        pid = state.get("pid")
        if pid and not args.dry_run:
            pid_stopped = stop_pid(int(pid), timeout_sec=args.timeout)
            time.sleep(1.0)

    if not args.dry_run and b_path.exists() and not query_bridge(b_path, call_status=False):
        b_path.unlink(missing_ok=True)

    restored = restore_environment(cfg, dry_run=args.dry_run)
    print(
        json.dumps(
            {"ok": True, "pid": pid, "process_stopped": pid_stopped, "restore": restored},
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_status(args: argparse.Namespace) -> None:
    proj_dir = getattr(args, "project", ".") or "."
    print(json.dumps(get_mc_status(args.config or None, proj_dir), ensure_ascii=False, indent=2))


def register_subcommands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_start = sub.add_parser("start", help="全自动匹配项目 MC 版本、切环境、启用 flashback 模组与 MCP autoStart、拉起 MC 并等待就绪")
    p_start.add_argument("--project", default=".", help="剪辑项目目录（默认当前目录，优先读取项目内 config.json）")
    p_start.add_argument("--config", default="", help="可选显式配置文件路径")
    p_start.add_argument("--timeout", type=int, default=180, help="等待 MCP 就绪超时秒数（默认 180）")
    p_start.add_argument("--dry-run", action="store_true", help="仅预演，不修改文件也不启动进程")
    p_start.set_defaults(func=cmd_start)

    p_stop = sub.add_parser("stop", help="关闭托管的 Minecraft 进程并自动还原语言、模组与配置")
    p_stop.add_argument("--project", default=".", help="剪辑项目目录（默认当前目录）")
    p_stop.add_argument("--config", default="", help="可选全局配置文件路径")
    p_stop.add_argument("--timeout", type=int, default=20, help="等待进程温和退出超时秒数（默认 20）")
    p_stop.add_argument("--dry-run", action="store_true")
    p_stop.set_defaults(func=cmd_stop)

    p_stat = sub.add_parser("status", help="查看当前托管进程与 Flashback Director MCP 在线状态")
    p_stat.add_argument("--project", default=".", help="剪辑项目目录（默认当前目录）")
    p_stat.add_argument("--config", default="", help="可选全局配置文件路径")
    p_stat.set_defaults(func=cmd_status)
