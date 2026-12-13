"""One-command preparation pipeline: export full authentic POV for every player + chronological local ASR."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import launcher, project, video, voice
from .config import (
    EXIT_TIMEOUT,
    MineCutError,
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
    vis = current_visuals.get("visuals") if isinstance(current_visuals.get("visuals"), dict) else current_visuals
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
    Export one player's full, authentic gameplay POV (all HUD/overlays enabled, original time/weather)
    from their Flashback replay via the local Director HTTP bridge.
    """
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    replay_zip = replay_zip.resolve()
    if not replay_zip.exists():
        raise MineCutError(f"录制包不存在: {replay_zip}")

    target_entity = str(uuid_str or "").strip() or str(mc_id or "").strip()
    if not target_entity:
        raise MineCutError(f"玩家缺少 mc_id 或 uuid，无法锁定视角: {replay_zip.name}")

    print(f"[prepare] 打开录制包导出 {mc_id} 真实游玩视角: {replay_zip.name}", file=sys.stderr, flush=True)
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
                replay_obj = src_obj.get("replay") if isinstance(src_obj.get("replay"), dict) else src_obj
                cand = replay_obj.get("total_ticks") or replay_obj.get("length_ticks") or 0
                if cand:
                    total_ticks = max(total_ticks, int(cand))
        if total_ticks <= 0:
            light = voice.inspect_replay_light(replay_zip)
            total_ticks = int(light.get("total_ticks") or 0)

        scene_name = f"pov_{safe_filename(mc_id)}"
        call_tool("manage_scene", {"action": "add", "name": scene_name, "select": True})

        # Ensure full authentic HUD/gameplay rendering without modifying recorded time-of-day
        try:
            cur_visuals = call_tool("get_visuals", {})
            visuals_patch = build_authentic_pov_visuals_patch(cur_visuals if isinstance(cur_visuals, dict) else {})
            if visuals_patch:
                call_tool("set_visuals", {"values": visuals_patch})
        except Exception as exc:
            print(f"[prepare] 警告：读取/重置视觉参数时跳过 ({exc})", file=sys.stderr, flush=True)

        # Lock camera & spatial audio listener to this player's exact gameplay POV
        call_tool(
            "set_keyframes",
            {
                "track_type": "TRACK_ENTITY",
                "clear_existing": True,
                "keyframes": [{"tick": 0, "value": target_entity}],
            },
        )
        try:
            call_tool("configure_entities", {"audio_source_entity": target_entity})
        except Exception:
            pass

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
        if total_ticks > 0:
            export_args["start_tick"] = 0
            export_args["end_tick"] = total_ticks
            try:
                call_tool("set_export_range", {"start_tick": 0, "end_tick": total_ticks})
            except Exception:
                pass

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
            exp = cur.get("export") if isinstance(cur, dict) and isinstance(cur.get("export"), dict) else {}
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
        except Exception:
            pass


def _resolve_replay_zip_path(raw: str, project_dir: Path | None) -> Path | None:
    s = str(raw or "").strip()
    if not s:
        return None
    p = Path(s)
    if not p.is_absolute() and project_dir is not None and (project_dir / p).exists():
        p = project_dir / p
    return p.resolve() if p.exists() else None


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


def run_prepare_project(
    project_dir: Path,
    *,
    skip_pov: bool = False,
    skip_asr: bool = False,
    force: bool = False,
    auto_start_mc: bool = True,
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
      1. Export every player's full authentic gameplay POV (all HUD/overlays on) to renders/pov_<mc_id>.mp4
      2. Extract per-player voice tracks and run local ASR with automatic player ID/nickname/alias hotwords,
         producing chronological voice/transcript.json + voice/script.md
      3. Link transcript.json into timeline.json without touching existing shots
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

    pov_results: list[dict[str, Any]] = []
    if not skip_pov:
        need_export: list[tuple[dict[str, Any], Path, Path]] = []
        for p in players:
            mc_id = str(p.get("mc_id") or "").strip()
            if not mc_id:
                continue
            player_zip = _resolve_replay_zip_path(str(p.get("replay_zip") or ""), project_dir)
            if player_zip is None:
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
            if out_mp4.exists() and out_mp4.stat().st_size > 0 and not force:
                p["pov_video"] = Path(to_project_rel_path(out_mp4, project_dir)).as_posix()
                pov_results.append(
                    {
                        "mc_id": mc_id,
                        "uuid": str(p.get("uuid") or ""),
                        "replay_zip": str(player_zip),
                        "output": str(out_mp4),
                        "size_bytes": out_mp4.stat().st_size,
                        "skipped": True,
                    }
                )
            else:
                need_export.append((p, player_zip, out_mp4))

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
                    launcher.cmd_start(start_ns)

                def _bridge_call(tool_name: str, tool_args: dict[str, Any]) -> Any:
                    return launcher.call_director_tool(b_path, tool_name, tool_args, timeout=180.0)

                call_fn = _bridge_call

            for p, player_zip, out_mp4 in need_export:
                mc_id = str(p.get("mc_id") or "").strip()
                res = export_player_pov_via_bridge(
                    call_tool=call_fn,
                    mc_id=mc_id,
                    uuid_str=str(p.get("uuid") or ""),
                    replay_zip=player_zip,
                    output_path=out_mp4,
                    width=width,
                    height=height,
                    fps=fps,
                    export_timeout_sec=export_timeout_sec,
                )
                p["pov_video"] = Path(to_project_rel_path(out_mp4, project_dir)).as_posix()
                pov_results.append(res)

        project.save_project_data(project_dir, proj_data)

    asr_result: dict[str, Any] = {"skipped": True}
    chosen_voice_replay = _select_voice_replay(players, explicit_replay=voice_replay, project_dir=project_dir, proj_data=proj_data)
    if not skip_asr:
        voice_dir = project_dir / "voice"
        transcript_path = (voice_dir / "transcript.json").resolve()
        script_path = (voice_dir / "script.md").resolve()

        if transcript_path.exists() and transcript_path.stat().st_size > 0 and not force:
            tr_existing = json.loads(transcript_path.read_text(encoding="utf-8"))
            if not script_path.exists():
                voice.write_chronological_script(
                    tr_existing.get("utterances") or [],
                    script_path,
                    replay=str(tr_existing.get("replay") or ""),
                )
            asr_result = {
                "skipped": True,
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
                manifest, manifest_path = voice.run_extract_core(
                    replay_path=chosen_voice_replay,
                    output_dir=voice_dir,
                    project_path=proj_path,
                    split_segments=True,
                )
                tr = voice.run_transcribe_core(
                    manifest_path=manifest_path,
                    output_path=transcript_path,
                    project_path=proj_path,
                    backend=asr_backend,
                    model=asr_model,
                    language=asr_language,
                    extra_hotwords=extra_hotwords,
                    config_path=config_path,
                    script_out=script_path,
                )
                asr_result = {
                    "skipped": False,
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

    # Ensure timeline.json exists and links transcript.json (preserving existing shots)
    tl_path = project_dir / "timeline.json"
    tl_data = video.load_timeline(tl_path) if tl_path.exists() else video.default_timeline_data(width=width, height=height, fps=fps)
    if chosen_voice_replay is not None and not tl_data.get("replay"):
        tl_data["replay"] = str(chosen_voice_replay)
    if (project_dir / "voice" / "transcript.json").exists():
        tl_data["transcript"] = to_project_rel_path(project_dir / "voice" / "transcript.json", project_dir)
    save_json(tl_path, tl_data)

    return {
        "ok": True,
        "project_dir": str(project_dir),
        "pov_exports": pov_results,
        "asr": asr_result,
        "timeline": str(tl_path),
        "next_hint": (
            "前置准备完成！请阅读 voice/script.md 结合各玩家已导出的 renders/pov_<mc_id>.mp4 "
            "纵观整局剧情与动态分队轮次，先写出剪辑大纲和脚本，再按需切段（POV 直接切片，仅自由视角回到 Flashback 运镜导出）。"
        ),
    }


def cmd_prepare(args: argparse.Namespace) -> None:
    res = run_prepare_project(
        project_dir=Path(args.project_dir),
        skip_pov=args.skip_pov,
        skip_asr=args.skip_asr,
        force=args.force,
        auto_start_mc=not args.no_auto_start_mc,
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
        help="一键前期准备：自动导出全员真实玩家视角 POV（全开 HUD）+ 全员分人语音按时间顺序本地 ASR 转录与脚本生成",
    )
    p.add_argument("project_dir", nargs="?", default=".", help="剪辑项目目录（默认当前目录）")
    p.add_argument("--skip-pov", action="store_true", help="跳过玩家视角 POV 导出，仅执行语音提取与 ASR")
    p.add_argument("--skip-asr", action="store_true", help="跳过语音提取与 ASR，仅导出全员玩家视角 POV")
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
