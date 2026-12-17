"""Render cut-only MineCut timelines with a continuous mix and NVENC.

A shot may use an excerpt from a native Spectate export. The corresponding
audio can still be indexed on the full replay clock. Pre-render available
shots with --available while the rest of a capture queue is in progress.
"""

import argparse
import hashlib
import json
import subprocess
import wave
from pathlib import Path

import numpy as np

from minecut import edit, video
from minecut.config import load_binary_paths
from minecut.proxies import staged_path
from minecut.voice import format_ass_time

folder = Path("cache/encode")
rate = 48000
ffmpeg, _ = load_binary_paths(project_dir=Path.cwd())


def read_ass(path):
    header = []
    events = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.startswith("Dialogue:"):
            header.append(line)
            continue
        fields = line.split(",", 3)

        def timestamp(value):
            h, m, s = value.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)

        events.append((timestamp(fields[1]), timestamp(fields[2]), fields[0], fields[3]))
    return "\n".join(header) + "\n", events


def local_ass(script, t0, t1):
    header, events = script
    keep = []
    for start, end, prefix, data in events:
        if end <= t0 or start >= t1:
            continue
        # Preserve the relative timing of fades and motion across camera cuts.
        keep.append(f"{prefix},{format_ass_time(start)},{format_ass_time(end)},{data}")
    return header + "\n".join(keep) + "\n" if keep else ""


def fingerprint(path):
    source = Path(path)
    stat = source.stat()
    if source.suffix == ".png":
        return hashlib.sha256(source.read_bytes()).hexdigest()
    return (str(source.resolve()), stat.st_size, stat.st_mtime_ns)


def encode(shot, start, frames, width, height, fps, script):
    badge = shot.get("badge")
    text = local_ass(script, start, start + frames / fps)
    media = [fingerprint(shot["file"])]
    if badge:
        media.append(fingerprint(badge))
    settings = [shot, media, frames, start, width, height, fps, text, Path(__file__).stat().st_mtime_ns]
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:16]
    dst = folder / f"{digest}.mp4"
    if dst.is_file():
        return dst
    offset = float(shot.get("in_sec", 0))
    speed = float(shot.get("speed", 1))
    cmd = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-ss",
        str(offset),
        "-t",
        str(frames * speed / fps),
        "-i",
        shot["file"],
    ]
    base = f"[0:v]settb=AVTB,setpts=(PTS-STARTPTS)/{speed},fps={fps},scale={width}:{height},setsar=1"
    # Round up the tail for a fractional last source frame after slow motion.
    base += ",tpad=stop_mode=clone:stop=2"
    if badge:
        cmd.extend(["-i", badge])
        pos = video.badge_overlay_expr(shot.get("badge_position", "top-left"))
        base += f"[native];[native][1:v]overlay={pos}"
    if text:
        sub = folder / f"{digest}.ass"
        with staged_path(sub) as temp_sub:
            temp_sub.write_text(text, encoding="utf-8-sig")
            temp_sub.replace(sub)
        base += f",setpts=PTS+{round(start * fps)},ass={sub.as_posix()},setpts=PTS-STARTPTS"
    cmd.extend(
        [
            "-filter_complex",
            base + "[v]",
            "-map",
            "[v]",
            "-frames:v",
            str(frames),
            "-c:v",
            "h264_nvenc",
            "-preset",
            "p4",
            "-rc",
            "vbr",
            "-cq",
            "17",
            "-b:v",
            "0",
            "-maxrate",
            "35M",
            "-bufsize",
            "40M",
            "-g",
            str(round(fps * 2)),
            "-bf",
            "2",
            "-pix_fmt",
            "yuv420p",
            "-video_track_timescale",
            str(round(fps * 1000)),
        ]
    )
    with staged_path(dst) as pending:
        subprocess.run([*cmd, str(pending)], check=True)
        result = video.probe_media(pending)
        if abs(result["duration_sec"] - frames / fps) > 0.003 or result["fps"] != fps:
            raise ValueError(f"Frame alignment failed: {shot['id']} {result}")
        pending.replace(dst)
    return dst


def samples(shot, size):
    path = shot.get("audio_file") or shot["file"]
    t = (
        edit.source_start(shot) - shot.get("audio_offset_sec", 0)
        if shot.get("audio_file")
        else shot["in_sec"]
    )
    speed = shot.get("speed", 1)
    args = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-ss",
        str(t),
        "-t",
        str(size * speed / rate),
        "-i",
        path,
        "-vn",
        "-ar",
        str(rate),
        "-ac",
        "2",
    ]
    if speed != 1:
        args += ["-af", video.build_atempo_chain(speed)]
    raw = subprocess.check_output([*args, "-f", "f32le", "-"])
    audio = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
    if len(audio) + int(rate * 0.15) < size:
        raise ValueError(f"Missing audio for {shot['id']}")
    return np.pad(audio[:size], ((0, max(0, size - len(audio))), (0, 0)))


def matched(a, b):
    return (
        a
        and b
        and a.get("audio_file")
        and a["audio_file"] == b.get("audio_file")
        and a.get("audio_offset_sec") == b.get("audio_offset_sec")
        and a.get("speed", 1) == b.get("speed", 1) == 1
        and abs(edit.source_start(a) + a["out_sec"] - a["in_sec"] - edit.source_start(b)) < 0.0001
    )


def write_audio(plan, path):
    with wave.open(str(path), "wb") as track:
        track.setparams((2, 2, rate, 0, "NONE", "not compressed"))
        last = None
        for i, (shot, size) in enumerate(plan):
            pcm = samples(shot, size)
            next_shot = plan[i + 1][0] if i + 1 < len(plan) else None
            if not matched(last, shot):
                pcm[:720] *= np.linspace(0, 1, min(720, size))[:, None]
            if not matched(shot, next_shot):
                pcm[-1440:] *= np.linspace(1, 0, min(1440, size))[:, None]
            last = shot
            track.writeframesraw(np.round(np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes())


def render(args):
    data = video.load_timeline(args.timeline)
    if data.get("bgm") or any(s.get("transition", "cut") != "cut" for s in data["shots"]):
        raise ValueError("This encoder expects cut-only timelines with pre-mixed music")
    if any(s.get("quad") or s.get("land_on") or s.get("letterbox") for s in data["shots"]):
        raise ValueError("Use mcut timeline render for quad, landing cues or letterbox effects")
    if data.get("subtitles") and Path(data["subtitles"]).suffix.lower() != ".ass":
        raise ValueError("Use mcut timeline render for JSON subtitles")
    output = Path(args.output)
    sources = {Path(s[k]).resolve() for s in data["shots"] for k in ("file", "audio_file") if s.get(k)}
    if output.resolve() in sources or output.resolve() == args.timeline.resolve():
        raise ValueError("Output would overwrite a timeline input")
    folder.mkdir(parents=True, exist_ok=True)
    fps = data["fps"]
    shots = data["shots"]
    script = read_ass(Path(data["subtitles"])) if data.get("subtitles") else ("", [])
    parts = []
    audio = []
    total = 0
    missing = []
    for i, shot in enumerate(shots):
        frames = round(fps * (shot["out_sec"] - shot["in_sec"]) / shot.get("speed", 1))
        start = total / fps
        size = round((total + frames) * rate / fps) - round(total * rate / fps)
        total += frames
        audio.append((shot, size))
        if args.only and shot["id"] not in args.only:
            continue
        if not Path(shot["file"]).is_file():
            missing.append(shot["id"])
            continue
        dst = encode(shot, start, frames, data["width"], data["height"], fps, script)
        parts.append(f"file '{dst.name}'")
        print(i, shot["id"], dst.name, flush=True)
    print("Encoded", len(parts), "missing", len(missing), "timeline frames", total, flush=True)
    if args.only or args.available:
        return
    if missing:
        raise FileNotFoundError(missing)
    report = edit.check(Path.cwd(), data)
    if report.get("errors"):
        raise ValueError(report["errors"])
    with (
        staged_path(folder / "mix.wav") as mix,
        staged_path(folder / "clips.ffconcat") as concat,
        staged_path(output) as partial,
    ):
        write_audio(audio, mix)
        concat.write_text("\n".join(parts) + "\n", encoding="utf8")
        subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                concat,
                "-i",
                mix,
                "-map",
                "0:v",
                "-map",
                "1:a",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-af",
                "volume=-1.3dB",
                "-b:a",
                "256k",
                "-metadata",
                "title=" + data["name"],
                "-movflags",
                "+faststart",
                partial,
            ],
            check=True,
        )
        info = video.probe_media(partial)
        if not info["has_audio"] or abs(info["duration_sec"] - total / fps) > 0.025:
            raise ValueError(info)
        partial.replace(output)
    print(output, info["duration_sec"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeline", type=Path, default=Path("timeline.json"))
    parser.add_argument("--available", action="store_true")
    parser.add_argument("--only", nargs="+")
    parser.add_argument("-o", "--output", default="outputs/final.mp4")
    render(parser.parse_args())
