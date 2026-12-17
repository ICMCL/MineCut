"""Frame-synchronous FFmpeg effects used by both preview and final rendering."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import MineCutError


def quad_inputs(root: Path, spec: dict[str, Any], start: float, proxy_for=None) -> dict[str, Any]:
    """Resolve each angle on the replay clock. The first audio input is the incoming POV."""
    views = []
    for view in spec["views"]:
        path = (root / view["file"]).resolve()
        proxy = proxy_for(path) if proxy_for else None
        views.append(
            {
                "file": proxy or path,
                "badge": (root / view["badge"]).resolve(),
                "start": round(start - view["origin"], 6),
                "color": view["color"],
                "proxy": proxy is not None,
            }
        )
    players = [view["player"] for view in spec["views"]]
    return {"views": views, "enter": players.index(spec["enter"]), "exit": players.index(spec["exit"])}


def quad_graph(
    cmd: list[str],
    quad: dict[str, Any],
    filters: str,
    duration: float,
    width: int,
    height: int,
    fps: float,
    speed: float,
) -> str:
    """Move a 2×2 canvas about the entering and exiting corners without losing source frames."""
    incoming, outgoing = quad["enter"], quad["exit"]
    last = max(1, round(duration * fps) - 1)
    ramp = max(1, min(round(0.78 * fps), last // 3))
    focus = min(round(1.55 * fps), last // 2)
    border = max(2, round(height / 120))
    margin = max(5, round(height / 40))
    parts = []
    for i, view in enumerate(quad["views"]):
        cmd.extend(
            [
                "-ss",
                f"{view['start']:.6f}",
                "-t",
                f"{duration * speed:.6f}",
                "-i",
                str(view["file"]),
                "-i",
                str(view["badge"]),
            ]
        )
        tint = int(view["color"].lstrip("#"), 16)
        x = f"W-w-{margin}" if i % 2 else str(margin)
        parts.append(f"[{2 * i}:v]{filters}[base{i}]")
        parts.append(f"[{2 * i + 1}:v]scale=iw*{height}/900:-1[badge{i}]")
        chain = f"[base{i}][badge{i}]overlay=x={x}:y={margin},drawbox=color=black:t={border}"
        for player, condition in [(incoming, f"lt(n,{focus})"), (outgoing, f"gt(n,{last - focus})")]:
            if player == i:
                chain += f",drawbox=color=0x{tint:06X}:t={border}:enable='{condition}'"
            else:
                chain += f",drawbox=color=black@0.34:t=fill:enable='{condition}'"
        parts.append(f"{chain}[cell{i}]")

    # zoompan consumes one mosaic per output frame. At zoom 2 a single cell is pixel-for-pixel.
    zoom = f"1.5+0.5*cos(PI*clip(min(on,{last}-on)/{ramp},0,1))"
    x = f"(iw-iw/zoom)*if(lt(on,{last / 2}),{incoming % 2},{outgoing % 2})"
    y = f"(ih-ih/zoom)*if(lt(on,{last / 2}),{incoming // 2},{outgoing // 2})"
    parts.append(
        "[cell0][cell1][cell2][cell3]xstack=inputs=4:layout=0_0|w0_0|0_h0|w0_h0:shortest=1,"
        f"zoompan=z='{zoom}':x='{x}':y='{y}':d=1:s={width}x{height}:fps={fps},setsar=1"
    )
    return ";".join(parts)


def matte_edges(shots: list[dict[str, Any]]) -> dict[str, tuple[bool, bool]]:
    """Open and close once per run, including when a preview selects only its middle."""

    def joined(left, right):
        return (
            left.get("letterbox") == right.get("letterbox")
            and left.get("scene") == right.get("scene")
            and left.get("transition", "cut") == "cut"
        )

    edges = {}
    for index, shot in enumerate(shots):
        if shot.get("letterbox") is None:
            continue
        opening = index == 0 or not joined(shots[index - 1], shot)
        closing = index == len(shots) - 1 or not joined(shot, shots[index + 1])
        edges[shot["id"]] = (opening, closing)
    return edges


def letterbox_graph(
    width: int,
    height: int,
    fps: float,
    duration: float,
    ratio: float,
    edges: tuple[bool, bool] = (True, True),
) -> str:
    """Animate the mattes in output seconds, leaving the frame geometry and subtitle canvas intact."""
    if not width / height < ratio <= width / 2:
        raise MineCutError("letterbox 需大于画幅宽高比并保留可见画面")
    size = max(2, 2 * round((height - width / ratio) / 4))
    last = max(0, round(duration * fps) - 1)
    ramp = max(1, min(round(0.35 * fps), last // 3))
    opening, closing = edges
    distance_in = f"t*{fps}" if opening else str(ramp)
    distance_out = f"{last}-t*{fps}" if closing else str(ramp)
    fraction = f"(1-cos(PI*clip(min({distance_in},{distance_out})/{ramp},0,1)))/2"
    return (
        f"[picture];color=c=black:s={width}x{size}:r={fps}:d={duration:.8f},split[top][bottom];"
        f"[picture][top]overlay=shortest=1:y='h*({fraction}-1)'[upper];"
        f"[upper][bottom]overlay=shortest=1:y='H-h*{fraction}'"
    )
