"""Prepare native Spectate or head-tracked views, viewing proxies and chronological local ASR."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Callable

from . import launcher, project, proxies, video, voice
from .config import (
    EXIT_TIMEOUT,
    MineCutError,
    load_asr_config,
    load_binary_paths,
    resolve_effective_mc_config,
    safe_filename,
    save_json,
    to_project_rel_path,
)


# Keys in Flashback Visuals that hide authentic player HUD/gameplay elements when True
_HIDE_TRUE_TO_FALSE_TOKENS = (
    "hud",
    "gui",
    "hand",
    "hotbar",
    "chat",
    "nametag",
    "scoreboard",
    "crosshair",
    "bossbar",
    "actionbar",
    "title",
    "effect",
    "subtitle",
    "overlay",
    "vignette",
)

# Keys in Flashback Visuals that render authentic player HUD/gameplay elements when True
_RENDER_FALSE_TO_TRUE_TOKENS = (
    "hud",
    "gui",
    "hand",
    "hotbar",
    "chat",
    "nametag",
    "scoreboard",
    "crosshair",
    "bossbar",
    "actionbar",
    "player",
    "entit",
    "particle",
)

# Visual override flags that should be disabled for authentic POV (never tamper with time/weather/FOV)
_DISABLE_OVERRIDE_KEYS = {
    "overridetimeofday",
    "overrideweather",
    "overridefov",
    "overrideroll",
    "overridecamerashake",
    "overridefogcolour",
    "overridefogcolor",
    "overrideskycolour",
    "overrideskycolor",
}


def build_authentic_pov_visuals_patch(current_visuals: dict[str, Any] | None) -> dict[str, Any]:
    """
    Derive a safe visual settings patch from `get_visuals()` so authentic player POV exports
    keep ALL HUD/gameplay elements visible and never tamper with recorded time-of-day or weather.
    Supports both flat dicts and nested `{"visuals": {...}}` payloads returned by Flashback Director.
    Only touches keys confirmed to exist in the visuals mapping.
    """
    if not isinstance(current_visuals, dict):
        return {}
    vis = current_visuals["visuals"] if isinstance(current_visuals.get("visuals"), dict) else current_visuals
    patch: dict[str, Any] = {}
    for key, val in vis.items():
        if not isinstance(val, bool):
            continue
        low = key.lower()
        if low in _DISABLE_OVERRIDE_KEYS:
            if val is True:
                patch[key] = False
            continue
        if low.startswith("hide") and "spectator" not in low:
            if val is True and any(tok in low for tok in _HIDE_TRUE_TO_FALSE_TOKENS):
                patch[key] = False
            continue
        if low.startswith(("render", "show")):
            if val is False and any(tok in low for tok in _RENDER_FALSE_TO_TRUE_TOKENS):
                patch[key] = True
            continue
    return patch


def export_player_pov_via_bridge(
    *,
    call_tool: Callable[[str, dict[str, Any]], Any],
    mc_id: str,
    uuid_str: str,
    replay_zip: Path,
    output_path: Path,
    width: int = 1920,
    height: int = 1080,
    fps: float = 60.0,
    export_timeout_sec: float = 3600.0,
    poll_interval_sec: float = 2.0,
) -> dict[str, Any]:
    """
    Export a head-tracked camera via Director. This does not enter native Spectate mode.
    """
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    replay_zip = replay_zip.resolve()
    if not replay_zip.exists():
        raise MineCutError(f"录制包不存在: {replay_zip}")

    target_entity = str(uuid_str or "").strip() or str(mc_id or "").strip()
    if not target_entity:
        raise MineCutError(f"玩家缺少 mc_id 或 uuid，无法锁定视角: {replay_zip.name}")

    print(f"[prepare] 导出 {mc_id} 头部跟随视角（非原生 Spectate，可能缺少快捷栏与手部）: {replay_zip.name}", file=sys.stderr, flush=True)
    open_res = call_tool("open_replay", {"path": str(replay_zip)})
    try:
        st = call_tool("status", {})
        if isinstance(st, dict) and st.get("fullscreen"):
            raise MineCutError(
                "Minecraft 当前处于全屏模式（fullscreen: true），无法导出视频。",
                hint="请按 F11 切回窗口模式，或用 mcut mc stop && mcut mc start 重新以窗口模式启动。",
            )

        total_ticks = 0
        for src_obj in (open_res, st):
            if isinstance(src_obj, dict):
                replay_obj = src_obj["replay"] if isinstance(src_obj.get("replay"), dict) else src_obj
                cand = replay_obj.get("total_ticks") or replay_obj.get("length_ticks") or 0
                if cand:
                    total_ticks = max(total_ticks, int(cand))
        if total_ticks <= 0:
            light = voice.inspect_replay_light(replay_zip)
            total_ticks = int(light.get("total_ticks") or 0)

        scene_name = f"pov_{safe_filename(mc_id)}"
        call_tool("manage_scene", {"action": "add", "name": scene_name, "select": True})

        # Keep available overlays without modifying recorded time-of-day.
        try:
            cur_visuals = call_tool("get_visuals", {})
            visuals_patch = build_authentic_pov_visuals_patch(cur_visuals if isinstance(cur_visuals, dict) else {})
            if visuals_patch:
                call_tool("set_visuals", {"values": visuals_patch})
            if "showScoreboard" in visuals_patch:
                updated = call_tool("get_visuals", {})
                if not isinstance(updated, dict) or updated.get("visuals", updated).get("showScoreboard") is not True:
                    raise MineCutError("Flashback 未开启右侧计分板（Visuals → Scoreboard）")
        except MineCutError as exc:
            raise MineCutError(f"无法设置 {mc_id} 的回放画面: {exc}") from exc

        # A single tracking keyframe only applies at its own tick in Flashback 0.50.
        if total_ticks <= 0:
            raise MineCutError(f"无法确定 {mc_id} 的完整录制时长")
        tracking = {"target": target_entity, "trackingBodyPart": "HEAD",
                    "positionOffset": [0, 0, 0], "viewOffset": [0, 0, 0]}
        call_tool(
            "set_keyframes",
            {
                "track_type": "TRACK_ENTITY",
                "clear_existing": True,
                "keyframes": [{"tick": tick, **tracking} for tick in (0, total_ticks)],
            },
        )
        try:
            call_tool("configure_entities", {"audio_source_entity": target_entity, "hide_entities": [target_entity]})
        except MineCutError as exc:
            raise MineCutError(f"无法锁定 {mc_id} 的空间音源: {exc}") from exc

        export_args: dict[str, Any] = {
            "output": str(output_path),
            "overwrite": True,
            "width": int(width),
            "height": int(height),
            "framerate": float(fps),
            "no_gui": False,
            "record_audio": True,
            "stereo_audio": True,
            "wait": False,
        }
        export_args["start_tick"] = 0
        export_args["end_tick"] = total_ticks
        call_tool("set_export_range", {"start_tick": 0, "end_tick": total_ticks})

        print(
            f"[prepare] 开始导出 {mc_id} 视角 -> {output_path.name} ({width}x{height}@{fps:g}fps, ticks=0..{total_ticks})",
            file=sys.stderr,
            flush=True,
        )
        call_tool("export_video", export_args)

        deadline = time.time() + export_timeout_sec
        last_pct = -1
        saw_exporting = False
        while time.time() < deadline:
            cur = call_tool("status", {})
            state_str = str(cur.get("state") or "").lower() if isinstance(cur, dict) else ""
            exp = cur["export"] if isinstance(cur, dict) and isinstance(cur.get("export"), dict) else {}
            in_progress = state_str == "exporting" or bool(exp.get("active") or exp.get("exporting"))
            if in_progress:
                saw_exporting = True
                pct = exp.get("progress")
                if isinstance(pct, (int, float)):
                    pct_int = int(pct * 100) if pct <= 1.0 else int(pct)
                    if pct_int >= last_pct + 10:
                        last_pct = pct_int
                        print(f"[prepare] {mc_id} 导出进度: {pct_int}%", file=sys.stderr, flush=True)
            else:
                if exp.get("error"):
                    raise MineCutError(f"Flashback 导出 {mc_id} 视角失败: {exp['error']}")
                if output_path.exists() and output_path.stat().st_size > 0 and (saw_exporting or exp.get("done") or state_str in ("replay", "menu", "in_world")):
                    break
            time.sleep(poll_interval_sec)
        else:
            raise MineCutError(
                f"等待导出 {mc_id} 视角超时 ({export_timeout_sec}s): {output_path}",
                exit_code=EXIT_TIMEOUT,
            )

        if not output_path.exists() or output_path.stat().st_size == 0:
            raise MineCutError(f"导出结束但未生成有效视频文件: {output_path}")

        return {
            "mc_id": mc_id,
            "uuid": uuid_str,
            "replay_zip": str(replay_zip),
            "output": str(output_path),
            "total_ticks": total_ticks,
            "size_bytes": output_path.stat().st_size,
            "skipped": False,
        }
    finally:
        try:
            call_tool("close_replay", {})
        except MineCutError as exc:
            raise MineCutError(f"无法关闭 {mc_id} 的录制包，已停止切换视角: {exc}") from exc


def _resolve_replay_zip_path(raw: str, project_dir: Path | None) -> Path | None:
    s = str(raw or "").strip()
    if not s:
        return None
    p = Path(s)
    if not p.is_absolute() and project_dir is not None and (project_dir / p).exists():
        p = project_dir / p
    return p.resolve() if p.is_file() else None


def _find_fallback_replay_zip(proj_data: dict[str, Any], project_dir: Path) -> Path | None:
    for pl in proj_data.get("players") or []:
        zp = _resolve_replay_zip_path(str(pl.get("replay_zip") or ""), project_dir)
        if zp is not None:
            return zp
    for rp in proj_data.get("replays") or []:
        raw = rp.get("path") if isinstance(rp, dict) else rp
        zp = _resolve_replay_zip_path(str(raw or ""), project_dir)
        if zp is not None:
            return zp
    replays_dir = project_dir / "replays"
    if replays_dir.is_dir():
        for zp in sorted(replays_dir.glob("*.zip")):
            if zp.is_file():
                return zp.resolve()
    return None


def _select_voice_replay(
    players: list[dict[str, Any]],
    explicit_replay: str = "",
    project_dir: Path | None = None,
    proj_data: dict[str, Any] | None = None,
) -> Path | None:
    if explicit_replay:
        return _resolve_replay_zip_path(explicit_replay, project_dir)

    candidates: list[Path] = []
    seen: set[str] = set()
    for pl in players:
        zp = _resolve_replay_zip_path(str(pl.get("replay_zip") or ""), project_dir)
        if zp is not None and str(zp).lower() not in seen:
            seen.add(str(zp).lower())
            candidates.append(zp)
    if not candidates and project_dir is not None and isinstance(proj_data, dict):
        fb = _find_fallback_replay_zip(proj_data, project_dir)
        if fb is not None:
            candidates.append(fb)

    best_path: Path | None = None
    best_score: tuple[int, int, int] = (-1, -1, -1)
    for zp in candidates:
        try:
            info = voice.inspect_replay_light(zp)
            has_vc = 1 if info.get("record_voice_chat") else 0
            n_players = len(info.get("profiles") or {})
            ticks = int(info.get("total_ticks") or 0)
            score = (has_vc, n_players, ticks)
            if score > best_score:
                best_score = score
                best_path = zp
        except Exception:
            if best_path is None:
                best_path = zp
    return best_path


def _cached_pov(master: Path, source: dict[str, Any], ffprobe: str) -> float | None:
    if not master.is_file() or not master.stat().st_size:
        return None
    sidecar = proxies.sidecar(master)
    record = proxies.read_record(sidecar)
    if record.get("source") and not record.get("legacy"):
        if record["source"] != source or record.get("output") != proxies.fingerprint(master):
            return None
        try:
            return proxies.check_video(master, ffprobe, float(record["duration_sec"]))
        except (MineCutError, KeyError, ValueError, TypeError):
            return None

    # Pre-sidecar projects can contain expensive, manually supplied masters. Never
    # infer permission to replace those files from the current CLI defaults.
    if sidecar.exists() and record.get("source") != source:
        raise MineCutError(f"旧版 POV 来源或参数发生变化: {master}", hint="请先核实或备份，再用 --force 重新导出。")
    replay = Path(source["replay"]["path"])
    expected = voice.inspect_replay_light(replay, max_scan_bytes=0)["duration_sec"]
    try:
        duration = proxies.check_video(master, ffprobe, expected)
    except MineCutError as exc:
        raise MineCutError(f"旧版 POV 校验失败: {exc}", hint="请备份原文件后用 --force 重新导出。") from exc
    if not record:
        print(f"[prepare] 复用已校验的旧版 POV，原始导出参数未知: {master}", file=sys.stderr)
        proxies.save_record(sidecar, {"legacy": True, "source": source})
    return duration


def _matches_voice_source(transcript: dict[str, Any], path: Path, replay: Path | None) -> bool:
    if not isinstance(transcript.get("utterances"), list):
        return False
    if replay is None:
        return True
    if "prepare_source" in transcript:
        return transcript["prepare_source"] == proxies.fingerprint(replay)
    # Earlier transcripts already contained the originating replay path.
    previous = _resolve_replay_zip_path(str(transcript.get("replay") or ""), path.parent.parent)
    return previous == replay and replay.stat().st_mtime_ns <= path.stat().st_mtime_ns


def _archive_stale_transcript(path: Path, script: Path) -> Path:
    # Downstream tools also look up voice/transcript.json when timeline.transcript is empty.
    # Move, never delete, the previous recording's files when ASR was explicitly skipped.
    backup = path.parent / f"previous-{time.time_ns()}"
    backup.mkdir()
    path.rename(backup / path.name)
    if script.is_file():
        script.rename(backup / script.name)
    return backup


def _spectate_master(master: Path, replay: Path, source: dict[str, Any], start: int | None,
                     ffmpeg: str, ffprobe: str) -> tuple[float, bool]:
    """Import only visually confirmed exports, preserving replay tick zero for every downstream cut."""
    record = proxies.read_record(proxies.sidecar(master))
    previous = record.get("source")
    confirmed = start is not None
    if master.exists() and (not isinstance(previous, dict) or previous.get("camera") != "spectate"
                            or record.get("output") != proxies.fingerprint(master)):
        raise MineCutError(f"原生母版没有可信记录或已被修改，请先备份并移出: {master}")
    total = voice.inspect_replay_light(replay, max_scan_bytes=0)["total_ticks"]
    if start is None:
        start = previous.get("start_tick") if isinstance(previous, dict) else None
    if not isinstance(start, int) or not 0 <= start < total:
        raise MineCutError(f"{source['mc_id']} 的旁观起点无效: {start}，录制总长 {total} ticks")
    raw = master.with_name(f"spectate_tick{start}_{safe_filename(source['mc_id'])}.mp4")
    if not raw.is_file():
        raise MineCutError(f"缺少已确认的原生旁观导出: {raw}")
    source.update(camera="spectate", start_tick=start, raw=proxies.fingerprint(raw))
    if isinstance(previous, dict):
        if previous.get("replay") != source["replay"] and previous.get("raw") == source["raw"]:
            raise MineCutError(f"录制包已更换，请重新导出原生旁观视频: {raw}")
        if previous != source and not confirmed:
            raise MineCutError(f"旁观来源或参数已变化，请复核玩家、计分板和导出参数后重新指定 --spectate: {raw}")
    expected = total / voice.TICKS_PER_SEC
    size = (source["width"], source["height"])
    fps = source["fps"]
    if master.is_file() and previous == source:
        return proxies.check_video(master, ffprobe, expected, fps=fps, size=size), True
    offset = start / voice.TICKS_PER_SEC
    duration = proxies.check_video(raw, ffprobe, expected - offset, fps=fps, size=size)
    if abs(duration + offset - expected) > 1 / fps + 0.001:
        raise MineCutError(f"原生旁观视频与起止 tick 不符: {raw}，请核对导出区间 {start}..{total}")
    # Seeking back before create_local_player loses Spectate. Fill only that missing prefix.
    options = ["-c", "copy"] if start == 0 else [
        "-vf", f"tpad=start_mode=clone:start_duration={offset}",
        "-af", f"adelay={round(offset * 1000)}:all=1",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-c:a", "aac", "-b:a", "192k",
    ]
    with proxies.staged_path(master) as pending:
        video.run_cmd([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(raw),
                       "-map", "0:V:0", "-map", "0:a:0", *options, str(pending)], capture=True)
        duration = proxies.check_video(pending, ffprobe, expected, fps=fps, size=size)
        if proxies.fingerprint(replay) != source["replay"] or proxies.fingerprint(raw) != source["raw"]:
            raise MineCutError(f"导入期间录制包或旁观视频已改变，请重试: {raw}")
        pending.replace(master)
    proxies.save_record(proxies.sidecar(master), {
        "source": source, "output": proxies.fingerprint(master), "duration_sec": duration,
    })
    return duration, False


def run_prepare_project(
    project_dir: Path,
    *,
    skip_pov: bool = False,
    skip_proxy: bool = False,
    skip_asr: bool = False,
    force: bool = False,
    auto_start_mc: bool = True,
    spectate: list[str] | None = None,
    require_spectate: bool = False,
    width: int = 1920,
    height: int = 1080,
    fps: float = 60.0,
    voice_replay: str = "",
    asr_backend: str = "",
    asr_model: str = "",
    asr_language: str = "",
    extra_hotwords: list[str] | None = None,
    config_path: Path | None = None,
    export_timeout_sec: float = 3600.0,
    call_tool_override: Callable[[str, dict[str, Any]], Any] | None = None,
) -> dict[str, Any]:
    """
    One-command project preparation:
      1. Use a supplied full-length Spectate video, otherwise export a head-tracked camera
      2. Generate full-length low-resolution proxies from the validated masters.
      3. Extract per-player voice tracks and run local ASR with automatic player ID/nickname/alias hotwords,
         producing chronological voice/transcript.json + voice/script.md
      4. Link transcript.json into timeline.json without touching existing shots
    """
    project_dir = project_dir.resolve()
    project._ensure_layout(project_dir)

    proj_path = project_dir / "project.json"
    if not proj_path.exists():
        zips = project._collect_replays_zips(project_dir)
        if not zips:
            raise MineCutError(
                f"项目目录 {project_dir} 下既没有 project.json，也没有 replays/*.zip。",
                hint="请先运行 mcut init -i <录制包.zip> 初始化项目并完善 project.json 中的玩家 names。",
            )
        project.sync_project_from_replays(project_dir)

    proj_data = project.load_project(project_dir)
    players: list[dict[str, Any]] = proj_data.get("players") or []
    if not players:
        raise MineCutError(
            "project.json 中没有任何玩家记录。",
            hint="请先将录制包放入 replays/ 并运行 mcut init。",
        )

    chosen_voice_replay = _resolve_replay_zip_path(voice_replay, project_dir)
    if voice_replay and chosen_voice_replay is None:
        raise MineCutError(f"指定的语音录制包不存在: {voice_replay}")

    pov_results: list[dict[str, Any]] = []
    proxy_results: list[dict[str, Any]] = []
    if skip_pov and (spectate or require_spectate):
        raise MineCutError("--skip-pov 不能与 --spectate 或 --require-spectate 同时使用")
    if not skip_pov:
        starts: dict[str, int] = {}
        owners = {p["mc_id"] for p in players if p.get("mc_id") and p.get("replay_zip")}
        for item in spectate or []:
            name, _, tick = item.partition("=")
            if name not in owners or not tick.isdecimal() or name in starts:
                raise MineCutError(f"无效或重复的 --spectate {item}，请按 录制者ID=起始tick 指定")
            starts[name] = int(tick)
        ffmpeg, ffprobe = load_binary_paths(config_path, project_dir=project_dir)
        need_export: list[tuple[dict[str, Any], Path, Path, dict[str, Any]]] = []
        for p in players:
            mc_id = str(p.get("mc_id") or "").strip()
            if not mc_id:
                continue
            player_zip = _resolve_replay_zip_path(str(p.get("replay_zip") or ""), project_dir)
            if player_zip is None:
                if mc_id in owners:
                    raise MineCutError(f"找不到 {mc_id} 的录制包: {p['replay_zip']}")
                pov_results.append(
                    {
                        "mc_id": mc_id,
                        "uuid": str(p.get("uuid") or ""),
                        "replay_zip": "",
                        "output": "",
                        "skipped": True,
                        "reason": "无独立录制包（仅作同局队友保留于 project.json，供语音/字幕/铭牌使用）",
                    }
                )
                continue
            out_mp4 = (project_dir / "renders" / f"pov_{safe_filename(mc_id)}.mp4").resolve()
            source = {
                "replay": proxies.fingerprint(player_zip),
                "mc_id": mc_id, "uuid": p.get("uuid"), "width": width, "height": height, "fps": fps,
                "camera": "head_track_v2",
            }
            native = out_mp4.with_name(f"native_{safe_filename(mc_id)}.mp4")
            if mc_id in starts or native.is_file() or proxies.sidecar(native).exists():
                duration, reused = _spectate_master(native, player_zip, source, starts.get(mc_id), ffmpeg, ffprobe)
                p["pov_video"] = to_project_rel_path(native, project_dir)
                pov_results.append({
                    "mc_id": mc_id, "uuid": p.get("uuid"), "replay_zip": str(player_zip),
                    "output": str(native), "size_bytes": native.stat().st_size, "duration_sec": duration,
                    "camera": "spectate", "start_tick": source["start_tick"], "skipped": reused,
                })
                continue
            if require_spectate:
                raise MineCutError(f"缺少 {mc_id} 的原生玩家视角，未使用跟随镜头。",
                                   hint="确认 Spectate 导出画面后，以 --spectate 玩家ID=起始tick 导入。")
            duration = None if force else _cached_pov(out_mp4, source, ffprobe)
            if duration is not None:
                p["pov_video"] = Path(to_project_rel_path(out_mp4, project_dir)).as_posix()
                pov_results.append(
                    {
                        "mc_id": mc_id,
                        "uuid": str(p.get("uuid") or ""),
                        "replay_zip": str(player_zip),
                        "output": str(out_mp4),
                        "size_bytes": out_mp4.stat().st_size,
                        "duration_sec": duration,
                        "camera": "legacy" if proxies.read_record(proxies.sidecar(out_mp4)).get("legacy") else source["camera"],
                        "skipped": True,
                    }
                )
            else:
                need_export.append((p, player_zip, out_mp4, source))

        if need_export:
            if call_tool_override is not None:
                call_fn = call_tool_override
            else:
                cfg, _ = resolve_effective_mc_config(config_path, project_dir, required=True)
                b_path = launcher.bridge_file_path(cfg)
                mc_stat = launcher.get_mc_status(config_path, project_dir)
                bridge_ready = bool(mc_stat.get("director_status"))
                mismatch = bool(mc_stat.get("instance_mismatch"))
                if not bridge_ready or mismatch:
                    if not auto_start_mc:
                        if mismatch:
                            raise MineCutError(
                                f"当前运行的托管 Minecraft 实例 ({mc_stat.get('managed_game_dir')}) 与本项目所需实例 ({cfg.get('gameDir')}) 不一致。",
                                hint="请先执行 mcut mc stop，或去掉 --no-auto-start-mc 让 mcut prepare 自动切换实例。",
                            )
                        raise MineCutError(
                            "Minecraft + Flashback Director MCP 尚未运行，无法导出玩家 POV。",
                            hint="请去掉 --no-auto-start-mc，或先运行 mcut mc start。",
                        )
                    msg = (
                        "[prepare] 已运行的托管 MC 实例与当前项目不匹配，自动切换实例并等待 MCP 就绪..."
                        if mismatch
                        else "[prepare] Minecraft 未在线，自动启动并等待 Flashback Director MCP 就绪..."
                    )
                    print(msg, file=sys.stderr, flush=True)
                    start_ns = argparse.Namespace(
                        project=str(project_dir),
                        config=str(config_path) if config_path else "",
                        dry_run=False,
                        timeout=240,
                    )
                    with redirect_stdout(sys.stderr):
                        launcher.cmd_start(start_ns)

                def _bridge_call(tool_name: str, tool_args: dict[str, Any]) -> Any:
                    return launcher.call_director_tool(b_path, tool_name, tool_args, timeout=180.0)

                call_fn = _bridge_call

            for p, player_zip, out_mp4, source in need_export:
                mc_id = str(p.get("mc_id") or "").strip()
                with proxies.staged_path(out_mp4) as pending:
                    res = export_player_pov_via_bridge(
                        call_tool=call_fn,
                        mc_id=mc_id,
                        uuid_str=str(p.get("uuid") or ""),
                        replay_zip=player_zip,
                        output_path=pending,
                        width=width,
                        height=height,
                        fps=fps,
                        export_timeout_sec=export_timeout_sec,
                    )
                    duration = proxies.check_video(pending, ffprobe, res["total_ticks"] / voice.TICKS_PER_SEC,
                                                   fps=fps, size=(width, height))
                    if source["replay"] != proxies.fingerprint(player_zip):
                        raise MineCutError(f"导出时录制包发生变化，请重试: {player_zip}")
                    pending.replace(out_mp4)
                proxies.save_record(proxies.sidecar(out_mp4), {
                    "source": source, "output": proxies.fingerprint(out_mp4), "duration_sec": duration,
                })
                res.update(output=str(out_mp4), duration_sec=duration, camera=source["camera"])
                p["pov_video"] = Path(to_project_rel_path(out_mp4, project_dir)).as_posix()
                pov_results.append(res)
                project.save_project_data(project_dir, proj_data)
        else:
            project.save_project_data(project_dir, proj_data)

        if not skip_proxy:
            for pov in pov_results:
                if not pov["output"]:
                    continue
                proxy = proxies.prepare_proxy(Path(pov["output"]), pov["duration_sec"], ffmpeg, ffprobe, force=force)
                proxy_results.append({"mc_id": pov["mc_id"], **proxy})

    tl_path = project_dir / "timeline.json"
    if skip_asr and not chosen_voice_replay and tl_path.exists():
        # A media-only refresh must not silently undo a previous explicit --voice-replay.
        previous = video.load_timeline(tl_path).get("replay") or ""
        chosen_voice_replay = _resolve_replay_zip_path(previous, project_dir)
    if chosen_voice_replay is None:
        chosen_voice_replay = _select_voice_replay(players, project_dir=project_dir, proj_data=proj_data)

    asr_result: dict[str, Any] = {"skipped": True}
    voice_dir = project_dir / "voice"
    transcript_path = voice_dir / "transcript.json"
    script_path = voice_dir / "script.md"
    tr_existing = proxies.read_record(transcript_path)
    matching_voice = _matches_voice_source(tr_existing, transcript_path, chosen_voice_replay)
    if skip_asr and not matching_voice and chosen_voice_replay and tr_existing:
        backup = _archive_stale_transcript(transcript_path, script_path)
        asr_result.update(reason="主语音包已更换，旧转录已备份，请重新转录。", backup=str(backup))
    if not skip_asr:
        settings = {
            "config": load_asr_config(config_path, project_dir=project_dir),
            "env": {k: v for k, v in os.environ.items() if k.startswith("MINECUT_ASR_")},
            "backend": asr_backend, "model": asr_model, "language": asr_language,
            "hotwords": extra_hotwords or [],
            "players": [[p["mc_id"], p["uuid"], p["names"]] for p in players],
        }
        signature = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
        if matching_voice and tr_existing.get("prepare_settings", signature) == signature and not force:
            if not script_path.exists():
                voice.write_chronological_script(
                    tr_existing.get("utterances") or [],
                    script_path,
                    replay=str(tr_existing.get("replay") or ""),
                )
            asr_result = {
                "skipped": True,
                "reason": tr_existing.get("reason", ""),
                "transcript": str(transcript_path),
                "script": str(script_path),
                "utterance_count": int(tr_existing.get("utterance_count", len(tr_existing.get("utterances") or []))),
                "backend": tr_existing.get("backend", ""),
                "vocab_injected": tr_existing.get("vocab_injected") or [],
            }
        else:
            if chosen_voice_replay is None:
                asr_result = {"skipped": True, "reason": "未找到可用于语音提取的录制包"}
            else:
                print(f"[prepare] 提取语音并运行本地 ASR: {chosen_voice_replay.name}", file=sys.stderr, flush=True)
                voice_source = proxies.fingerprint(chosen_voice_replay)
                manifest, manifest_path = voice.run_extract_core(
                    replay_path=chosen_voice_replay,
                    output_dir=voice_dir,
                    project_path=proj_path,
                    split_segments=True,
                )
                with proxies.staged_path(transcript_path) as pending, proxies.staged_path(script_path) as script:
                    if any(track["segments"] for track in manifest["tracks"]):
                        tr = voice.run_transcribe_core(
                            manifest_path=manifest_path,
                            output_path=pending,
                            project_path=proj_path,
                            backend=asr_backend,
                            model=asr_model,
                            language=asr_language,
                            extra_hotwords=extra_hotwords,
                            config_path=config_path,
                            script_out=script,
                        )
                    else:
                        reason = manifest.get("encoded_voice_warning") or "未检出有效语音，跳过 ASR，请根据画面和游戏事件选镜。"
                        print(f"[prepare] {reason}", file=sys.stderr, flush=True)
                        voice.write_chronological_script([], script, replay=str(chosen_voice_replay))
                        tr = {"replay": str(chosen_voice_replay), "utterances": [], "utterance_count": 0, "reason": reason}
                    if voice_source != proxies.fingerprint(chosen_voice_replay):
                        raise MineCutError(f"转录时录制包发生变化，请重试: {chosen_voice_replay}")
                    tr.update(prepare_source=voice_source, prepare_settings=signature, script_path=str(script_path))
                    save_json(pending, tr)
                    script.replace(script_path)
                    pending.replace(transcript_path)
                matching_voice = True
                asr_result = {
                    "skipped": bool(tr.get("reason")),
                    "reason": tr.get("reason", ""),
                    "replay": str(chosen_voice_replay),
                    "manifest": str(manifest_path),
                    "transcript": str(transcript_path),
                    "script": tr.get("script_path", str(script_path)),
                    "backend": tr.get("backend", ""),
                    "model": tr.get("model", ""),
                    "utterance_count": tr.get("utterance_count", 0),
                    "tracks_count": len(manifest.get("tracks") or []),
                    "vocab_injected": tr.get("vocab_injected") or [],
                }

    tl_data = video.load_timeline(tl_path) if tl_path.exists() else video.default_timeline_data(width=width, height=height, fps=fps)
    if chosen_voice_replay is not None:
        tl_data["replay"] = str(chosen_voice_replay)
    if matching_voice:
        tl_data["transcript"] = to_project_rel_path(transcript_path, project_dir)
    elif tl_data.get("transcript") and (project_dir / tl_data["transcript"]).resolve() == transcript_path:
        tl_data["transcript"] = ""
    proxies.save_record(tl_path, tl_data)

    return {
        "ok": True,
        "project_dir": str(project_dir),
        "pov_exports": pov_results,
        "proxy_exports": proxy_results,
        "asr": asr_result,
        "timeline": str(tl_path),
        "next_hint": (
            "依次运行 mcut sync 对齐各视角、mcut analyze 梳理事件，再用 mcut inspect 核对画面。"
            "结合 voice/script.md 编写大纲与分镜，剪辑时从高清 POV 切片。"
        ),
    }


def cmd_prepare(args: argparse.Namespace) -> None:
    res = run_prepare_project(
        project_dir=Path(args.project_dir),
        skip_pov=args.skip_pov,
        skip_proxy=args.skip_proxy,
        skip_asr=args.skip_asr,
        force=args.force,
        auto_start_mc=not args.no_auto_start_mc,
        spectate=args.spectate,
        require_spectate=args.require_spectate,
        width=args.width,
        height=args.height,
        fps=args.fps,
        voice_replay=args.voice_replay,
        asr_backend=args.backend,
        asr_model=args.model,
        asr_language=args.language,
        extra_hotwords=args.hotwords,
        config_path=Path(args.config) if args.config else None,
        export_timeout_sec=args.export_timeout,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def register_prepare_subcommand(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser(
        "prepare",
        help="一键准备：优先使用原生 Spectate 视频，否则导出头部跟随视角；生成全长代理及本地 ASR 剧本",
    )
    p.add_argument("project_dir", nargs="?", default=".", help="剪辑项目目录（默认当前目录）")
    p.add_argument("--skip-pov", action="store_true", help="跳过 POV 导出与代理生成，仅执行语音提取与 ASR")
    p.add_argument("--skip-proxy", action="store_true", help="跳过从高清 POV 生成全长代理（最大 640×360，15 fps）")
    p.add_argument("--skip-asr", action="store_true", help="跳过语音提取与 ASR")
    p.add_argument("--spectate", action="append", metavar="ID=TICK",
                   help="导入已确认第一人称和计分板的 renders/spectate_tick<TICK>_<ID>.mp4，补齐开头并记住来源；可重复")
    p.add_argument("--require-spectate", action="store_true", help="要求所有录制者使用原生旁观视频，缺失则停止，不退回跟随镜头")
    p.add_argument("--force", action="store_true", help="忽略已有输出强制重新导出与重新转录")
    p.add_argument("--no-auto-start-mc", action="store_true", help="若 MC 未运行则报错而不自动启动")
    p.add_argument("--width", type=int, default=1920, help="POV 导出宽度（默认 1920）")
    p.add_argument("--height", type=int, default=1080, help="POV 导出高度（默认 1080）")
    p.add_argument("--fps", type=float, default=60.0, help="POV 导出帧率（默认 60）")
    p.add_argument("--voice-replay", default="", help="可选：显式指定用于提取语音的主录制包 .zip")
    p.add_argument("--backend", default="", choices=["", "auto", "faster-whisper", "sherpa-onnx"], help="本地 ASR 后端（留空读取 config.json）")
    p.add_argument("--model", default="", help="faster-whisper 模型名（留空读取 config.json）")
    p.add_argument("--language", default="", help="ASR 语言（留空读取 config.json，默认 zh）")
    p.add_argument("--hotwords", nargs="*", default=[], help="额外热词（玩家 MC ID/称呼/别名已自动注入）")
    p.add_argument("--export-timeout", type=float, default=3600.0, help="单个玩家视角导出最大等待秒数（默认 3600）")
    p.add_argument("--config", default="", help="可选 MineCut 配置文件路径")
    p.set_defaults(func=cmd_prepare)
