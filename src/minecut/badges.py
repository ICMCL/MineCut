"""Minecraft player badge renderer (avatar + white nickname + team/dominant-color outline)."""

from __future__ import annotations

import argparse
import base64
import colorsys
import hashlib
import io
import json
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import (
    default_avatar_cache_dir,
    resolve_output_path,
    resolve_project_file,
    resolve_rel_path,
    safe_filename,
)
from .voice import find_skin_url_in_replay

if TYPE_CHECKING:
    import numpy as np


FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\Dengb.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\segoeuib.ttf",
]


def http_get_bytes(url: str, timeout: float = 10.0) -> bytes:
    import requests

    resp = requests.get(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MineCut/0.1",
            "Accept": "*/*",
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.content


def crop_head_from_skin(skin_bytes: bytes, size: int = 128) -> Image.Image:
    """从标准 64x64 / 64x32 Minecraft 皮肤贴图裁剪脸部 + 头饰外层。"""
    skin = Image.open(io.BytesIO(skin_bytes)).convert("RGBA")
    w, h = skin.size
    scale = max(1, w // 64)
    face = skin.crop((8 * scale, 8 * scale, 16 * scale, 16 * scale))
    if w >= 64 * scale and h >= 32 * scale:
        hat = skin.crop((40 * scale, 8 * scale, 48 * scale, 16 * scale))
        if hat.getchannel("A").getextrema() != (255, 255):
            face = Image.alpha_composite(face, hat)
    return face.resize((size, size), Image.Resampling.NEAREST)


def generate_fallback_avatar(mc_id: str, size: int = 128) -> Image.Image:
    """离线降级：根据用户名哈希生成稳定像素风占位头像。"""
    digest = hashlib.sha256(mc_id.encode("utf-8")).digest()
    hue = digest[0] / 255.0
    r, g, b = [int(c * 255) for c in colorsys.hsv_to_rgb(hue, 0.58, 0.78)]
    r2, g2, b2 = [int(c * 255) for c in colorsys.hsv_to_rgb((hue + 0.08) % 1.0, 0.65, 0.52)]
    grid = Image.new("RGBA", (8, 8), (r, g, b, 255))
    px = grid.load()
    if px is None:
        raise RuntimeError("无法初始化占位头像")
    for y in range(8):
        for x in range(4):
            bit = (digest[(y * 4 + x) // 8] >> ((y * 4 + x) % 8)) & 1
            if bit:
                px[x, y] = (r2, g2, b2, 255)
                px[7 - x, y] = (r2, g2, b2, 255)
    for ex in (1, 2, 5, 6):
        px[ex, 4] = (245, 245, 245, 255)
    px[2, 4] = (35, 35, 45, 255)
    px[5, 4] = (35, 35, 45, 255)
    return grid.resize((size, size), Image.Resampling.NEAREST)


def fetch_avatar(
    mc_id: str,
    uuid_str: str = "",
    skin_url: str = "",
    replay_path: Path | None = None,
    cache_dir: Path | None = None,
    size: int = 128,
    force_refresh: bool = False,
) -> tuple[Path, str]:
    """
    拉取玩家头像并保存到 cache_dir/<mc_id>.png。
    优先使用录制包内嵌的皮肤纹理，其次回退在线接口与离线占位。
    """
    cache_dir = cache_dir if cache_dir is not None else default_avatar_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_path = cache_dir / f"{safe_filename(mc_id)}.png"

    if out_path.exists() and not force_refresh:
        return out_path, "cache"

    if not skin_url and replay_path:
        skin_url = find_skin_url_in_replay(replay_path, mc_id=mc_id, uuid_str=uuid_str)

    if skin_url:
        try:
            raw = http_get_bytes(skin_url, timeout=8.0)
            img = crop_head_from_skin(raw, size=size)
            img.save(out_path, format="PNG")
            return out_path, "replay_skin_url"
        except Exception:
            pass

    if mc_id:
        try:
            raw = http_get_bytes(f"https://minotar.net/helm/{mc_id}/{size}.png", timeout=8.0)
            img = Image.open(io.BytesIO(raw)).convert("RGBA")
            img = img.resize((size, size), Image.Resampling.NEAREST)
            img.save(out_path, format="PNG")
            return out_path, "minotar"
        except Exception:
            pass

    try:
        clean_uuid = uuid_str.replace("-", "").strip()
        if not clean_uuid and mc_id:
            prof = json.loads(
                http_get_bytes(f"https://api.mojang.com/users/profiles/minecraft/{mc_id}", timeout=8.0).decode("utf-8")
            )
            clean_uuid = prof.get("id", "")
        if clean_uuid:
            sess = json.loads(
                http_get_bytes(f"https://sessionserver.mojang.com/session/minecraft/profile/{clean_uuid}", timeout=8.0).decode("utf-8")
            )
            for prop in sess.get("properties", []):
                if prop.get("name") == "textures":
                    tex = json.loads(base64.b64decode(prop["value"]).decode("utf-8"))
                    s_url = tex.get("textures", {}).get("SKIN", {}).get("url")
                    if s_url:
                        raw = http_get_bytes(s_url, timeout=8.0)
                        img = crop_head_from_skin(raw, size=size)
                        img.save(out_path, format="PNG")
                        return out_path, "mojang_api"
    except Exception:
        pass

    img = generate_fallback_avatar(mc_id or uuid_str or "player", size=size)
    img.save(out_path, format="PNG")
    return out_path, "fallback"


def normalize_hex_color(color: str) -> str:
    c = color.strip()
    if not c.startswith("#"):
        c = "#" + c
    if len(c) == 4:
        c = "#" + "".join(ch * 2 for ch in c[1:])
    if len(c) != 7:
        raise ValueError(f"无效颜色格式: {color}（应为 #RRGGBB）")
    int(c[1:], 16)
    return c.upper()


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = normalize_hex_color(color)
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def extract_dominant_color(avatar_img: Image.Image) -> str:
    """从玩家头像中提取高辨识度主色（返回 #RRGGBB）。"""
    import numpy as np

    small = avatar_img.convert("RGBA").resize((16, 16), Image.Resampling.NEAREST)
    arr = np.array(small, dtype=np.float32)

    bins = 24
    bin_weights = np.zeros(bins, dtype=np.float64)
    bin_rgb_sum = np.zeros((bins, 3), dtype=np.float64)

    all_rgb: list[tuple[float, float, float]] = []
    for y in range(16):
        for x in range(16):
            r, g, b, a = arr[y, x]
            if a < 128:
                continue
            rn, gn, bn = r / 255.0, g / 255.0, b / 255.0
            all_rgb.append((rn, gn, bn))
            h, s, v = colorsys.rgb_to_hsv(rn, gn, bn)
            if v < 0.14 or (v > 0.96 and s < 0.12) or s < 0.14:
                continue
            weight = (s ** 1.4) * (0.4 + 0.6 * v)
            if 0.04 <= h <= 0.11 and s < 0.45 and v > 0.65:
                weight *= 0.45
            idx = int(h * bins) % bins
            bin_weights[idx] += weight
            bin_rgb_sum[idx] += np.array([rn, gn, bn]) * weight

    if bin_weights.max() > 0:
        smoothed = np.array(
            [bin_weights[(i - 1) % bins] * 0.25 + bin_weights[i] + bin_weights[(i + 1) % bins] * 0.25 for i in range(bins)]
        )
        best = int(np.argmax(smoothed))
        if bin_weights[best] > 0:
            avg_rgb = bin_rgb_sum[best] / bin_weights[best]
        else:
            nb = (best + 1) % bins if bin_weights[(best + 1) % bins] >= bin_weights[(best - 1) % bins] else (best - 1) % bins
            avg_rgb = bin_rgb_sum[nb] / bin_weights[nb]
        h, s, v = colorsys.rgb_to_hsv(*avg_rgb)
        s = min(0.88, max(0.48, s))
        v = min(0.92, max(0.45, v))
        rr, gg, bb = colorsys.hsv_to_rgb(h, s, v)
        return f"#{int(round(rr * 255)):02X}{int(round(gg * 255)):02X}{int(round(bb * 255)):02X}"

    if all_rgb:
        avg_v = sum(max(c) for c in all_rgb) / len(all_rgb)
        return "#4B5563" if avg_v < 0.4 else "#64748B"
    return "#3B82F6"


def load_font(font_size: int, font_path: str = "") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [font_path] if font_path else []
    candidates.extend(FONT_CANDIDATES)
    for fp in candidates:
        if fp and Path(fp).exists():
            try:
                return ImageFont.truetype(fp, font_size)
            except Exception:
                continue
    return ImageFont.load_default()


def dilate_alpha_circular(alpha: np.ndarray, radius: int) -> np.ndarray:
    """使用平滑圆形距离场对 alpha 通道做抗锯齿膨胀，生成圆润描边。"""
    import numpy as np

    if radius <= 0:
        return alpha.copy()
    h, w = alpha.shape
    a_f = alpha.astype(np.float32) / 255.0
    out = np.zeros((h, w), dtype=np.float32)
    r_ceil = int(math.ceil(radius))
    for dy in range(-r_ceil, r_ceil + 1):
        for dx in range(-r_ceil, r_ceil + 1):
            dist = math.hypot(dx, dy)
            if dist > radius + 0.75:
                continue
            falloff = 1.0 if dist <= radius - 0.5 else max(0.0, min(1.0, (radius + 0.5 - dist)))
            if falloff <= 0.0:
                continue
            y0_src = max(0, -dy)
            y1_src = min(h, h - dy)
            x0_src = max(0, -dx)
            x1_src = min(w, w - dx)
            y0_dst = max(0, dy)
            y1_dst = min(h, h + dy)
            x0_dst = max(0, dx)
            x1_dst = min(w, w + dx)
            shifted = a_f[y0_src:y1_src, x0_src:x1_src] * falloff
            np.maximum(out[y0_dst:y1_dst, x0_dst:x1_dst], shifted, out=out[y0_dst:y1_dst, x0_dst:x1_dst])
    return np.clip(out * 255.0, 0, 255).astype(np.uint8)


def render_badge(
    avatar_img: Image.Image,
    nickname: str,
    outline_color: str = "",
    avatar_size: int = 64,
    font_size: int = 0,
    outline_width: int = 6,
    style: str = "outline",
    font_path: str = "",
) -> tuple[Image.Image, str]:
    """渲染「头像 + 白色昵称 + 彩色整体描边」透明背景 PNG。"""
    import numpy as np

    resolved_color = normalize_hex_color(outline_color) if outline_color else extract_dominant_color(avatar_img)
    rgb = hex_to_rgb(resolved_color)

    if font_size <= 0:
        font_size = max(24, int(round(avatar_size * 0.64)))

    font = load_font(font_size, font_path)
    avatar = avatar_img.convert("RGBA").resize((avatar_size, avatar_size), Image.Resampling.NEAREST)

    dummy = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    bbox = ImageDraw.Draw(dummy).textbbox((0, 0), nickname, font=font)
    text_w = max(1, math.ceil(bbox[2] - bbox[0]))
    text_h = max(1, math.ceil(bbox[3] - bbox[1]))

    gap = max(12, int(round(avatar_size * 0.24)))
    shadow_pad = 6
    pad = outline_width + shadow_pad + 6

    if style == "pill":
        inner_pad_x = max(14, int(round(avatar_size * 0.24)))
        inner_pad_y = max(8, int(round(avatar_size * 0.14)))
        content_h = max(avatar_size, text_h)
        pill_w = inner_pad_x * 2 + avatar_size + gap + text_w + 4
        pill_h = inner_pad_y * 2 + content_h
        canvas_w = pill_w + pad * 2
        canvas_h = pill_h + pad * 2

        canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        radius = min(pill_h // 2, max(16, int(round(avatar_size * 0.28))))

        shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle(
            [pad, pad + 3, pad + pill_w, pad + pill_h + 3],
            radius=radius,
            fill=(0, 0, 0, 125),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=4))
        canvas = Image.alpha_composite(canvas, shadow)

        pill_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        ImageDraw.Draw(pill_layer).rounded_rectangle(
            [pad, pad, pad + pill_w, pad + pill_h],
            radius=radius,
            fill=(15, 18, 26, 205),
            outline=(rgb[0], rgb[1], rgb[2], 255),
            width=max(2, outline_width),
        )
        canvas = Image.alpha_composite(canvas, pill_layer)

        av_x = pad + inner_pad_x
        av_y = pad + (pill_h - avatar_size) // 2
        canvas.alpha_composite(avatar, (av_x, av_y))

        txt_x = av_x + avatar_size + gap - bbox[0]
        txt_y = pad + (pill_h - text_h) // 2 - bbox[1]
        ImageDraw.Draw(canvas).text((txt_x, txt_y), nickname, font=font, fill=(255, 255, 255, 255))
        return canvas, resolved_color

    content_w = avatar_size + gap + text_w
    content_h = max(avatar_size, text_h)
    canvas_w = content_w + pad * 2
    canvas_h = content_h + pad * 2

    fg = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    av_x = pad
    av_y = pad + (content_h - avatar_size) // 2
    fg.alpha_composite(avatar, (av_x, av_y))

    txt_x = av_x + avatar_size + gap - bbox[0]
    txt_y = pad + (content_h - text_h) // 2 - bbox[1]
    ImageDraw.Draw(fg).text((txt_x, txt_y), nickname, font=font, fill=(255, 255, 255, 255))

    fg_alpha = np.array(fg.split()[3], dtype=np.uint8)
    outline_alpha = dilate_alpha_circular(fg_alpha, outline_width)

    shadow_alpha = Image.fromarray(outline_alpha, mode="L").filter(ImageFilter.GaussianBlur(radius=3.0))
    shadow_img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    shadow_fill = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 115))
    shadow_mask = shadow_alpha.point(lambda p: int(p * 0.55))
    shadow_img.paste(shadow_fill, (0, 3), shadow_mask)

    outline_img = Image.new("RGBA", (canvas_w, canvas_h), (rgb[0], rgb[1], rgb[2], 0))
    outline_img.putalpha(Image.fromarray(outline_alpha, mode="L"))

    result = Image.alpha_composite(shadow_img, outline_img)
    result = Image.alpha_composite(result, fg)
    return result, resolved_color


def _extract_player_names(p: dict[str, Any]) -> list[str]:
    names: list[str] = []
    raw_names = p.get("names")
    if isinstance(raw_names, list):
        names.extend(str(x).strip() for x in raw_names if str(x).strip())
    if not names:
        if p.get("nickname"):
            names.append(str(p["nickname"]).strip())
        for a in p.get("aliases") or []:
            if str(a).strip():
                names.append(str(a).strip())
    return names


def _find_player_record(project_path: Path, query: str) -> tuple[dict[str, Any] | None, Path]:
    resolved = resolve_project_file(project_path, "project.json")
    proj_dir = resolved.parent.resolve()
    if not resolved.is_file():
        return None, proj_dir
    try:
        proj = json.loads(resolved.read_text(encoding="utf-8"))
    except Exception:
        return None, proj_dir
    want = str(query or "").strip().lower()
    if not want:
        return None, proj_dir
    for p in proj.get("players", []):
        keys = [str(p.get("mc_id") or ""), str(p.get("uuid") or "")] + _extract_player_names(p)
        if any(k.strip().lower() == want for k in keys if k.strip()):
            return p, proj_dir
    return None, proj_dir


# ==================== CLI 子命令 ====================

def cmd_fetch_avatar(args: argparse.Namespace) -> None:
    cache_dir = Path(args.cache_dir) if args.cache_dir else default_avatar_cache_dir()
    avatar_path, source = fetch_avatar(
        mc_id=args.mc_id,
        uuid_str=args.uuid or "",
        skin_url=args.skin_url or "",
        replay_path=Path(args.replay) if args.replay else None,
        cache_dir=cache_dir,
        size=args.size,
        force_refresh=args.refresh,
    )
    img = Image.open(avatar_path).convert("RGBA")
    dom_color = extract_dominant_color(img)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out, format="PNG")
        avatar_path = out
    print(
        json.dumps(
            {
                "mc_id": args.mc_id,
                "avatar_path": str(avatar_path.resolve()),
                "source": source,
                "dominant_color": dom_color,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_render(args: argparse.Namespace) -> None:
    print(json.dumps(render_from_options(args), ensure_ascii=False, indent=2))


def render_from_options(args: argparse.Namespace) -> dict[str, Any]:
    proj_path = resolve_project_file(args.project, "project.json")
    player_query = str(args.player or args.mc_id or "").strip()
    if not player_query:
        raise ValueError("必须指定 --player（从 project.json 查找）或 --mc-id")

    p_rec, proj_dir = _find_player_record(proj_path, player_query)
    p_names = _extract_player_names(p_rec) if p_rec else []
    mc_id = str(args.mc_id or (p_rec or {}).get("mc_id") or player_query).strip()
    nickname = str(args.nickname or (p_names[0] if p_names else "") or mc_id).strip()
    uuid_str = str(args.uuid or (p_rec or {}).get("uuid") or "").strip()
    skin_url = str(args.skin_url or (p_rec or {}).get("skin_url") or "").strip()
    replay_raw = str(args.replay or (p_rec or {}).get("replay_zip") or "").strip()
    replay_path = resolve_rel_path(replay_raw, proj_dir) if replay_raw else None
    cache_dir = Path(args.cache_dir) if args.cache_dir else default_avatar_cache_dir(proj_dir if proj_path.is_file() else None)

    p_avatar_raw = str((p_rec or {}).get("avatar_path") or "").strip()
    p_avatar_path = resolve_rel_path(p_avatar_raw, proj_dir) if p_avatar_raw else None

    if args.avatar:
        avatar_path = Path(args.avatar)
        if not avatar_path.exists():
            raise FileNotFoundError(f"头像文件不存在: {avatar_path}")
        source = "local"
    elif p_avatar_path and p_avatar_path.exists() and not args.refresh:
        avatar_path = p_avatar_path
        source = str((p_rec or {}).get("avatar_source") or "project_cache")
    else:
        avatar_path, source = fetch_avatar(
            mc_id=mc_id,
            uuid_str=uuid_str,
            skin_url=skin_url,
            replay_path=replay_path,
            cache_dir=cache_dir,
            force_refresh=args.refresh,
        )

    avatar_img = Image.open(avatar_path).convert("RGBA")
    resolved_color = normalize_hex_color(args.color) if str(args.color or "").strip() else extract_dominant_color(avatar_img)

    target_base = proj_dir if proj_path.is_file() else Path.cwd()
    if args.output:
        out_path = resolve_output_path(args.output, target_base)
    else:
        out_path = (target_base / "badges" / f"badge_{safe_filename(mc_id)}_{resolved_color.lstrip('#')}.png").resolve()

    cached = False
    if out_path.exists() and out_path.stat().st_size > 0 and not args.force:
        with Image.open(out_path) as existing_img:
            size = [existing_img.width, existing_img.height]
        cached = True
    else:
        badge_img, resolved_color = render_badge(
            avatar_img=avatar_img,
            nickname=nickname,
            outline_color=resolved_color,
            avatar_size=args.avatar_size,
            font_size=args.font_size,
            outline_width=args.outline_width,
            style=args.style,
            font_path=args.font or "",
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        badge_img.save(out_path, format="PNG")
        size = [badge_img.width, badge_img.height]

    try:
        rel_out = str(out_path.relative_to(proj_dir if proj_path.exists() else Path.cwd())).replace("\\", "/")
    except ValueError:
        rel_out = str(out_path)

    return {
        "ok": True,
        "mc_id": mc_id,
        "nickname": nickname,
        "avatar_source": source,
        "color": resolved_color,
        "style": args.style,
        "size": size,
        "cached": cached,
        "output": str(out_path),
        "rel_output": rel_out,
    }


def register_subcommands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_fetch = sub.add_parser("fetch-avatar", help="拉取玩家头像并提取主色")
    p_fetch.add_argument("mc_id", help="Minecraft 玩家用户名")
    p_fetch.add_argument("--uuid", default="", help="可选 UUID")
    p_fetch.add_argument("--skin-url", default="", help="可选回放内嵌皮肤 URL")
    p_fetch.add_argument("--replay", default="", help="可选录制包 .zip 路径（优先提取包内嵌皮肤）")
    p_fetch.add_argument("--size", type=int, default=128)
    p_fetch.add_argument("--cache-dir", default="", help="头像缓存目录（默认 <当前项目>/cache/avatars）")
    p_fetch.add_argument("--refresh", action="store_true")
    p_fetch.add_argument("-o", "--output", default="", help="另存路径（可选）")
    p_fetch.set_defaults(func=cmd_fetch_avatar)

    p_ren = sub.add_parser("render", help="按显式颜色/样式按需生成单个玩家顶部铭牌 PNG（同色默认复用缓存）")
    p_ren.add_argument("--player", default="", help="从 project.json 查找的玩家 MC ID / 昵称 / 别名")
    p_ren.add_argument("--mc-id", default="", help="直接指定 Minecraft 玩家用户名（可替代 --player）")
    p_ren.add_argument("--project", default="", help="project.json 路径（默认自动查找当前目录 project.json）")
    p_ren.add_argument("--nickname", default="", help="铭牌显示称呼（留空时从 project.json 读取，否则使用 mc-id）")
    p_ren.add_argument("--uuid", default="", help="可选 UUID")
    p_ren.add_argument("--skin-url", default="", help="可选回放内嵌皮肤 URL")
    p_ren.add_argument("--replay", default="", help="可选录制包 .zip 路径（优先提取包内嵌皮肤）")
    p_ren.add_argument("--avatar", default="", help="可选本地头像路径（跳过联网拉取）")
    p_ren.add_argument("--color", default="", help="显式描边颜色 #RRGGBB（留空则自动提取头像主色）")
    p_ren.add_argument("--avatar-size", type=int, default=64, help="头像像素尺寸（默认 64）")
    p_ren.add_argument("--font-size", type=int, default=0, help="文字字号（默认按头像大小自适应）")
    p_ren.add_argument("--outline-width", type=int, default=6, help="彩色描边粗细 px（默认 6）")
    p_ren.add_argument("--style", choices=["outline", "pill"], default="outline", help="outline=透明整体描边 / pill=圆角半透明底+描边")
    p_ren.add_argument("--font", default="", help="自定义字体路径")
    p_ren.add_argument("--cache-dir", default="", help="头像缓存目录（默认 <当前项目>/cache/avatars）")
    p_ren.add_argument("--refresh", action="store_true", help="强制重新拉取头像")
    p_ren.add_argument("--force", action="store_true", help="即使目标铭牌 PNG 已存在也强制重新渲染")
    p_ren.add_argument("-o", "--output", default="", help="输出 PNG 路径（留空默认 badges/badge_<mc_id>_<HEX>.png）")
    p_ren.set_defaults(func=cmd_render)
