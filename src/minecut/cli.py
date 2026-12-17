"""Unified CLI entry point for MineCut (`mcut`)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from . import __version__, anim, badges, camera, config, edit, launcher, prepare, project, rushes, studio, video, voice
from .config import (
    EXIT_ERROR,
    EXIT_OK,
    MineCutError,
    REPO_ROOT,
    SKILL_SOURCE_DIR,
    default_config_template,
    discover_mc_instances,
    ensure_utf8_stdio,
    load_asr_config,
    load_binary_paths,
    load_global_config_template,
    project_config_path,
    resolve_config_path,
    save_json,
)


def cmd_doctor(args: argparse.Namespace) -> int:
    raw_proj = getattr(args, "project_dir", "") or ""
    if not raw_proj or raw_proj == ".":
        raw_proj = getattr(args, "project", ".") or "."
    proj_dir = Path(raw_proj).resolve()
    explicit_cfg = args.config or None

    global_cfg, global_path, global_exists = load_global_config_template()
    init_created = False
    if getattr(args, "init_config", False) and not global_exists:
        save_json(global_path, default_config_template())
        global_cfg, global_path, global_exists = load_global_config_template()
        init_created = True

    proj_cfg_path = project_config_path(proj_dir)
    cfg_path = resolve_config_path(explicit_cfg, project_dir=proj_dir)
    if explicit_cfg:
        cfg_scope = "explicit"
    elif proj_cfg_path.is_file():
        cfg_scope = "project"
    elif global_exists:
        cfg_scope = "global_template"
    else:
        cfg_scope = "default"

    ffmpeg_bin, ffprobe_bin = load_binary_paths(explicit_cfg, project_dir=proj_dir)
    ffmpeg_found = shutil.which(ffmpeg_bin) or (ffmpeg_bin if Path(ffmpeg_bin).exists() else "")
    ffprobe_found = shutil.which(ffprobe_bin) or (ffprobe_bin if Path(ffprobe_bin).exists() else "")

    pkgs = {
        "fastapi": importlib.util.find_spec("fastapi") is not None,
        "uvicorn": importlib.util.find_spec("uvicorn") is not None,
        "psutil": importlib.util.find_spec("psutil") is not None,
        "requests": importlib.util.find_spec("requests") is not None,
        "Pillow": importlib.util.find_spec("PIL") is not None,
        "numpy": importlib.util.find_spec("numpy") is not None,
        "faster_whisper": importlib.util.find_spec("faster_whisper") is not None,
        "sherpa_onnx": importlib.util.find_spec("sherpa_onnx") is not None,
    }
    asr_cfg = load_asr_config(explicit_cfg, project_dir=proj_dir)
    sherpa_model_dir = str(asr_cfg.get("modelDir") or "").strip()

    mcp_script = REPO_ROOT / "tools" / "flashback-director-mcp.mjs"
    vscode_mcp = REPO_ROOT / ".vscode" / "mcp.json"
    static_index = studio.STATIC_DIR / "index.html"

    try:
        mc_info = launcher.get_mc_status(explicit_cfg, proj_dir)
    except Exception as exc:
        mc_info = {"error": str(exc)}

    cfg_data, mc_res_meta = config.resolve_effective_mc_config(
        explicit_cfg,
        proj_dir,
        required=False,
    )

    extra_roots = list(config._extra_mc_roots_from_cfg(global_cfg))
    for r in config._extra_mc_roots_from_cfg(cfg_data):
        if r not in extra_roots:
            extra_roots.append(r)
    mc_instances = discover_mc_instances(extra_roots=extra_roots)

    mc_preflight = (
        launcher.preflight_mc_launch(cfg_data)
        if cfg_data.get("gameDir")
        else {"ok": False, "error": "未找到可用的 gameDir（在项目目录执行 mcut init 会自动生成 config.json 并按录制包版本匹配实例，也可直接编辑 config.json 或全局模板）"}
    )
    mc_preflight["resolution"] = mc_res_meta

    issues: list[str] = []
    if not ffmpeg_found:
        issues.append("未找到 ffmpeg，请安装 FFmpeg 并加入 PATH，或在 config.json 中设置 ffmpegPath")
    if not ffprobe_found:
        issues.append("未找到 ffprobe")
    for req_pkg in ("fastapi", "uvicorn", "psutil", "requests", "Pillow"):
        if not pkgs[req_pkg]:
            issues.append(f"缺少核心 Python 依赖 {req_pkg}（请执行 pip install -e .）")
    if not (pkgs["faster_whisper"] or pkgs["sherpa_onnx"]):
        issues.append("未安装本地 ASR 引擎（可选安装 faster-whisper 或 sherpa-onnx）")
    if not cfg_path.exists() and not cfg_data.get("gameDir"):
        issues.append(f"未找到配置文件且未匹配到 MC 实例: {cfg_path}（可选：运行 mcut doctor --init-config 生成全局模板后编辑 JSON）")
    if not static_index.is_file():
        issues.append("Studio 前端未构建（可选：在 web/ 目录执行 pnpm install && pnpm run build）")
    if not mcp_script.exists():
        issues.append(f"可选：未在默认路径找到 Flashback Director MCP 脚本: {mcp_script}（若已放在自定义路径并配置于编辑器 MCP 设置可忽略）")
    if cfg_data.get("gameDir") and not mc_preflight.get("ok"):
        issues.append(f"Minecraft 启动预检未通过: {mc_preflight.get('error', 'unknown')}")

    hard_issues = [i for i in issues if "可选" not in i]
    ok = len(hard_issues) == 0

    report: dict[str, Any] = {
        "ok": ok,
        "name": "minecut",
        "command": "mcut",
        "version": __version__,
        "python": sys.executable,
        "python_version": sys.version.split()[0],
        "mcut_on_path": shutil.which("mcut") or "",
        "repo_root": str(REPO_ROOT),
        "skill_source": str(SKILL_SOURCE_DIR),
        "config": {
            "active_scope": cfg_scope,
            "active_path": str(cfg_path),
            "active_exists": cfg_path.exists(),
            "project_config_path": str(proj_cfg_path),
            "project_config_exists": proj_cfg_path.is_file(),
            "global_template_path": str(global_path),
            "global_template_exists": global_exists,
            "global_template_created": init_created,
            "effective": cfg_data,
        },
        "binaries": {"ffmpeg": ffmpeg_found, "ffprobe": ffprobe_found},
        "studio_ui": {"built": static_index.is_file(), "index_path": str(static_index)},
        "python_packages": pkgs,
        "asr": {
            "configured_backend": asr_cfg.get("backend", "faster-whisper"),
            "configured_model": asr_cfg.get("model", "small"),
            "configured_model_dir": sherpa_model_dir,
            "model_dir_exists": bool(sherpa_model_dir and Path(sherpa_model_dir).exists()),
            "local_engine_ready": pkgs["faster_whisper"] or pkgs["sherpa_onnx"],
        },
        "mcp": {
            "script_path": str(mcp_script),
            "script_exists": mcp_script.exists(),
            "vscode_mcp_json_exists": vscode_mcp.exists(),
        },
        "mc_instances": mc_instances,
        "mc": mc_info,
        "mc_preflight": mc_preflight,
        "issues": issues,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return EXIT_OK if ok else EXIT_ERROR


def cmd_install_skill(args: argparse.Namespace) -> None:
    if not SKILL_SOURCE_DIR.exists():
        raise MineCutError(f"未找到内置 Skill 目录: {SKILL_SOURCE_DIR}")

    if args.user_global:
        dst = Path.home() / ".copilot" / "skills" / "mc-video-editing"
    else:
        target_root = Path(args.target_dir).resolve()
        dst = target_root / ".github" / "skills" / "mc-video-editing"

    if dst.resolve() == SKILL_SOURCE_DIR.resolve():
        print(json.dumps({"installed": False, "reason": "目标路径与源目录相同", "path": str(dst)}, ensure_ascii=False, indent=2))
        return

    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        if not args.force:
            raise MineCutError(f"目标 Skill 目录已存在: {dst}", hint="如需覆盖请加 --force")
        shutil.rmtree(dst)
    shutil.copytree(SKILL_SOURCE_DIR, dst)
    print(json.dumps({"installed": True, "source": str(SKILL_SOURCE_DIR), "target": str(dst)}, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcut",
        description="MineCut — AI Agent 驱动的多人 Minecraft Flashback 视频剪辑工具集",
    )
    parser.add_argument("-V", "--version", action="version", version=f"minecut {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # 顶层高频项目命令
    project.register_top_level_subcommands(sub)
    prepare.register_prepare_subcommand(sub)
    rushes.register(sub)
    video.register_preview(sub)
    anim.register(sub)
    camera.register(sub)

    p_doc = sub.add_parser("doctor", help="环境体检、生效配置查看与本机 HMCL 实例扫描（FFmpeg / ASR / 配置 / MC 预检 / MCP）")
    p_doc.add_argument("project_dir", nargs="?", default=".", help="项目目录（默认当前目录，优先检查项目内 config.json）")
    p_doc.add_argument("--project", default=".", help="可选：显式指定项目目录（与位置参数等效）")
    p_doc.add_argument("--config", default="", help="可选显式配置文件路径")
    p_doc.add_argument("--init-config", action="store_true", help="若本机全局默认模板不存在，则生成一份模板 JSON 以便直接编辑")
    p_doc.set_defaults(func=cmd_doctor)

    p_sk = sub.add_parser("install-skill", help="将内置 mc-video-editing Skill 安装到外部项目或用户全局目录")
    p_sk.add_argument("target_dir", nargs="?", default=".", help="目标外部项目目录（默认当前目录）")
    p_sk.add_argument("--global", dest="user_global", action="store_true", help="安装到用户全局 ~/.copilot/skills/mc-video-editing")
    p_sk.add_argument("--force", action="store_true", help="若目标已存在则覆盖更新")
    p_sk.set_defaults(func=cmd_install_skill)

    # 分组子命令
    p_mc = sub.add_parser("mc", help="无人值守 Minecraft 启动、语言/Flashback Mod 切换与自动还原")
    launcher.register_subcommands(p_mc.add_subparsers(dest="mc_cmd", required=True))

    p_voice = sub.add_parser("voice", help="Simple Voice Chat 分人语音提取、免费本地 ASR 与彩色 ASS 字幕")
    voice.register_subcommands(p_voice.add_subparsers(dest="voice_cmd", required=True))

    p_badge = sub.add_parser("badge", help="录制包内嵌头像提取与顶部玩家铭牌渲染")
    badges.register_subcommands(p_badge.add_subparsers(dest="badge_cmd", required=True))

    p_tl = sub.add_parser("timeline", help="声明式 timeline.json 时间轴编辑与合成渲染")
    timeline = p_tl.add_subparsers(dest="timeline_cmd", required=True)
    video.register_timeline_subcommands(timeline)
    edit.register(timeline)

    p_clip = sub.add_parser("clip", help="原子媒体探测与视觉检查工具（probe / contact-sheet）")
    video.register_clip_subcommands(p_clip.add_subparsers(dest="clip_cmd", required=True))

    p_st = sub.add_parser("studio", help="MineCut Studio 常驻网页审片批注台")
    studio.register_subcommands(p_st.add_subparsers(dest="studio_cmd", required=True))

    return parser


def main(argv: list[str] | None = None) -> None:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        rc = args.func(args)
        if isinstance(rc, int) and rc != EXIT_OK:
            sys.exit(rc)
    except MineCutError as exc:
        err_payload: dict[str, Any] = {"ok": False, "error": str(exc), "exit_code": exc.exit_code}
        if exc.hint:
            err_payload["hint"] = exc.hint
        print(json.dumps(err_payload, ensure_ascii=False), file=sys.stderr)
        sys.exit(exc.exit_code)
    except KeyboardInterrupt:
        print(json.dumps({"ok": False, "error": "操作被用户中断", "exit_code": config.EXIT_CANCELLED}, ensure_ascii=False), file=sys.stderr)
        sys.exit(config.EXIT_CANCELLED)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc), "exit_code": EXIT_ERROR}, ensure_ascii=False), file=sys.stderr)
        sys.exit(EXIT_ERROR)


if __name__ == "__main__":
    main()
