"""Plan Flashback handoffs on the reference clock, before starting Minecraft."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
import zipfile
from pathlib import Path

import yaml

from . import motion, project, rushes
from .config import REPO_ROOT, MineCutError, safe_filename
from .proxies import fingerprint, save_record
from .voice import TICKS_PER_SEC

DEFAULT_PLAN = "cache/cameras.json"


def _replay(root: Path, players: list[dict], name: str) -> Path:
    path = next((p.get("replay_zip") for p in players if p["mc_id"] == name), None)
    if not path or not (root / path).is_file():
        raise MineCutError(f"{name} 缺少运镜所需的回放包")
    return root / path


def validate_plan(root: Path, plan: dict, offsets: dict) -> None:
    if not isinstance(plan, dict) or not plan.get("cameras") or not plan.get("replay"):
        raise MineCutError("缺少运镜计划，请先执行 mcut camera plan")
    player = plan["replay"]
    source = _replay(root, project.load_project(root)["players"], player)
    if fingerprint(source) != plan.get("source") or rushes.offset_for(offsets, player) != plan.get("offset"):
        raise MineCutError("回放或同步已变化，请重新执行 mcut camera plan")


def _vector(values) -> tuple[float, float, float]:
    if not isinstance(values, list) or len(values) != 3:
        raise MineCutError("eye 和 look_at 应为 [x, y, z]")
    x, y, z = map(float, values)
    if not all(map(math.isfinite, (x, y, z))):
        raise MineCutError("机位坐标必须是有限数值")
    return x, y, z


def _keyframe(point, tick, poses, previous_yaw):
    if point.get("behind"):
        if "eye" in point or "look_at" in point:
            raise MineCutError("同一关键帧请只用 behind 或 eye + look_at")
        x, y, z, yaw, pitch = poses[max(0, tick - 1), point["behind"]]
        distance = float(point.get("distance", 0.9))
        lift = float(point.get("lift", 0.4))
        if not (distance > 0 and math.isfinite(distance) and math.isfinite(lift)):
            raise MineCutError("肩后距离必须为正，距离和抬升量必须有限")
        # Look through the player's crosshair rather than down at their feet.
        angle = math.radians(yaw)
        eye = (x + distance * math.sin(angle), y + 1.62 + lift, z - distance * math.cos(angle))
        pitch = math.degrees(math.atan2(lift + 2.3 * math.tan(math.radians(pitch)), distance + 2.3))
    else:
        eye = _vector(point.get("eye"))
        target = _vector(point.get("look_at"))
        if eye == target:
            raise MineCutError("eye 和 look_at 不能重合")
        dx, dy, dz = (a - b for a, b in zip(target, eye))
        yaw = math.degrees(math.atan2(-dx, dz)) if dx or dz else previous_yaw or 0
        pitch = math.degrees(math.atan2(-dy, math.hypot(dx, dz)))
    if previous_yaw is not None:
        yaw = previous_yaw + math.remainder(yaw - previous_yaw, 360)
    roll = float(point.get("roll", 0))
    fov = float(point.get("fov", 70 if point.get("behind") else 63))
    if not 0 < fov < 180 or not math.isfinite(roll):
        raise MineCutError("fov 应在 0 到 180 度之间，roll 必须有限")
    return [round(v, 5) for v in (tick / TICKS_PER_SEC, *eye, yaw, pitch, roll, fov)]


def compile_routes(root: Path, spec: dict) -> dict:
    if not isinstance(spec, dict) or not spec.get("replay") or not isinstance(spec.get("shots"), list):
        raise MineCutError("运镜 YAML 需要 replay 和 shots 列表")
    players = project.load_project(root)["players"]
    player = spec["replay"]
    offset = rushes.offset_for(rushes.offsets(root), player)
    source = _replay(root, players, player)
    with zipfile.ZipFile(source) as archive:
        meta = json.loads(archive.read("metadata.json"))
    total = int(meta["total_ticks"])
    routes = {}
    wanted = set()
    for shot in spec["shots"]:
        if not isinstance(shot, dict):
            raise MineCutError("shots 中每个镜头都需要 id 和 path")
        name = shot.get("id")
        if not isinstance(name, str) or not name or name in routes or safe_filename(name) != name:
            raise MineCutError(f"重复或无效的镜头 ID: {name}")
        rate = str(shot.get("fps", 60))
        if not rate.isdecimal() or int(rate) < 1:
            raise MineCutError(f"{name}: fps 必须为正整数")
        fps = int(rate)
        points = shot.get("path")
        if not isinstance(points, list) or any(not isinstance(p, dict) or "at" not in p for p in points):
            raise MineCutError(f"{name}: path 需要带 at 时间的关键帧列表")
        ticks = [round((rushes.seconds(p["at"]) - offset) * TICKS_PER_SEC) for p in points]
        if len(ticks) < 2 or ticks != sorted(set(ticks)) or ticks[0] < 0 or ticks[-1] > total:
            raise MineCutError(f"{name}: 至少两个关键帧，换算到回放 tick 后需严格递增且在录制区间内")
        for tick, point in zip(ticks, points):
            if point.get("behind"):
                wanted.add((max(0, tick - 1), point["behind"]))
        routes[name] = (fps, points, ticks)
    if not routes:
        raise MineCutError("运镜计划缺少 shots")
    poses = motion.sample_players(source, players, wanted, root=root)
    stamp = fingerprint(source)
    rows = []
    for name, (fps, points, ticks) in routes.items():
        path = []
        for point, tick in zip(points, ticks):
            path.append(_keyframe(point, tick, poses, path[-1][4] if path else None))
        start = max(0, ticks[0] - 16)
        end = min(total, ticks[-1] + 6)
        digest = hashlib.sha256(json.dumps([stamp, start, end, fps, path]).encode()).hexdigest()[:12]
        file = f"renders/cameras/{name}_{digest}.mp4"
        clip = {
            "id": name,
            "file": file,
            "origin": round(start / TICKS_PER_SEC + offset, 6),
            "from": round(ticks[0] / TICKS_PER_SEC + offset, 6),
            "to": round(ticks[-1] / TICKS_PER_SEC + offset, 6),
        }
        rows.append(
            {
                "key": name,
                "file": file,
                "fps": fps,
                "start": start,
                "end": end,
                "path": path,
                "shot": clip,
                "enter": points[0].get("behind"),
                "exit": points[-1].get("behind"),
            }
        )
    return {"replay": player, "source": stamp, "offset": offset, "total_ticks": total, "cameras": rows}


def storyboard_shot(spec: dict, routes: dict, lines: dict) -> dict:
    """Resolve one named take. Only retain shoulder cues at the original endpoints."""
    key = spec["camera"]
    if key not in routes:
        raise MineCutError(f"{spec['id']}: 运镜计划里没有 {key}")
    if any(k in spec for k in ("origin", "player", "land_on", "lift_from")):
        raise MineCutError(f"{spec['id']}: camera 的首帧和出入镜玩家由运镜计划决定")
    row = routes[key]
    clip = row["shot"]
    resolved = {**clip, **spec}
    start = rushes.seconds(resolved["from"], lines)
    end = rushes.seconds(resolved["to"], lines)
    if not clip["from"] <= start < end <= clip["to"]:
        raise MineCutError(f"{spec['id']}: 裁切超出运镜 {key} 的动作区间 {clip['from']}–{clip['to']}")
    if row.get("enter") and start == clip["from"]:
        resolved["lift_from"] = row["enter"]
    if row.get("exit") and end == clip["to"]:
        resolved["land_on"] = row["exit"]
    return resolved


def cmd_plan(args):
    route = Path(args.route)
    spec = yaml.load(route.read_text(encoding="utf-8-sig"), Loader=yaml.BaseLoader)
    result = compile_routes(Path.cwd(), spec)
    output = Path(args.output)
    if output.resolve() in (route.resolve(), Path(result["source"]["path"])):
        raise MineCutError("运镜计划不能覆盖原始分镜或录制包")
    save_record(output, result)
    print(
        json.dumps(
            {"ok": True, "plan": str(output), "shots": [s["shot"] for s in result["cameras"]]},
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_shoot(args):
    script = REPO_ROOT / "tools/spectate/dolly.py"
    if not script.is_file():
        raise MineCutError("需要包含 tools/spectate 的 MineCut 源码安装")
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(script), args.plan, *args.keys, "--managed"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode:
        raise MineCutError(result.stderr.strip() or result.stdout.strip())
    print(result.stdout.splitlines()[-1])


def register(sub):
    group = sub.add_parser("camera", help="从全局时间规划和拍摄 Flashback 运镜")
    commands = group.add_subparsers(dest="camera_cmd", required=True)
    plan = commands.add_parser("plan", help="把肩后机位和俯拍点转换为相机轨及分镜入点")
    plan.add_argument("route", help="含 replay、shots 的运镜 YAML/JSON")
    plan.add_argument("-o", "--output", default=DEFAULT_PLAN)
    plan.set_defaults(func=cmd_plan)
    shoot = commands.add_parser("shoot", help="启动独立托管回放，按计划导出并校验相机镜头")
    shoot.add_argument("plan", help="camera plan 生成的 JSON 文件")
    shoot.add_argument("keys", nargs="*", help="指定镜头 ID，省略则导出全部")
    shoot.set_defaults(func=cmd_shoot)
