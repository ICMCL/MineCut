"""Editable block scenes. Coordinates are in skin pixels, angles in degrees."""

from __future__ import annotations

import io
import math
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image

from . import badges, video, voice
from .config import MineCutError, to_project_rel_path
from .proxies import staged_path

ACTIONS = ("idle", "wave", "shocked_turn", "celebrate", "walk", "still")
TEMPLATES = ("character", "trophy", "block")
JOINTS = ("head", "body", "arm_r", "arm_l", "leg_r", "leg_l")


def player_skin(root: Path, name: str) -> str:
    player, project = video._find_player_in_project(root, name)
    if not player or not project:
        raise MineCutError(f"找不到玩家 {name}，请核对 project.json 或使用 --skin")
    mc_id = player["mc_id"]
    local = root / "skins" / f"{mc_id}.png"
    if local.is_file():
        return to_project_rel_path(local, root)
    replays = dict.fromkeys(p.get("replay_zip") for p in [player, *project["players"]])
    for replay in filter(None, replays):
        url = voice.find_skin_url_in_replay(root / replay, mc_id, player.get("uuid", ""))
        if not url:
            continue
        parsed = urlparse(url)
        if parsed.hostname != "textures.minecraft.net" or not re.fullmatch(r"/texture/[0-9a-fA-F]+", parsed.path):
            continue
        target = root / "cache" / "skins" / (parsed.path.rsplit("/", 1)[1] + ".png")
        if not target.is_file():
            try:
                raw = badges.http_get_bytes("https://textures.minecraft.net" + parsed.path)
                with staged_path(target) as pending:
                    pending.write_bytes(raw)
                    check_skin(raw, False)
                    pending.replace(target)
            except Exception as exc:
                raise MineCutError(f"{mc_id} 下载皮肤失败，请提供 {local} 或 --skin。{exc}") from exc
        return to_project_rel_path(target, root)
    raise MineCutError(f"录像缺少 {mc_id} 的皮肤地址，请提供 {local} 或 --skin 原始皮肤 PNG")


def check_skin(raw: bytes, slim: bool) -> None:
    with Image.open(io.BytesIO(raw)) as image:
        w, h = image.size
        if image.format != "PNG" or w % 64 or h not in (w, w // 2):
            raise MineCutError("请使用完整皮肤 PNG（64×64、64×32 或整数倍）")
        if slim and h != w:
            raise MineCutError("细手臂需要 64×64 或等比放大的皮肤")
        image.load()


def template(kind: str, seconds: float, skin: str, slim: bool, action: str) -> dict:
    scene = {"seconds": seconds, "background": "#182944",
             "camera": {"yaw": 24, "pitch": 13, "zoom": 1},
             "actors": [], "blocks": [], "tracks": {}}
    if kind == "character":
        scene["actors"].append({"name": "hero", "position": [0, 0, 0],
                                "skin": skin, "slim": slim, "action": action})
        return scene

    def block(name, position, size, color):
        scene["blocks"].append(dict(name=name, position=position, size=size, color=color))

    if kind == "block":
        block("base", [0, 0, 4], [12, 12, 8], "#21B9B5")
        return scene

    dark, gold, light, amber = "#23304D", "#FFAB27", "#FFE280", "#C56311"
    block("foot", [0, 0, 1], [16, 12, 2], dark)
    block("stripe", [0, 0, 2.5], [15, 11, 1], gold)
    block("plinth", [0, 0, 4.5], [14, 10, 3], dark)
    block("plaque", [0, -5.2, 4.5], [8, .5, 1.6], light)
    block("collar", [0, 0, 6.5], [8, 8, 1], amber)
    block("stem", [0, 0, 9], [4, 4, 4], gold)
    block("bowl", [0, 0, 12], [9, 8, 2], amber)
    block("cup", [0, 0, 16], [13, 10, 6], gold)
    block("rim", [0, 0, 20], [15, 12, 2], light)
    block("inset", [0, 0, 21], [12, 9, .2], amber)
    for sign, side in [(-1, "r"), (1, "l")]:
        block(side + "_top", [sign * 9, 0, 18], [5, 2, 2], gold)
        block(side + "_edge", [sign * 11, 0, 16], [2, 2, 2], light)
        block(side + "_base", [sign * 8.5, 0, 14], [4, 2, 2], amber)
    block("gem", [0, -5.3, 16], [3, 1, 3], "#00E0DF")
    scene["blocks"][-1]["rotation"] = [0, 45, 0]
    scene["loop"] = True
    scene["tracks"]["root"] = [{"at": 0, "rotation": [0, 0, 0]}, {"at": 1, "rotation": [0, 0, 360]}]
    return scene


def _fields(item: dict, allowed: str, where: str) -> None:
    if not isinstance(item, dict):
        raise MineCutError(f"{where} 需要 JSON 对象")
    extra = set(item).difference(allowed.split())
    if extra:
        raise MineCutError(f"{where} 未知字段 {sorted(extra)}，可用字段 {allowed}")


def _number(value: Any, field: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise MineCutError(f"{field} 需要有限数字")
    return value


def _vector(item: dict, field: str, where: str) -> None:
    v = item.get(field)
    if not isinstance(v, list) or len(v) != 3:
        raise MineCutError(f"{where}.{field} 需要三维数组 [x, y, z]")
    for component in v:
        _number(component, f"{where}.{field}")


def _color(color: str, where: str) -> None:
    if not isinstance(color, str) or not re.fullmatch("#[0-9a-fA-F]{6}", color):
        raise MineCutError(f"{where} 需要 #RRGGBB 颜色")


def _actor(item: dict) -> None:
    name = item["name"]
    if _number(item.get("scale", 1), f"{name}.scale") <= 0:
        raise MineCutError(f"{name}.scale 需要正数")
    if item.get("action", "idle") not in ACTIONS:
        raise MineCutError(f"{name}.action 可选 {', '.join(ACTIONS)}")
    if not isinstance(item.get("slim", False), bool):
        raise MineCutError(f"{name}.slim 需要 true 或 false")


def _block(item: dict, names: set[str]) -> None:
    name = item["name"]
    if item.get("parent", "root") not in names:
        raise MineCutError(f"{name}.parent 请引用角色、关节或已定义的方块")
    _vector(item, "size", name)
    if min(item["size"]) <= 0:
        raise MineCutError(f"{name}.size 三个尺寸均需大于零")
    if item.get("texture") and "color" in item:
        raise MineCutError(f"{name} 请在 color 和 texture 之间选择一种")
    if not item.get("texture"):
        _color(item.get("color"), name + ".color")
    if _number(item.get("emission", 0), f"{name}.emission") < 0:
        raise MineCutError(f"{name}.emission 需要非负亮度")
    if "offset" in item:
        _vector(item, "offset", name)


def _texture(root: Path, item: dict, field: str) -> bytes:
    path = root / item[field]
    if not path.is_file():
        raise MineCutError(f"{item['name']}.{field} 找不到 {path}")
    raw = path.read_bytes()
    if field == "skin":
        check_skin(raw, item.get("slim", False))
    else:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != "PNG":
                raise MineCutError(f"{item['name']}.texture 需要 PNG")
            image.load()
    return raw


def validate(root: Path, scene: dict) -> dict[str, bytes]:
    """Check agent input before starting Blender. Snapshot textures for the render."""
    _fields(scene, "seconds loop background camera actors blocks tracks", "scene")
    if _number(scene.get("seconds"), "seconds") <= 0:
        raise MineCutError("seconds 必须大于零")
    if not isinstance(scene.get("loop", False), bool):
        raise MineCutError("loop 需要 true 或 false")
    if scene.get("background") != "transparent":
        _color(scene.get("background", "#182944"), "background")
    camera = scene.get("camera", {})
    _fields(camera, "yaw pitch zoom target", "camera")
    for field in ("yaw", "pitch", "zoom"):
        if field in camera:
            _number(camera[field], "camera." + field)
    if camera.get("zoom", 1) <= 0:
        raise MineCutError("camera.zoom 必须大于零")
    if "target" in camera:
        _vector(camera, "target", "camera")

    names = {"root"}
    textures = {}
    for kind in ("actors", "blocks"):
        if not isinstance(scene.get(kind, []), list):
            raise MineCutError(f"{kind} 需要数组")
        for index, item in enumerate(scene.get(kind, [])):
            where = f"{kind}[{index}]"
            attrs = "skin slim action scale" if kind == "actors" else "size color texture emission parent offset"
            _fields(item, "name position rotation " + attrs, where)
            name = item.get("name")
            if not isinstance(name, str) or not name.strip() or "." in name or name in names:
                raise MineCutError(f"{where}.name 需唯一、非空且不含点，root 为保留名")
            for field in ("position", "rotation"):
                if field in item:
                    _vector(item, field, name)
            if kind == "actors":
                _actor(item)
                names.update(f"{name}.{joint}" for joint in JOINTS)
                field = "skin"
            else:
                _block(item, names)
                field = "texture"
            if item.get(field):
                textures[name] = _texture(root, item, field)
            names.add(name)
    if len(names) == 1:
        raise MineCutError("请添加至少一个 actor 或 block")
    _tracks(scene.get("tracks", {}), names)
    return textures


def _tracks(tracks: dict, names: set[str]) -> None:
    if not isinstance(tracks, dict):
        raise MineCutError("tracks 应为部件名到关键帧数组的映射")
    for name, keys in tracks.items():
        if name not in names:
            raise MineCutError(f"未知动画目标 {name}，可用 {', '.join(sorted(names))}")
        if not isinstance(keys, list):
            raise MineCutError(f"tracks.{name} 需要关键帧数组")
        prev = -1
        for key in keys:
            _fields(key, "at position rotation", name)
            time = _number(key.get("at"), f"{name}.at")
            if not (0 <= time <= 1 and time > prev):
                raise MineCutError(f"{name}.at 需从 0 到 1 严格递增")
            prev = time
            if len(key) < 2:
                raise MineCutError(f"{name} 关键帧需设置 position 或 rotation")
            for field in ("position", "rotation"):
                if field in key:
                    _vector(key, field, name)
