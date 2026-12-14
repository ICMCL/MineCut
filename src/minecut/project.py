"""External project scaffolding, idempotent replay initialization, and unified status."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any

from . import badges, launcher, video, voice
from .config import (
    MineCutError,
    default_avatar_cache_dir,
    ensure_project_config,
    project_config_path,
    resolve_output_path,
    resolve_rel_path,
    save_json,
    to_project_rel_path,
)


PROJECT_SUBDIRS = (
    "replays",
    "badges",
    "voice",
    "renders",
    "outputs",
    "cache/avatars",
    "cache/norm",
)


def _ensure_layout(project_dir: Path) -> list[str]:
    created: list[str] = []
    project_dir.mkdir(parents=True, exist_ok=True)
    for rel in PROJECT_SUBDIRS:
        p = project_dir / rel
        if not p.exists():
            p.mkdir(parents=True, exist_ok=True)
            created.append(rel)
    return created


def _default_project_data() -> dict[str, Any]:
    return {
        "mc_version": "",
        "players": [],
        "notes": "",
    }


def get_player_names(player: dict[str, Any]) -> list[str]:
    """Read player's unified `names` list (first item = display name), staying compatible with legacy fields."""
    out: list[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        s = str(val or "").strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)

    raw_names = player.get("names")
    if isinstance(raw_names, list):
        for x in raw_names:
            _add(x)
    elif isinstance(raw_names, str) and raw_names.strip():
        for chunk in raw_names.replace("，", ",").split(","):
            _add(chunk)

    # Legacy compatibility: nickname + aliases
    if not out:
        _add(player.get("nickname"))
        raw_aliases = player.get("aliases")
        if isinstance(raw_aliases, list):
            for x in raw_aliases:
                _add(x)
        elif isinstance(raw_aliases, str) and raw_aliases.strip():
            for chunk in raw_aliases.replace("｜", "|").replace("，", ",").replace(",", "|").split("|"):
                _add(chunk)
    return out


def get_player_display_name(player: dict[str, Any]) -> str:
    names = get_player_names(player)
    return names[0] if names else str(player.get("mc_id") or "").strip()


def _clean_player_entry(p: dict[str, Any], project_dir: Path) -> dict[str, Any]:
    mc_id = str(p.get("mc_id") or "").strip()
    names = get_player_names(p)
    if not names and mc_id:
        names = [mc_id]

    def _norm_rel(raw: str) -> str:
        s = str(raw or "").strip()
        if not s:
            return ""
        rp = resolve_output_path(s, project_dir)
        return to_project_rel_path(rp, project_dir)

    return {
        "mc_id": mc_id,
        "uuid": str(p.get("uuid") or "").strip(),
        "names": names,
        "replay_zip": _norm_rel(str(p.get("replay_zip") or "")),
        "avatar_path": _norm_rel(str(p.get("avatar_path") or "")),
        "pov_video": _norm_rel(str(p.get("pov_video") or "")),
    }


def _collect_replays_zips(project_dir: Path) -> list[Path]:
    rdir = project_dir / "replays"
    if not rdir.exists():
        return []
    return sorted(p.resolve() for p in rdir.glob("*.zip") if p.is_file())


def _import_replays_into_dir(
    project_dir: Path,
    import_paths: list[str],
    *,
    copy_mode: bool = False,
) -> list[dict[str, Any]]:
    replays_dir = (project_dir / "replays").resolve()
    replays_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    for raw in import_paths:
        src = Path(raw).expanduser()
        if not src.is_absolute():
            cand = (project_dir / src).resolve()
            src = cand if cand.exists() else src.resolve()
        else:
            src = src.resolve()

        if not src.exists() or not src.is_file():
            raise MineCutError(f"找不到要导入的录制包: {src}", hint="请确认 -i 参数中的 .zip 路径正确。")
        if src.suffix.lower() != ".zip":
            raise MineCutError(f"仅支持导入 .zip 格式的 Flashback 录制包: {src.name}")

        if src.parent == replays_dir:
            results.append({"source": str(src), "target": str(src), "action": "already_in_replays"})
            continue

        dst = replays_dir / src.name
        if dst.exists():
            if dst.stat().st_size == src.stat().st_size:
                results.append({"source": str(src), "target": str(dst), "action": "skipped_duplicate"})
                continue
            idx = 2
            while True:
                cand_dst = replays_dir / f"{src.stem}_{idx}{src.suffix}"
                if not cand_dst.exists():
                    dst = cand_dst
                    break
                idx += 1

        if copy_mode:
            shutil.copy2(str(src), str(dst))
            action = "copied"
        else:
            shutil.move(str(src), str(dst))
            action = "moved"
        results.append({"source": str(src), "target": str(dst), "action": action})
    return results


def parse_zip_to_player_record(zip_path: Path, cache_dir: Path | None = None) -> dict[str, Any]:
    """轻量解析一个 Flashback .zip，提取内嵌皮肤头像、版本与同局玩家列表（不解码语音）。"""
    info = voice.inspect_replay_light(zip_path)
    owner = info["owner"]
    mc_id = str(owner.get("mc_id") or "").strip()
    owner_unresolved = bool(owner.get("owner_unresolved", False))
    owner_uuid = str(owner.get("uuid") or "")

    profiles = info["profiles"]
    skin_url = ""
    if owner_uuid and owner_uuid in profiles:
        skin_url = profiles[owner_uuid].get("skin_url", "")
        mc_id = mc_id or profiles[owner_uuid].get("mc_id", "")
    elif mc_id:
        for prof in profiles.values():
            if prof.get("mc_id", "").lower() == mc_id.lower():
                owner_uuid = owner_uuid or prof.get("uuid", "")
                skin_url = prof.get("skin_url", "")
                break

    display_id = mc_id or f"unknown_{zip_path.stem[:16]}"
    avatar_path, _avatar_source = badges.fetch_avatar(
        mc_id=display_id,
        uuid_str=owner_uuid,
        skin_url=skin_url,
        replay_path=zip_path,
        cache_dir=cache_dir,
    )
    filename_matches_id = bool(mc_id) and zip_path.name.lower().startswith(mc_id.lower())

    other_players = [
        {"mc_id": p["mc_id"], "uuid": p["uuid"], "skin_url": p.get("skin_url", "")}
        for p in profiles.values()
        if p.get("mc_id") and p["mc_id"].lower() != display_id.lower()
    ]

    return {
        "mc_id": display_id,
        "uuid": owner_uuid,
        "owner_unresolved": owner_unresolved,
        "names": [display_id],
        "skin_url": skin_url,
        "avatar_path": str(avatar_path.resolve()),
        "replay_zip": str(zip_path.resolve()),
        "replay_filename": zip_path.name,
        "filename_matches_id": filename_matches_id,
        "world_name": info["world_name"] or "",
        "mc_version": info["mc_version"] or "",
        "total_ticks": info["total_ticks"],
        "duration_sec": info["duration_sec"],
        "record_voice_chat": bool(info["record_voice_chat"]),
        "other_players_in_replay": other_players,
    }


def load_project(project_dir: Path) -> dict[str, Any]:
    proj_path = project_dir / "project.json"
    data = _default_project_data()
    if proj_path.exists():
        try:
            existing = json.loads(proj_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                data["mc_version"] = str(existing.get("mc_version") or "")
                data["notes"] = str(existing.get("notes") or "")
                data["players"] = [
                    _clean_player_entry(p, project_dir)
                    for p in (existing.get("players") or [])
                    if isinstance(p, dict) and str(p.get("mc_id") or "").strip()
                ]
        except Exception:
            pass
    return data


def save_project_data(project_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Save a clean, minimal project.json (pure content & player archive; runtime config lives in config.json)."""
    proj_path = project_dir / "project.json"
    clean = {
        "mc_version": str(payload.get("mc_version") or "").strip(),
        "players": [
            _clean_player_entry(p, project_dir)
            for p in (payload.get("players") or [])
            if isinstance(p, dict) and str(p.get("mc_id") or "").strip()
        ],
        "notes": str(payload.get("notes") or ""),
    }
    save_json(proj_path, clean)
    return clean


def sync_project_from_replays(
    project_dir: Path,
    *,
    import_zips: list[str] | None = None,
    copy_mode: bool = False,
    force_reset: bool = False,
) -> dict[str, Any]:
    """
    Idempotent project initializer & replay scanner:
      1. Ensure project directory layout and timeline.json exist
      2. Move (or --copy) any `-i` replay zips into replays/
      3. Scan all replays/*.zip, detect MC version, copy/refresh isolated project `config.json` with matched `gameDir`
      4. Merge replay owners AND co-playing teammates into clean `project.json` without clobbering existing `names`
    """
    project_dir = project_dir.resolve()
    created_dirs = _ensure_layout(project_dir)
    proj_path = project_dir / "project.json"
    timeline_path = project_dir / "timeline.json"
    avatar_cache = default_avatar_cache_dir(project_dir)

    created_files: list[str] = []
    if force_reset or not timeline_path.exists():
        save_json(timeline_path, video.default_timeline_data())
        created_files.append("timeline.json")

    imported = _import_replays_into_dir(project_dir, import_zips or [], copy_mode=copy_mode)

    existing = _default_project_data() if force_reset else load_project(project_dir)
    if force_reset or not proj_path.exists():
        created_files.append("project.json")

    players_by_key: dict[str, dict[str, Any]] = {}
    key_by_zip: dict[str, str] = {}
    key_by_uuid: dict[str, str] = {}
    order: list[str] = []
    for pl in existing.get("players") or []:
        key = pl["mc_id"].lower()
        players_by_key[key] = dict(pl)
        order.append(key)
        pz = str(pl.get("replay_zip") or "").strip().lower()
        if pz:
            key_by_zip[pz] = key
        pu = str(pl.get("uuid") or "").strip().lower()
        if pu:
            key_by_uuid[pu] = key

    zips = _collect_replays_zips(project_dir)
    replays_summary: list[dict[str, Any]] = []
    warnings: list[str] = []
    versions_found: list[str] = []
    co_players: dict[str, dict[str, Any]] = {}
    assigned_zip_by_player: dict[str, str] = {}

    for zp in zips:
        rec = parse_zip_to_player_record(zp, cache_dir=avatar_cache)
        ver = rec["mc_version"]
        if ver and ver not in versions_found:
            versions_found.append(ver)

        rel_zip = to_project_rel_path(zp, project_dir)
        rel_zip_low = rel_zip.lower()
        rel_avatar = to_project_rel_path(Path(rec["avatar_path"]), project_dir)

        # 3-tier match against existing project.json players: replay_zip -> uuid -> mc_id
        matched_key: str | None = key_by_zip.get(rel_zip_low)
        if matched_key is None and rec["uuid"]:
            matched_key = key_by_uuid.get(rec["uuid"].lower())
        if matched_key is None:
            cand_key = rec["mc_id"].lower()
            if cand_key in players_by_key:
                matched_key = cand_key

        resolved_by_user = bool(
            rec["owner_unresolved"]
            and matched_key is not None
            and not players_by_key[matched_key]["mc_id"].lower().startswith("unknown_")
        )
        if resolved_by_user and matched_key is not None:
            eff_owner_id = players_by_key[matched_key]["mc_id"]
            eff_owner_uuid = players_by_key[matched_key].get("uuid") or rec["uuid"]
        else:
            eff_owner_id, eff_owner_uuid = rec["mc_id"], rec["uuid"]
        eff_unresolved = False if resolved_by_user else rec["owner_unresolved"]

        if eff_unresolved:
            warnings.append(
                f"录制包 {zp.name} 文件名疑似以日期/数字开头且无服务端归属元数据，"
                f"请直接在 project.json 中将该条目的 mc_id 与 names 修改为对应玩家"
            )
        elif not resolved_by_user and not rec["filename_matches_id"]:
            warnings.append(f"录制包 {zp.name} 文件名未以玩家 ID {eff_owner_id} 开头")

        replays_summary.append(
            {
                "filename": zp.name,
                "replay_zip": rel_zip,
                "owner_mc_id": eff_owner_id,
                "owner_uuid": eff_owner_uuid,
                "owner_unresolved": eff_unresolved,
                "mc_version": ver,
                "world_name": rec["world_name"],
                "duration_sec": rec["duration_sec"],
                "record_voice_chat": rec["record_voice_chat"],
                "players_in_replay": [
                    {"mc_id": eff_owner_id, "uuid": eff_owner_uuid},
                    *[{"mc_id": op["mc_id"], "uuid": op["uuid"]} for op in rec["other_players_in_replay"]],
                ],
            }
        )

        # Merge replay owner (preserve user/agent-edited `mc_id`, `names`, and `pov_video`)
        target_key = matched_key if matched_key is not None else eff_owner_id.lower()
        if target_key in players_by_key:
            cur = players_by_key[target_key]
            if eff_owner_uuid and not cur.get("uuid"):
                cur["uuid"] = eff_owner_uuid
                key_by_uuid[eff_owner_uuid.lower()] = target_key
            prev_assigned = assigned_zip_by_player.get(target_key)
            if prev_assigned and prev_assigned.lower() != rel_zip_low:
                warnings.append(
                    f"玩家 {cur['mc_id']} 在 replays/ 中存在多份录制包（保留 {prev_assigned}，跳过 {rel_zip}），"
                    f"如需切换请直接编辑 project.json 的 replay_zip"
                )
            else:
                cur["replay_zip"] = rel_zip
                assigned_zip_by_player[target_key] = rel_zip
                key_by_zip[rel_zip_low] = target_key
            if rel_avatar and not cur.get("avatar_path"):
                cur["avatar_path"] = rel_avatar
        else:
            players_by_key[target_key] = {
                "mc_id": eff_owner_id,
                "uuid": eff_owner_uuid,
                "names": [eff_owner_id],
                "replay_zip": rel_zip,
                "avatar_path": rel_avatar,
                "pov_video": "",
            }
            order.append(target_key)
            assigned_zip_by_player[target_key] = rel_zip
            key_by_zip[rel_zip_low] = target_key
            if eff_owner_uuid:
                key_by_uuid[eff_owner_uuid.lower()] = target_key

        for op in rec["other_players_in_replay"]:
            ok = str(op.get("mc_id") or "").strip().lower()
            if ok and ok not in co_players:
                co_players[ok] = {**op, "_replay_path": zp}

    # Auto-include co-playing teammates without their own replay zip (with avatar cached)
    for ok, op in co_players.items():
        op_uid = str(op.get("uuid") or "").strip().lower()
        existing_k = key_by_uuid.get(op_uid) if op_uid else None
        if existing_k is None and ok in players_by_key:
            existing_k = ok
        if existing_k is not None:
            cur = players_by_key[existing_k]
            if not cur.get("uuid") and op.get("uuid"):
                cur["uuid"] = str(op["uuid"]).strip()
                key_by_uuid[cur["uuid"].lower()] = existing_k
            continue
        mc_id = str(op["mc_id"]).strip()
        uid = str(op.get("uuid") or "").strip()
        ap, _ = badges.fetch_avatar(
            mc_id=mc_id,
            uuid_str=uid,
            skin_url=str(op.get("skin_url") or ""),
            replay_path=op.get("_replay_path"),
            cache_dir=avatar_cache,
        )
        players_by_key[ok] = {
            "mc_id": mc_id,
            "uuid": uid,
            "names": [mc_id],
            "replay_zip": "",
            "avatar_path": to_project_rel_path(ap, project_dir),
            "pov_video": "",
        }
        order.append(ok)
        if uid:
            key_by_uuid[uid.lower()] = ok

    if len(versions_found) > 1:
        warnings.append(
            f"replays/ 中包含多个不同 Minecraft 版本的录制包: {', '.join(versions_found)}，"
            f"请核对 project.json 的 mc_version 与 config.json 的 gameDir"
        )

    previous_version = str(existing.get("mc_version") or "").strip()
    detected_version = versions_found[0] if versions_found else previous_version

    # Copy global template into project-local config.json and auto-match gameDir by detected MC version
    cfg_res = ensure_project_config(
        project_dir,
        detected_mc_version=detected_version,
        previous_mc_version=previous_version,
        force_reset=force_reset,
    )
    if cfg_res["created"]:
        created_files.append("config.json")
    warnings.extend(cfg_res["warnings"])
    proj_cfg = cfg_res["config"]
    match_info = cfg_res["match_info"]

    saved = save_project_data(
        project_dir,
        {
            "mc_version": detected_version,
            "players": [players_by_key[k] for k in order],
            "notes": existing.get("notes", ""),
        },
    )

    next_hint = (
        "请打开或编辑 project.json，为每位玩家的 names 列表补充实际称呼与别名（第一项为显示称呼，如 [\"老科\", \"科科\"]）；如需调整本项目的实例目录、内存或 ASR 模型可直接编辑 config.json；确认无误后执行 mcut prepare。"
        if zips
        else "项目目录与独立 config.json 已初始化！请将 Flashback .zip 放入 replays/ 后再次执行 mcut init，或直接执行 mcut init -i <zip1> <zip2>。"
    )

    return {
        "ok": True,
        "project_dir": str(project_dir),
        "project_json": str(proj_path.resolve()),
        "config_json": str(cfg_res["config_path"].resolve()),
        "timeline_json": str(timeline_path.resolve()),
        "created_dirs": created_dirs,
        "created_files": created_files,
        "imported": imported,
        "mc_version": saved["mc_version"],
        "game_dir": str(proj_cfg.get("gameDir") or ""),
        "game_dir_match": match_info,
        "replay_count": len(replays_summary),
        "replays": replays_summary,
        "player_count": len(saved["players"]),
        "players": saved["players"],
        "warnings": warnings,
        "next_hint": next_hint,
    }


def cmd_init(args: argparse.Namespace) -> None:
    res = sync_project_from_replays(
        project_dir=Path(args.project_dir),
        import_zips=args.import_zips,
        copy_mode=args.copy,
        force_reset=args.force,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_status(args: argparse.Namespace) -> None:
    from .proxies import find_proxy

    project_dir = Path(args.project_dir).resolve()
    proj_path = project_dir / "project.json"
    timeline_path = project_dir / "timeline.json"
    feedback_path = project_dir / "review_feedback.json"
    replays = _collect_replays_zips(project_dir)
    badge_files = sorted((project_dir / "badges").glob("*.png")) if (project_dir / "badges").exists() else []
    renders = sorted((project_dir / "renders").glob("*.mp4")) if (project_dir / "renders").exists() else []
    outputs = sorted((project_dir / "outputs").glob("*.mp4")) if (project_dir / "outputs").exists() else []
    voice_dir = project_dir / "voice"

    proj = load_project(project_dir) if proj_path.exists() else _default_project_data()
    players_summary: list[dict[str, Any]] = []
    for p in proj.get("players", []):
        rz = str(p.get("replay_zip") or "").strip()
        rz_path = resolve_rel_path(rz, project_dir) if rz else None
        pv = str(p.get("pov_video") or "").strip()
        pv_path = resolve_rel_path(pv, project_dir) if pv else None
        players_summary.append(
            {
                "mc_id": p.get("mc_id"),
                "names": get_player_names(p),
                "has_replay": bool(rz_path and rz_path.exists()),
                "has_pov": bool(pv_path and pv_path.exists()),
                "has_proxy": bool(pv_path and pv_path.is_file() and find_proxy(pv_path)),
            }
        )

    shots_count = 0
    if timeline_path.exists():
        try:
            tl = json.loads(timeline_path.read_text(encoding="utf-8"))
            shots_count = len(tl.get("shots", []))
        except Exception:
            pass

    from . import studio

    raw_studio = studio.probe_studio_server()
    studio_state = (
        {"running": True, **{k: v for k, v in raw_studio.items() if k != "token"}}
        if raw_studio
        else {"running": False}
    )
    try:
        mc_state = launcher.get_mc_status(project_dir=project_dir)
    except Exception as exc:
        mc_state = {"error": str(exc)}

    p_cfg_path = project_config_path(project_dir)
    res = {
        "project_dir": str(project_dir),
        "initialized": proj_path.exists() and timeline_path.exists(),
        "has_project_config": p_cfg_path.is_file(),
        "config_json": str(p_cfg_path) if p_cfg_path.is_file() else "",
        "mc_version": proj.get("mc_version", ""),
        "game_dir": mc_state.get("effective_game_dir", "") if isinstance(mc_state, dict) else "",
        "replays_in_dir": [p.name for p in replays],
        "players": players_summary,
        "badges": [p.name for p in badge_files],
        "voice": {
            "has_manifest": (voice_dir / "voice_manifest.json").exists(),
            "has_transcript": (voice_dir / "transcript.json").exists(),
            "has_script_md": (voice_dir / "script.md").exists(),
        },
        "timeline_shots": shots_count,
        "has_sync": (project_dir / "sync.json").is_file(),
        "has_events": (project_dir / "events.json").is_file(),
        "renders": [p.name for p in renders],
        "outputs": [p.name for p in outputs],
        "has_review_feedback": feedback_path.exists(),
        "studio": studio_state,
        "mc": mc_state,
    }
    print(json.dumps(res, ensure_ascii=False, indent=2))


def register_top_level_subcommands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_init = sub.add_parser(
        "init",
        help="幂等初始化/刷新剪辑项目（目录不存在自动递归创建）：导入录制包、生成独立 config.json 并按 MC 版本匹配实例、扫描全员并生成 project.json",
    )
    p_init.add_argument("project_dir", nargs="?", default=".", help="目标剪辑项目目录（默认当前目录，不存在时自动递归创建）")
    p_init.add_argument(
        "-i",
        "--import",
        dest="import_zips",
        nargs="+",
        default=[],
        help="要导入项目 replays/ 的 Flashback .zip 路径（默认直接移动，加 --copy 可改为复制）",
    )
    p_init.add_argument("--copy", action="store_true", help="与 -i 配合使用：复制而非移动原始 .zip 文件")
    p_init.add_argument("--force", action="store_true", help="强制重置 project.json、config.json 与 timeline.json")
    p_init.set_defaults(func=cmd_init)

    p_stat = sub.add_parser("status", help="查看当前剪辑项目、MC 版本匹配、常驻 Studio 与游戏就绪状态")
    p_stat.add_argument("project_dir", nargs="?", default=".", help="剪辑项目目录（默认当前目录）")
    p_stat.set_defaults(func=cmd_status)
