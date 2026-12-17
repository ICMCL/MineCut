"""Run with MineCut's Python from the project root (Fabric, MC 26.3, Flashback 0.50).
start, open ID, probe ID TICK, export ID TICK END_TICK [NAME], close, stop.
"""
import argparse
from functools import cache
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile

import requests

from minecut import launcher
from minecut.config import resolve_effective_mc_config

queue = Path("cache/spectate").resolve()


@cache
def mc_config():
    # A cached shoot can be validated on an editing machine without Minecraft.
    return resolve_effective_mc_config(None, ".", required=True)[0]


def start():
    config = mc_config()
    if launcher.get_mc_status(None, ".")["managed_pid_running"]:
        raise RuntimeError("MineCut is already running")
    _, _, _, mods = launcher.resolve_runtime_dirs(config)
    command, _, _ = launcher.build_direct_launch_command(config, write_argfile=False)
    flashback = next(mods.glob("Flashback-0.50*.jar"))
    queue.mkdir(parents=True, exist_ok=True)
    (queue / "request").unlink(missing_ok=True)
    jar = queue / "spectate.jar"
    source = Path(__file__).with_name("Spectate.java")
    cp_arg = next(i for i, arg in enumerate(command) if arg in ("-cp", "-classpath"))
    classpath = command[cp_arg+1] + os.pathsep + str(flashback)
    subprocess.run(["javac", "-classpath", classpath, "-d", queue, source], check=True)
    with zipfile.ZipFile(jar, "w") as archive:
        archive.write(queue / "minecut/Spectate.class", "minecut/Spectate.class")
        archive.writestr("fabric.mod.json", json.dumps({
            "schemaVersion": 1, "id": "minecut_spectate", "version": "1.0.0",
            "environment": "client", "entrypoints": {"client": ["minecut.Spectate"]},
            "depends": {"minecraft": "26.3", "flashback": "0.50.x"},
        }))
    # Keep the helper and the 0.50.0 Extras workaround local to this launch.
    opts = f'"-Dfabric.addMods={jar}" "-Dminecut.queue={queue}" -Dfabric.debug.disableModIds=flashbackextras'
    env = os.environ.copy()
    env["JAVA_TOOL_OPTIONS"] = (env.get("JAVA_TOOL_OPTIONS", "") + " " + opts).strip()
    subprocess.run([sys.executable, "-m", "minecut", "mc", "start"], env=env, check=True)


def director(tool, **args):
    info = json.loads(launcher.bridge_file_path(mc_config()).read_text(encoding="utf8"))
    response = requests.post(f"http://127.0.0.1:{int(info['port'])}/call",
                             headers={"Authorization": "Bearer " + info["token"]},
                             json={"tool": tool, "args": args}, timeout=90).json()
    if not response.get("ok"):
        raise RuntimeError(response.get("error", response))
    return response["result"]


def switch(target):
    reply = queue / "reply"
    reply.unlink(missing_ok=True)
    temp = queue / "request.tmp"
    temp.write_text(target, encoding="utf8")
    temp.replace(queue / "request")
    for _ in range(100):
        time.sleep(.05)
        if reply.exists() and reply.stat().st_size:
            return reply.read_text(encoding="utf8")
    raise TimeoutError("No Spectate reply")


def players():
    project = json.loads(Path("project.json").read_text(encoding="utf-8-sig"))
    return {p["mc_id"]: p for p in project["players"]}


def open_replay(player):
    path = Path(players()[player]["replay_zip"]).resolve()
    print(director("open_replay", path=str(path)), flush=True)
    for _ in range(120):
        time.sleep(.25)
        state = director("status")
        if state["state"] == "replay" and state["replay"]["ready"]:
            director("playback", paused=True, speed=1)
            return
    raise TimeoutError(path)


def prepare(player, tick, end, chat=True):
    director("seek", tick=tick)
    # Seeking across a snapshot may span several client frames.
    for _ in range(120):
        if director("status")["replay"]["tick"] == tick:
            break
        time.sleep(.1)
    else:
        raise TimeoutError(f"Seek to {tick} did not settle")
    director("set_export_range", start_tick=tick, end_tick=end)
    target = players()[player]["uuid"] if player != "free" else "free"
    result = switch(target)
    if result != "sent":
        raise RuntimeError(result)
    for _ in range(25):
        if switch("status") == target:
            break
    else:
        raise RuntimeError("Spectate failed")
    values = {key: target != "free" for key in (
        "showChat", "showBossBar", "showTitleText", "showScoreboard", "showActionBar", "showHotbar")}
    values.update(renderEntities=True, renderPlayers=True, renderNametags=True)
    if not chat:
        values["showChat"] = False
    director("set_visuals", values=values)
    status = director("status")
    if status["replay"]["tick"] != tick:
        raise RuntimeError(status)
    return status


def export(player, tick, end, name=None, fps=60, chat=True, camera=None, custom_score=False):
    output = Path("renders", (name or f"spectate_tick{tick}_{player}") + ".mp4").resolve()
    if output.exists():
        raise FileExistsError(output)
    prepare(player, tick, end, chat)
    if custom_score:
        director("set_visuals", values={"showBossBar": False, "showScoreboard": False,
                                           "showActionBar": False, "showTitleText": False})
    if camera:
        director("set_camera", **camera)
    result = director("export_video", output=str(output), start_tick=tick, end_tick=end,
                      width=1920, height=1080, framerate=fps, no_gui=False, container="MP4",
                      record_audio=True, stereo_audio=True, codec="H264", encoder="h264_nvenc",
                      bitrate=40000000, ssaa=False)
    if not result.get("started"):
        raise RuntimeError(result)
    print(output.name, tick, end, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start","stop","open","close","probe","export","status","visuals","entities"])
    parser.add_argument("player", nargs="?")
    parser.add_argument("tick", type=int, nargs="?")
    parser.add_argument("end", type=int, nargs="?")
    parser.add_argument("name", nargs="?")
    parser.add_argument("--fps", type=int, default=60)
    args = parser.parse_args()
    if args.action == "start":
        start()
    elif args.action == "stop":
        subprocess.run([sys.executable, "-m", "minecut", "mc", "stop"], check=True)
    elif args.action == "open":
        open_replay(args.player)
    elif args.action == "probe":
        print(prepare(args.player, args.tick, args.end or args.tick + 20))
    elif args.action == "export":
        export(args.player, args.tick, args.end, args.name, args.fps)
    else:
        tool = {"close":"close_replay", "visuals":"get_visuals", "entities":"list_entities"}.get(args.action, args.action)
        print(json.dumps(director(tool), ensure_ascii=False))
