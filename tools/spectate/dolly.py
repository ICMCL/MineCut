"""Shoot matched, moving Flashback cameras from a JSON list of camera paths.
Paths use [seconds, eye x, eye y, eye z, yaw, pitch, roll, vertical fov].
Run from the edit directory with the reference replay already open.
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from batch import valid, wait_idle
from capture import director, export, open_replay, start

from minecut import camera, rushes
from minecut.proxies import staged_path

SCENE = "MineCut • Travelling"
VISUALS = (
    "showChat",
    "showBossBar",
    "showTitleText",
    "showScoreboard",
    "showActionBar",
    "showHotbar",
    "renderEntities",
    "renderPlayers",
    "renderNametags",
    "overrideFov",
    "overrideFovAmount",
    "overrideRoll",
    "overrideRollAmount",
)


def select_camera_scene(timeline):
    scene = next((s for s in timeline["scenes"] if s["name"] == SCENE), None)
    if scene is None:
        director("manage_scene", action="add", name=SCENE, select=True)
        for kind, name in [("CAMERA", "MineCut Camera"), ("FOV", "MineCut Lens")]:
            director("manage_track", action="add", type=kind, name=name, enabled=True)
    else:
        director("manage_scene", action="select", index=scene["index"])
    tracks = director("get_timeline", include_keyframes=False)["tracks"]
    if [(t["type"], t["name"]) for t in tracks] != [("CAMERA", "MineCut Camera"), ("FOV", "MineCut Lens")]:
        raise ValueError("Camera scene already in use")


def set_path(path):
    camera, lens = [], []
    for sec, x, y, z, yaw, pitch, roll, fov in path:
        key = {"tick": round(sec * 20), "interpolation": "SMOOTH"}
        camera.append(dict(key, position=[x, y - 1.62, z], yaw=yaw, pitch=pitch, roll=roll))
        lens.append(dict(key, fov=fov))
    for track, keys in enumerate((camera, lens)):
        response = director("set_keyframes", track=track, keyframes=keys, clear_existing=True)
        if response["total_keyframes_on_track"] != len(keys):
            raise ValueError(response)


def validate(path, frames, fps):
    # At high frame rates Flashback sometimes includes the end tick's first sample.
    if not valid(path, frames, fps, extra_frame=True):
        raise ValueError(f"Expected 1080p, {fps} fps, {frames} frames and audio: {path}")


def shoot(row):
    dest = Path(row["file"]).resolve()
    render_dir = Path("renders").resolve()
    if not dest.is_relative_to(render_dir) or dest.suffix.lower() != ".mp4":
        raise ValueError(f"Expected an MP4 under renders: {dest}")
    a, b, fps = row["start"], row["end"], row.get("fps", 60)
    frames = round((b - a) * fps / 20)
    if dest.is_file():
        validate(dest, frames, fps)
        return
    set_path(row["path"])
    with staged_path(dest) as pending:
        name = str(pending.relative_to(render_dir).with_suffix(""))
        export("free", a, b, name, fps, chat=False)
        time.sleep(0.55)
        if wait_idle(240) != "replay":
            raise ValueError("Replay closed during export")
        validate(pending, frames, fps)
        pending.replace(dest)


def batch(rows):
    if wait_idle(120) != "replay":
        raise ValueError("Open the reference replay first")
    timeline = director("get_timeline", include_keyframes=False)
    visuals = director("get_visuals")
    try:
        select_camera_scene(timeline)
        for row in rows:
            shoot(row)
    finally:
        if wait_idle(240) == "replay":
            director("manage_scene", action="select", index=timeline["scene_index"])
            director("set_visuals", values={k: visuals[k] for k in VISUALS if k in visuals})


def managed(plan, rows):
    camera.validate_plan(Path.cwd(), plan, rushes.offsets(Path.cwd()))
    player = plan["replay"]
    pending = []
    for row in rows:
        if Path(row["file"]).exists():
            shoot(row)
        else:
            pending.append(row)
    if pending:
        start()
        try:
            open_replay(player)
            if director("status")["replay"]["total_ticks"] != plan["total_ticks"]:
                raise ValueError("Wrong replay")
            batch(pending)
        finally:
            try:
                if wait_idle(240) == "replay":
                    director("close_replay")
            finally:
                subprocess.run([sys.executable, "-m", "minecut", "mc", "stop"], check=True)
    print(
        json.dumps(
            {
                "ok": True,
                "exported": len(pending),
                "reused": len(rows) - len(pending),
                "shots": [row["shot"] for row in rows],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=Path)
    parser.add_argument("keys", nargs="*")
    parser.add_argument("--managed", action="store_true")
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf8"))
    shots = plan["cameras"] if isinstance(plan, dict) else plan
    unknown = set(args.keys) - {shot["key"] for shot in shots}
    if unknown:
        parser.error(f"Unknown cameras: {sorted(unknown)}")
    selected = [shot for shot in shots if not args.keys or shot["key"] in args.keys]
    if args.managed:
        managed(plan, selected)
    else:
        batch(selected)
        print("Camera exports verified")
