"""Validated full-length POV media and seekable, disposable viewing copies."""

from __future__ import annotations

import json
import math
import sys
from contextlib import contextmanager, suppress
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from .config import MineCutError, save_json
from .video import run_cmd


_PROXY_FPS = 15
_PROXY_OPTIONS = [
    "-map", "0:V:0", "-map", "0:a:0?",
    "-vf", rf"fps={_PROXY_FPS},scale=min(iw\,640):min(ih\,360):force_original_aspect_ratio=decrease:force_divisible_by=2",
    "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-crf", "28", "-g", str(_PROXY_FPS),
    "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart",
]


def fingerprint(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {"path": str(path.resolve()), "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns}


@contextmanager
def staged_path(target: Path) -> Iterator[Path]:
    """Use a fresh sibling (same filesystem and extension), never an old partial export."""
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name(f".{target.stem}.{uuid4().hex}.partial{target.suffix}")
    try:
        yield pending
    finally:
        # On Windows Director can still hold a timed-out export open.
        with suppress(PermissionError):
            pending.unlink(missing_ok=True)


def sidecar(media: Path) -> Path:
    return media.with_suffix(media.suffix + ".minecut.json")


def read_record(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_record(path: Path, data: dict[str, Any]) -> None:
    with staged_path(path) as pending:
        save_json(pending, data)
        pending.replace(path)


def check_video(path: Path, ffprobe: str, expected_sec: float, *, fps: float | None = None,
                size: tuple[int, int] | None = None) -> float:
    # Probe video, not container duration: a complete audio track can mask a truncated picture.
    # Seek near the end to exercise decoding without walking an entire long recording.
    interval = f"{max(0, expected_sec - 0.25)}%{expected_sec + 0.25}" if expected_sec else "%+#10"
    result = run_cmd([
        ffprobe, "-v", "error", "-select_streams", "V:0", "-read_intervals", interval,
        "-count_frames", "-show_entries", "stream=duration,avg_frame_rate,width,height,nb_read_frames",
        "-of", "json", str(path),
    ], capture=True)
    try:
        stream = json.loads(result.stdout)["streams"][0]
        duration = float(stream["duration"])
        rate = float(Fraction(stream["avg_frame_rate"]))
        if (result.stderr or not math.isfinite(duration) or duration <= 0 or rate <= 0
                or min(stream["width"], stream["height"], int(stream["nb_read_frames"])) <= 0):
            raise ValueError(result.stderr)
    except (IndexError, KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise MineCutError(f"视频流损坏或无法读取: {path} ({exc})") from exc
    if expected_sec and abs(duration - expected_sec) > max(0.15, 1.5 / rate):
        raise MineCutError(f"视频时长不匹配: {path}（实际 {duration:g}s，预期 {expected_sec:g}s）")
    if fps is not None and not math.isclose(rate, fps, abs_tol=0.05):
        raise MineCutError(f"视频帧率不匹配: {path}（实际 {rate:g}，预期 {fps:g}）")
    if size and (stream["width"], stream["height"]) != size:
        raise MineCutError(f"视频分辨率不匹配: {path}（实际 {stream['width']}×{stream['height']}，预期 {size[0]}×{size[1]}）")
    return duration


def find_proxy(master: Path) -> Path | None:
    """Return only an unchanged, previously validated proxy of this exact master."""
    proxy = master.parent / "proxy" / master.name
    record = read_record(sidecar(proxy))
    try:
        if (record.get("settings") != _PROXY_OPTIONS or record.get("source") != fingerprint(master)
                or record.get("output") != fingerprint(proxy)):
            return None
        replay = read_record(sidecar(master))["source"]["replay"]
        return proxy if replay == fingerprint(Path(replay["path"])) else None
    except (OSError, KeyError, TypeError, ValueError):
        return None


def prepare_proxy(master: Path, duration: float, ffmpeg: str, ffprobe: str, *, force: bool) -> dict[str, Any]:
    proxy = master.parent / "proxy" / master.name
    source = fingerprint(master)
    skipped = not force and find_proxy(master) is not None
    if skipped:
        try:
            check_video(proxy, ffprobe, duration, fps=_PROXY_FPS)
        except MineCutError:
            skipped = False
    if not skipped:
        print(f"[prepare] 生成全长代理: {proxy}", file=sys.stderr, flush=True)
        with staged_path(proxy) as pending:
            run_cmd([
                ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(master),
                *_PROXY_OPTIONS, str(pending),
            ], capture=True)
            check_video(pending, ffprobe, duration, fps=_PROXY_FPS)
            if source != fingerprint(master):
                raise MineCutError(f"生成代理时高清源发生变化，请重试: {master}")
            pending.replace(proxy)
        save_record(sidecar(proxy), {"settings": _PROXY_OPTIONS, "source": source, "output": fingerprint(proxy)})
    return {"source": str(master), "output": str(proxy), "size_bytes": proxy.stat().st_size, "skipped": skipped}
