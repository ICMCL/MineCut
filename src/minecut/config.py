"""Centralized path, config, structured error, and utility helpers for MineCut."""

from __future__ import annotations

import copy
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
EXAMPLE_CONFIG_PATH = CONFIG_DIR / "minecut.example.json"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "minecut.local.json"
USER_CONFIG_DIR = Path.home() / ".minecut"
USER_CONFIG_PATH = USER_CONFIG_DIR / "config.json"
PROJECT_CONFIG_FILENAME = "config.json"
MC_SESSION_STATE_PATH = USER_CONFIG_DIR / "mc_session.json"
LEGACY_MC_SESSION_STATE_PATH = CONFIG_DIR / ".mc_session.json"
SKILL_SOURCE_DIR = REPO_ROOT / ".github" / "skills" / "mc-video-editing"


EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_TIMEOUT = 3
EXIT_CANCELLED = 4


class MineCutError(RuntimeError):
    """Structured error carrying an actionable hint and CLI exit code."""

    def __init__(self, message: str, *, hint: str = "", exit_code: int = EXIT_ERROR) -> None:
        super().__init__(message)
        self.hint = hint
        self.exit_code = exit_code


def ensure_utf8_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def resolve_global_config_path() -> Path:
    """Resolve MineCut global default template path: env -> ~/.minecut/config.json -> repo local."""
    env_cfg = os.environ.get("MINECUT_CONFIG", "").strip()
    if env_cfg:
        return Path(env_cfg).expanduser().resolve()
    if USER_CONFIG_PATH.exists():
        return USER_CONFIG_PATH
    if DEFAULT_CONFIG_PATH.exists():
        return DEFAULT_CONFIG_PATH
    return USER_CONFIG_PATH


def project_config_path(project_dir: str | Path | None = None) -> Path:
    base = Path(project_dir).resolve() if project_dir else Path.cwd().resolve()
    return base / PROJECT_CONFIG_FILENAME


def resolve_config_path(
    explicit: str | Path | None = None,
    project_dir: str | Path | None = None,
) -> Path:
    """
    Resolve active config path:
      1. Explicit `--config` path
      2. Project-local `<project_dir>/config.json` (when present)
      3. Global default template (`MINECUT_CONFIG` / `~/.minecut/config.json` / `config/minecut.local.json`)
    """
    if explicit:
        return Path(explicit).expanduser().resolve()
    p_cfg = project_config_path(project_dir)
    if p_cfg.is_file():
        return p_cfg
    return resolve_global_config_path()


def active_mc_session_path() -> Path:
    if MC_SESSION_STATE_PATH.exists():
        return MC_SESSION_STATE_PATH
    if LEGACY_MC_SESSION_STATE_PATH.exists():
        return LEGACY_MC_SESSION_STATE_PATH
    return MC_SESSION_STATE_PATH


def default_config_template() -> dict[str, Any]:
    if EXAMPLE_CONFIG_PATH.exists():
        try:
            data = json.loads(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "gameDir": "",
        "modsDir": "",
        "language": "en_us",
        "forceWindowed": True,
        "modPrefixes": ["flashback"],
        "maxMemory": "4G",
        "windowWidth": 1280,
        "windowHeight": 720,
        "ffmpegPath": "ffmpeg",
        "ffprobePath": "ffprobe",
        "blenderPath": "",
        "asr": {
            "backend": "faster-whisper",
            "model": "small",
            "modelDir": "",
            "sherpaType": "auto",
            "language": "zh",
            "device": "cpu",
            "computeType": "int8",
            "customWords": [],
        },
    }


def _merge_config_layers(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    """Merge override onto base, treating `null` (`None`) fields as 'inherit from base'."""
    merged = copy.deepcopy(base)
    if not isinstance(override, dict):
        return merged
    for k, v in override.items():
        if v is None:
            continue
        if k == "asr" and isinstance(v, dict):
            asr = dict(merged.get("asr") or {})
            for ak, av in v.items():
                if av is not None:
                    asr[ak] = av
            merged["asr"] = asr
        else:
            merged[k] = v
    return merged


def _merge_with_defaults(raw: dict[str, Any] | None) -> dict[str, Any]:
    return _merge_config_layers(default_config_template(), raw)


def empty_project_config_skeleton() -> dict[str, Any]:
    """Return a project config schema with all keys initialized to `null` (inherit defaults)."""
    tmpl = default_config_template()
    skeleton: dict[str, Any] = {}
    for k, v in tmpl.items():
        if isinstance(v, dict):
            skeleton[k] = {sk: None for sk in v.keys()}
        else:
            skeleton[k] = None
    return skeleton


def _read_json_dict(path: Path, *, required: bool = False) -> dict[str, Any]:
    if not path.exists():
        if required:
            raise MineCutError(
                f"未找到配置文件: {path}",
                hint="请运行 mcut init 生成项目独立 config.json，或运行 mcut doctor --init-config 生成本机全局模板后直接编辑 JSON。",
            )
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise MineCutError(
            f"配置文件 JSON 语法无效 ({path}): {exc}",
            hint="请检查 JSON 语法（Windows 路径中的反斜杠请写成 \\\\ 或 /）。",
        ) from exc
    return data if isinstance(data, dict) else {}


def load_global_config_template() -> tuple[dict[str, Any], Path, bool]:
    gpath = resolve_global_config_path()
    if gpath.is_file():
        return _merge_with_defaults(_read_json_dict(gpath, required=False)), gpath, True
    return default_config_template(), gpath, False


def load_config(
    explicit: str | Path | None = None,
    required: bool = True,
    project_dir: str | Path | None = None,
) -> dict[str, Any]:
    """
    Load effective configuration with null-fallback inheritance:
      builtin defaults -> global template -> project `<project_dir>/config.json` (or explicit `--config`).
    Any field set to `null` in project/explicit config transparently inherits from global/builtin defaults.
    """
    global_cfg, global_path, global_exists = load_global_config_template()
    if explicit:
        exp_path = Path(explicit).expanduser().resolve()
        raw_exp = _read_json_dict(exp_path, required=required)
        if not exp_path.exists():
            return {}
        return _merge_config_layers(global_cfg, raw_exp)

    p_cfg = project_config_path(project_dir)
    if p_cfg.is_file():
        raw_proj = _read_json_dict(p_cfg, required=False)
        return _merge_config_layers(global_cfg, raw_proj)

    if not global_exists:
        if required:
            raise MineCutError(
                f"未找到配置文件: {global_path}",
                hint="请运行 mcut init 生成项目独立 config.json，或运行 mcut doctor --init-config 生成本机全局模板后直接编辑 JSON。",
            )
        return default_config_template()
    return global_cfg


def load_asr_config(
    explicit: str | Path | None = None,
    project_dir: str | Path | None = None,
) -> dict[str, Any]:
    cfg = load_config(explicit, required=False, project_dir=project_dir)
    merged = _merge_with_defaults(cfg)
    asr = merged.get("asr")
    return dict(asr) if isinstance(asr, dict) else {}


def load_binary_paths(
    explicit: str | Path | None = None,
    project_dir: str | Path | None = None,
) -> tuple[str, str]:
    cfg = load_config(explicit, required=False, project_dir=project_dir)
    ffmpeg = str(cfg.get("ffmpegPath") or "ffmpeg")
    ffprobe = str(cfg.get("ffprobePath") or "ffprobe")
    return ffmpeg, ffprobe


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def safe_filename(name: str, fallback: str = "player") -> str:
    cleaned = "".join(c if (c.isalnum() or c in "_-") else "_" for c in name.strip())
    return cleaned or fallback


def default_avatar_cache_dir(project_dir: Path | None = None) -> Path:
    base = project_dir if project_dir is not None else Path.cwd()
    return (base / "cache" / "avatars").resolve()


def resolve_rel_path(raw: str | Path, base_dir: Path, *, fallback_cwd: bool = True) -> Path:
    """Resolve an existing input path relative to base_dir first, optionally falling back to CWD."""
    p = Path(raw)
    if p.is_absolute():
        return p.resolve()
    cand = (base_dir / p).resolve()
    if cand.exists() or not fallback_cwd:
        return cand
    return p.resolve()


def resolve_output_path(raw: str | Path, base_dir: Path) -> Path:
    """Resolve a target/output path strictly relative to base_dir (never drifting to CWD)."""
    p = Path(raw)
    if p.is_absolute():
        return p.resolve()
    return (base_dir / p).resolve()


def resolve_project_file(raw: str | Path | None, default_filename: str) -> Path:
    """Accept either a concrete file path (e.g. project.json / timeline.json) or a project directory."""
    if not raw:
        return (Path.cwd() / default_filename).resolve()
    p = Path(raw).expanduser().resolve()
    if p.is_dir():
        return (p / default_filename).resolve()
    return p


def to_project_rel_path(path: Path, base_dir: Path) -> str:
    """Return a POSIX-style relative path when path sits under base_dir, otherwise absolute string."""
    resolved = path.resolve()
    base = base_dir.resolve()
    try:
        return resolved.relative_to(base).as_posix()
    except ValueError:
        return str(resolved)


_OFFICIAL_MC_TYPES = {"release", "snapshot", "old_beta", "old_alpha"}


def _normalize_mc_version(raw: str) -> str:
    return str(raw or "").strip().lower()


def _read_version_from_client_jar(jar_path: Path) -> str:
    """Read authoritative Minecraft version from the client JAR's built-in `version.json` (MC 1.14+)."""
    if not jar_path.is_file():
        return ""
    try:
        with zipfile.ZipFile(jar_path, "r") as zf:
            if "version.json" not in zf.namelist():
                return ""
            vj = json.loads(zf.read("version.json").decode("utf-8", errors="replace"))
            if isinstance(vj, dict):
                vid = str(vj.get("id") or vj.get("name") or "").strip()
                if vid:
                    return vid
    except Exception:
        pass
    return ""


def _find_instance_meta_json(instance_dir: Path) -> Path | None:
    exact = instance_dir / f"{instance_dir.name}.json"
    if exact.is_file():
        return exact
    for jf in sorted(instance_dir.glob("*.json")):
        if jf.name.lower() in ("hmclversion.cfg", "options.json", "servers.json"):
            continue
        try:
            data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict) and any(
                k in data for k in ("patches", "inheritsFrom", "mainClass", "libraries", "downloads", "clientVersion")
            ):
                return jf
        except Exception:
            continue
    return None


def extract_instance_mc_version(instance_dir: Path, _visited: set[str] | None = None) -> str:
    """
    Extract Minecraft game version strictly from instance metadata (never guessing from folder/display names):
      1. HMCL `patches` entry with `id == "game"` -> `version`
      2. Client JAR internal official `version.json` -> `id` / `name`
      3. `inheritsFrom` -> recursively inspect parent version metadata (or raw `inheritsFrom` if standalone)
      4. Explicit `clientVersion` metadata field
      5. Pure vanilla official profile JSON (no `patches`/`inheritsFrom`, has `downloads.client` and official `type`) -> `id`
    Returns `""` when no trustworthy metadata is present.
    """
    inst = instance_dir.resolve()
    visited = _visited if _visited is not None else set()
    key = str(inst).lower()
    if key in visited or not inst.is_dir():
        return ""
    visited.add(key)

    meta_file = _find_instance_meta_json(inst)
    meta: dict[str, Any] = {}
    if meta_file is not None:
        try:
            raw = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, dict):
                meta = raw
        except Exception:
            meta = {}

    # 1. HMCL patches[id == "game"].version (authoritative even for arbitrary pack names)
    patches = meta.get("patches")
    if isinstance(patches, list):
        for patch in patches:
            if isinstance(patch, dict) and str(patch.get("id") or "").strip().lower() == "game":
                v = str(patch.get("version") or "").strip()
                if v:
                    return v

    # 2. Client JAR built-in official `version.json`
    jar_candidates: list[Path] = []
    jar_field = str(meta.get("jar") or "").strip()
    if jar_field:
        jar_candidates.append(inst / f"{jar_field}.jar")
        if inst.parent.name.lower() == "versions":
            jar_candidates.append(inst.parent / jar_field / f"{jar_field}.jar")
    jar_candidates.append(inst / f"{inst.name}.jar")
    for jc in jar_candidates:
        v = _read_version_from_client_jar(jc)
        if v:
            return v

    # 3. inheritsFrom (Fabric/Forge/OptiFine child profile)
    inh = str(meta.get("inheritsFrom") or "").strip()
    if inh:
        if inst.parent.name.lower() == "versions":
            parent_dir = inst.parent / inh
            if parent_dir.is_dir():
                pv = extract_instance_mc_version(parent_dir, _visited=visited)
                if pv:
                    return pv
        return inh

    # 4. Explicit clientVersion field (HMCL / third-party launcher metadata)
    client_ver = str(meta.get("clientVersion") or "").strip()
    if client_ver:
        return client_ver

    # 5. Pure official Mojang version JSON (no custom patches/inheritsFrom; `id` is the official version ID)
    has_patches = isinstance(patches, list) and len(patches) > 0
    downloads = meta.get("downloads")
    has_official_client_dl = isinstance(downloads, dict) and isinstance(downloads.get("client"), dict)
    mc_type = str(meta.get("type") or "").strip().lower()
    if meta and not has_patches and not inh and has_official_client_dl and mc_type in _OFFICIAL_MC_TYPES:
        vid = str(meta.get("id") or "").strip()
        if vid:
            return vid

    return ""


def _dir_has_flashback_mod(mods_dir: Path) -> bool:
    if not mods_dir.is_dir():
        return False
    try:
        return any(f.name.lower().startswith("flashback") for f in mods_dir.iterdir() if f.is_file())
    except OSError:
        return False


def discover_mc_instances(extra_roots: list[Path] | None = None) -> list[dict[str, Any]]:
    """Scan common HMCL / .minecraft locations for candidate Minecraft version directories."""
    candidate_mc_roots: list[Path] = []
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        candidate_mc_roots.append(Path(appdata) / ".minecraft")
        hmcl_cfg = Path(appdata) / ".hmcl" / "hmcl.json"
        if hmcl_cfg.exists():
            try:
                hmcl_data = json.loads(hmcl_cfg.read_text(encoding="utf-8", errors="replace"))
                for cfg_item in (hmcl_data.get("configurations") or {}).values():
                    gd = cfg_item.get("gameDir") if isinstance(cfg_item, dict) else None
                    if gd:
                        candidate_mc_roots.append(Path(str(gd)))
            except Exception:
                pass
    for root in (extra_roots or []):
        candidate_mc_roots.append(root)

    seen: set[str] = set()
    instances: list[dict[str, Any]] = []
    for root in candidate_mc_roots:
        v_root = root if root.name.lower() == "versions" else (root / "versions")
        if not v_root.exists() or not v_root.is_dir():
            continue
        shared_mods_dir = v_root.parent / "mods"
        shared_has_flashback = _dir_has_flashback_mod(shared_mods_dir)
        for entry in sorted(v_root.iterdir()):
            if not entry.is_dir():
                continue
            key = str(entry.resolve()).lower()
            if key in seen:
                continue
            if _find_instance_meta_json(entry) is None:
                continue
            seen.add(key)
            mods_dir = entry / "mods"
            has_isolated_mods = mods_dir.is_dir()
            has_flashback = _dir_has_flashback_mod(mods_dir) or (not has_isolated_mods and shared_has_flashback)
            instances.append(
                {
                    "name": entry.name,
                    "mc_version": extract_instance_mc_version(entry),
                    "gameDir": str(entry.resolve()),
                    "has_mods_dir": has_isolated_mods or shared_mods_dir.is_dir(),
                    "has_flashback_mod": has_flashback,
                }
            )
    return instances


def _extra_mc_roots_from_cfg(cfg: dict[str, Any]) -> list[Path]:
    extra: list[Path] = []
    gd_raw = str(cfg.get("gameDir") or "").strip()
    if gd_raw:
        gd = Path(gd_raw).expanduser()
        if gd.parent.name.lower() == "versions":
            extra.append(gd.parent.parent)
        elif gd.name.lower() == "versions":
            extra.append(gd.parent)
        elif (gd / "versions").is_dir():
            extra.append(gd)
    return extra


def match_mc_instance_for_version(
    mc_version: str,
    *,
    preferred_game_dir: str = "",
    extra_roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Find the best local HMCL Minecraft instance matching `mc_version` strictly by metadata."""
    target = _normalize_mc_version(mc_version)
    all_instances = discover_mc_instances(extra_roots=extra_roots)
    if not target:
        return {"matched": None, "candidates": [], "all_instances": all_instances, "reason": "未指定 mc_version"}

    ver_matches = [
        inst for inst in all_instances
        if _normalize_mc_version(inst.get("mc_version", "")) == target
    ]
    if not ver_matches:
        return {
            "matched": None,
            "candidates": [],
            "all_instances": all_instances,
            "reason": f"本机 HMCL 实例中未找到 MC {mc_version}",
        }

    pref_root_norm = ""
    pref_norm = ""
    if preferred_game_dir:
        pref_p = Path(preferred_game_dir).expanduser().resolve()
        pref_norm = str(pref_p).lower()
        if pref_p.parent.name.lower() == "versions":
            pref_root_norm = str(pref_p.parent.parent).lower()

    def _same_pref_root(inst: dict[str, Any]) -> bool:
        if not pref_root_norm:
            return False
        gp = Path(inst["gameDir"]).resolve()
        return gp.parent.name.lower() == "versions" and str(gp.parent.parent).lower() == pref_root_norm

    fb_matches = [inst for inst in ver_matches if inst.get("has_flashback_mod")]
    pool = fb_matches if fb_matches else ver_matches
    pool.sort(
        key=lambda inst: (
            not _same_pref_root(inst),
            not bool(inst.get("has_mods_dir")),
            str(inst.get("name") or "").lower(),
        )
    )

    if pref_norm:
        for inst in pool:
            if str(Path(inst["gameDir"]).resolve()).lower() == pref_norm:
                return {
                    "matched": inst,
                    "candidates": pool,
                    "all_instances": all_instances,
                    "reason": "matched_with_preferred",
                }
    chosen = pool[0]
    return {
        "matched": chosen,
        "candidates": pool,
        "all_instances": all_instances,
        "reason": "matched_flashback" if fb_matches else "matched_without_flashback",
    }


def ensure_project_config(
    project_dir: Path,
    *,
    detected_mc_version: str = "",
    previous_mc_version: str = "",
    force_reset: bool = False,
) -> dict[str, Any]:
    """
    Create or refresh project-local `<project_dir>/config.json` using a full-key null skeleton
    (any `null` field inherits from global template -> built-in defaults, while exposing all
    configurable keys for humans and AI agents).
    Only `gameDir` is auto-populated when a local HMCL instance matches `detected_mc_version`.
    Existing non-null overrides inside `<project_dir>/config.json` are preserved unless `force_reset=True`.
    """
    project_dir = project_dir.resolve()
    cfg_path = project_config_path(project_dir)
    global_cfg, global_path, global_exists = load_global_config_template()
    global_gd = str(global_cfg.get("gameDir") or "").strip()

    created = force_reset or not cfg_path.is_file()
    proj_cfg = empty_project_config_skeleton()
    if not created:
        raw_existing = _read_json_dict(cfg_path, required=False)
        for k, v in raw_existing.items():
            if k == "asr" and isinstance(v, dict):
                asr_skel = dict(proj_cfg.get("asr") or {})
                for ak, av in v.items():
                    asr_skel[ak] = av
                proj_cfg["asr"] = asr_skel
            else:
                proj_cfg[k] = v

    extra_roots = list(_extra_mc_roots_from_cfg(global_cfg))
    for r in _extra_mc_roots_from_cfg(proj_cfg):
        if r not in extra_roots:
            extra_roots.append(r)

    warnings: list[str] = []
    match_info: dict[str, Any] = {"source": "unset", "matched": None, "candidates": []}
    existing_gd = str(proj_cfg.get("gameDir") or "").strip()

    preserve_existing = False
    if not created and existing_gd and Path(existing_gd).exists():
        if not detected_mc_version:
            preserve_existing = True
        else:
            existing_ver = extract_instance_mc_version(Path(existing_gd))
            same_ver = bool(existing_ver) and _normalize_mc_version(existing_ver) == _normalize_mc_version(detected_mc_version)
            if same_ver:
                preserve_existing = True
            elif not previous_mc_version:
                preserve_existing = False
            else:
                preserve_existing = True
                warnings.append(
                    f"项目 config.json 当前配置的 gameDir ({existing_gd}) 元信息版本为 "
                    f"{existing_ver or '未知'}，与录制包版本 MC {detected_mc_version} 不一致，请核对 config.json"
                )

    if preserve_existing:
        match_info = {"source": "preserved_project_config", "matched": existing_gd, "candidates": []}
    elif detected_mc_version:
        mres = match_mc_instance_for_version(
            detected_mc_version,
            preferred_game_dir=global_gd,
            extra_roots=extra_roots,
        )
        matched = mres.get("matched")
        cands = mres.get("candidates") or []
        if matched:
            resolved_gd = matched["gameDir"]
            proj_cfg["gameDir"] = resolved_gd
            match_info = {
                "source": mres.get("reason", "matched"),
                "matched": resolved_gd,
                "has_flashback_mod": bool(matched.get("has_flashback_mod")),
                "candidates": [c["gameDir"] for c in cands],
            }
            if not matched.get("has_flashback_mod"):
                warnings.append(
                    f"自动匹配到 MC {detected_mc_version} 实例 {resolved_gd}，但其 mods/ 下未检测到 flashback* 模组"
                )
            if len(cands) > 1:
                warnings.append(
                    f"本机找到 {len(cands)} 个 MC {detected_mc_version} 带 Flashback 的实例，已默认写入 config.json 为 {resolved_gd}，"
                    f"如需更换请直接编辑 {cfg_path.name} 的 gameDir"
                )
        else:
            proj_cfg["gameDir"] = None
            match_info = {"source": "not_found", "matched": None, "candidates": []}
            warnings.append(
                f"未在本机 HMCL 实例中匹配到 MC {detected_mc_version}，已将 config.json 的 gameDir 设为 null"
                f"（请在 HMCL 安装对应版本，或直接编辑 {cfg_path.name} 填入 gameDir）"
            )
    elif existing_gd:
        match_info = {"source": "preserved_project_config", "matched": existing_gd, "candidates": []}

    save_json(cfg_path, proj_cfg)
    effective_cfg = _merge_config_layers(global_cfg, proj_cfg)
    return {
        "config": proj_cfg,
        "effective_config": effective_cfg,
        "config_path": cfg_path,
        "created": created,
        "template_path": str(global_path),
        "template_exists": global_exists,
        "match_info": match_info,
        "warnings": warnings,
    }


def resolve_effective_mc_config(
    config_path: str | Path | None = None,
    project_dir: str | Path | None = None,
    *,
    required: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Resolve effective MC launch config with null-fallback inheritance & strict project isolation:
      - Non-gameDir fields inherit: builtin defaults -> global template -> project config.json (skipping nulls)
      - gameDir precedence:
          1. Explicit `--config` or project `<project_dir>/config.json` own non-null `gameDir`
          2. Legacy `project.json` -> `game_dir` (read-only compatibility)
          3. Auto-match local HMCL instance by `project.json` -> `mc_version`
          4. Global template `gameDir` (only when project has no `mc_version`)
    """
    pdir = Path(project_dir).resolve() if project_dir else Path.cwd().resolve()
    global_cfg, global_path, _ = load_global_config_template()
    global_gd = str(global_cfg.get("gameDir") or "").strip()

    p_cfg_path = project_config_path(pdir)
    own_gd = ""
    if config_path:
        active_path = Path(config_path).expanduser().resolve()
        active_scope = "explicit_config"
        raw_override = _read_json_dict(active_path, required=False)
        own_gd = str(raw_override.get("gameDir") or "").strip()
        cfg = _merge_config_layers(global_cfg, raw_override)
    elif p_cfg_path.is_file():
        active_path = p_cfg_path
        active_scope = "project.config.json"
        raw_override = _read_json_dict(p_cfg_path, required=False)
        own_gd = str(raw_override.get("gameDir") or "").strip()
        cfg = _merge_config_layers(global_cfg, raw_override)
    else:
        active_path = global_path
        active_scope = "global_template"
        cfg = copy.deepcopy(global_cfg)

    proj_path = pdir / "project.json"
    legacy_proj_game_dir = ""
    proj_mc_version = ""
    if proj_path.exists():
        try:
            pdata = json.loads(proj_path.read_text(encoding="utf-8"))
            if isinstance(pdata, dict):
                legacy_proj_game_dir = str(pdata.get("game_dir") or "").strip()
                proj_mc_version = str(pdata.get("mc_version") or "").strip()
                if not proj_mc_version:
                    for pl in pdata.get("players") or []:
                        mv = str(pl.get("mc_version") or "").strip()
                        if mv:
                            proj_mc_version = mv
                            break
        except Exception:
            pass

    if active_scope in ("explicit_config", "project.config.json") and own_gd:
        pg = Path(own_gd).expanduser().resolve()
        if pg.exists():
            cfg["gameDir"] = str(pg)
            return cfg, {
                "source": active_scope,
                "config_path": str(active_path),
                "game_dir": str(pg),
                "mc_version": proj_mc_version or extract_instance_mc_version(pg),
            }

    if legacy_proj_game_dir:
        pg = Path(legacy_proj_game_dir).expanduser().resolve()
        if pg.exists():
            cfg["gameDir"] = str(pg)
            return cfg, {
                "source": "legacy_project.game_dir",
                "config_path": str(proj_path),
                "game_dir": str(pg),
                "mc_version": proj_mc_version or extract_instance_mc_version(pg),
            }

    extra_roots = list(_extra_mc_roots_from_cfg(global_cfg))
    for r in _extra_mc_roots_from_cfg(cfg):
        if r not in extra_roots:
            extra_roots.append(r)

    if proj_mc_version:
        match_res = match_mc_instance_for_version(
            proj_mc_version,
            preferred_game_dir=global_gd,
            extra_roots=extra_roots,
        )
        matched = match_res.get("matched")
        if matched:
            cfg["gameDir"] = matched["gameDir"]
            return cfg, {
                "source": "auto_matched_version",
                "config_path": str(active_path),
                "game_dir": matched["gameDir"],
                "mc_version": proj_mc_version,
                "has_flashback_mod": bool(matched.get("has_flashback_mod")),
                "candidates_count": len(match_res.get("candidates") or []),
            }
        if global_gd and Path(global_gd).exists():
            g_ver = extract_instance_mc_version(Path(global_gd))
            if g_ver and _normalize_mc_version(g_ver) == _normalize_mc_version(proj_mc_version):
                cfg["gameDir"] = str(Path(global_gd).resolve())
                return cfg, {
                    "source": "global_template_version_match",
                    "config_path": str(global_path),
                    "game_dir": cfg["gameDir"],
                    "mc_version": proj_mc_version,
                }
        cfg["gameDir"] = ""
        if required:
            raise MineCutError(
                f"当前项目录制包版本为 MC {proj_mc_version}，但本机 HMCL 实例中未找到对应版本。",
                hint=f"请在 HMCL 安装 MC {proj_mc_version}（Fabric + Flashback + Flashback Director MCP），或直接编辑 {pdir / PROJECT_CONFIG_FILENAME} 填入 gameDir。",
            )
        return cfg, {"source": "version_not_found", "config_path": str(active_path), "game_dir": "", "mc_version": proj_mc_version}

    if global_gd:
        cfg["gameDir"] = str(Path(global_gd).expanduser().resolve())
        return cfg, {
            "source": "global_template",
            "config_path": str(global_path),
            "game_dir": cfg["gameDir"],
            "mc_version": extract_instance_mc_version(Path(cfg["gameDir"])) if Path(cfg["gameDir"]).exists() else "",
        }

    cfg["gameDir"] = ""
    if required:
        raise MineCutError(
            "未配置任何 Minecraft 实例目录（项目 config.json 与本机全局模板均未指定 gameDir）。",
            hint="请运行 mcut doctor 查看扫描到的本机 HMCL 实例，并直接编辑当前项目的 config.json（或本机全局模板）填入 gameDir。",
        )
    return cfg, {"source": "none", "config_path": str(active_path), "game_dir": "", "mc_version": proj_mc_version}


