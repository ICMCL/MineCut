"""Local FFmpeg timeline and clip editing engine for MineCut."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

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


def escape_ffmpeg_filter_path(p: Path) -> str:
    s = str(p.resolve()).replace("\\", "/")
    return s.replace(":", r"\:").replace("'", r"\'")


def badge_overlay_expr(position: str, margin_x: int = 32, margin_y: int = 24) -> str:
    pos = (position or "top-center").lower()
    if pos == "top-left":
        return f"x={margin_x}:y={margin_y}"
    if pos == "top-right":
        return f"x=W-w-{margin_x}:y={margin_y}"
    return f"x=(W-w)/2:y={margin_y}"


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
) -> dict[str, Any]:
    info = probe_media(src)
    cmd = [ffmpeg, "-y"]
    if in_sec is not None and in_sec > 0:
        cmd += ["-ss", f"{in_sec:.4f}"]
    if out_sec is not None:
        start = in_sec or 0.0
        dur = out_sec - start
        if dur <= 0:
            raise ValueError(f"片段 {src.name} 的 out_sec ({out_sec}) 必须大于 in_sec ({start})")
        cmd += ["-t", f"{dur:.4f}"]
    cmd += ["-i", str(src)]

    has_badge = bool(badge_path and badge_path.exists())
    if has_badge:
        cmd += ["-i", str(badge_path)]

    v_filters = [
        f"scale={width}:{height}:force_original_aspect_ratio=decrease",
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black",
        f"fps={fps}",
        "setsar=1",
    ]
    if abs(speed - 1.0) > 1e-4:
        v_filters.append(f"setpts=PTS/{speed:.6f}")

    if info["has_audio"]:
        a_filters = ["aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"]
        if abs(speed - 1.0) > 1e-4:
            a_filters.append(build_atempo_chain(speed))
        if has_badge:
            ov = badge_overlay_expr(badge_position, margin_y=badge_margin_y)
            fc = f"[0:v]{','.join(v_filters)}[base];[base][1:v]overlay={ov}:format=auto[vout]"
            cmd += ["-filter_complex", fc, "-map", "[vout]", "-map", "0:a:0", "-af", ",".join(a_filters)]
        else:
            cmd += ["-vf", ",".join(v_filters), "-af", ",".join(a_filters)]
    else:
        null_idx = 2 if has_badge else 1
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        if has_badge:
            ov = badge_overlay_expr(badge_position, margin_y=badge_margin_y)
            fc = f"[0:v]{','.join(v_filters)}[base];[base][1:v]overlay={ov}:format=auto[vout]"
            cmd += ["-filter_complex", fc, "-map", "[vout]", "-map", f"{null_idx}:a:0", "-shortest"]
        else:
            cmd += ["-map", "0:v:0", "-map", f"{null_idx}:a:0", "-shortest", "-vf", ",".join(v_filters)]

    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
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
            "pov_player": shots[0].get("pov_player", ""),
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
                "pov_player": shots[idx].get("pov_player", ""),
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
                "pov_player": str(shot.get("pov_player") or ""),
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
    """Auto-resolve pre-exported full POV video (`renders/pov_<mc_id>.mp4`) from project.json or renders/."""
    p, _ = _find_player_in_project(base_dir, pov_player)
    if p:
        pv = str(p.get("pov_video") or "").strip()
        if pv:
            cand = resolve_rel_path(pv, base_dir)
            if cand.exists():
                return cand
        mc_id = str(p.get("mc_id") or "").strip()
        if mc_id:
            cand2 = base_dir / "renders" / f"pov_{safe_filename(mc_id)}.mp4"
            if cand2.exists():
                return cand2
    cand3 = base_dir / "renders" / f"pov_{safe_filename(pov_player)}.mp4"
    return cand3 if cand3.exists() else None


def compute_timeline_segments(timeline_path: Path, *, use_cached_layout: bool = True) -> list[dict[str, Any]]:
    """Compute shot timeline intervals (from cached layout or exact clip probing)."""
    if not timeline_path.exists():
        return []
    try:
        data = json.loads(timeline_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if use_cached_layout and isinstance(data.get("last_render_layout"), list) and data["last_render_layout"]:
        return data["last_render_layout"]
    shots = data.get("shots") or []
    if not shots:
        return []
    base_dir = timeline_path.parent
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
    p = resolve_project_file(args.project, "timeline.json")
    base_dir = p.parent
    data = load_timeline(p)
    if any(s["id"] == args.id for s in data["shots"]):
        raise MineCutError(f"shot id 已存在: {args.id}", hint="请改用 mcut timeline replace-shot 更新该镜头，或使用新的 --id。")

    used_auto_pov = False
    if args.file:
        file_resolved = resolve_rel_path(args.file, base_dir)
    elif args.view_type == "pov" and args.pov_player:
        auto_pov = _lookup_pov_video_for_player(base_dir, args.pov_player)
        if auto_pov is None:
            raise MineCutError(
                f"未找到玩家 {args.pov_player} 预先导出的完整视角视频（renders/pov_<mc_id>.mp4）",
                hint="请先执行 mcut prepare 导出全员玩家视角，或通过 --file 显式指定素材路径。",
            )
        file_resolved = auto_pov.resolve()
        used_auto_pov = True
    else:
        raise MineCutError("必须指定 --file，或在 --view-type pov 时指定已预导出视角的 --pov-player。")

    if not args.allow_missing:
        if not file_resolved.exists():
            raise MineCutError(
                f"镜头素材文件不存在: {file_resolved}",
                hint="玩家视角应先通过 mcut prepare 导出整局 renders/pov_<mc_id>.mp4；上帝视角请在 Flashback 导出到 renders/<shot_id>.mp4。",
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
    if replay_start is None and args.start_tick is not None:
        replay_start = round(float(args.start_tick) / TICKS_PER_SEC, 3)
    elif replay_start is None and (used_auto_pov or file_resolved.name.lower().startswith("pov_")):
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
        "replay_offset_sec": args.replay_offset,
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

    if args.file is not None:
        file_resolved = resolve_rel_path(args.file, base_dir)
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

    utterances = load_subtitle_entries(tr_path)
    layout = compute_timeline_segments(p, use_cached_layout=False)
    mapped = remap_transcript_to_timeline(utterances, shots, layout)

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

    out_path = resolve_output_path(args.output, base_dir)
    # Preserve previously assigned per-line colors AND text edits (including default white lines)
    if out_path.exists() and not args.no_preserve_colors:
        try:
            prev_entries = load_subtitle_entries(out_path)
            by_src_id: dict[str, dict[str, Any]] = {}
            by_sig: dict[tuple[str, str], dict[str, Any]] = {}
            for pe in prev_entries:
                sid = str(pe.get("source_id") or "").strip()
                if sid:
                    by_src_id[sid] = pe
                col = str(pe.get("color") or "").strip()
                sig = (str(pe.get("speaker") or "").strip().lower(), str(pe.get("text") or "").strip())
                if col and sig[1]:
                    by_sig[sig] = pe
            for item in mapped:
                src_id = str(item.get("source_id") or "")
                prev = by_src_id.get(src_id) if src_id else None
                if prev is None:
                    prev = by_sig.get(
                        (str(item.get("speaker") or "").strip().lower(), str(item.get("text") or "").strip())
                    )
                if prev:
                    if not item.get("color") and prev.get("color"):
                        item["color"] = str(prev["color"])
                    if src_id and str(prev.get("text") or "").strip():
                        item["text"] = str(prev["text"]).strip()
        except Exception:
            pass

    payload = {
        "timeline": to_project_rel_path(p, base_dir),
        "transcript": to_project_rel_path(tr_path, base_dir),
        "subtitles": mapped,
    }
    save_json(out_path, payload)

    if args.bind:
        data["subtitles"] = to_project_rel_path(out_path, base_dir)
        save_json(p, data)

    missing_color = sum(1 for item in mapped if not str(item.get("color") or "").strip())
    print(
        json.dumps(
            {
                "ok": True,
                "output": str(out_path),
                "rel_output": to_project_rel_path(out_path, base_dir),
                "subtitle_count": len(mapped),
                "missing_color_count": missing_color,
                "bound_to_timeline": bool(args.bind),
                "next_hint": "请为 subtitles.json 中每句话填入显式 color（如 \"#E53935\"），可顺手校对文案，再运行 mcut timeline render --subtitles <文件>。",
            },
            ensure_ascii=False,
            indent=2,
        )
    )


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


def cmd_timeline_render(args: argparse.Namespace) -> None:
    p = resolve_project_file(args.project, "timeline.json")
    base_dir = p.parent
    ffmpeg, _ = load_binary_paths(project_dir=base_dir)
    data = load_timeline(p)
    shots = data.get("shots", [])
    if not shots:
        raise MineCutError("时间轴中还没有任何 shot", hint="请先通过 mcut timeline add-shot 添加至少一个镜头。")

    width = int(data.get("width") or 1920)
    height = int(data.get("height") or 1080)
    fps = float(data.get("fps") or 60)
    out = resolve_output_path(args.output, base_dir)

    norm_cache_dir = base_dir / "cache" / "norm"
    norm_cache_dir.mkdir(parents=True, exist_ok=True)

    norm_clips: list[tuple[Path, float, str, float]] = []
    durations: list[float] = []
    cache_hits = 0

    for s in shots:
        src = resolve_rel_path(s["file"], base_dir)
        if not src.exists():
            raise MineCutError(f"镜头 {s['id']} 的素材文件不存在: {src}")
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

        cache_key = _compute_norm_cache_key(
            src=src,
            width=width,
            height=height,
            fps=fps,
            in_sec=in_sec,
            out_sec=out_sec,
            speed=speed,
            badge_path=badge_p,
            badge_position=badge_pos,
            badge_margin_y=24,
        )
        cached_dst = norm_cache_dir / f"{safe_filename(str(s['id']), 'shot')}_{cache_key}.mp4"
        if cached_dst.exists() and cached_dst.stat().st_size > 0 and not args.no_cache:
            info = probe_media(cached_dst, project_dir=base_dir)
            cache_hits += 1
        else:
            tmp_dst = norm_cache_dir / f".tmp_{safe_filename(str(s['id']), 'shot')}_{cache_key}.mp4"
            info = normalize_clip(
                ffmpeg=ffmpeg,
                src=src,
                dst=tmp_dst,
                width=width,
                height=height,
                fps=fps,
                in_sec=in_sec,
                out_sec=out_sec,
                speed=speed,
                badge_path=badge_p,
                badge_position=badge_pos,
            )
            tmp_dst.replace(cached_dst)

        dur = float(info["duration_sec"])
        durations.append(dur)
        norm_clips.append((cached_dst, dur, str(s.get("transition") or "cut"), float(s.get("transition_duration") or 0.3)))

    layout = compute_shot_layout(shots, durations)

    # Subtitle resolution:
    # 1. Explicit per-line subtitles (.json with per-line colors, or pre-built .ass)
    # 2. Fallback: remap full-replay voice/transcript.json onto edited shots
    sub_arg = args.subtitles or data.get("subtitles") or data.get("subtitles_ass") or ""
    tr_arg = args.transcript or data.get("transcript") or ""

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
                if entries:
                    sub_ass_path = tmp_dir / "per_line.ass"
                    ass_res = generate_ass_from_entries(
                        entries=entries,
                        output_path=sub_ass_path,
                        project_path=proj_arg,
                        width=width,
                        height=height,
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
            has_replay_ts = any(s.get("replay_start_sec") is not None or s.get("start_tick") is not None for s in shots)
            if has_replay_ts:
                mapped_entries = remap_transcript_to_timeline(utterances, shots, layout)
                subtitle_mode = "transcript_remapped"
            else:
                mapped_entries = utterances
                subtitle_mode = "transcript_direct"
            if mapped_entries:
                sub_ass_path = tmp_dir / "remapped.ass"
                ass_res = generate_ass_from_entries(
                    entries=mapped_entries,
                    output_path=sub_ass_path,
                    project_path=proj_arg,
                    width=width,
                    height=height,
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
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(stitched, out)

    data["last_render_layout"] = layout
    save_json(p, data)

    print(
        json.dumps(
            {
                "ok": True,
                "rendered": probe_media(out, project_dir=base_dir),
                "shot_count": len(shots),
                "norm_cache_hits": cache_hits,
                "subtitle_mode": subtitle_mode,
                "subtitle_dialogues": remapped_count,
                "subtitle_missing_color_count": missing_color_count,
                "layout": layout,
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
    t_add.add_argument("--file", default="", help="镜头素材路径（POV 视角若已通过 mcut prepare 导出可省略，自动关联 renders/pov_<mc_id>.mp4）")
    t_add.add_argument("--scene", default="")
    t_add.add_argument("--view-type", choices=["pov", "god"], default="pov", help="pov=玩家视角 / god=上帝视角")
    t_add.add_argument("--pov-player", default="", help="玩家视角对应的玩家 MC ID 或昵称（省略 --file 时自动匹配预导出 renders/pov_<mc_id>.mp4）")
    t_add.add_argument("--badge", default="", help="显式装配的顶部铭牌 PNG 路径（先通过 mcut badge render --player ... --color \"#HEX\" 生成；上帝视角留空）")
    t_add.add_argument("--badge-position", choices=["top-center", "top-left", "top-right"], default="top-center")
    t_add.add_argument("--start-tick", type=int, default=None, help="该镜头在录制包中的起始 tick（用于字幕精准重映射）")
    t_add.add_argument("--end-tick", type=int, default=None, help="该镜头在录制包中的结束 tick")
    t_add.add_argument("--replay-start", type=float, default=None, help="该镜头在录制包中的起始秒数（可选，整局 POV 导出默认 0.0）")
    t_add.add_argument("--replay-offset", type=float, default=0.0, help="多玩家录制包相对主语音包的时间偏移秒数")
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
