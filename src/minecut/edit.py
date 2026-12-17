"""Compile source-time storyboards and validate edits before encoding."""

from __future__ import annotations

import argparse
import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any, Callable

from . import badges, camera, rushes, video, voice
from .config import MineCutError, resolve_project_file, safe_filename, to_project_rel_path
from .proxies import save_record, validate_clip


def source_start(shot: dict[str, Any]) -> float:
    base = shot.get("replay_start_sec")
    if base is None:
        base = (shot.get("start_tick") or 0) / voice.TICKS_PER_SEC
    return round(base + (shot.get("in_sec") or 0) + (shot.get("replay_offset_sec") or 0), 6)


def _master(root: Path, name: str) -> str:
    path = video._lookup_pov_video_for_player(root, name)
    if not path:
        raise MineCutError(f"{name} 没有可用的完整 POV，请先 mcut prepare")
    return to_project_rel_path(path, root)


def _badge(root: Path, name: str, color: str) -> str:
    player, _ = video._find_player_in_project(root, name)
    if not player:
        raise MineCutError(f"玩家不存在: {name}")
    nickname = (player.get("names") or [name])[0]
    avatar = root / player.get("avatar_path", "")
    stamp = avatar.stat().st_mtime_ns if avatar.is_file() else 0
    key = hashlib.sha256(f"{nickname}:{stamp}".encode()).hexdigest()[:10]
    out = f"badges/badge_{safe_filename(name)}_{color[1:]}_{key}.png"
    if not (root / out).is_file():
        badges.render_from_options(argparse.Namespace(
            player=name, project=str(root / "project.json"), color=color, output=out,
            mc_id="", nickname="", uuid="", skin_url="", replay="", cache_dir="", avatar="",
            refresh=False, force=False, avatar_size=64, font_size=0, outline_width=6,
            style="outline", font="",
        ))
    return out


def switch(root: Path, shot: dict[str, Any], name: str, badge: str | None = None,
           sync: dict[str, float | None] | None = None) -> None:
    if shot.get("view_type") == "animation" and shot.get("replay_start_sec") is None:
        raise MineCutError(f"{shot['id']}: 独立动画缺少回放时间，请先在分镜中指定 from 和 to")
    player, _ = video._find_player_in_project(root, name)
    if not player:
        raise MineCutError(f"玩家不存在: {name}")
    name = player["mc_id"]
    mapping = rushes.offsets(root) if sync is None else sync
    delta = rushes.offset_for(mapping, name) if mapping else 0.0
    start = source_start(shot)
    end = shot.get("out_sec")
    if end is None:
        end = video.probe_media(root / shot["file"], project_dir=root)["duration_sec"]
    duration = end - (shot.get("in_sec") or 0)
    local = round(start - delta, 6)
    if local < 0 or duration <= 0:
        raise MineCutError(f"{shot['id']}: {name} 无法覆盖该时间段")
    master = _master(root, name)
    color = shot.get("colors", {}).get(name)
    if badge is None:
        if not color and (shot.get("badge") or shot.get("colors")):
            raise MineCutError(f"{name} 缺少本阶段颜色，请补充配色或传 --badge")
        badge = _badge(root, name, color) if color else ""
    if badge and not (root / badge).is_file():
        raise MineCutError(f"铭牌不存在: {badge}")
    shot.pop("quad", None)
    shot.pop("clip_player", None)
    shot.pop("land_on", None)
    shot.pop("lift_from", None)
    shot.update(view_type="pov", pov_player=name, file=master, badge=badge,
                in_sec=local, out_sec=round(local + duration, 6), replay_start_sec=0,
                replay_offset_sec=delta, start_tick=None, end_tick=None)


def _colors(plan: dict[str, Any], phase: str) -> dict[str, str]:
    phases = plan.get("phases", {})
    if phase and phase not in phases:
        raise MineCutError(f"未定义阶段: {phase}")
    spec = phases.get(phase, {})
    colors = dict(spec.get("colors", {}))
    for team, members in spec.get("teams", {}).items():
        if team not in plan.get("palette", {}):
            raise MineCutError(f"未定义队色: {team}")
        for member in members:
            if member in colors:
                raise MineCutError(f"{phase}: {member} 重复指定了队色")
            colors[member] = plan["palette"][team]
    return {name: badges.normalize_hex_color(c) for name, c in colors.items()}


def _excerpt(spec: dict[str, Any]) -> dict[str, Any]:
    """The time of frame zero on the reference clock, including any pre-roll."""
    if not spec.get("file") or "origin" not in spec:
        raise MineCutError("局部素材需要 file 和 origin（文件起点的全局秒数）")
    raw = str(spec["origin"]).strip()
    origin = -rushes.seconds(raw[1:]) if raw.startswith("-") else rushes.seconds(raw)
    return {"file": spec["file"], "origin": origin}


def _quad(root: Path, spec: dict[str, Any], colors: dict[str, str],
          sync: dict[str, float | None]) -> dict[str, Any]:
    views = []
    if not isinstance(spec["quad"], list) or len(spec["quad"]) != 4:
        raise MineCutError(f"{spec['id']}: quad 需要四个视角，按左上、右上、左下、右下排列")
    for item in spec["quad"]:
        if isinstance(item, str):
            player = item
            view = {"file": _master(root, player), "origin": rushes.offset_for(sync, player), "master": True}
        elif isinstance(item, dict) and item.get("file") and item.get("player"):
            player = item["player"]
            view = _excerpt(item)
        else:
            raise MineCutError(f"{spec['id']}: quad 每格需填玩家 ID 或 player、file、origin")
        if player not in colors:
            raise MineCutError(f"{spec['id']}: 未指定 {player} 本阶段颜色")
        view.update(player=player, color=colors[player], badge=_badge(root, player, colors[player]))
        views.append(view)
    names = [v["player"] for v in views]
    enter, exit_player = spec.get("enter"), spec.get("exit")
    if len(set(names)) != 4 or enter not in names or exit_player not in names:
        raise MineCutError(f"{spec['id']}: 四屏需四名不同玩家，enter、exit 指向其中的玩家")
    return {"views": views, "enter": enter, "exit": exit_player}


def cmd_build(args: argparse.Namespace) -> None:
    import yaml

    root = Path.cwd()
    path = root / "timeline.json"
    data = video.load_timeline(path)
    if data.get("shots") and not data.get("storyboard") and not args.replace:
        raise MineCutError("现有手工时间轴非空，确认替换请加 --replace")
    # BaseLoader keeps MC IDs like 'No' and sexagesimal time strings intact.
    plan = yaml.load(Path(args.plan).read_text(encoding="utf-8-sig"), Loader=yaml.BaseLoader)
    if not isinstance(plan, dict) or not plan.get("scenes"):
        raise MineCutError("分镜缺少 scenes")
    lines = {u["id"]: u for u in rushes.transcript(root, data)}
    sync = rushes.offsets(root)
    routes = None
    shots = []
    overrides = plan.get("subtitle_overrides", {})
    for sid in overrides:
        if sid not in lines:
            raise MineCutError(f"字幕覆盖找不到原始台词: {sid}")
    for scene in plan["scenes"]:
        for spec in scene["shots"]:
            sources = [kind for kind in ("pov", "file", "animation", "quad", "camera") if spec.get(kind)]
            if len(sources) != 1:
                raise MineCutError(f"{spec['id']}: 请指定 pov、file、animation、quad、camera 中的一种")
            kind = sources[0]
            if kind == "camera":
                if routes is None:
                    compiled = rushes.read_json(root / plan.get("camera_plan", camera.DEFAULT_PLAN))
                    camera.validate_plan(root, compiled, sync)
                    routes = {row["key"]: row for row in compiled["cameras"]}
                spec = camera.storyboard_shot(spec, routes, lines)
                kind = "file"
            if kind != "file" and any(k in spec for k in ("origin", "player", "land_on", "lift_from")):
                raise MineCutError(f"{spec['id']}: origin、player、lift_from 和 land_on 只用于 file 素材")
            if spec.get("player") and (spec.get("land_on") or spec.get("lift_from")):
                raise MineCutError(f"{spec['id']}: 局部 POV 用 player，运镜用 lift_from 和 land_on")
            standalone = kind == "animation" and "from" not in spec and "to" not in spec
            if standalone:
                if spec.get("audio") and spec["audio"] != "pov" and not isinstance(spec["audio"], dict):
                    raise MineCutError(f"{spec['id']}: 使用玩家原声时请指定 from 和 to")
                start = 0
                end = video.probe_media(root / spec["animation"], project_dir=root)["duration_sec"]
            else:
                if "from" not in spec or "to" not in spec:
                    raise MineCutError(f"{spec['id']}: 请同时指定 from 和 to")
                start = rushes.seconds(spec["from"], lines)
                end = rushes.seconds(spec["to"], lines)
            colors = _colors(plan, spec.get("phase", scene.get("phase", "")))
            shot = {
                "id": spec["id"], "scene": scene["id"], "note": spec.get("note", ""),
                "in_sec": start, "out_sec": end, "replay_start_sec": 0.0,
                "speed": float(spec.get("speed", 1)), "transition": spec.get("transition", "cut"),
                "transition_duration": float(spec.get("transition_duration", 0.3)),
                "colors": colors, "subtitle_overrides": spec.get("subtitle_overrides", {}),
            }
            if "letterbox" in spec:
                shot["letterbox"] = float(spec["letterbox"])
            if kind == "pov":
                name = spec["pov"]
                if name not in colors:
                    raise MineCutError(f"{shot['id']}: 未指定 {name} 本阶段颜色")
                switch(root, shot, name, sync=sync)
            elif kind == "quad":
                quad = _quad(root, spec, colors, sync)
                # Make the incoming view the default sound source and the trim/split clock.
                base = next(v for v in quad["views"] if v["player"] == quad["enter"])
                shot.update(quad=quad, view_type="quad", file=base["file"], replay_start_sec=base["origin"],
                            in_sec=round(start - base["origin"], 6), out_sec=round(end - base["origin"], 6))
            else:
                shot.update(file=spec[kind], view_type="god" if kind == "file" else "animation",
                            pov_player="", badge="", in_sec=0, out_sec=round(end - start, 6),
                            replay_start_sec=None if standalone else start)
                if "origin" in spec or "player" in spec:
                    origin = _excerpt(spec)["origin"]
                    shot.update(in_sec=round(start - origin, 6), out_sec=round(end - origin, 6),
                                replay_start_sec=origin)
                if spec.get("lift_from"):
                    shot["lift_from"] = spec["lift_from"]
                if spec.get("player") or spec.get("land_on"):
                    name = spec.get("player") or spec["land_on"]
                    if name not in colors:
                        raise MineCutError(f"{shot['id']}: 未指定 {name} 本阶段颜色")
                    shot.update(badge=_badge(root, name, colors[name]), badge_position="top-left")
                    if spec.get("player"):
                        shot.update(view_type="pov", clip_player=name)
                    else:
                        shot["land_on"] = name
            if "badge_position" in spec:
                if spec["badge_position"] not in ("top-left", "top-right", "top-center"):
                    raise MineCutError(f"{shot['id']}: 无效 badge_position")
                shot["badge_position"] = spec["badge_position"]
            audio = spec.get("audio") if standalone else spec.get("audio", scene.get("audio", plan.get("audio")))
            if isinstance(audio, dict):
                track = _excerpt(audio)
                shot.update(audio_file=track["file"], audio_offset_sec=track["origin"])
            elif audio and audio != "pov":
                shot.update(audio_player=audio, audio_file=_master(root, audio),
                            audio_offset_sec=rushes.offset_for(sync, audio))
            shots.append(shot)
    data.update(name=plan.get("title", data.get("name")), storyboard=args.plan,
                shots=shots, subtitle_overrides=overrides)
    data.pop("last_render_layout", None)
    if lines and not data.get("transcript"):
        data["transcript"] = "voice/transcript.json"
    report = check(root, data, check_subtitles=False)
    if report["errors"]:
        raise MineCutError("; ".join(report["errors"]))
    data["subtitles"] = "subtitles.json"
    payload = video.subtitle_payload(path, data, root / "subtitles.json", lines=list(lines.values()))
    save_record(root / "subtitles.json", payload)
    save_record(path, data)
    print(json.dumps({**report, "subtitle_count": len(payload["subtitles"]),
                      "missing_color_count": sum(not u.get("color") for u in payload["subtitles"])},
                     ensure_ascii=False, indent=2))


def _endpoint(shot: dict[str, Any], edge: str) -> str | None:
    shoulder = shot.get("land_on" if edge == "exit" else "lift_from")
    return shoulder or shot.get("quad", {}).get(edge) or shot.get("pov_player") or shot.get("clip_player")


def _check_quad(root, shot, start, end, sync, media, lookup_pov):
    quad = shot["quad"]
    views = quad["views"]
    names = {v["player"] for v in views}
    files = {(root / v["file"]).resolve() for v in views}
    if (len(views) != 4 or len(names) != 4 or len(files) != 4
            or quad["enter"] not in names or quad["exit"] not in names):
        raise MineCutError("四屏需四个不同来源和有效的 enter、exit")
    for view in views:
        player, origin = view["player"], view["origin"]
        item = media(view["file"])
        if not item["has_video"] or start < origin or end > origin + item["duration_sec"] + .001:
            raise MineCutError(f"四屏 {player} 无法覆盖全局 {start:g}–{end:g} 秒")
        if view.get("master") and (lookup_pov(root, player) != (root / view["file"]).resolve()
                                   or sync.get(player) != origin):
            raise MineCutError(f"{player} 母版或同步信息已变，请重建分镜")
        if not (root / view["badge"]).is_file():
            raise MineCutError(f"找不到 {player} 的四屏铭牌")
        if player == quad["enter"] and (shot["file"] != view["file"] or shot["replay_start_sec"] != origin):
            raise MineCutError("四屏入镜来源与时间基准不一致，请重建分镜")


def check(
    root: Path, data: dict[str, Any], *, check_subtitles: bool = True,
    probe: Callable[[Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    shots = data.get("shots") or []
    if not shots:
        errors.append("时间轴为空")
    seen: set[str] = set()
    probe_media = probe or video.cached_probe(root)
    lookup_pov = cache(video._lookup_pov_video_for_player)
    durations = []
    previous_end = None
    lines = rushes.transcript(root, data)
    sync = rushes.offsets(root) if data.get("storyboard") else {}

    @cache
    def media(raw: str) -> dict[str, Any]:
        path = (root / raw).resolve()
        validate_clip(path)
        if not path.is_file():
            raise MineCutError(f"素材不存在: {raw}")
        return probe_media(path)

    for index, shot in enumerate(shots):
        sid = shot.get("id")
        if not sid or sid in seen:
            errors.append(f"镜头 ID 为空或重复: {sid}")
        seen.add(sid)
        try:
            info = media(shot["file"])
            first = float(shot.get("in_sec") or 0)
            last = float(shot["out_sec"] if shot.get("out_sec") is not None else info["duration_sec"])
            speed = float(shot.get("speed", 1))
            if not info["has_video"] or not 0 <= first < last <= info["duration_sec"] + 0.001:
                errors.append(f"{sid}: 无视频流或切片越界 [{first}, {last}] / {info['duration_sec']}s")
                continue
            if not 0.05 <= speed <= 100:
                errors.append(f"{sid}: 无效速度 {speed}")
                continue
            duration = (last - first) / speed
            durations.append(duration)
            if "letterbox" in shot:
                ratio = float(shot["letterbox"])
                if not data["width"] / data["height"] < ratio <= data["width"] / 2:
                    errors.append(f"{sid}: letterbox 需大于画幅宽高比并保留可见画面")
            target_fps = data.get("fps", 60)
            if speed < 1 and info.get("fps") and info["fps"] * speed < target_fps - .1:
                warnings.append(f"{sid}: 慢放后仅有 {info['fps'] * speed:g} 个不同源帧/秒，"
                                f"流畅播放建议以 {target_fps / speed:g} fps 补拍")
            if duration < 0.25:
                warnings.append(f"{sid}: 镜头过短 ({duration:.3f}s)")
            name = shot.get("pov_player")
            if name:
                master = lookup_pov(root, name)
                if (master or data.get("storyboard")) and master != (root / shot["file"]).resolve():
                    errors.append(f"{sid}: 素材不属于 {name}")
                if sync and rushes.offset_for(sync, name) != shot.get("replay_offset_sec"):
                    errors.append(f"{sid}: 同步信息已变，请重建分镜")
                if not shot.get("badge"):
                    warnings.append(f"{sid}: 缺少 POV 铭牌")
            if shot.get("badge") and not (root / shot["badge"]).is_file():
                errors.append(f"{sid}: 找不到铭牌")
            start = source_start(shot)
            end = start + last - first
            if shot.get("view_type") == "quad":
                _check_quad(root, shot, start, end, sync, media, lookup_pov)
            if shot.get("audio_file"):
                audio = media(shot["audio_file"])
                if shot.get("audio_player") and lookup_pov(root, shot["audio_player"]) != (root / shot["audio_file"]).resolve():
                    errors.append(f"{sid}: 音轨不属于已导入的原生视角")
                offset = shot["audio_offset_sec"]
                if sync and shot.get("audio_player") and offset != rushes.offset_for(sync, shot["audio_player"]):
                    errors.append(f"{sid}: 声音同步信息已变化")
                if not audio["has_audio"] or start < offset or end - offset > audio["duration_sec"] + 0.001:
                    errors.append(f"{sid}: 指定音轨无法覆盖该区间")
            if shot.get("view_type") == "animation" and shot.get("replay_start_sec") is None:
                previous_end = None
                continue
            if previous_end is not None and start < previous_end - 0.05:
                warnings.append(f"{sid}: 源时间回退 {previous_end - start:.2f}s")
            previous_end = end
            if index + 1 < len(shots) and shot.get("transition", "cut") == "cut":
                upcoming = shots[index + 1]
                departing, arriving = _endpoint(shot, "exit"), _endpoint(upcoming, "enter")
                if departing and arriving and departing != arriving and shot.get("scene") == upcoming.get("scene"):
                    warnings.append(f"{sid} → {upcoming.get('id')}: 同场景直接切换 {departing} → {arriving}，"
                                    "检查空间引导，可插入上帝视角或匹配四屏的 enter / exit")
                elif (departing and departing == arriving and shot.get("scene") == upcoming.get("scene")
                      and (shot.get("land_on") or upcoming.get("lift_from") or shot.get("quad") or upcoming.get("quad"))
                      and abs(source_start(upcoming) - end) > .001):
                    warnings.append(f"{sid} → {upcoming.get('id')}: {departing} 的接力时间不连续，"
                                    f"前镜结束 {end:g}s，后镜开始 {source_start(upcoming):g}s")
                # Audio running uninterrupted across a camera change keeps the whole sentence.
                if (shot.get("audio_file") and upcoming.get("audio_file") == shot["audio_file"]
                        and shot.get("audio_offset_sec") == upcoming.get("audio_offset_sec")
                        and abs(source_start(upcoming) - end) < .001):
                    continue
            for u in lines:
                if u["start"] + 0.1 < end < u["end"] - 0.1:
                    warnings.append(f"{sid}: 切点落在 {u.get('id')} 句中")
        except (MineCutError, KeyError, ValueError, TypeError) as exc:
            errors.append(f"{sid}: {exc}")
    layout = video.compute_shot_layout(shots, durations) if len(durations) == len(shots) else []
    if check_subtitles and data.get("subtitles"):
        sub = root / data["subtitles"]
        if not sub.is_file():
            errors.append(f"找不到字幕: {sub}")
        elif sub.suffix.lower() == ".json":
            doc = rushes.read_json(sub)
            if video.stale_subtitles(root, data, doc):
                errors.append("字幕已过期，请重新生成")
            active: list[float] = []
            for u in sorted(voice.load_subtitle_entries(sub), key=lambda x: x["start"]):
                active = [t for t in active if t > u["start"]]
                active.append(u["end"])
                if len(active) == 3:
                    warnings.append(f"{u['start']}s: 三句字幕重叠")
                if not u.get("color"):
                    warnings.append(f"{u.get('id')}: 未指定字幕颜色")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "shot_count": len(shots),
            "duration_sec": layout[-1]["out_end"] if layout else None}


def cmd_check(args: argparse.Namespace) -> int:
    path = resolve_project_file(args.project, "timeline.json")
    report = check(path.parent, video.load_timeline(path))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(not report["ok"])


def cmd_change(args: argparse.Namespace) -> None:
    path = Path.cwd() / "timeline.json"
    data = video.load_timeline(path)
    shots = data["shots"]

    def locate(sid: str) -> int:
        for idx, shot in enumerate(shots):
            if shot["id"] == sid:
                return idx
        raise MineCutError(f"找不到镜头 {sid}")

    idx = locate(args.id)
    shot = shots[idx]
    if args.timeline_cmd == "switch-pov":
        switch(path.parent, shot, args.player, args.badge)
    elif args.timeline_cmd == "trim":
        shot["in_sec"] = round((shot.get("in_sec") or 0) + args.start_delta, 6)
        end = shot.get("out_sec")
        if end is None:
            end = video.probe_media(shot["file"])["duration_sec"]
        shot["out_sec"] = round(end + args.end_delta, 6)
    elif args.timeline_cmd == "move":
        shots.pop(idx)
        shots.insert(locate(args.after) + 1, shot)
    else:
        copy = {**shot, "id": args.new_id}
        if args.timeline_cmd == "split":
            segment = video.compute_timeline_segments(path, use_cached_layout=False)[idx]
            at = rushes.seconds(args.at)
            if not segment["out_start"] < at < segment["out_end"]:
                raise MineCutError("切点必须在镜头内部（成片时间）")
            point = (shot.get("in_sec") or 0) + (at - segment["out_start"]) * shot.get("speed", 1)
            copy["in_sec"] = shot["out_sec"] = round(point, 6)
            copy.pop("lift_from", None)
            if shot.pop("land_on", None):
                shot.pop("badge", None)
            shot["transition"] = "cut"
        shots.insert(idx + 1, copy)
    report = check(path.parent, data, check_subtitles=False)
    if not report["ok"]:
        raise MineCutError("; ".join(report["errors"]))
    data.pop("last_render_layout", None)
    if data.get("subtitles") and data["subtitles"].lower().endswith(".json"):
        sub = path.parent / data["subtitles"]
        if not sub.exists() or not rushes.read_json(sub).get("timeline_signature"):
            raise MineCutError("无法自动重排外部字幕，请先绑定 extract-subtitles 生成的字幕")
        payload = video.subtitle_payload(path, data, sub, lines=rushes.transcript(path.parent, data))
        save_record(sub, payload)
    save_record(path, data)
    print(json.dumps(report, ensure_ascii=False))


def register(sub: argparse._SubParsersAction) -> None:
    build = sub.add_parser("build", help="从全局时间 YAML/JSON 分镜编译高清时间轴和逐句字幕")
    build.add_argument("plan", nargs="?", default="edit.yaml")
    build.add_argument("--replace", action="store_true", help="允许替换非空的手工时间轴")
    build.set_defaults(func=cmd_build)
    validate = sub.add_parser("check", help="渲染前检查素材、切点、同步和字幕")
    validate.add_argument("project", nargs="?", default="timeline.json")
    validate.set_defaults(func=cmd_check)
    for op in ("switch-pov", "trim", "split", "move", "duplicate"):
        parser = sub.add_parser(op)
        parser.add_argument("--id", required=True)
        parser.set_defaults(func=cmd_change)
        if op == "switch-pov":
            parser.add_argument("--player", required=True)
            parser.add_argument("--badge")
        elif op == "trim":
            parser.add_argument("--start-delta", type=float, default=0)
            parser.add_argument("--end-delta", type=float, default=0)
        elif op == "move":
            parser.add_argument("--after", required=True)
        else:
            parser.add_argument("--as", dest="new_id", required=True)
            if op == "split":
                parser.add_argument("--at", required=True, help="成片中的秒或 MM:SS.s")
