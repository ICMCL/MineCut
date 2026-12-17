"""Local FFmpeg timeline and clip editing engine for MineCut."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
from functools import cache, partial
from pathlib import Path
from typing import Any, Callable

from . import cinema
from .config import (
    MineCutError,
    load_binary_paths,
    resolve_output_path,
    resolve_project_file,
    resolve_rel_path,
    safe_filename,
    save_json,
    to_project_rel_path,
)
from .voice import TICKS_PER_SEC, generate_ass_from_entries, load_project_player_lookup, load_subtitle_entries


def run_cmd(cmd: list[str], capture: bool = False, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd is not None else None,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        msg = f"命令执行失败 (exit={proc.returncode}): {' '.join(cmd)}"
        if capture and proc.stderr:
            msg += f"\n{proc.stderr.strip()}"
        raise MineCutError(msg)
    return proc


def probe_media(path: str | Path, *, project_dir: str | Path | None = None) -> dict[str, Any]:
    _, ffprobe = load_binary_paths(project_dir=project_dir)
    p = Path(path).resolve()
    if not p.exists():
        raise FileNotFoundError(f"媒体文件不存在: {p}")

    proc = run_cmd(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(p),
        ],
        capture=True,
    )
    raw = json.loads(proc.stdout)
    fmt = raw.get("format", {})
    streams = raw.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    fps = None
    if v_stream and v_stream.get("avg_frame_rate"):
        num, _, den = v_stream["avg_frame_rate"].partition("/")
        try:
            if float(den or 1) != 0:
                fps = round(float(num) / float(den or 1), 3)
        except ValueError:
            fps = None

    return {
        "path": str(p),
        "duration_sec": round(float(fmt.get("duration", 0.0)), 3),
        "size_bytes": int(fmt.get("size", 0)),
        "bit_rate": int(fmt.get("bit_rate", 0)) if fmt.get("bit_rate") else None,
        "has_video": v_stream is not None,
        "has_audio": a_stream is not None,
        "width": v_stream.get("width") if v_stream else None,
        "height": v_stream.get("height") if v_stream else None,
        "fps": fps,
        "video_codec": v_stream.get("codec_name") if v_stream else None,
        "audio_codec": a_stream.get("codec_name") if a_stream else None,
    }


def find_drawtext_font() -> str | None:
    candidates = [
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "consola.ttf",
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
        Path("/System/Library/Fonts/Menlo.ttc"),
    ]
    for font in candidates:
        if font.exists():
            return str(font).replace("\\", "/").replace(":", "\\:")
    return None


def build_atempo_chain(factor: float) -> str:
    parts: list[str] = []
    remaining = factor
    while remaining < 0.5:
        parts.append("atempo=0.5")
        remaining /= 0.5
    while remaining > 2.0:
        parts.append("atempo=2.0")
        remaining /= 2.0
    parts.append(f"atempo={remaining:.5f}")
    return ",".join(parts)


def badge_overlay_expr(position: str, margin_x: int = 32, margin_y: int = 24) -> str:
    pos = (position or "top-center").lower()
    if pos == "top-left":
        return f"x={margin_x}:y={margin_y}"
    if pos == "top-right":
        return f"x=W-w-{margin_x}:y={margin_y}"
    return f"x=(W-w)/2:y={margin_y}"


def cached_probe(root: Path) -> Callable[[Path], dict[str, Any]]:
    """Share input metadata within one command, never across edits or renders."""
    return cache(partial(probe_media, project_dir=root))


def normalize_clip(
    ffmpeg: str,
    src: Path,
    dst: Path,
    width: int,
    height: int,
    fps: float,
    in_sec: float | None = None,
    out_sec: float | None = None,
    speed: float = 1.0,
    badge_path: Path | None = None,
    badge_position: str = "top-center",
    badge_margin_y: int = 24,
    audio_src: Path | None = None,
    audio_start: float = 0,
    draft: bool = False,
    src_has_audio: bool | None = None,
    quad: dict[str, Any] | None = None,
    letterbox: float | None = None,
    landing: bool = False,
    matte_edges: tuple[bool, bool] = (True, True),
) -> dict[str, Any]:
    cmd = [ffmpeg, "-y", "-nostdin"]
    duration = None
    if out_sec is not None:
        start = in_sec or 0.0
        dur = out_sec - start
        if dur <= 0:
            raise ValueError(f"片段 {src.name} 的 out_sec ({out_sec}) 必须大于 in_sec ({start})")
        duration = dur / speed
    if (quad or landing or letterbox is not None) and duration is None:
        raise MineCutError("四屏、落点提示或电影黑边需要明确的镜头结束时间")
    # Slow down on the source timebase before sampling at the delivery frame rate.
    # Reducing 240 fps to 60 first would discard 3 of every 4 frames in a 0.25x shot.
    filters = []
    if abs(speed - 1.0) > 1e-4:
        filters += ["settb=AVTB", f"setpts=(PTS-STARTPTS)/{speed:.8f}"]
    filters += [f"fps={fps}", f"scale={width}:{height}:force_original_aspect_ratio=decrease",
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black", "setsar=1"]
    if duration is not None and (speed != 1 or quad):
        # VFR rounding and a fractional final frame can otherwise truncate the last beat.
        filters += [f"tpad=stop_mode=clone:stop={math.ceil(1 / speed) + 1}",
                    f"trim=end_frame={max(1, round(duration * fps))}"]
    graph = ",".join(filters)
    if quad:
        graph = cinema.quad_graph(cmd, quad, graph, duration, width, height, fps, speed)
        audio_index = 2 * len(quad["views"])
    else:
        if in_sec:
            cmd += ["-ss", f"{in_sec:.6f}"]
        if duration is not None:
            cmd += ["-t", f"{dur:.6f}"]
        cmd += ["-i", str(src)]
        graph = "[0:v]" + graph
        if badge_path is not None:
            cmd += ["-i", str(badge_path)]
        audio_index = 2 if badge_path is not None else 1
    audio_filters = ["aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"]
    if audio_src:
        if out_sec is None:
            raise MineCutError("指定音轨时必须设置镜头结束时间")
        cmd += ["-ss", f"{audio_start:.6f}", "-t", f"{out_sec - (in_sec or 0):.6f}", "-i", str(audio_src)]
    else:
        if src_has_audio is None:
            src_has_audio = probe_media(src)["has_audio"]
        if src_has_audio:
            audio_index = 2 * quad["enter"] if quad else 0
        else:
            cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]

    if abs(speed - 1.0) > 1e-4:
        audio_filters.append(build_atempo_chain(speed))
        if duration is not None:
            audio_filters += ["apad", f"atrim=end_sample={round(duration * 48000)}"]

    if letterbox is not None:
        graph += cinema.letterbox_graph(width, height, fps, duration, letterbox, matte_edges)
    if badge_path is not None and not quad:
        overlay = badge_overlay_expr(badge_position, margin_y=badge_margin_y)
        badge_filter = f"scale=iw*{height}/1080:-1" if draft else "null"
        if landing:
            # Introduce the new player's badge before the POV handoff, on the output clock.
            reveal = max(0, duration - min(1.2, duration / 2))
            overlay += f":enable='gte(t,{reveal:.6f})'"
        graph += f"[base];[1:v]{badge_filter}[badge];[base][badge]overlay={overlay}:format=auto"
    cmd += ["-filter_complex", graph + "[vout]", "-map", "[vout]"]
    cmd += ["-map", f"{audio_index}:a:0"]
    cmd += ["-af", ",".join(audio_filters)] if audio_src or src_has_audio else ["-shortest"]

    cmd += [
        "-c:v", "libx264", "-preset", "ultrafast" if draft else "veryfast", "-crf", "24" if draft else "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        str(dst),
    ]
    run_cmd(cmd, capture=True)
    return probe_media(dst)


def _compute_norm_cache_key(
    src: Path,
    width: int,
    height: int,
    fps: float,
    in_sec: float | None,
    out_sec: float | None,
    speed: float,
    badge_path: Path | None,
    badge_position: str,
    badge_margin_y: int,
    audio_src: Path | None = None,
    audio_start: float = 0,
    quad: dict[str, Any] | None = None,
    letterbox: float | None = None,
    landing: bool = False,
    matte_edges: tuple[bool, bool] = (True, True),
) -> str:
    st = src.stat()
    payload: dict[str, Any] = {
        "src": str(src.resolve()),
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "width": width,
        "height": height,
        "fps": fps,
        "in_sec": in_sec,
        "out_sec": out_sec,
        "speed": speed,
        "badge_position": badge_position,
        "badge_margin_y": badge_margin_y,
    }
    if speed != 1:
        payload["retime_before_fps"] = True
    if letterbox is not None:
        payload["letterbox"] = letterbox
        payload["matte_edges"] = matte_edges
    if landing:
        payload["landing"] = True
    if quad:
        from .proxies import fingerprint

        views = [dict(view, file=fingerprint(view["file"]), badge=fingerprint(view["badge"]))
                 for view in quad["views"]]
        payload["quad"] = dict(quad, views=views)
    if audio_src:
        ast = audio_src.stat()
        payload["audio"] = [str(audio_src), ast.st_mtime_ns, ast.st_size, audio_start]
    if badge_path and badge_path.exists():
        bst = badge_path.stat()
        payload["badge"] = str(badge_path.resolve())
        payload["badge_mtime_ns"] = bst.st_mtime_ns
        payload["badge_size"] = bst.st_size
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def compute_shot_layout(
    shots: list[dict[str, Any]],
    durations: list[float],
) -> list[dict[str, Any]]:
    """Compute each shot's exact [out_start, out_end] interval on the rendered timeline."""
    layout: list[dict[str, Any]] = []
    if not shots or not durations:
        return layout

    elapsed = durations[0]
    layout.append(
        {
            "id": shots[0].get("id", "shot_0"),
            "label": shots[0].get("scene") or shots[0].get("id", "shot_0"),
            "view_type": shots[0].get("view_type", "pov"),
            "pov_player": shots[0].get("pov_player") or shots[0].get("clip_player", ""),
            "note": shots[0].get("note", ""),
            "out_start": 0.0,
            "out_end": round(elapsed, 3),
            "duration": round(elapsed, 3),
            "overlap_prev": 0.0,
        }
    )

    for idx in range(1, len(shots)):
        next_dur = durations[idx]
        prev_shot = shots[idx - 1]
        trans = str(prev_shot.get("transition") or "cut").lower()
        trans_dur = float(prev_shot.get("transition_duration") or 0.3)

        if trans == "cut" or trans_dur <= 0:
            out_start = elapsed
            overlap = 0.0
            elapsed += next_dur
        else:
            d = min(trans_dur, max(0.05, elapsed * 0.4), max(0.05, next_dur * 0.4))
            out_start = max(0.0, elapsed - d)
            overlap = d
            elapsed = out_start + next_dur

        layout.append(
            {
                "id": shots[idx].get("id", f"shot_{idx}"),
                "label": shots[idx].get("scene") or shots[idx].get("id", f"shot_{idx}"),
                "view_type": shots[idx].get("view_type", "pov"),
                "pov_player": shots[idx].get("pov_player") or shots[idx].get("clip_player", ""),
                "note": shots[idx].get("note", ""),
                "out_start": round(out_start, 3),
                "out_end": round(elapsed, 3),
                "duration": round(next_dur, 3),
                "overlap_prev": round(overlap, 4),
            }
        )
    return layout


def remap_transcript_to_timeline(
    utterances: list[dict[str, Any]],
    shots: list[dict[str, Any]],
    layout: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Slice and linearly remap full-replay utterances into each edited shot's rendered timeline window.
    Preserves each utterance's own `color` if present; never infers global colors from project.json.
    """
    remapped: list[dict[str, Any]] = []
    for shot, seg in zip(shots, layout):
        base_replay_start: float | None = None
        if shot.get("replay_start_sec") is not None:
            base_replay_start = float(shot["replay_start_sec"])
        elif shot.get("start_tick") is not None:
            base_replay_start = float(shot["start_tick"]) / TICKS_PER_SEC
        if base_replay_start is None:
            continue

        replay_offset = float(shot.get("replay_offset_sec") or 0.0)
        in_sec = float(shot.get("in_sec") or 0.0)
        speed = max(0.05, float(shot.get("speed") or 1.0))
        out_start = float(seg["out_start"])
        out_dur = float(seg["duration"])

        src_start = base_replay_start + replay_offset + in_sec
        src_end = src_start + out_dur * speed

        for u in utterances:
            u_start = float(u.get("start", 0.0))
            u_end = float(u.get("end", u_start + 1.0))
            if u_end <= src_start or u_start >= src_end:
                continue
            ov_s = max(u_start, src_start)
            ov_e = min(u_end, src_end)
            orig_dur = max(0.01, u_end - u_start)
            if (ov_e - ov_s) < min(0.15, orig_dur * 0.5):
                continue
            mapped_s = out_start + (ov_s - src_start) / speed
            mapped_e = out_start + (ov_e - src_start) / speed
            if mapped_e <= mapped_s + 0.05:
                continue
            item = {
                "source_id": str(u.get("id") or ""),
                "shot_id": str(shot.get("id") or ""),
                "pov_player": str(shot.get("pov_player") or shot.get("clip_player") or ""),
                "start": round(mapped_s, 3),
                "end": round(mapped_e, 3),
                "speaker": str(u.get("speaker") or u.get("mc_id") or u.get("uuid") or ""),
                "mc_id": str(u.get("mc_id") or ""),
                "uuid": str(u.get("uuid") or ""),
                "nickname": str(u.get("nickname") or ""),
                "text": str(u.get("text") or ""),
                "color": str(u.get("color") or ""),
            }
            remapped.append(item)

    remapped.sort(key=lambda x: (float(x["start"]), float(x["end"])))
    for idx, item in enumerate(remapped, start=1):
        item["id"] = f"s{idx:04d}"
    return remapped


def stitch_normalized_clips(
    ffmpeg: str,
    clips: list[tuple[Path, float, str, float]],
    output: Path,
    *,
    fps: float = 60.0,
    subtitles_ass: Path | None = None,
) -> None:
    """
    Stitch normalized clips with unified timebase (fixing mixed cut + xfade)
    and optionally burn ASS subtitles in the SAME FFmpeg pass using a temp cwd
    so Windows special paths (apostrophes, brackets, colons) never break ass=.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    has_sub = bool(subtitles_ass and subtitles_ass.exists())

    with tempfile.TemporaryDirectory(prefix="minecut_stitch_") as stitch_tmp:
        work_dir = Path(stitch_tmp)
        sub_local_name = "subtitles.ass"
        if has_sub:
            shutil.copy2(subtitles_ass, work_dir / sub_local_name)  # type: ignore[arg-type]

        if len(clips) == 1:
            if not has_sub:
                shutil.copy2(clips[0][0], output)
                return
            run_cmd(
                [
                    ffmpeg, "-y", "-i", str(clips[0][0].resolve()),
                    "-vf", f"ass={sub_local_name}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                    "-c:a", "copy",
                    str(output.resolve()),
                ],
                capture=True,
                cwd=work_dir,
            )
            return

        all_hard_cuts = all((t or "cut").lower() == "cut" or d <= 0 for _, _, t, d in clips[:-1])
        if all_hard_cuts:
            list_file = work_dir / "concat.txt"
            lines = []
            for p, _, _, _ in clips:
                escaped = str(p.resolve()).replace("'", "'\\''")
                lines.append(f"file '{escaped}'")
            list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

            if not has_sub:
                run_cmd(
                    [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(output.resolve())],
                    capture=True,
                    cwd=work_dir,
                )
            else:
                run_cmd(
                    [
                        ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
                        "-vf", f"ass={sub_local_name}",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                        "-c:a", "copy",
                        str(output.resolve()),
                    ],
                    capture=True,
                    cwd=work_dir,
                )
            return

        cmd = [ffmpeg, "-y"]
        for p, _, _, _ in clips:
            cmd += ["-i", str(p.resolve())]

        filter_parts: list[str] = []
        # Normalize fps & timebase (AVTB) on every input upfront so cut + xfade never mismatches timebase
        for i in range(len(clips)):
            filter_parts.append(f"[{i}:v]fps={fps},settb=AVTB,setpts=PTS-STARTPTS[sv{i}]")
            filter_parts.append(f"[{i}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,asetpts=PTS-STARTPTS[sa{i}]")

        cur_v, cur_a = "[sv0]", "[sa0]"
        elapsed = clips[0][1]

        for idx in range(1, len(clips)):
            _, next_dur, _, _ = clips[idx]
            _, _, trans_type, trans_dur = clips[idx - 1]
            trans = (trans_type or "cut").lower()
            out_v, out_a = f"[v{idx}]", f"[a{idx}]"

            if trans == "cut" or trans_dur <= 0:
                filter_parts.append(f"{cur_v}[sv{idx}]concat=n=2:v=1:a=0,settb=AVTB{out_v}")
                filter_parts.append(f"{cur_a}[sa{idx}]concat=n=2:v=0:a=1{out_a}")
                elapsed += next_dur
            else:
                d = min(trans_dur, max(0.05, elapsed * 0.4), max(0.05, next_dur * 0.4))
                offset = max(0.0, elapsed - d)
                filter_parts.append(
                    f"{cur_v}[sv{idx}]xfade=transition={trans}:duration={d:.4f}:offset={offset:.4f},settb=AVTB{out_v}"
                )
                filter_parts.append(f"{cur_a}[sa{idx}]acrossfade=d={d:.4f}{out_a}")
                elapsed = offset + next_dur

            cur_v, cur_a = out_v, out_a

        if has_sub:
            filter_parts.append(f"{cur_v}ass={sub_local_name}[vfinal]")
            cur_v = "[vfinal]"

        cmd += [
            "-filter_complex", ";".join(filter_parts),
            "-map", cur_v, "-map", cur_a,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            str(output.resolve()),
        ]
        run_cmd(cmd, capture=True, cwd=work_dir)


def mix_bgm_into_video(
    ffmpeg: str,
    video_path: Path,
    bgm_path: Path,
    output: Path,
    video_volume: float = 1.0,
    bgm_volume: float = 0.25,
    fade_out: float = 1.5,
) -> None:
    v_info = probe_media(video_path)
    dur = max(v_info["duration_sec"], 0.1)
    fade_start = max(0.0, dur - fade_out)

    output.parent.mkdir(parents=True, exist_ok=True)
    bgm_chain = f"[1:a]volume={bgm_volume:.3f}"
    if fade_out > 0 and dur > fade_out:
        bgm_chain += f",afade=t=out:st={fade_start:.3f}:d={fade_out:.3f}"
    bgm_chain += "[bgm]"

    if v_info["has_audio"]:
        fc = f"[0:a]volume={video_volume:.3f}[orig];{bgm_chain};[orig][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
    else:
        fc = f"{bgm_chain};[bgm]atrim=0:{dur:.3f}[aout]"

    run_cmd(
        [
            ffmpeg, "-y", "-i", str(video_path), "-stream_loop", "-1", "-i", str(bgm_path),
            "-filter_complex", fc, "-map", "0:v:0", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
            str(output),
        ],
        capture=True,
    )


# ==================== Clip 子命令（仅保留高频实用原子工具） ====================

def cmd_probe(args: argparse.Namespace) -> None:
    print(json.dumps(probe_media(args.input), ensure_ascii=False, indent=2))


def cmd_contact_sheet(args: argparse.Namespace) -> None:
    ffmpeg, _ = load_binary_paths(project_dir=Path.cwd())
    info = probe_media(args.input, project_dir=Path.cwd())
    duration = max(info["duration_sec"], 0.1)
    fps = (args.cols * args.rows) / duration

    out = Path(args.output).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    filters = [f"fps={fps:.6f}", f"scale={args.tile_width}:-1"]
    font_escaped = find_drawtext_font()
    if font_escaped:
        filters.append(
            f"drawtext=fontfile='{font_escaped}':text='%{{pts\\:hms}}':x=8:y=8:fontsize=20:fontcolor=white:box=1:boxcolor=black@0.65"
        )
    filters.append(f"tile={args.cols}x{args.rows}")
    run_cmd([ffmpeg, "-y", "-i", str(Path(args.input).resolve()), "-vf", ",".join(filters), "-frames:v", "1", str(out)], capture=True)
    print(json.dumps({"output": str(out), "grid": f"{args.cols}x{args.rows}", "source_duration_sec": duration}, ensure_ascii=False, indent=2))


# ==================== Timeline 工程管理 ====================

def default_timeline_data(
    name: str = "timeline",
    replay: str = "",
    width: int = 1920,
    height: int = 1080,
    fps: float = 60,
    subtitles: str = "",
    transcript: str = "",
    bgm: str = "",
    bgm_volume: float = 0.25,
) -> dict[str, Any]:
    return {
        "name": name,
        "replay": replay,
        "width": width,
        "height": height,
        "fps": fps,
        "transcript": transcript,
        "subtitles": subtitles,
        "bgm": bgm,
        "bgm_volume": bgm_volume,
        "shots": [],
    }


def load_timeline(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise MineCutError(
            f"时间轴工程不存在: {path}",
            hint="请先执行 mcut init 或 mcut timeline init 创建 timeline.json。",
        )
    return json.loads(path.read_text(encoding="utf-8"))


def _find_player_in_project(base_dir: Path, pov_player: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    want = pov_player.strip().lower()
    if not want:
        return None, None
    proj_path = base_dir / "project.json"
    if not proj_path.exists():
        return None, None
    try:
        proj = json.loads(proj_path.read_text(encoding="utf-8"))
    except Exception:
        return None, None
    for p in proj.get("players", []):
        raw_names = [str(x) for x in (p.get("names") or []) if str(x).strip()]
        if not raw_names:
            raw_names = [str(p.get("nickname") or "")] + [str(a) for a in (p.get("aliases") or [])]
        keys = [str(p.get("mc_id") or ""), str(p.get("uuid") or "")] + raw_names
        if any(k.strip().lower() == want for k in keys if k.strip()):
            return p, proj
    return None, proj


def _lookup_pov_video_for_player(base_dir: Path, pov_player: str) -> Path | None:
    from .proxies import player_master

    p, _ = _find_player_in_project(base_dir, pov_player)
    return player_master(base_dir, p) if p else None


def timeline_signature(data: dict[str, Any]) -> str:
    content = [data.get(k) for k in ("shots", "replay", "transcript", "subtitle_overrides")]
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def stale_subtitles(root: Path, data: dict[str, Any], doc: Any) -> bool:
    if not isinstance(doc, dict) or not doc.get("timeline_signature"):
        return False
    if doc["timeline_signature"] != timeline_signature(data):
        return True
    if doc.get("transcript_signature"):
        source = root / doc["transcript"]
        return not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != doc["transcript_signature"]
    return False


def compute_timeline_segments(timeline_path: Path, *, use_cached_layout: bool = True) -> list[dict[str, Any]]:
    """Compute shot timeline intervals (from cached layout or exact clip probing)."""
    if not timeline_path.exists():
        return []
    try:
        data = json.loads(timeline_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if use_cached_layout and data.get("last_render_signature") == timeline_signature(data) and data.get("last_render_layout"):
        return data["last_render_layout"]
    return planned_layout(timeline_path.parent, data)


def planned_layout(base_dir: Path, data: dict[str, Any]) -> list[dict[str, Any]]:
    shots = data.get("shots") or []
    if not shots:
        return []
    durations: list[float] = []
    for s in shots:
        dur = None
        if s.get("in_sec") is not None and s.get("out_sec") is not None:
            dur = max(0.1, (float(s["out_sec"]) - float(s["in_sec"])) / max(0.05, float(s.get("speed") or 1.0)))
        else:
            src = resolve_rel_path(s["file"], base_dir)
            if src.exists() and src.stat().st_size > 0:
                try:
                    raw_dur = float(probe_media(src)["duration_sec"])
                    in_s = float(s.get("in_sec") or 0.0)
                    out_s = float(s["out_sec"]) if s.get("out_sec") is not None else raw_dur
                    dur = max(0.1, max(0.1, out_s - in_s) / max(0.05, float(s.get("speed") or 1.0)))
                except Exception:
                    dur = 3.0
            else:
                dur = 3.0
        durations.append(dur)
    return compute_shot_layout(shots, durations)


def cmd_timeline_init(args: argparse.Namespace) -> None:
    p = resolve_project_file(args.project, "timeline.json")
    base_dir = p.parent

    sub_raw = args.subtitles or ""
    tr_raw = args.transcript or ""

    if p.exists() and not args.force:
        data = load_timeline(p)
        if args.name:
            data["name"] = args.name
        if args.replay:
            data["replay"] = args.replay
        if args.width is not None:
            data["width"] = args.width
        if args.height is not None:
            data["height"] = args.height
        if args.fps is not None:
            data["fps"] = args.fps
        if sub_raw:
            data["subtitles"] = to_project_rel_path(resolve_rel_path(sub_raw, base_dir), base_dir)
        if tr_raw:
            data["transcript"] = to_project_rel_path(resolve_rel_path(tr_raw, base_dir), base_dir)
        if args.bgm:
            data["bgm"] = to_project_rel_path(resolve_rel_path(args.bgm, base_dir), base_dir)
        if args.bgm_volume is not None:
            data["bgm_volume"] = args.bgm_volume
        save_json(p, data)
        print(json.dumps({"ok": True, "updated_existing": str(p), "shots_preserved": len(data.get("shots", [])), "project": data}, ensure_ascii=False, indent=2))
        return

    data = default_timeline_data(
        name=args.name or p.stem,
        replay=args.replay or "",
        width=args.width if args.width is not None else 1920,
        height=args.height if args.height is not None else 1080,
        fps=args.fps if args.fps is not None else 60,
        subtitles=to_project_rel_path(resolve_rel_path(sub_raw, base_dir), base_dir) if sub_raw else "",
        transcript=to_project_rel_path(resolve_rel_path(tr_raw, base_dir), base_dir) if tr_raw else "",
        bgm=to_project_rel_path(resolve_rel_path(args.bgm, base_dir), base_dir) if args.bgm else "",
        bgm_volume=args.bgm_volume if args.bgm_volume is not None else 0.25,
    )
    save_json(p, data)
    print(json.dumps({"ok": True, "initialized": str(p), "project": data}, ensure_ascii=False, indent=2))


def cmd_timeline_add(args: argparse.Namespace) -> None:
    from .proxies import validate_clip

    p = resolve_project_file(args.project, "timeline.json")
    base_dir = p.parent
    data = load_timeline(p)
    if any(s["id"] == args.id for s in data["shots"]):
        raise MineCutError(f"shot id 已存在: {args.id}", hint="请改用 mcut timeline replace-shot 更新该镜头，或使用新的 --id。")

    used_auto_pov = False
    if args.file:
        file_resolved = resolve_rel_path(args.file, base_dir)
        validate_clip(file_resolved)
    elif args.view_type == "pov" and args.pov_player:
        auto_pov = _lookup_pov_video_for_player(base_dir, args.pov_player)
        if auto_pov is None:
            raise MineCutError(
                f"未找到玩家 {args.pov_player} 的有效原生视角",
                hint="请先用 mcut prepare --spectate 玩家ID=起始tick 导入已验收的旁观视频。",
            )
        file_resolved = auto_pov.resolve()
        used_auto_pov = True
    else:
        raise MineCutError("必须指定 --file，或在 --view-type pov 时指定已预导出视角的 --pov-player。")

    if not args.allow_missing:
        if not file_resolved.exists():
            raise MineCutError(
                f"镜头素材文件不存在: {file_resolved}",
                hint="玩家视角请先用 mcut prepare 导入原生旁观视频；上帝视角请在 Flashback 导出到 renders/<shot_id>.mp4。",
            )
        if file_resolved.stat().st_size == 0:
            raise MineCutError(f"镜头素材文件为空 (0 字节): {file_resolved}")

    badge_stored = ""
    if args.badge:
        badge_resolved = resolve_rel_path(args.badge, base_dir)
        if not args.allow_missing and not badge_resolved.exists():
            raise MineCutError(
                f"指定的铭牌 PNG 不存在: {badge_resolved}",
                hint="请先通过 `mcut badge render --player <玩家> --color \"#HEX\"` 按需生成铭牌，再将其路径传给 --badge。",
            )
        badge_stored = to_project_rel_path(badge_resolved, base_dir)

    replay_start = args.replay_start
    if args.start is not None or args.end is not None:
        from .rushes import offset_for, offsets, seconds

        if not used_auto_pov or any(v is not None for v in (
            args.in_sec, args.out_sec, args.start_tick, args.end_tick, args.replay_start, args.replay_offset
        )):
            raise MineCutError("--from/--to 仅用于自动关联的 POV，不能与本地时间参数混用")
        player, _ = _find_player_in_project(base_dir, args.pov_player)
        args.pov_player = player["mc_id"] if player else args.pov_player
        args.replay_offset = offset_for(offsets(base_dir), args.pov_player)
        args.in_sec = round(seconds(args.start) - args.replay_offset, 6)
        args.out_sec = round(seconds(args.end) - args.replay_offset, 6)
        duration = probe_media(file_resolved, project_dir=base_dir)["duration_sec"]
        if not 0 <= args.in_sec < args.out_sec <= duration:
            raise MineCutError(f"{args.pov_player} 无法覆盖指定的全局时间段")
    if replay_start is None and args.start_tick is not None:
        replay_start = round(float(args.start_tick) / TICKS_PER_SEC, 3)
    elif replay_start is None and (used_auto_pov or file_resolved.name.lower().startswith("native_")):
        # Full-replay POV export starts at replay t=0.0, so in_sec/out_sec directly map onto replay time
        replay_start = 0.0

    shot: dict[str, Any] = {
        "id": args.id,
        "scene": args.scene or args.id,
        "file": to_project_rel_path(file_resolved, base_dir),
        "view_type": args.view_type,
        "pov_player": args.pov_player or "",
        "badge": badge_stored,
        "badge_position": args.badge_position,
        "start_tick": args.start_tick,
        "end_tick": args.end_tick,
        "replay_start_sec": replay_start,
        "replay_offset_sec": args.replay_offset or 0.0,
        "in_sec": args.in_sec,
        "out_sec": args.out_sec,
        "speed": args.speed,
        "transition": args.transition,
        "transition_duration": args.transition_duration,
        "note": args.note or "",
    }
    if args.index is not None:
        idx = max(0, min(args.index, len(data["shots"])))
        data["shots"].insert(idx, shot)
    else:
        data["shots"].append(shot)
    save_json(p, data)
    print(json.dumps({"ok": True, "added": shot, "total_shots": len(data["shots"])}, ensure_ascii=False, indent=2))


def cmd_timeline_replace(args: argparse.Namespace) -> None:
    p = resolve_project_file(args.project, "timeline.json")
    base_dir = p.parent
    data = load_timeline(p)
    target = next((s for s in data["shots"] if s["id"] == args.id), None)
    if target is None:
        raise MineCutError(f"未找到 shot id: {args.id}")

    if target.get("quad") and (args.file or args.view_type or args.badge):
        raise MineCutError("四屏素材请在分镜中修改并重新 build，切回单人请用 switch-pov")
    if (target.get("clip_player") or target.get("land_on") or target.get("lift_from")) and (args.file or args.view_type):
        target.pop("clip_player", None)
        target.pop("land_on", None)
        target.pop("lift_from", None)
        target["badge"] = ""
    if args.pov_player and args.pov_player != target.get("pov_player") and not args.file:
        from .edit import switch

        switch(base_dir, target, args.pov_player, args.badge)
        duration = probe_media(base_dir / target["file"], project_dir=base_dir)["duration_sec"]
        first = target["in_sec"] if args.in_sec is None else args.in_sec
        last = target["out_sec"] if args.out_sec is None else args.out_sec
        if not 0 <= first < last <= duration:
            raise MineCutError(f"{args.pov_player} 无法覆盖指定的时间段")
        args.pov_player = target["pov_player"]
    elif args.pov_player and args.pov_player != target.get("pov_player") and args.badge is None:
        target["badge"] = ""
    if args.view_type == "god":
        target.update(pov_player="", badge="")
    if args.file is not None:
        from .proxies import validate_clip

        file_resolved = resolve_rel_path(args.file, base_dir)
        validate_clip(file_resolved)
        if not args.allow_missing and (not file_resolved.exists() or file_resolved.stat().st_size == 0):
            raise MineCutError(f"替换素材不存在或为空: {file_resolved}")
        target["file"] = to_project_rel_path(file_resolved, base_dir)
    if args.scene is not None:
        target["scene"] = args.scene
    if args.view_type is not None:
        target["view_type"] = args.view_type
    if args.pov_player is not None:
        target["pov_player"] = args.pov_player
    if args.badge is not None:
        if args.badge:
            badge_resolved = resolve_rel_path(args.badge, base_dir)
            if not args.allow_missing and not badge_resolved.exists():
                raise MineCutError(
                    f"指定的铭牌 PNG 不存在: {badge_resolved}",
                    hint="请先通过 `mcut badge render --player <玩家> --color \"#HEX\"` 生成铭牌。",
                )
            target["badge"] = to_project_rel_path(badge_resolved, base_dir)
        else:
            target["badge"] = ""
    if args.badge_position is not None:
        target["badge_position"] = args.badge_position
    if args.start_tick is not None:
        target["start_tick"] = args.start_tick
        if args.replay_start is None:
            target["replay_start_sec"] = round(float(args.start_tick) / TICKS_PER_SEC, 3)
    if args.end_tick is not None:
        target["end_tick"] = args.end_tick
    if args.replay_start is not None:
        target["replay_start_sec"] = args.replay_start
    if args.replay_offset is not None:
        target["replay_offset_sec"] = args.replay_offset
    if args.in_sec is not None:
        target["in_sec"] = args.in_sec
    if args.out_sec is not None:
        target["out_sec"] = args.out_sec
    if args.speed is not None:
        target["speed"] = args.speed
    if args.transition is not None:
        target["transition"] = args.transition
    if args.transition_duration is not None:
        target["transition_duration"] = args.transition_duration
    if args.note is not None:
        target["note"] = args.note

    save_json(p, data)
    print(json.dumps({"ok": True, "updated": target}, ensure_ascii=False, indent=2))


def cmd_timeline_extract_subtitles(args: argparse.Namespace) -> None:
    """
    Slice and remap full-replay `voice/transcript.json` onto the current edited `timeline.json`,
    writing a per-line `subtitles.json` so the Agent can assign an explicit `color` (and edit text)
    to every single line before passing `--subtitles subtitles.json` to `mcut timeline render`.
    """
    p = resolve_project_file(args.project, "timeline.json")
    base_dir = p.parent
    data = load_timeline(p)
    shots = data.get("shots", [])
    if not shots:
        raise MineCutError("时间轴中还没有任何 shot", hint="请先通过 mcut timeline add-shot 编排镜头。")

    tr_arg = args.transcript or data.get("transcript") or "voice/transcript.json"
    tr_path = resolve_rel_path(tr_arg, base_dir)
    if not tr_path.exists():
        raise MineCutError(
            f"转录文件不存在: {tr_path}",
            hint="请先运行 mcut prepare 生成 voice/transcript.json，或通过 --transcript 指定路径。",
        )

    out_path = resolve_output_path(args.output, base_dir)
    payload = subtitle_payload(p, data, out_path, lines=load_subtitle_entries(tr_path), transcript=tr_path,
                               preserve=not args.no_preserve_colors)
    mapped = payload["subtitles"]
    save_json(out_path, payload)
    if args.bind:
        data["subtitles"] = to_project_rel_path(out_path, base_dir)
        save_json(p, data)
    print(json.dumps({"ok": True, "output": str(out_path), "rel_output": to_project_rel_path(out_path, base_dir),
                      "subtitle_count": len(mapped), "missing_color_count": sum(not u["color"] for u in mapped),
                      "bound_to_timeline": bool(args.bind), "next_hint": "请核对台词和缺失配色，再执行 mcut timeline check。"},
                     ensure_ascii=False, indent=2))


def subtitle_payload(p: Path, data: dict[str, Any], out_path: Path, *,
                     lines: list[dict[str, Any]], preserve: bool = True,
                     transcript: Path | None = None) -> dict[str, Any]:
    from .badges import normalize_hex_color

    base_dir = p.parent
    shots = data["shots"]
    mapped = remap_transcript_to_timeline(lines, shots, planned_layout(base_dir, data))

    # Refresh display nickname from latest project.json (`names[0]`) so renaming players propagates immediately
    proj_json = base_dir / "project.json"
    if proj_json.is_file():
        by_uuid, by_key = load_project_player_lookup(proj_json)
        for item in mapped:
            uid_k = str(item.get("uuid") or "").strip().lower()
            mc_k = str(item.get("mc_id") or "").strip().lower()
            sp_k = str(item.get("speaker") or "").strip().lower()
            p_info = (by_uuid.get(uid_k) if uid_k else None) or (by_key.get(mc_k) if mc_k else None) or by_key.get(sp_k)
            if p_info and p_info.get("nickname"):
                item["nickname"] = str(p_info["nickname"])
            if p_info and not item.get("mc_id"):
                item["mc_id"] = p_info["mc_id"]

    transcript = transcript or (base_dir / data["transcript"] if data.get("transcript") else None)
    digest = hashlib.sha256(transcript.read_bytes()).hexdigest() if transcript else ""
    previous = load_subtitle_entries(out_path) if preserve and out_path.exists() else []
    by_pair = {(u.get("shot_id"), u.get("source_id")): u for u in previous if u.get("source_id")}
    unique: dict[str, dict[str, Any] | None] = {}
    for u in previous:
        sid = u.get("source_id")
        if sid:
            unique[sid] = None if sid in unique else u
    by_shot = {s["id"]: s for s in shots}
    result = []
    for item in mapped:
        shot = by_shot[item["shot_id"]]
        sid = item["source_id"]
        item["source_text"] = item["text"]
        rule = {**data.get("subtitle_overrides", {}).get(sid, {}),
                **shot.get("subtitle_overrides", {}).get(sid, {})}
        if str(rule.get("hidden", "")).lower() == "true":
            continue
        item["color"] = rule.get("color", shot.get("colors", {}).get(item["mc_id"], item["color"]))
        item["text"] = rule.get("text", item["text"])
        prev = by_pair.get((item["shot_id"], sid)) or unique.get(sid)
        if prev and (prev.get("source_text", item["text"]) != item["text"] or prev.get("speaker") != item["speaker"]):
            prev = None
        for key in ("color", "text"):
            # Generated values follow a phase/ASR change; only explicit corrections survive.
            baseline = "generated_" + key
            item[baseline] = item[key]
            if prev and key not in rule and prev.get(key) and prev[key] != prev.get(baseline):
                item[key] = prev[key]
        if item["color"]:
            item["color"] = normalize_hex_color(item["color"])
            if item["generated_color"]:
                item["generated_color"] = normalize_hex_color(item["generated_color"])
        result.append(item)
    return {
        "timeline": to_project_rel_path(p, base_dir),
        "timeline_signature": timeline_signature(data),
        "transcript": to_project_rel_path(transcript, base_dir) if transcript else "",
        "transcript_signature": digest,
        "subtitles": result,
    }


def cmd_timeline_remove(args: argparse.Namespace) -> None:
    p = resolve_project_file(args.project, "timeline.json")
    data = load_timeline(p)
    before = len(data["shots"])
    data["shots"] = [s for s in data["shots"] if s["id"] != args.id]
    if len(data["shots"]) == before:
        raise MineCutError(f"未找到 shot id: {args.id}")
    save_json(p, data)
    print(json.dumps({"ok": True, "removed": args.id, "total_shots": len(data["shots"])}, ensure_ascii=False, indent=2))


def cmd_timeline_list(args: argparse.Namespace) -> None:
    print(json.dumps(load_timeline(resolve_project_file(args.project, "timeline.json")), ensure_ascii=False, indent=2))


def register_preview(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("preview", help="代理粗剪，按镜头、场景或成片时间局部预览")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--shot")
    group.add_argument("--scene")
    group.add_argument("--from", dest="start")
    parser.add_argument("--to", dest="end")
    parser.add_argument("--context", type=float, default=0)
    parser.add_argument("-o", "--output", default="outputs/preview.mp4")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--draft", action="store_true", help="代理预览（默认）")
    parser.set_defaults(func=cmd_timeline_render, draft=True, project="timeline.json", subtitles="",
                        transcript="", bgm="", bgm_volume=None, video_volume=1.0, fade_out=0)


def _preview_range(args: argparse.Namespace, shots: list[dict[str, Any]],
                   layout: list[dict[str, Any]]) -> tuple[float, float]:
    from .rushes import seconds

    total = layout[-1]["out_end"]
    if args.start is not None or args.end is not None:
        start, end = seconds(args.start), seconds(args.end)
    elif args.shot or args.scene:
        key, value = ("id", args.shot) if args.shot else ("scene", args.scene)
        matches = [i for i, s in enumerate(shots) if s.get(key) == value]
        if not matches:
            raise MineCutError(f"找不到 {key}: {value}")
        start, end = layout[matches[0]]["out_start"], layout[matches[-1]]["out_end"]
    else:
        return 0.0, total
    if not 0 <= start < end <= total + 0.001 or not 0 <= args.context < math.inf:
        raise MineCutError(f"预览区间无效，成片总长 {total}s")
    return max(0.0, start - args.context), min(total, end + args.context)


def _window_entries(entries: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    return [{**u, "start": round(max(0, u["start"] - start), 4),
             "end": round(min(end, u["end"]) - start, 4)}
            for u in entries if u["end"] > start and u["start"] < end]


def _align_entries(entries: list[dict[str, Any]], planned: list[dict[str, Any]],
                   actual: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Proxy frame rounding accumulates over many cuts. Keep each line anchored to its own shot.
    starts = {seg["id"]: seg["out_start"] for seg in planned}
    rendered = {seg["id"]: seg for seg in actual}
    aligned = []
    for u in entries:
        seg = rendered.get(u.get("shot_id"))
        if not seg:
            continue
        delta = seg["out_start"] - starts[seg["id"]]
        start = max(seg["out_start"], round(u["start"] + delta, 4))
        end = min(seg["out_end"], round(u["end"] + delta, 4))
        if end > start:
            aligned.append({**u, "start": start, "end": end})
    return aligned


def cmd_timeline_render(args: argparse.Namespace) -> None:
    from .edit import check, source_start
    from .proxies import find_proxy, staged_path, validate_clip

    p = resolve_project_file(args.project, "timeline.json")
    base_dir = p.parent
    ffmpeg, _ = load_binary_paths(project_dir=base_dir)
    data = load_timeline(p)
    shots = data.get("shots", [])
    if not shots:
        raise MineCutError("时间轴中还没有任何 shot", hint="请先通过 mcut timeline add-shot 添加至少一个镜头。")

    draft = getattr(args, "draft", False)
    probe = cached_probe(base_dir)
    if data.get("storyboard") or any(s.get("quad") for s in shots):
        report = check(base_dir, data, probe=probe)
        if report["errors"]:
            raise MineCutError("; ".join(report["errors"]))
    sub_arg = args.subtitles or data.get("subtitles") or data.get("subtitles_ass") or ""
    tr_arg = args.transcript or data.get("transcript") or ""
    generated_json = False
    if sub_arg and Path(sub_arg).suffix.lower() == ".json":
        doc = json.loads(resolve_rel_path(sub_arg, base_dir).read_text(encoding="utf-8-sig"))
        generated_json = isinstance(doc, dict) and bool(doc.get("timeline_signature"))
        if stale_subtitles(base_dir, data, doc):
            raise MineCutError("字幕已过期，请重新执行 mcut timeline extract-subtitles 或 build")
    width = int(data.get("width") or 1920)
    height = int(data.get("height") or 1080)
    fps = float(data.get("fps") or 60)
    out = resolve_output_path(args.output, base_dir)
    sources = {resolve_rel_path(s[k], base_dir) for s in shots for k in ("file", "audio_file") if s.get(k)}
    sources.update(resolve_rel_path(v["file"], base_dir) for s in shots
                   for v in s.get("quad", {}).get("views", []))
    if out in sources:
        raise MineCutError("不能覆盖镜头源文件")
    if not data.get("storyboard"):
        for path in sources:
            validate_clip(path)
    origin = trim_start = 0.0
    trim_end = None
    matte_edges = cinema.matte_edges(shots)
    if draft:
        scale = min(1.0, 640 / width, 360 / height)
        width, height, fps = int(width * scale / 2) * 2, int(height * scale / 2) * 2, min(15, fps)
        planned = planned_layout(base_dir, data)
        start, end = _preview_range(args, shots, planned)
        if start or end < planned[-1]["out_end"]:
            if data.get("bgm") or (sub_arg and Path(sub_arg).suffix.lower() != ".json"):
                raise MineCutError("局部预览需要 JSON 字幕且不支持 BGM，请预览全片")
            indices = [i for i, seg in enumerate(planned) if seg["out_end"] > start and seg["out_start"] < end]
            origin = planned[indices[0]]["out_start"]
            trim_start, trim_end = start - origin, end - origin
            shots = [shots[i] for i in indices]

    norm_cache_dir = base_dir / "cache" / ("draft" if draft else "norm")
    norm_cache_dir.mkdir(parents=True, exist_ok=True)

    norm_clips: list[tuple[Path, float, str, float]] = []
    durations: list[float] = []
    cache_hits = 0
    proxy_hits = 0
    cache_keys = []
    proxy_for = cache(find_proxy)

    for s in shots:
        src = resolve_rel_path(s["file"], base_dir)
        if not src.exists():
            raise MineCutError(f"镜头 {s['id']} 的素材文件不存在: {src}")
        quad = None
        if s.get("quad"):
            quad = cinema.quad_inputs(base_dir, s["quad"], source_start(s), proxy_for if draft else None)
            src = quad["views"][quad["enter"]]["file"]
            proxy_hits += sum(v["proxy"] for v in quad["views"])
        elif draft and s.get("view_type") == "pov":
            proxy = proxy_for(src)
            if proxy:
                src = proxy
                proxy_hits += 1
        audio_src = resolve_rel_path(s["audio_file"], base_dir) if s.get("audio_file") else None
        audio_start = source_start(s) - s.get("audio_offset_sec", 0) if audio_src else 0.0
        if draft and audio_src:
            audio_src = proxy_for(audio_src) or audio_src
        badge_p = resolve_rel_path(s["badge"], base_dir) if s.get("badge") else None
        if badge_p is not None and not badge_p.exists():
            raise MineCutError(
                f"镜头 {s['id']} 指定的铭牌文件不存在: {badge_p}",
                hint="请先运行 `mcut badge render --player <玩家> --color \"#HEX\"` 生成铭牌 PNG。",
            )
        badge_pos = str(s.get("badge_position") or "top-center")
        in_sec = s.get("in_sec")
        out_sec = s.get("out_sec")
        speed = float(s.get("speed") or 1.0)
        if not 0.05 <= speed <= 100:
            raise MineCutError(f"{s['id']}: 无效速度 {speed}")
        margin = 8 if draft else 24
        edges = matte_edges.get(s["id"], (True, True))

        cache_key = _compute_norm_cache_key(
            src, width, height, fps, in_sec, out_sec, speed,
            badge_path=badge_p, badge_position=badge_pos, badge_margin_y=margin,
            audio_src=audio_src, audio_start=audio_start, quad=quad, letterbox=s.get("letterbox"),
            landing=bool(s.get("land_on")), matte_edges=edges,
        )
        cache_keys.append(cache_key)
        cached_dst = norm_cache_dir / f"{safe_filename(str(s['id']), 'shot')}_{cache_key}.mp4"
        if cached_dst.exists() and cached_dst.stat().st_size > 0 and not args.no_cache:
            info = probe_media(cached_dst, project_dir=base_dir)
            cache_hits += 1
        else:
            with staged_path(cached_dst) as pending:
                info = normalize_clip(
                    ffmpeg, src, pending, width, height, fps, in_sec, out_sec, speed,
                    badge_path=badge_p, badge_position=badge_pos, badge_margin_y=margin,
                    audio_src=audio_src, audio_start=audio_start, draft=draft,
                    src_has_audio=None if audio_src else probe(src)["has_audio"],
                    quad=quad, letterbox=s.get("letterbox"), landing=bool(s.get("land_on")), matte_edges=edges,
                )
                pending.replace(cached_dst)

        dur = float(info["duration_sec"])
        durations.append(dur)
        norm_clips.append((cached_dst, dur, str(s.get("transition") or "cut"), float(s.get("transition_duration") or 0.3)))

    layout = compute_shot_layout(shots, durations)

    # Subtitle resolution:
    # 1. Explicit per-line subtitles (.json with per-line colors, or pre-built .ass)
    # 2. Fallback: remap full-replay voice/transcript.json onto edited shots
    entries: list[dict[str, Any]] = []
    window_end = trim_end if trim_end is not None else layout[-1]["out_end"]

    subtitle_mode = "none"
    remapped_count = 0
    missing_color_count = 0

    with tempfile.TemporaryDirectory(prefix="minecut_render_") as tmp:
        tmp_dir = Path(tmp)
        sub_ass_path: Path | None = None
        project_json_path = base_dir / "project.json"
        proj_arg = project_json_path if project_json_path.exists() else None

        if sub_arg:
            cand_sub = resolve_rel_path(sub_arg, base_dir)
            if not cand_sub.exists():
                raise MineCutError(f"字幕文件不存在: {cand_sub}")
            if cand_sub.suffix.lower() == ".json":
                entries = load_subtitle_entries(cand_sub)
                if generated_json:
                    entries = _align_entries(entries, planned_layout(base_dir, data), layout)
                elif trim_end is not None:
                    entries = _window_entries(entries, origin, origin + layout[-1]["out_end"])
                if entries:
                    sub_ass_path = tmp_dir / "per_line.ass"
                    ass_res = generate_ass_from_entries(
                        entries=entries,
                        output_path=sub_ass_path,
                        project_path=proj_arg,
                        width=int(data.get("width") or 1920),
                        height=int(data.get("height") or 1080),
                    )
                    remapped_count = int(ass_res.get("dialogue_count", 0))
                    missing_color_count = int(ass_res.get("missing_color_count", 0))
                subtitle_mode = "per_line_json"
            else:
                sub_ass_path = cand_sub
                subtitle_mode = "static_ass"
        elif tr_arg:
            tr_path = resolve_rel_path(tr_arg, base_dir)
            if not tr_path.exists():
                raise MineCutError(f"转录文件不存在: {tr_path}")
            utterances = load_subtitle_entries(tr_path)
            has_replay_ts = any(s.get("replay_start_sec") is not None or s.get("start_tick") is not None
                                or s.get("view_type") == "animation" for s in shots)
            if has_replay_ts:
                mapped_entries = remap_transcript_to_timeline(utterances, shots, layout)
                subtitle_mode = "transcript_remapped"
            else:
                mapped_entries = _window_entries(utterances, origin, origin + layout[-1]["out_end"]) if trim_end is not None else utterances
                subtitle_mode = "transcript_direct"
            entries = mapped_entries
            if mapped_entries:
                sub_ass_path = tmp_dir / "remapped.ass"
                ass_res = generate_ass_from_entries(
                    entries=mapped_entries,
                    output_path=sub_ass_path,
                    project_path=proj_arg,
                    width=int(data.get("width") or 1920),
                    height=int(data.get("height") or 1080),
                )
                remapped_count = int(ass_res.get("dialogue_count", 0))
                missing_color_count = int(ass_res.get("missing_color_count", 0))

        stitched = tmp_dir / "stitched.mp4"
        stitch_normalized_clips(
            ffmpeg=ffmpeg,
            clips=norm_clips,
            output=stitched,
            fps=fps,
            subtitles_ass=sub_ass_path,
        )

        bgm = args.bgm or data.get("bgm")
        if bgm:
            mix_bgm_into_video(
                ffmpeg=ffmpeg,
                video_path=stitched,
                bgm_path=resolve_rel_path(bgm, base_dir),
                output=out,
                video_volume=args.video_volume,
                bgm_volume=args.bgm_volume if args.bgm_volume is not None else float(data.get("bgm_volume", 0.25)),
                fade_out=args.fade_out,
            )
        elif trim_end is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            run_cmd([ffmpeg, "-y", "-ss", str(trim_start), "-i", str(stitched),
                     "-t", str(trim_end - trim_start), "-c:v", "libx264", "-preset", "ultrafast",
                     "-c:a", "aac", str(out)], capture=True)
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(stitched, out)

    review_shots = []
    for shot, seg, key in zip(shots, layout, cache_keys):
        first = max(trim_start, seg["out_start"])
        last = min(window_end, seg["out_end"])
        if last <= first:
            continue
        speed = float(shot.get("speed") or 1)
        delta = (first - seg["out_start"]) * speed
        signature = hashlib.sha256(json.dumps([shot, key], sort_keys=True).encode()).hexdigest()
        standalone = shot.get("view_type") == "animation" and shot.get("replay_start_sec") is None
        review_shots.append({**seg, "file": shot["file"], "signature": signature, "speed": speed,
                             "in_sec": (shot.get("in_sec") or 0) + delta,
                             "source_start": None if standalone else source_start(shot) + delta,
                             "out_start": round(first - trim_start, 4), "out_end": round(last - trim_start, 4),
                             "duration": round(last - first, 4)})
    save_json(Path(str(out) + ".review.json"), {"shots": review_shots,
              "subtitles": _window_entries(entries, trim_start, window_end), "draft": draft,
              "timeline_start": origin + trim_start})
    if not draft:
        data["last_render_layout"] = layout
        data["last_render_signature"] = timeline_signature(data)
        save_json(p, data)

    print(
        json.dumps(
            {
                "ok": True,
                "rendered": probe_media(out, project_dir=base_dir),
                "shot_count": len(shots),
                "norm_cache_hits": cache_hits,
                "proxy_hits": proxy_hits,
                "subtitle_mode": subtitle_mode,
                "subtitle_dialogues": remapped_count,
                "subtitle_missing_color_count": missing_color_count,
                "layout": review_shots,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def register_clip_subcommands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_probe = sub.add_parser("probe", help="探测媒体文件信息（时长、分辨率、帧率、音视频流）")
    p_probe.add_argument("input")
    p_probe.set_defaults(func=cmd_probe)

    p_cs = sub.add_parser("contact-sheet", help="生成带时间戳的预览拼图")
    p_cs.add_argument("input")
    p_cs.add_argument("-o", "--output", required=True)
    p_cs.add_argument("--cols", type=int, default=4)
    p_cs.add_argument("--rows", type=int, default=3)
    p_cs.add_argument("--tile-width", type=int, default=480)
    p_cs.set_defaults(func=cmd_contact_sheet)


def register_timeline_subcommands(tl_sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    t_init = tl_sub.add_parser("init", help="初始化或安全更新 timeline.json 元数据（默认保留已有镜头）")
    t_init.add_argument("project", nargs="?", default="timeline.json")
    t_init.add_argument("--name", default="")
    t_init.add_argument("--replay", default="")
    t_init.add_argument("--width", type=int, default=None)
    t_init.add_argument("--height", type=int, default=None)
    t_init.add_argument("--fps", type=float, default=None)
    t_init.add_argument("--transcript", default="", help="全回放原始转录文件（如 voice/transcript.json，供 extract-subtitles 切片重映射）")
    t_init.add_argument("--subtitles", default="", help="成片逐句字幕 JSON（每句自带 color）或预生成 ASS 字幕")
    t_init.add_argument("--bgm", default="")
    t_init.add_argument("--bgm-volume", type=float, default=None)
    t_init.add_argument("--force", action="store_true", help="强制重置并清空已有镜头")
    t_init.set_defaults(func=cmd_timeline_init)

    t_add = tl_sub.add_parser("add-shot", help="添加或插入一个镜头（POV 自动关联预导出视频，铭牌通过 --badge 显式装配）")
    t_add.add_argument("project", nargs="?", default="timeline.json")
    t_add.add_argument("--id", required=True)
    t_add.add_argument("--file", default="", help="镜头素材路径（已导入原生 POV 时可省略）")
    t_add.add_argument("--scene", default="")
    t_add.add_argument("--view-type", choices=["pov", "god"], default="pov", help="pov=玩家视角 / god=上帝视角")
    t_add.add_argument("--pov-player", default="", help="玩家 MC ID 或昵称（省略 --file 时自动匹配已导入的原生母版）")
    t_add.add_argument("--badge", default="", help="显式装配的顶部铭牌 PNG 路径（先通过 mcut badge render --player ... --color \"#HEX\" 生成；上帝视角留空）")
    t_add.add_argument("--badge-position", choices=["top-center", "top-left", "top-right"], default="top-center")
    t_add.add_argument("--start-tick", type=int, default=None, help="该镜头在录制包中的起始 tick（用于字幕精准重映射）")
    t_add.add_argument("--end-tick", type=int, default=None, help="该镜头在录制包中的结束 tick")
    t_add.add_argument("--replay-start", type=float, default=None, help="该镜头在录制包中的起始秒数（可选，整局 POV 导出默认 0.0）")
    t_add.add_argument("--replay-offset", type=float, default=None, help="多玩家录制包相对主语音包的时间偏移秒数")
    t_add.add_argument("--from", dest="start", help="自动 POV 在主包时间上的切入点")
    t_add.add_argument("--to", dest="end", help="自动 POV 在主包时间上的切出点")
    t_add.add_argument("--index", type=int, default=None, help="插入位置（省略则追加到末尾）")
    t_add.add_argument("--in-sec", type=float, default=None)
    t_add.add_argument("--out-sec", type=float, default=None)
    t_add.add_argument("--speed", type=float, default=1.0)
    t_add.add_argument("--transition", default="cut")
    t_add.add_argument("--transition-duration", type=float, default=0.3)
    t_add.add_argument("--note", default="")
    t_add.add_argument("--allow-missing", action="store_true", help="允许登记尚未导出的占位素材路径")
    t_add.set_defaults(func=cmd_timeline_add)

    t_rep = tl_sub.add_parser("replace-shot", help="局部替换/修改已有镜头")
    t_rep.add_argument("project", nargs="?", default="timeline.json")
    t_rep.add_argument("--id", required=True)
    t_rep.add_argument("--file", default=None)
    t_rep.add_argument("--scene", default=None)
    t_rep.add_argument("--view-type", choices=["pov", "god"], default=None)
    t_rep.add_argument("--pov-player", default=None)
    t_rep.add_argument("--badge", default=None)
    t_rep.add_argument("--badge-position", choices=["top-center", "top-left", "top-right"], default=None)
    t_rep.add_argument("--start-tick", type=int, default=None)
    t_rep.add_argument("--end-tick", type=int, default=None)
    t_rep.add_argument("--replay-start", type=float, default=None)
    t_rep.add_argument("--replay-offset", type=float, default=None)
    t_rep.add_argument("--in-sec", type=float, default=None)
    t_rep.add_argument("--out-sec", type=float, default=None)
    t_rep.add_argument("--speed", type=float, default=None)
    t_rep.add_argument("--transition", default=None)
    t_rep.add_argument("--transition-duration", type=float, default=None)
    t_rep.add_argument("--note", default=None)
    t_rep.add_argument("--allow-missing", action="store_true")
    t_rep.set_defaults(func=cmd_timeline_replace)

    t_rm = tl_sub.add_parser("remove-shot", help="移除镜头")
    t_rm.add_argument("project", nargs="?", default="timeline.json")
    t_rm.add_argument("--id", required=True)
    t_rm.set_defaults(func=cmd_timeline_remove)

    t_ls = tl_sub.add_parser("list", help="查看当前时间轴")
    t_ls.add_argument("project", nargs="?", default="timeline.json")
    t_ls.set_defaults(func=cmd_timeline_list)

    t_sub = tl_sub.add_parser("extract-subtitles", help="按当前 timeline.json 从 transcript.json 提取重映射后的成片逐句字幕 JSON，供逐句指定颜色与校对文案")
    t_sub.add_argument("project", nargs="?", default="timeline.json")
    t_sub.add_argument("--transcript", default="", help="全回放转录文件（默认读 timeline.transcript 或 voice/transcript.json）")
    t_sub.add_argument("-o", "--output", default="subtitles.json", help="输出成片逐句字幕 JSON 路径（默认 subtitles.json）")
    t_sub.add_argument("--bind", action="store_true", help="同时将该字幕路径写入 timeline.json 的 subtitles 字段")
    t_sub.add_argument("--no-preserve-colors", action="store_true", help="忽略已有输出文件中已填好的每句颜色，全部重置为空")
    t_sub.set_defaults(func=cmd_timeline_extract_subtitles)

    t_ren = tl_sub.add_parser("render", help="按当前时间轴合成预览/成片（带单镜缓存与逐句彩色字幕烧录）")
    t_ren.add_argument("project", nargs="?", default="timeline.json")
    t_ren.add_argument("-o", "--output", required=True)
    t_ren.add_argument("--subtitles", default="", help="推荐：成片逐句字幕 JSON（每句自带 color，如 subtitles.json）或 ASS 字幕")
    t_ren.add_argument("--transcript", default="", help="备选粗剪：全回放 voice/transcript.json（自动重映射，未设 color 的句子默认白色）")
    t_ren.add_argument("--bgm", default="")
    t_ren.add_argument("--video-volume", type=float, default=1.0)
    t_ren.add_argument("--bgm-volume", type=float, default=None)
    t_ren.add_argument("--fade-out", type=float, default=1.5)
    t_ren.add_argument("--no-cache", action="store_true", help="忽略单镜归一化缓存强制重编")
    t_ren.set_defaults(func=cmd_timeline_render)
