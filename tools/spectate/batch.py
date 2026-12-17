"""Export a list of tick ranges from each player's original synchronized replay."""

import argparse
import json
import subprocess
import time
import zipfile
from pathlib import Path

from capture import director, export, open_replay, players

from minecut.config import load_binary_paths
from minecut.proxies import staged_path


def wait_idle(timeout):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        state = director("status")["state"]
        if state != "exporting":
            return state
        time.sleep(0.5)
    raise TimeoutError("Waiting for Flashback to finish")


def valid(path, frames, fps=60, *, extra_frame=False):
    if not path.is_file():
        return False
    _, ffprobe = load_binary_paths(project_dir=Path.cwd())
    probe = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,width,height,nb_frames,r_frame_rate",
            "-of",
            "json",
            path,
        ],
        capture_output=True,
        check=False,
    )
    if probe.returncode:
        return False
    streams = json.loads(probe.stdout)["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    count = str(video.get("nb_frames", ""))
    return (
        video.get("width") == 1920
        and video.get("height") == 1080
        and video.get("r_frame_rate") == f"{fps}/1"
        and count.isdecimal()
        and frames <= int(count) <= frames + int(extra_frame)
        and any(s["codec_type"] == "audio" for s in streams)
    )


def capture_group(owner, shots):
    pending = []
    for shot in shots:
        target = Path(shot["file"]).resolve()
        if not target.is_relative_to(Path("renders").resolve()) or target.suffix.lower() != ".mp4":
            raise ValueError(f"Expected an MP4 under renders: {target}")
        start = shot["offset"]
        end = shot["end"] + 8
        if target.exists():
            if not valid(target, (end - start) * 3):
                raise ValueError(f"Check existing export: {target}")
        else:
            pending.append((shot, target, start, end))
    if not pending:
        return
    if wait_idle(120) == "replay":
        director("close_replay")
    for _ in range(60):
        if director("status")["state"] == "menu":
            break
        time.sleep(0.25)
    else:
        raise TimeoutError("Still closing the previous replay")
    with zipfile.ZipFile(players()[owner]["replay_zip"]) as archive:
        total = json.loads(archive.read("metadata.json"))["total_ticks"]
    open_replay(owner)
    if director("status")["replay"]["total_ticks"] != total:
        raise RuntimeError(f"Wrong replay for {owner}")
    for shot, target, start, end in sorted(pending, key=lambda item: item[2]):
        if not 0 <= start < end <= total:
            raise ValueError((start, end, total))
        options = shot.get("custom_score", False)
        with staged_path(target) as pending_file:
            name = str(pending_file.relative_to(Path("renders").resolve()).with_suffix(""))
            if options:
                saved = director("get_visuals")
            try:
                export(
                    shot["name"],
                    start,
                    end,
                    name,
                    chat=False,
                    camera=shot.get("camera"),
                    custom_score=options,
                )
                time.sleep(0.7)
                wait_idle(180)
            finally:
                if options and wait_idle(180) == "replay":
                    keys = [
                        "showChat",
                        "showBossBar",
                        "showTitleText",
                        "showScoreboard",
                        "showActionBar",
                        "showHotbar",
                    ]
                    director("set_visuals", values={key: saved[key] for key in keys})
            for _ in range(20):
                if pending_file.is_file():
                    break
                time.sleep(0.25)
            if not valid(pending_file, (end - start) * 3):
                raise ValueError(f"Missing or incomplete export: {target}")
            pending_file.replace(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=Path)
    parser.add_argument("names", nargs="+")
    parser.add_argument("--reference", required=True, help="Replay for free cameras")
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf8"))
    for name in args.names:
        shots = [s for s in plan if s["name"] == name]
        capture_group(args.reference if name == "free" else name, shots)
    print("Exports verified")
