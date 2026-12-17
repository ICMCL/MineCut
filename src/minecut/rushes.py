"""Source-time tools. Global seconds = POV-local seconds + offset."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import re
import statistics
import subprocess
import wave
from bisect import bisect_left
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from . import project, video, voice
from .config import MineCutError, load_binary_paths, resolve_rel_path, safe_filename, save_json
from .proxies import find_proxy


def seconds(value: Any, lines: dict[str, dict[str, Any]] | None = None) -> float:
    text = str(value).strip()
    anchor = re.fullmatch(r"(u\d+)\.(start|end)([+-]\d+(?:\.\d+)?)?", text)
    if anchor:
        uid, edge, adjustment = anchor.groups()
        if not lines or uid not in lines:
            raise MineCutError(f"找不到台词: {uid}")
        return round(float(lines[uid][edge]) + float(adjustment or 0), 6)
    if not re.fullmatch(r"(?:\d+:){0,2}\d+(?:\.\d+)?", text):
        raise MineCutError(f"无效时间 {text}，请用秒、MM:SS.s 或 u0001.start-1")
    result = 0.0
    for idx, n in enumerate(text.split(":")):
        if idx and float(n) >= 60:
            raise MineCutError(f"无效时间: {text}")
        result = result * 60 + float(n)
    if not math.isfinite(result):
        raise MineCutError(f"无效时间: {text}")
    return result


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def transcript(root: Path, data: dict[str, Any]) -> list[dict[str, Any]]:
    path = root / (data.get("transcript") or "voice/transcript.json")
    if not data.get("transcript") and not path.exists():
        return []
    return voice.load_subtitle_entries(path)


def _recordings(root: Path) -> dict[str, Path]:
    return {p["mc_id"]: resolve_rel_path(p["replay_zip"], root)
            for p in project.load_project(root)["players"] if p.get("replay_zip")}


def _reference(root: Path, recordings: dict[str, Path]) -> str:
    replay = video.load_timeline(root / "timeline.json").get("replay")
    if replay:
        path = resolve_rel_path(replay, root)
        for player, source in recordings.items():
            if source == path:
                return player
        if not path.is_file():
            raise MineCutError(f"主语音包不存在: {path}")
        recordings["@voice"] = path
        return "@voice"
    return next(iter(recordings))


def _stamp(path: Path) -> list[Any]:
    stat = path.stat()
    return [path.name, stat.st_size, stat.st_mtime_ns]


def _anchors(path: Path) -> dict[tuple[str, bytes], int]:
    # Only unique packets can serve as anchors. Silence and repeated audio are ambiguous.
    anchors: dict[tuple[str, bytes], int] = {}
    for speaker, packets in voice.analyze_replay(path)["voice_packets"].items():
        for tick, pcm in packets:
            if not pcm.strip(b"\0"):
                continue
            key = (speaker, hashlib.blake2b(pcm, digest_size=12).digest())
            anchors[key] = -1 if key in anchors else tick
    return {key: t for key, t in anchors.items() if t >= 0}


def _match(ref: dict[tuple[str, bytes], int], other: dict[tuple[str, bytes], int]) -> dict[str, Any]:
    matches = sorted((ref[k], ref[k] - t) for k, t in other.items() if k in ref)
    result: dict[str, Any] = {"method": "unresolved", "matches": len(matches), "offset_sec": None}
    if not matches:
        return result
    median = statistics.median(d for _, d in matches)
    good = [t for t, d in matches if abs(d - median) <= 3]
    result["agreement"] = round(len(good) / len(matches), 3)
    result["candidate_sec"] = median / voice.TICKS_PER_SEC
    if len(good) >= 5 and good[-1] - good[0] >= 20 and len(good) >= 0.95 * len(matches):
        result.update(method="pcm", offset_sec=result["candidate_sec"])
    return result


def cmd_sync(args: argparse.Namespace) -> int:
    root = Path.cwd()
    records = _recordings(root)
    if not records:
        raise MineCutError("没有独立录制包，请先 mcut init")
    ref = _reference(root, records)
    path = root / "sync.json"
    old = read_json(path) if path.exists() else {}
    stamps = {name: _stamp(p) for name, p in records.items()}
    manual = {}
    for item in args.offset:
        name, _, raw = item.partition("=")
        if name not in records or name == ref or not math.isfinite(float(raw)):
            raise MineCutError(f"无效偏移 {item}，请指定非基准玩家 MC ID，例如 Alex=8.2")
        manual[name] = float(raw)
    unchanged = old.get("reference") == ref and old.get("files", {}).get(ref) == stamps[ref]
    sources: dict[str, Any] = {ref: {"method": "reference", "offset_sec": 0}}
    anchors = None
    for name, replay in records.items():
        if name == ref:
            continue
        if name in manual:
            sources[name] = {"method": "manual", "offset_sec": manual[name]}
        elif unchanged and not args.force and old["files"].get(name) == stamps[name]:
            sources[name] = old["sources"][name]
        else:
            if anchors is None:
                anchors = _anchors(records[ref])
            sources[name] = _match(anchors, _anchors(replay))
    result = {"reference": ref, "sources": sources, "files": stamps}
    save_json(path, result)
    missing = [p for p, s in sources.items() if s["offset_sec"] is None]
    print(json.dumps({**result, "ok": not missing, "unresolved": missing,
                      "next_hint": "按共同事件校准：mcut sync --offset Alex=8（晚开录为正）" if missing else "mcut analyze"},
                     ensure_ascii=False, indent=2))
    return int(bool(missing))


def offsets(root: Path) -> dict[str, float | None]:
    records = _recordings(root)
    if not records:
        return {}
    ref = _reference(root, records)
    if len(records) == 1:
        return {name: 0.0 for name in records}
    path = root / "sync.json"
    if not path.exists():
        raise MineCutError("多录制包尚未同步，请先 mcut sync")
    sync = read_json(path)
    if sync["reference"] != ref or sync["files"] != {n: _stamp(p) for n, p in records.items()}:
        raise MineCutError("录制包或主语音源已变化，请重新 mcut sync")
    return {name: sync["sources"][name]["offset_sec"] for name in records if name != "@voice"}


def offset_for(mapping: dict[str, float | None], player: str) -> float:
    value = mapping.get(player)
    if value is None:
        raise MineCutError(f"{player} 无独立录制包或未同步", hint="mcut sync --offset 玩家ID=秒数")
    return value


def _loud_segments(root: Path, replay: str) -> list[float]:
    manifest = root / "voice" / "voice_manifest.json"
    if not manifest.exists():
        return []
    import numpy as np

    loud = []
    info = read_json(manifest)
    if replay and info.get("replay") and (root / replay).resolve() != (root / info["replay"]).resolve():
        return []
    for track in info["tracks"]:
        levels = []
        for seg in track["segments"]:
            if not seg.get("wav_path"):
                continue
            with wave.open(str(root / seg["wav_path"]), "rb") as wav:
                samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(float)
            if samples.size:
                levels.append((float(np.mean(samples ** 2)), seg["start_sec"]))
        if len(levels) >= 3:
            threshold = 4 * statistics.median(v for v, _ in levels)
            loud.extend(t for v, t in levels if v > threshold)
    return loud


def _visual_peaks(ffmpeg: str, path: Path) -> list[float]:
    """Rank visible changes, not story value. Use a tiny 2 Hz luma stream per proxy."""
    import numpy as np

    proc = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-an", "-vf",
                           "fps=2,scale=64:36,format=gray", "-f", "rawvideo", "-"], capture_output=True)
    if proc.returncode:
        raise MineCutError(f"画面扫描失败 {path}: {proc.stderr.decode(errors='replace')}")
    frames = np.frombuffer(proc.stdout, dtype=np.uint8).reshape(-1, 64 * 36)
    if len(frames) < 2:
        return []
    changes = np.mean(np.abs(np.diff(frames.astype(np.int16), axis=0)), axis=1)
    threshold = max(12.0, float(np.quantile(changes, .95)))
    peaks: list[float] = []
    for i in np.argsort(-changes):
        if changes[i] < threshold:
            break
        at = (int(i) + 1) / 2
        if all(abs(at - t) >= 6 for t in peaks):
            peaks.append(at)
    return peaks


def cmd_analyze(args: argparse.Namespace) -> None:
    root = Path.cwd()
    data = video.load_timeline(root / "timeline.json")
    lines = sorted(transcript(root, data), key=lambda u: u["start"])
    signals: list[tuple[float, str]] = [(t, "响度突增") for t in _loud_segments(root, data.get("replay", ""))]
    scanned = []
    if not args.no_visual:
        ffmpeg, _ = load_binary_paths(project_dir=root)
        for name, delta in offsets(root).items():
            master = video._lookup_pov_video_for_player(root, name)
            proxy = find_proxy(master) if master else None
            if proxy and delta is not None:
                scanned.append(name)
                signals.extend((t + delta, f"{name} 画面突变") for t in _visual_peaks(ffmpeg, proxy) if t + delta >= 0)
    if args.highlights:
        raw = read_json(Path(args.highlights))
        delta = offset_for(offsets(root), args.player) if args.player else 0
        for h in raw if isinstance(raw, list) else raw["highlights"]:
            signals.append((float(h["tick"]) / voice.TICKS_PER_SEC + delta, str(h.get("label") or "游戏事件")))
    for line in lines:
        signals.append((line["start"], ""))
    events = []
    # Keep windows short even when there is continuous speech.
    last = -math.inf
    for t, label in sorted(signals):
        if t - last > 4 or t - events[-1]["anchor"] >= 12:
            events.append({"id": f"E{len(events)+1:03d}", "anchor": t, "start": max(0, t - 3), "signals": []})
        if label:
            events[-1]["signals"].append(label)
        events[-1]["end"] = t + 3
        last = t
    starts = [u["start"] for u in lines]
    for event in events:
        group = lines[bisect_left(starts, event["start"]):bisect_left(starts, event["end"])]
        speakers = sorted({u.get("mc_id") or u.get("speaker") or "?" for u in group})
        score = len(speakers) * 3 + min(8, len(group)) + 5 * len(event["signals"])
        if any(a["end"] > b["start"] for a, b in zip(group, group[1:])):
            event["signals"].append("多人重叠" if len(speakers) > 1 else "台词重叠")
            score += 2
        event.update(score=score, speakers=speakers, utterances=[u["id"] for u in group],
                     excerpt=" / ".join(str(u.get("text", "")) for u in group)[:120])
    path = root / "events.json"
    save_json(path, {"events": events, "visual_players": scanned})
    print(json.dumps({"output": str(path), "count": len(events), "visual_players": scanned,
                      "candidates": sorted(events, key=lambda e: -e["score"])[:args.limit]}, ensure_ascii=False, indent=2))


def _frame(ffmpeg: str, path: Path, at: float) -> Image.Image:
    cmd = [ffmpeg, "-v", "error", "-ss", f"{at:.6f}", "-i", str(path), "-frames:v", "1",
           "-vf", "scale=320:180:force_original_aspect_ratio=decrease,pad=320:180:(ow-iw)/2:(oh-ih)/2",
           "-f", "image2pipe", "-c:v", "png", "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode or not proc.stdout:
        raise MineCutError(f"抽帧失败 {path} @ {at}: {proc.stderr.decode(errors='replace')}")
    return Image.open(io.BytesIO(proc.stdout)).convert("RGB")


def _cut_sheet(args: argparse.Namespace, root: Path) -> None:
    path = root / (args.video or "outputs/preview.mp4")
    snapshot = Path(str(path) + ".review.json")
    if not path.is_file() or not snapshot.is_file():
        raise MineCutError("找不到预览或其镜头快照，请先 mcut preview 或用 --video 指定已渲染的版本")
    review = read_json(snapshot)
    seg = next((s for s in review["shots"] if s["id"] == args.shot), None)
    if not seg:
        raise MineCutError(f"该版本没有镜头 {args.shot}")
    ffmpeg, _ = load_binary_paths(project_dir=root)
    info = video.probe_media(path, project_dir=root)
    step = args.step if args.step is not None else 0.1
    if not math.isfinite(step) or step <= 0:
        raise MineCutError("--step 必须为正")
    rows = []
    first, last = seg["out_start"], seg["out_end"]
    for label, cut in (("IN", first), ("OUT", last)):
        samples = [cut + i * step for i in (-3, -2, -1, 0, 1, 2)]
        rows.append((label, cut, samples))
    if args.motion:
        # Keep the full move and the fast final approach visible at different time scales.
        length = last - first
        frame = 1 / (info["fps"] or 15)
        travel = [first + length * progress for progress in (.05, .2, .4, .6, .8, .95)]
        latest = max(first, last - frame)
        approach = [min(latest, last - min(length, 1.2) * progress) for progress in (1, .8, .6, .4, .2, 0)]
        rows[1:1] = [("MOVE", first, travel), ("LAND", last, approach)]
    sheet = Image.new("RGB", (1920, len(rows) * 208), "#151622")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=16)
    times = []
    for y, (label, cut, samples) in enumerate(rows):
        row = [round(t, 6) for t in samples]
        times.append(row)
        for x, t in enumerate(row):
            left, top = x * 320, y * 208
            draw.text((left + 6, top + 4), f"{label}  {t:.3f}s  ({t - cut:+.3f})",
                      fill="#ffcb60" if x == 3 else "white", font=font)
            if 0 <= t <= info["duration_sec"] - 1 / (info["fps"] or 15):
                sheet.paste(_frame(ffmpeg, path, t), (left, top + 26))
    prefix = "motion" if args.motion else "cuts"
    output = root / (args.output or f"cache/{prefix}_{safe_filename(args.shot)}.png")
    if output.suffix.lower() != ".png":
        raise MineCutError("切点看板输出必须是 PNG")
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)
    print(json.dumps({"output": str(output), "video": str(path), "shot_id": args.shot, "times": times,
                      "dialogue": [u for u in review["subtitles"] if u.get("shot_id") == args.shot]}, ensure_ascii=False))


def cmd_inspect(args: argparse.Namespace) -> None:
    root = Path.cwd()
    if args.shot:
        _cut_sheet(args, root)
        return
    if args.video or args.cut_points or args.motion:
        raise MineCutError("请使用 --shot 指定成片镜头")
    timeline = video.load_timeline(root / "timeline.json")
    lines = transcript(root, timeline)
    if args.at is not None:
        t = seconds(args.at)
        start, end = t - args.before, t + args.after
    elif args.utterance:
        by_id = {u["id"]: u for u in lines}
        start = seconds(args.utterance + ".start", by_id) - args.before
        end = seconds(args.utterance + ".end", by_id) + args.after
    elif args.event:
        events = read_json(root / "events.json")["events"]
        event = next((e for e in events if e["id"] == args.event), None)
        if not event:
            raise MineCutError(f"找不到事件 {args.event}，请先 mcut analyze")
        start, end = event["start"], event["end"]
    else:
        start, end = seconds(args.start), seconds(args.end)
    start = max(0.0, start)
    if end <= start or not math.isfinite(end) or args.before < 0 or args.after < 0:
        raise MineCutError("请指定有效的时间范围")
    step = args.step if args.step is not None else (end - start) / 4
    if not math.isfinite(step) or step <= 0 or (end - start) / step > 11.000001:
        raise MineCutError("抽帧间隔必须为正，每行最多 12 帧，请缩小区间或增加 --step")
    times = [round(start + i * step, 6) for i in range(1 + int((end - start) / step + 1e-7))]
    sync = offsets(root)
    players = args.players or list(sync)
    if not players or len(players) * len(times) > 120:
        raise MineCutError("请用 --players 指定有录像的玩家，每张最多 120 帧")
    ffmpeg, _ = load_binary_paths(project_dir=root)
    sheet = Image.new("RGB", (320 * len(times), 208 * len(players)), "#151622")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=16)
    rows = []
    for y, name in enumerate(players):
        delta = offset_for(sync, name)
        master = video._lookup_pov_video_for_player(root, name)
        if master is None:
            raise MineCutError(f"{name} 尚无 POV，请先 mcut prepare")
        source = master if args.hd else find_proxy(master) or master
        info = video.probe_media(source, project_dir=root)
        rows.append({"player": name, "file": str(source), "offset_sec": delta})
        for x, t in enumerate(times):
            left, top = x * 320, y * 208
            draw.text((left + 6, top + 4), f"{name}   {int(t // 60):02}:{t % 60:06.3f}", font=font)
            local = t - delta
            if 0 <= local < info["duration_sec"]:
                frame_at = min(local, max(0, info["duration_sec"] - 1 / (info["fps"] or 15)))
                sheet.paste(_frame(ffmpeg, source, frame_at), (left, top + 26))
            else:
                draw.text((left + 100, top + 100), "NO FOOTAGE", fill="#aaaaaa", font=font)
    out = root / (args.output or f"cache/inspect_{start:g}_{end:g}.png")
    if out.suffix.lower() != ".png":
        raise MineCutError("看板输出必须是 PNG")
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    print(json.dumps({"output": str(out), "times": times, "rows": rows,
                      "dialogue": [u for u in lines if u["end"] > start and u["start"] <= end]}, ensure_ascii=False, indent=2))


def register(sub: argparse._SubParsersAction) -> None:
    sync = sub.add_parser("sync", help="通过同一说话人的共同 PCM 包同步 POV；晚开录为正")
    sync.add_argument("--offset", action="append", default=[], metavar="ID=SEC")
    sync.add_argument("--force", action="store_true", help="重新匹配，丢弃旧手动偏移")
    sync.set_defaults(func=cmd_sync)
    analyze = sub.add_parser("analyze", help="索引语音事件，可合并 Director 高光")
    analyze.add_argument("--highlights", help="含 tick、label 的高光 JSON 数组")
    analyze.add_argument("--player", help="高光所属录制包的玩家，默认主包")
    analyze.add_argument("--no-visual", action="store_true", help="不扫描代理画面，仅按台词、响度和传入事件分析")
    analyze.add_argument("--limit", type=int, default=12)
    analyze.set_defaults(func=cmd_analyze)
    inspect = sub.add_parser("inspect", help="以全局时间抽取同步多视角看板和台词")
    group = inspect.add_mutually_exclusive_group(required=True)
    group.add_argument("--at")
    group.add_argument("--utterance")
    group.add_argument("--event")
    group.add_argument("--shot", help="按预览快照查看镜头入点和出点")
    inspect.add_argument("--video", help="切点看板的渲染版本，默认 outputs/preview.mp4")
    inspect.add_argument("--cut-points", action="store_true", help="查看切点前后连续帧（--shot 默认行为）")
    inspect.add_argument("--motion", action="store_true", help="额外查看镜头全程及落肩前 1.2 秒的连续画面")
    group.add_argument("--from", dest="start")
    inspect.add_argument("--to", dest="end")
    inspect.add_argument("--players", nargs="+")
    inspect.add_argument("--before", type=float, default=3)
    inspect.add_argument("--after", type=float, default=3)
    inspect.add_argument("--step", type=float)
    inspect.add_argument("--hd", action="store_true")
    inspect.add_argument("-o", "--output")
    inspect.set_defaults(func=cmd_inspect)
