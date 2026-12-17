"""MineCut's optional Blender CLI. bpy runs only in the Blender subprocess."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from PIL import Image

from . import anim_scene, config, video
from .config import MineCutError, to_project_rel_path
from .proxies import check_video, fingerprint, read_record, save_record

WORKER = Path(__file__).with_name("blender_scene.py")
# Width, height, frame rate, EEVEE samples.
PROFILES = {"build": (960, 540, 30, 16), "preview": (640, 360, 15, 4), "render": (1920, 1080, 30, 24)}


def blender_path() -> Path:
    explicit = config.load_config(required=False).get("blenderPath")
    candidate = shutil.which(str(explicit or "blender"))
    if candidate:
        return Path(candidate).resolve()
    if not explicit and sys.platform == "win32":
        base = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Blender Foundation"
        installed = list(base.glob("Blender */blender.exe"))
        if installed:
            return max(installed, key=lambda p: [int(n) for n in re.findall(r"\d+", p.parent.name)])
    if not explicit and sys.platform == "darwin":
        mac = Path("/Applications/Blender.app/Contents/MacOS/Blender")
        if mac.is_file():
            return mac
    raise MineCutError(f"找不到 Blender {explicit or ''}", hint="请在项目或用户 config.json 设置 blenderPath 为可执行文件路径")


def _blender(binary: Path, *args: str) -> str:
    result = subprocess.run([str(binary), "--background", "--disable-autoexec", "--python-exit-code", "1", *args],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode:
        raise MineCutError(f"Blender 退出码 {result.returncode}，日志末尾\n{result.stdout[-2400:]}")
    return result.stdout


def _doctor() -> dict:
    binary = blender_path()
    script = """import bpy, json, sys
plugin = sys.modules.get('MCprep_addon')
version = plugin.bl_info['version'] if plugin else None
print('MINECUT_INFO=' + json.dumps(dict(version=bpy.app.version_string, mcprep=version,
    glb=hasattr(bpy.ops.export_scene, 'gltf'), eevee=hasattr(bpy.context.scene, 'eevee'))))
"""
    output = _blender(binary, "--python-expr", script)
    info = json.loads(next(line.split("=", 1)[1] for line in output.splitlines() if line.startswith("MINECUT_INFO=")))
    ffmpeg, ffprobe = config.load_binary_paths()
    if not info["eevee"] or not info["glb"]:
        raise MineCutError("请检查 Blender 的 EEVEE 和 glTF 2.0 支持")
    if not shutil.which(ffmpeg) or not shutil.which(ffprobe):
        raise MineCutError("请配置 ffmpegPath 和 ffprobePath，或将 FFmpeg、FFprobe 加入 PATH")
    return {"blender": str(binary), **info, "ffmpeg": shutil.which(ffmpeg), "ffprobe": shutil.which(ffprobe)}


def _init(args, path: Path) -> dict:
    if path.exists():
        raise MineCutError(f"已有源文件 {path}，请直接编辑或换一个镜头名")
    if args.template != "character" and (args.player or args.skin or args.slim or args.action):
        raise MineCutError("--player、--skin、--slim、--action 适用于 character")
    root = Path.cwd()
    skin = anim_scene.player_skin(root, args.player) if args.player else args.skin
    spec = anim_scene.template(args.template, args.seconds, skin, args.slim, args.action or "wave")
    if args.loop:
        spec["loop"] = True
    anim_scene.validate(root, spec)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        json.dump(spec, file, ensure_ascii=False, indent=2)
        file.write("\n")
    return {"source": str(path), "template": args.template, "skin": skin, "next": f"mcut anim build {path.stem}"}


def _sheet(files: list[Path], target: Path, cols: int) -> None:
    with Image.open(files[0]) as first:
        width = min(480, first.width)
        height = max(1, round(first.height * width / first.width))
    sheet = Image.new("RGB", (width * cols, height * ((len(files)+cols-1)//cols)), "#263043")
    for i, file in enumerate(files):
        with Image.open(file) as image:
            tile = image.convert("RGBA").resize((width, height), Image.Resampling.LANCZOS)
            sheet.paste(tile, (width * (i % cols), height * (i // cols)), tile)
    sheet.save(target)


def _video(folder: Path, job: dict) -> None:
    frames = folder / "frames"
    files = [frames / f"frame_{i:04d}.png" for i in range(1, job["frames"] + 1)]
    if not all(path.is_file() and path.stat().st_size for path in files):
        raise MineCutError("Blender 输出帧不完整")
    _sheet([files[round(n*(len(files)-1)/5)] for n in range(6)], folder / "sheet.png", 3)
    ffmpeg, ffprobe = config.load_binary_paths()
    video.run_cmd([ffmpeg, "-nostdin", "-v", "error", "-framerate", str(job["fps"]), "-start_number", "1",
                   "-i", str(frames / "frame_%04d.png"), "-frames:v", str(len(files)), "-c:v", "libx264",
                   "-crf", "16", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(folder / "clip.mp4")],
                  capture=True)
    check_video(folder / "clip.mp4", ffprobe, len(files)/job["fps"], fps=job["fps"], size=tuple(job["size"]))
    if job["scene"].get("background") != "transparent":
        shutil.rmtree(frames)


def _produce(binary: Path, folder: Path, job: dict, textures: dict[str, bytes]) -> dict:
    for kind, field in (("actors", "skin"), ("blocks", "texture")):
        for item in job["scene"].get(kind, []):
            if item["name"] in textures:
                raw = textures[item["name"]]
                path = folder / f"tex_{hashlib.sha256(raw).hexdigest()[:16]}.png"
                path.write_bytes(raw)
                item[field] = str(path)
    config.save_json(folder / "job.json", job)
    _blender(binary, "--factory-startup", "--python", str(WORKER), "--", str(folder))
    (folder / "job.json").unlink()
    for path in folder.glob("tex_*.png"):
        path.unlink()  # Blender packs these into the project.
    paths = {"blend": "scene.blend", "sheet": "sheet.png"}
    if job["mode"] == "build":
        paths.update(glb="model.glb", image="main.png")
        views = [folder / (view + ".png") for view in ("main", "front", "side", "back")]
        _sheet(views, folder / "sheet.png", 2)
    else:
        _video(folder, job)
        paths["video"] = "clip.mp4"
        if (folder / "frames").exists():
            paths["frames_dir"] = "frames"
    for file in paths.values():
        if not (folder / file).exists() or (folder / file).is_file() and not (folder / file).stat().st_size:
            raise MineCutError(f"缺少 Blender 输出 {file}")
    return paths


def _inventory(folder: Path) -> list:
    return [[p.relative_to(folder).as_posix(), p.stat().st_size, p.stat().st_mtime_ns]
            for p in sorted(folder.rglob("*")) if p.is_file()]


def _run(args, path: Path) -> dict:
    root = Path.cwd()
    if not path.is_file():
        raise MineCutError(f"找不到 {path}", hint=f"先用 mcut anim init {args.id} 创建")
    scene = json.loads(path.read_text(encoding="utf-8-sig"))
    textures = anim_scene.validate(root, scene)
    if args.mode == "check":
        return {"source": str(path), "actors": len(scene.get("actors", [])),
                "blocks": len(scene.get("blocks", [])), "seconds": scene["seconds"]}
    w, h, fps, samples = PROFILES[args.mode]
    if args.size:
        if not re.fullmatch(r"[0-9]+x[0-9]+", args.size):
            raise MineCutError("--size 示例 1280x720")
        w, h = map(int, args.size.split("x"))
    if min(w, h) < 2 or w % 2 or h % 2:
        raise MineCutError("画幅宽高应为正偶数")
    if args.fps is not None:
        fps = args.fps
    if args.samples is not None:
        samples = args.samples
    if not 1 <= fps <= 32767 or not 1 <= samples <= 4096:
        raise MineCutError("请检查 fps 和 samples 的取值")
    # A fractional frame must still cover the storyboard's requested end time.
    frames = max(1, math.ceil(scene["seconds"] * fps - 1e-9))
    job = dict(scene=scene, mode=args.mode, fps=fps, size=[w, h], samples=samples, frames=frames)
    binary = blender_path()
    digest = hashlib.sha256(WORKER.read_bytes())
    digest.update(Path(__file__).read_bytes())
    digest.update(json.dumps([job, fingerprint(binary)], sort_keys=True).encode())
    for raw in textures.values():
        digest.update(hashlib.sha256(raw).digest())
    key = digest.hexdigest()[:20]
    record = root / "cache" / "anim" / args.id / (key + ".json")
    parent = root / "renders" / "animations" / args.id
    cached = read_record(record)
    previous = parent / cached.get("folder", "")
    if not args.force and cached.get("files") and cached["files"] == _inventory(previous):
        return {**cached["result"], "cached": True}
    parent.mkdir(parents=True, exist_ok=True)
    folder = parent / f"{args.mode}-{uuid.uuid4().hex[:10]}"
    with tempfile.TemporaryDirectory(dir=parent, prefix=".pending-") as temp:
        staging = Path(temp) / "output"
        staging.mkdir()
        paths = _produce(binary, staging, job, textures)
        staging.rename(folder)
    result = {key: to_project_rel_path(folder / file, root) for key, file in paths.items()}
    result.update(source=str(path), fps=fps, size=[w, h], frames=frames, seconds=frames/fps)
    save_record(record, {"folder": folder.name, "result": result, "files": _inventory(folder)})
    return {**result, "cached": False}


def command(args: argparse.Namespace) -> None:
    base = Path.cwd() / "animations"
    if args.mode == "doctor":
        result = _doctor()
    elif args.mode == "list":
        result = {"templates": anim_scene.TEMPLATES, "actions": anim_scene.ACTIONS,
                  "joints": anim_scene.JOINTS, "scenes": sorted(p.stem for p in base.glob("*.json"))}
    else:
        if not re.fullmatch(r"[\w-]+", args.id):
            raise MineCutError("镜头名请使用文字、数字、下划线或短横线")
        path = base / (args.id + ".json")
        result = _init(args, path) if args.mode == "init" else _run(args, path)
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("anim", help="用 Blender 制作方块模型、玩家角色和动画")
    parser.set_defaults(func=command)
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("doctor", help="定位 Blender、FFmpeg 和可选 MCprep")
    commands.add_parser("list", help="列出模板、动作、关节和当前目录的场景")
    init = commands.add_parser("init", help="新建可编辑的 animations/<id>.json")
    init.add_argument("id")
    init.add_argument("--template", choices=anim_scene.TEMPLATES, default="character")
    init.add_argument("--seconds", type=float, default=2)
    init.add_argument("--loop", action="store_true", help="循环动画，闭合帧留给下一轮")
    init.add_argument("--action", choices=anim_scene.ACTIONS)
    init.add_argument("--slim", action="store_true", help="使用三像素细手臂")
    skin = init.add_mutually_exclusive_group()
    skin.add_argument("--skin", default="", help="完整皮肤 PNG，相对当前目录")
    skin.add_argument("--player", help="项目玩家 ID，优先取 skins/<ID>.png，其次从录像查找")
    commands.add_parser("check", help="检查场景、贴图、层级和关键帧").add_argument("id")
    for mode, label in [("build", "建模并输出四视图、BLEND 和 GLB"),
                        ("preview", "快速动画预览"), ("render", "高清动画渲染")]:
        w, h, fps, samples = PROFILES[mode]
        p = commands.add_parser(mode, help=label)
        p.add_argument("id")
        p.add_argument("--size", help=f"画幅，默认 {w}x{h}")
        p.add_argument("--fps", type=int, help=f"帧率，默认 {fps}")
        p.add_argument("--samples", type=int, help=f"EEVEE 采样数，默认 {samples}")
        p.add_argument("--force", action="store_true", help="生成新版本并保留旧输出")
