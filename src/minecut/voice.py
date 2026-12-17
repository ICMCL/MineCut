"""Flashback Simple Voice Chat extraction, free local offline ASR, and colored ASS subtitle generator."""

from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import re
import struct
import sys
import tempfile
import uuid
import wave
import zipfile
from pathlib import Path
from typing import Any

from .config import MineCutError, load_asr_config, resolve_project_file, safe_filename, save_json


VOICE_ACTION_RAW = "flashback:action/simple_voice_chat_sound_optional"
VOICE_ACTION_ENCODED = "arcade-replay:action/encoded_simple_voice_chat_sound_optional"
SAMPLE_RATE = 48000
TICKS_PER_SEC = 20.0
SAMPLES_PER_TICK = int(SAMPLE_RATE / TICKS_PER_SEC)  # 2400 samples = 50ms

DEFAULT_MC_VOCAB = [
    "Minecraft",
    "TNT",
    "红队",
    "蓝队",
    "绿队",
    "黄队",
    "末影珍珠",
    "末影龙",
    "金苹果",
    "附魔金苹果",
    "下界合金",
    "钻石套",
    "黑曜石",
    "刷怪笼",
    "苦力怕",
    "凋灵",
    "潜影盒",
    "鞘翅",
    "烟花火箭",
    "重生锚",
    "不死图腾",
    "村民",
    "铁傀儡",
]


def read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def extract_embedded_profiles(raw: bytes) -> dict[str, dict[str, str]]:
    """从 c*.flashback 字节流中提取内嵌的玩家 textures JSON（含 UUID、用户名、皮肤 URL）。"""
    profiles: dict[str, dict[str, str]] = {}
    for m in re.finditer(rb"[A-Za-z0-9+/=]{120,1600}", raw):
        try:
            decoded = base64.b64decode(m.group(0), validate=False).decode("utf-8", errors="strict")
        except Exception:
            continue
        if '"textures"' not in decoded or '"profileName"' not in decoded:
            continue
        try:
            obj = json.loads(decoded)
        except Exception:
            continue
        pid_raw = str(obj.get("profileId") or "").replace("-", "").lower()
        pname = str(obj.get("profileName") or "").strip()
        skin_url = str(obj.get("textures", {}).get("SKIN", {}).get("url") or "").strip()
        if pid_raw and len(pid_raw) == 32:
            uid = str(uuid.UUID(pid_raw))
            profiles[uid] = {"uuid": uid, "mc_id": pname, "skin_url": skin_url}
    return profiles


DATE_OR_NUMERIC_PREFIX_RE = re.compile(r"^(?:\d{4}[-_.]\d{1,2}(?:[-_.]\d{1,2})?|\d{6,})$")


def parse_owner_from_replay(zf: zipfile.ZipFile, zip_path: Path) -> dict[str, Any]:
    """提取该 zip 对应的录制主体玩家名与 UUID（优先 arcade_replay_meta.json，回退文件名前缀并拦截日期前缀）。"""
    mc_id = ""
    uid = ""
    source = ""
    if "arcade_replay_meta.json" in zf.namelist():
        try:
            arcade = json.loads(zf.read("arcade_replay_meta.json").decode("utf-8", errors="replace"))
            mc_id = str(arcade.get("name") or "").strip()
            if mc_id:
                source = "arcade_replay_meta"
            loc = str(arcade.get("location") or "")
            m = re.search(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})", loc)
            if m:
                uid = m.group(1).lower()
        except Exception:
            pass

    owner_unresolved = False
    if not mc_id:
        stem = zip_path.stem
        cand = stem.split("_", 1)[0].strip() if "_" in stem else stem.strip()
        if not cand or DATE_OR_NUMERIC_PREFIX_RE.match(cand):
            owner_unresolved = True
            source = "unresolved_date_prefix"
        else:
            mc_id = cand
            source = "filename_prefix"

    return {"mc_id": mc_id, "uuid": uid, "owner_unresolved": owner_unresolved, "source": source}


def _ordered_chunk_names(meta: dict[str, Any], names: set[str]) -> list[str]:
    chunks_meta = meta.get("chunks") or {}
    if chunks_meta:
        return [c for c in chunks_meta.keys() if c in names]
    return sorted(
        [n for n in names if n.endswith(".flashback")],
        key=lambda s: int(re.sub(r"\D+", "", s) or "0"),
    )


def inspect_replay_light(zip_path: Path, max_scan_bytes: int = 8 * 1024 * 1024) -> dict[str, Any]:
    """轻量毫秒级解析 Flashback zip：仅读元数据与首分片头部提取玩家皮肤档案，不解压语音帧。"""
    if not zip_path.exists():
        raise FileNotFoundError(f"录制包不存在: {zip_path}")

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        meta = json.loads(zf.read("metadata.json").decode("utf-8")) if "metadata.json" in names else {}
        arcade = json.loads(zf.read("arcade_replay_meta.json").decode("utf-8")) if "arcade_replay_meta.json" in names else {}
        owner = parse_owner_from_replay(zf, zip_path)
        chunk_names = _ordered_chunk_names(meta, names)

        profiles: dict[str, dict[str, str]] = {}
        if chunk_names:
            with zf.open(chunk_names[0], "r") as fp:
                head = fp.read(max_scan_bytes)
            profiles.update(extract_embedded_profiles(head))

        total_ticks = int(meta.get("total_ticks") or 0)

    if owner["uuid"] and owner["uuid"] not in profiles:
        profiles[owner["uuid"]] = {"uuid": owner["uuid"], "mc_id": owner["mc_id"], "skin_url": ""}
    elif owner["uuid"] and owner["uuid"] in profiles and not profiles[owner["uuid"]].get("mc_id") and owner["mc_id"]:
        profiles[owner["uuid"]]["mc_id"] = owner["mc_id"]

    return {
        "zip_path": str(zip_path.resolve()),
        "owner": owner,
        "meta": meta,
        "arcade_meta": arcade,
        "mc_version": meta.get("version_string"),
        "world_name": meta.get("world_name"),
        "total_ticks": total_ticks,
        "duration_sec": round(total_ticks / TICKS_PER_SEC, 3),
        "record_voice_chat": arcade.get("settings", {}).get("record_voice_chat"),
        "compress_voice_chat_data": arcade.get("settings", {}).get("compress_voice_chat_data"),
        "profiles": profiles,
    }


def find_skin_url_in_replay(replay_zip: Path, mc_id: str = "", uuid_str: str = "") -> str:
    """从 Flashback 录制包内嵌玩家档案中轻量查找指定玩家的皮肤 URL。"""
    if not replay_zip or not replay_zip.exists():
        return ""
    want_id = mc_id.strip().lower()
    want_uuid = uuid_str.replace("-", "").strip().lower()
    try:
        info = inspect_replay_light(replay_zip)
    except Exception:
        return ""
    for prof in info.get("profiles", {}).values():
        s_url = str(prof.get("skin_url") or "").strip()
        if not s_url:
            continue
        pid = str(prof.get("uuid") or "").replace("-", "").strip().lower()
        pname = str(prof.get("mc_id") or "").strip().lower()
        if (want_uuid and pid == want_uuid) or (want_id and pname == want_id):
            return s_url
    return ""


def parse_flashback_chunk(
    data: bytes,
    tick_offset: int,
    voice_packets: dict[str, list[tuple[int, bytes]]],
    encoded_counts: dict[str, int],
) -> int:
    """解析单个 cN.flashback 分片，收集原始 PCM 语音包，返回该分片包含的 tick 数。"""
    if len(data) < 8:
        return 0
    if struct.unpack_from(">I", data, 0)[0] != 0xD780E884:
        return 0

    pos = 4
    n_actions, pos = read_varint(data, pos)
    actions: list[str] = []
    for _ in range(n_actions):
        s_len, pos = read_varint(data, pos)
        actions.append(data[pos : pos + s_len].decode("utf-8", errors="replace"))
        pos += s_len

    pos += 4  # 跳过 4 字节 snapshot size 头
    tick = 0
    n_len = len(data)

    while pos < n_len:
        aid, pos = read_varint(data, pos)
        if aid >= len(actions) or pos + 4 > n_len:
            break
        length = struct.unpack_from(">I", data, pos)[0]
        pos += 4
        if pos + length > n_len:
            break
        payload = data[pos : pos + length]
        pos += length
        aname = actions[aid]

        if aname == "flashback:action/next_tick":
            tick += 1
        elif aname == VOICE_ACTION_RAW and length >= 20:
            speaker_uuid = str(uuid.UUID(bytes=payload[:16]))
            n_samples, p2 = read_varint(payload, 16)
            pcm_bytes_len = n_samples * 2
            if p2 + pcm_bytes_len <= length and n_samples > 0:
                voice_packets.setdefault(speaker_uuid, []).append((tick_offset + tick, payload[p2 : p2 + pcm_bytes_len]))
        elif aname == VOICE_ACTION_ENCODED and length >= 16:
            speaker_uuid = str(uuid.UUID(bytes=payload[:16]))
            encoded_counts[speaker_uuid] = encoded_counts.get(speaker_uuid, 0) + 1

    return tick


def analyze_replay(zip_path: Path) -> dict[str, Any]:
    """解析整个 Flashback zip：元数据、内嵌玩家皮肤档案、分说话人原始语音包。"""
    if not zip_path.exists():
        raise FileNotFoundError(f"录制包不存在: {zip_path}")

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        meta = json.loads(zf.read("metadata.json").decode("utf-8")) if "metadata.json" in names else {}
        arcade = json.loads(zf.read("arcade_replay_meta.json").decode("utf-8")) if "arcade_replay_meta.json" in names else {}
        owner = parse_owner_from_replay(zf, zip_path)

        chunk_names = _ordered_chunk_names(meta, names)

        profiles: dict[str, dict[str, str]] = {}
        voice_packets: dict[str, list[tuple[int, bytes]]] = {}
        encoded_counts: dict[str, int] = {}
        tick_offset = 0

        for idx, cname in enumerate(chunk_names):
            raw = zf.read(cname)
            # Player profiles appear in the initial chunk(s); avoid regex scanning huge later chunks unnecessarily
            if idx == 0 or not profiles:
                profiles.update(extract_embedded_profiles(raw[: 8 * 1024 * 1024]))
            tick_offset += parse_flashback_chunk(raw, tick_offset, voice_packets, encoded_counts)

        total_ticks = int(meta.get("total_ticks") or tick_offset)

    if owner["uuid"] and owner["uuid"] not in profiles:
        profiles[owner["uuid"]] = {"uuid": owner["uuid"], "mc_id": owner["mc_id"], "skin_url": ""}
    elif owner["uuid"] and owner["uuid"] in profiles and not profiles[owner["uuid"]].get("mc_id") and owner["mc_id"]:
        profiles[owner["uuid"]]["mc_id"] = owner["mc_id"]

    return {
        "zip_path": str(zip_path.resolve()),
        "owner": owner,
        "meta": meta,
        "arcade_meta": arcade,
        "mc_version": meta.get("version_string"),
        "world_name": meta.get("world_name"),
        "total_ticks": total_ticks,
        "duration_sec": round(total_ticks / TICKS_PER_SEC, 3),
        "profiles": profiles,
        "voice_packets": voice_packets,
        "encoded_voice_counts": encoded_counts,
    }


def _find_lowest_energy_split(pcm_le: bytearray, start_sec: float, end_sec: float) -> float:
    """Locate the quietest 100ms frame in the second half of [start_sec, end_sec] for clean sentence splitting."""
    win_samples = int(SAMPLE_RATE * 0.1)
    search_start = int((start_sec + (end_sec - start_sec) * 0.5) * SAMPLE_RATE)
    search_end = min(len(pcm_le) // 2, int(end_sec * SAMPLE_RATE))
    if search_end - search_start < win_samples * 2:
        return (start_sec + end_sec) / 2.0

    best_pos = search_end
    best_energy = float("inf")
    step = win_samples
    for pos in range(search_start, search_end - win_samples, step):
        chunk = pcm_le[pos * 2 : (pos + win_samples) * 2]
        n = len(chunk) // 2
        if n <= 0:
            continue
        samples = struct.unpack(f"<{n}h", chunk)
        energy = sum(s * s for s in samples) / n
        if energy < best_energy:
            best_energy = energy
            best_pos = pos + n // 2
    return best_pos / SAMPLE_RATE


def packets_to_pcm_and_segments(
    packets: list[tuple[int, bytes]],
    total_ticks: int,
    silence_gap_sec: float = 0.65,
    rms_threshold: int = 120,
    max_segment_sec: float = 10.0,
) -> tuple[bytearray, list[dict[str, Any]]]:
    """将某位玩家的所有 20ms 大端 PCM 包对齐到总时间轴，输出小端 WAV PCM 字节与自然发言句段列表。"""
    total_samples = max(1, int(round(total_ticks * SAMPLES_PER_TICK))) + SAMPLE_RATE
    pcm_out = bytearray(total_samples * 2)

    cursor_sample = 0
    active_intervals: list[tuple[float, float]] = []

    for tick, pcm_be in packets:
        n_samples = len(pcm_be) // 2
        if n_samples <= 0:
            continue
        tick_sample = int(tick * SAMPLES_PER_TICK)
        if tick_sample > cursor_sample + int(SAMPLE_RATE * 0.12) or tick_sample + int(SAMPLE_RATE * 0.12) < cursor_sample:
            start_sample = tick_sample
        else:
            start_sample = cursor_sample

        end_sample = start_sample + n_samples
        if end_sample * 2 > len(pcm_out):
            pcm_out.extend(b"\x00" * (end_sample * 2 - len(pcm_out)))

        samples = struct.unpack(f">{n_samples}h", pcm_be)
        pcm_out[start_sample * 2 : end_sample * 2] = struct.pack(f"<{n_samples}h", *samples)

        mean_sq = sum(s * s for s in samples) / n_samples
        if mean_sq >= rms_threshold * rms_threshold:
            active_intervals.append((start_sample / SAMPLE_RATE, end_sample / SAMPLE_RATE))

        cursor_sample = end_sample

    raw_segments: list[dict[str, Any]] = []
    for s, e in active_intervals:
        if not raw_segments or s - raw_segments[-1]["end_sec"] > silence_gap_sec:
            raw_segments.append({"start_sec": s, "end_sec": e})
        else:
            raw_segments[-1]["end_sec"] = max(raw_segments[-1]["end_sec"], e)

    segments: list[dict[str, Any]] = []
    for seg in raw_segments:
        cur_s = max(0.0, seg["start_sec"] - 0.08)
        cur_e = seg["end_sec"] + 0.12
        while max_segment_sec > 0 and (cur_e - cur_s) > max_segment_sec:
            split_pt = _find_lowest_energy_split(pcm_out, cur_s, cur_s + max_segment_sec)
            if split_pt <= cur_s + 0.5:
                split_pt = cur_s + max_segment_sec
            segments.append({"start_sec": cur_s, "end_sec": split_pt})
            cur_s = split_pt
        segments.append({"start_sec": cur_s, "end_sec": cur_e})

    for seg in segments:
        seg["start_sec"] = round(seg["start_sec"], 3)
        seg["end_sec"] = round(seg["end_sec"], 3)
        seg["start_tick"] = int(round(seg["start_sec"] * TICKS_PER_SEC))
        seg["end_tick"] = int(round(seg["end_sec"] * TICKS_PER_SEC))
        seg["duration_sec"] = round(seg["end_sec"] - seg["start_sec"], 3)

    target_len = max(int(round(total_ticks * SAMPLES_PER_TICK)), cursor_sample) * 2
    return pcm_out[:target_len], segments


def _extract_names_from_player(p: dict[str, Any]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()

    def _push(v: Any) -> None:
        s = str(v or "").strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            names.append(s)

    raw_names = p.get("names")
    if isinstance(raw_names, list):
        for x in raw_names:
            _push(x)
    if not names:
        _push(p.get("nickname"))
        for a in p.get("aliases") or []:
            _push(a)
    return names


def load_project_player_lookup(project_path: Path | None) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    by_uuid: dict[str, dict[str, Any]] = {}
    by_key: dict[str, dict[str, Any]] = {}
    if not project_path:
        return by_uuid, by_key
    resolved = resolve_project_file(project_path, "project.json")
    if not resolved.is_file():
        return by_uuid, by_key
    proj = json.loads(resolved.read_text(encoding="utf-8"))

    for p in proj.get("players", []):
        entry = dict(p)
        names = _extract_names_from_player(entry)
        entry["names"] = names
        entry["nickname"] = names[0] if names else str(entry.get("mc_id") or "")
        if entry.get("uuid"):
            by_uuid[str(entry["uuid"]).lower()] = entry
        if entry.get("mc_id"):
            by_key[str(entry["mc_id"]).lower()] = entry
        for nm in names:
            by_key[nm.lower()] = entry
    return by_uuid, by_key


def _is_raw_uuid_or_hex_placeholder(word: str) -> bool:
    """Return True for raw 36-char UUIDs or 8-char hex-only UID prefixes that would pollute ASR."""
    s = str(word or "").strip()
    if not s:
        return True
    if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", s):
        return True
    if re.fullmatch(r"[0-9a-fA-F]{32}", s):
        return True
    return False


def _resolve_project_path(project_path: Path | None, hint_dirs: list[Path] | None = None) -> Path | None:
    """Resolve project.json (accepting a project dir or file), falling back to sibling/parent dirs."""
    if project_path is not None:
        resolved = resolve_project_file(project_path, "project.json")
        if resolved.is_file():
            return resolved
    for d in hint_dirs or []:
        for cand in (d / "project.json", d.parent / "project.json"):
            if cand.is_file():
                return cand
    return resolve_project_file(project_path, "project.json") if project_path is not None else None


def build_vocab_context(
    project_path: Path | None,
    extra_words: list[str] | None = None,
    include_default_mc: bool = True,
    manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    从 project.json、voice_manifest.json 与自定义热词组装词表：
    - prompt_text    : 用于 faster-whisper initial_prompt
    - hotwords_text  : 用于 faster-whisper 原生 hotwords 参数
    - hotwords_pairs : 用于 sherpa-onnx Transducer 的 [(word, boost_score), ...]
    """
    priority_words: list[str] = []
    normal_words: list[str] = []
    seen: set[str] = set()

    def add_word(target: list[str], w: str, *, skip_uuid_prefix: str = "") -> None:
        cleaned = str(w or "").strip()
        if not cleaned or len(cleaned) > 40 or _is_raw_uuid_or_hex_placeholder(cleaned):
            return
        if skip_uuid_prefix and cleaned.lower() == skip_uuid_prefix[:8].lower():
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            target.append(cleaned)

    if project_path and project_path.exists():
        try:
            proj = json.loads(project_path.read_text(encoding="utf-8"))
            for p in proj.get("players", []):
                uid_str = str(p.get("uuid") or "")
                for nm in _extract_names_from_player(p):
                    add_word(priority_words, nm, skip_uuid_prefix=uid_str)
                add_word(priority_words, p.get("mc_id", ""), skip_uuid_prefix=uid_str)
        except Exception:
            pass

    if isinstance(manifest, dict):
        for tr in manifest.get("tracks") or []:
            uid_str = str(tr.get("uuid") or "")
            add_word(priority_words, tr.get("nickname", ""), skip_uuid_prefix=uid_str)
            add_word(priority_words, tr.get("mc_id", ""), skip_uuid_prefix=uid_str)

    for w in extra_words or []:
        for part in re.split(r"[,，;；\n]+", str(w)):
            add_word(normal_words, part)

    if include_default_mc:
        for w in DEFAULT_MC_VOCAB:
            add_word(normal_words, w)

    prompt_parts: list[str] = ["Minecraft 多人联机游戏语音对话。"]
    if priority_words:
        prompt_parts.append("出场玩家与称呼：" + "、".join(priority_words[:30]) + "。")
    if normal_words:
        prompt_parts.append("常用词汇：" + "、".join(normal_words[:40]) + "。")

    # faster-whisper hotwords expects space-separated phrases/terms
    hotwords_list = priority_words[:30] + normal_words[:20]

    return {
        "priority_words": priority_words,
        "normal_words": normal_words,
        "prompt_text": "".join(prompt_parts),
        "hotwords_text": " ".join(hotwords_list),
        "hotwords_pairs": [(w, 2.5) for w in priority_words] + [(w, 1.5) for w in normal_words],
    }


def resolve_asr_backend(requested: str, cfg: dict[str, Any]) -> str:
    req = (requested or "").strip().lower()
    if req and req != "auto":
        return req
    cfg_backend = str(cfg.get("backend") or os.environ.get("MINECUT_ASR_BACKEND") or "").strip().lower()
    if cfg_backend and cfg_backend != "auto":
        return cfg_backend
    if importlib.util.find_spec("faster_whisper") is not None:
        return "faster-whisper"
    if importlib.util.find_spec("sherpa_onnx") is not None:
        return "sherpa-onnx"
    raise RuntimeError(
        "未检测到可用的免费本地 ASR 引擎。请任选其一安装：\n"
        "  1) 本地 faster-whisper（CPU int8，支持注入昵称/热词提示词）：pip install faster-whisper\n"
        "  2) 本地 sherpa-onnx（ONNX CPU，Transducer/Zipformer 原生热词加权 / SenseVoice）：pip install sherpa-onnx 并配置 --model-dir"
    )


def _read_wav_float32(wav_path: Path) -> tuple[Any, int]:
    import numpy as np

    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if sampwidth != 2:
        raise ValueError(f"仅支持 16-bit PCM WAV，当前 sampwidth={sampwidth}: {wav_path}")
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)
    return arr, sr


class _ASRRunner:
    """统一封装免费本地 ASR 引擎（faster-whisper / sherpa-onnx）的单句音频转录接口。"""

    def __init__(
        self,
        backend: str,
        model: str,
        model_dir: str,
        sherpa_type: str,
        language: str,
        device: str,
        compute_type: str,
        vocab: dict[str, Any],
        hotwords_score: float = 1.5,
        threads: int = 4,
    ) -> None:
        self.backend = backend
        self.model = model
        self.model_dir = model_dir
        self.sherpa_type = sherpa_type
        self.language = language
        self.device = device
        self.compute_type = compute_type
        self.vocab = vocab
        self.hotwords_score = hotwords_score
        self.threads = threads
        self._engine: Any = None
        self._tmp_hotwords_file: Path | None = None
        self._init_backend()

    def _init_backend(self) -> None:
        if self.backend == "faster-whisper":
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise RuntimeError("未安装 faster-whisper，请先执行: pip install faster-whisper") from exc
            model_name = self.model or "small"
            self._engine = WhisperModel(model_name, device=self.device or "cpu", compute_type=self.compute_type or "int8")
            print(f"[ASR] 已加载 faster-whisper: model={model_name}, device={self.device}, compute={self.compute_type}", file=sys.stderr, flush=True)
            return

        if self.backend == "sherpa-onnx":
            try:
                import sherpa_onnx
            except ImportError as exc:
                raise RuntimeError("未安装 sherpa-onnx，请先执行: pip install sherpa-onnx") from exc
            if not self.model_dir:
                raise RuntimeError("使用 sherpa-onnx 时必须指定 --model-dir（或在当前项目 config.json / 全局模板的 asr.modelDir 配置模型目录）")
            mdir = Path(self.model_dir).expanduser().resolve()
            if not mdir.exists():
                raise FileNotFoundError(f"sherpa-onnx 模型目录不存在: {mdir}")
            tokens = mdir / "tokens.txt"
            if not tokens.exists():
                raise FileNotFoundError(f"模型目录缺少 tokens.txt: {mdir}")

            def pick_onnx(prefix: str) -> str:
                cands = sorted(mdir.glob(f"{prefix}*.onnx"))
                for c in cands:
                    if "int8" in c.name.lower():
                        return str(c)
                return str(cands[0]) if cands else ""

            arch = (self.sherpa_type or "auto").lower()
            enc, dec, joi, single_model = pick_onnx("encoder"), pick_onnx("decoder"), pick_onnx("joiner"), pick_onnx("model")

            if arch == "auto":
                if enc and dec and joi:
                    arch = "transducer"
                elif "sense" in mdir.name.lower():
                    arch = "sense-voice"
                elif "paraformer" in mdir.name.lower():
                    arch = "paraformer"
                elif single_model:
                    arch = "sense-voice"
                else:
                    raise RuntimeError(f"无法自动识别 sherpa-onnx 模型结构，请显式传 --sherpa-type: {mdir}")

            if arch == "transducer":
                if not (enc and dec and joi):
                    raise RuntimeError(f"Transducer 模型需要 encoder/decoder/joiner *.onnx: {mdir}")
                kwargs: dict[str, Any] = {
                    "tokens": str(tokens),
                    "encoder": enc,
                    "decoder": dec,
                    "joiner": joi,
                    "num_threads": self.threads,
                    "decoding_method": "modified_beam_search",
                }
                if self.vocab.get("hotwords_pairs"):
                    tf = tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix="_hotwords.txt", delete=False)
                    for word, score in self.vocab["hotwords_pairs"]:
                        tf.write(f"{word} :{score:.1f}\n")
                    tf.close()
                    self._tmp_hotwords_file = Path(tf.name)
                    kwargs["hotwords_file"] = str(self._tmp_hotwords_file)
                    kwargs["hotwords_score"] = float(self.hotwords_score)
                self._engine = sherpa_onnx.OfflineRecognizer.from_transducer(**kwargs)
                print(
                    f"[ASR] 已加载 sherpa-onnx (Transducer，热词数={len(self.vocab.get('hotwords_pairs', []))}): {mdir.name}",
                    file=sys.stderr,
                    flush=True,
                )
            elif arch == "sense-voice":
                if not single_model:
                    raise RuntimeError(f"SenseVoice 模型目录缺少 model*.onnx: {mdir}")
                if self.vocab.get("priority_words"):
                    print(
                        "[ASR] 提示：官方 sherpa-onnx SenseVoice (CTC) 不支持热词加权；如需精准注入玩家昵称/专有名词，建议使用 Transducer/Zipformer 或 faster-whisper。",
                        file=sys.stderr,
                        flush=True,
                    )
                self._engine = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=single_model,
                    tokens=str(tokens),
                    num_threads=self.threads,
                    language=self.language if self.language and self.language != "auto" else "auto",
                    use_itn=True,
                )
                print(f"[ASR] 已加载 sherpa-onnx (SenseVoice): {mdir.name}", file=sys.stderr, flush=True)
            elif arch == "paraformer":
                if not single_model:
                    raise RuntimeError(f"Paraformer 模型目录缺少 model*.onnx: {mdir}")
                self._engine = sherpa_onnx.OfflineRecognizer.from_paraformer(
                    paraformer=single_model,
                    tokens=str(tokens),
                    num_threads=self.threads,
                )
                print(f"[ASR] 已加载 sherpa-onnx (Paraformer): {mdir.name}", file=sys.stderr, flush=True)
            else:
                raise ValueError(f"不支持的 sherpa_type: {arch}")
            return

        raise ValueError(f"不支持的本地 ASR 后端: {self.backend}（仅支持 faster-whisper / sherpa-onnx）")

    def close(self) -> None:
        if self._tmp_hotwords_file and self._tmp_hotwords_file.exists():
            self._tmp_hotwords_file.unlink(missing_ok=True)

    def transcribe_clip(self, wav_path: Path, seg_start: float, seg_end: float) -> list[dict[str, Any]]:
        if self.backend == "faster-whisper":
            lang = None if not self.language or self.language == "auto" else self.language
            kwargs: dict[str, Any] = {
                "language": lang,
                "initial_prompt": self.vocab.get("prompt_text") or None,
                "beam_size": 5,
                "vad_filter": False,
                "condition_on_previous_text": False,
            }
            hotwords_text = str(self.vocab.get("hotwords_text") or "").strip()
            if hotwords_text:
                import inspect

                try:
                    if "hotwords" in inspect.signature(self._engine.transcribe).parameters:
                        kwargs["hotwords"] = hotwords_text
                except (TypeError, ValueError):
                    pass
            segments, _ = self._engine.transcribe(str(wav_path), **kwargs)
            items: list[dict[str, Any]] = []
            for s in segments:
                txt = str(s.text or "").strip()
                if txt:
                    items.append(
                        {
                            "start": round(seg_start + float(s.start), 3),
                            "end": round(min(seg_end + 0.2, seg_start + float(s.end)), 3),
                            "text": txt,
                        }
                    )
            return items

        if self.backend == "sherpa-onnx":
            samples, sr = _read_wav_float32(wav_path)
            stream = self._engine.create_stream()
            stream.accept_waveform(sr, samples)
            self._engine.decode_stream(stream)
            txt = str(getattr(stream.result, "text", "") or "").strip()
            return [{"start": round(seg_start, 3), "end": round(seg_end, 3), "text": txt}] if txt else []

        return []


def run_extract_core(
    replay_path: Path,
    output_dir: Path,
    project_path: Path | None = None,
    split_segments: bool = True,
    export_full_tracks: bool = False,
    silence_gap: float = 0.65,
    rms_threshold: int = 120,
    max_segment_sec: float = 10.0,
) -> tuple[dict[str, Any], Path]:
    info = analyze_replay(replay_path)
    out_dir = output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    by_uuid, by_key = load_project_player_lookup(project_path)

    extracted: list[dict[str, Any]] = []
    for uid, pkts in info["voice_packets"].items():
        prof = info["profiles"].get(uid, {})
        mc_id = prof.get("mc_id") or ""
        p_info = by_uuid.get(uid.lower()) or (by_key.get(mc_id.lower()) if mc_id else None) or {}
        mc_id = mc_id or p_info.get("mc_id") or uid[:8]
        nickname = p_info.get("nickname") or mc_id
        safe = safe_filename(mc_id)

        pcm_le, segments = packets_to_pcm_and_segments(
            pkts,
            info["total_ticks"],
            silence_gap_sec=silence_gap,
            rms_threshold=rms_threshold,
            max_segment_sec=max_segment_sec,
        )

        wav_path_str = ""
        if export_full_tracks:
            wav_path = out_dir / f"voice_{safe}.wav"
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(pcm_le)
            wav_path_str = str(wav_path)

        seg_files: list[dict[str, Any]] = []
        if split_segments and segments:
            seg_dir = out_dir / f"segments_{safe}"
            seg_dir.mkdir(parents=True, exist_ok=True)
            for idx, seg in enumerate(segments, 1):
                s_idx = int(seg["start_sec"] * SAMPLE_RATE) * 2
                e_idx = min(len(pcm_le), int(seg["end_sec"] * SAMPLE_RATE) * 2)
                if e_idx <= s_idx:
                    continue
                seg_wav = seg_dir / f"seg_{idx:03d}_{seg['start_sec']:.2f}s-{seg['end_sec']:.2f}s.wav"
                with wave.open(str(seg_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(SAMPLE_RATE)
                    wf.writeframes(pcm_le[s_idx:e_idx])
                seg_copy = dict(seg)
                seg_copy["wav_path"] = str(seg_wav)
                seg_files.append(seg_copy)

        extracted.append(
            {
                "uuid": uid,
                "mc_id": mc_id,
                "nickname": nickname,
                "wav_path": wav_path_str,
                "packet_count": len(pkts),
                "segments": seg_files if split_segments else segments,
            }
        )

    manifest = {
        "replay": info["zip_path"],
        "total_ticks": info["total_ticks"],
        "duration_sec": info["duration_sec"],
        "sample_rate": SAMPLE_RATE,
        "tracks": extracted,
        "encoded_voice_warning": (
            "检测到压缩 Opus 语音包（compress_voice_chat_data=true），建议在服务端配置中保持 compress_voice_chat_data=false 以支持无损直接解包。"
            if info["encoded_voice_counts"]
            else ""
        ),
    }
    manifest_path = out_dir / "voice_manifest.json"
    save_json(manifest_path, manifest)
    return manifest, manifest_path


def _format_mmss(sec: float) -> str:
    sec = max(0.0, float(sec))
    m, s = divmod(sec, 60.0)
    return f"{int(m):02d}:{s:04.1f}"


def write_chronological_script(
    utterances: list[dict[str, Any]],
    output_path: Path,
    replay: str = "",
) -> Path:
    """将全员发言按时间顺序排成易读 Markdown 对话脚本，便于通读全盘剧情、分队轮次与编写剪辑大纲。"""
    sorted_u = sorted(utterances, key=lambda u: (float(u.get("start", 0.0)), float(u.get("end", 0.0))))
    lines = ["# 全员按时间顺序语音剧本", ""]
    if replay:
        lines.append(f"- 录制包：`{replay}`")
    lines.append(f"- 总台词数：{len(sorted_u)}")
    lines.append("")
    if not sorted_u:
        lines.append("（未检测到有效人声台词）")
    else:
        for idx, u in enumerate(sorted_u, start=1):
            uid_tag = str(u.get("id") or f"u{idx:04d}")
            s_str = _format_mmss(float(u.get("start", 0.0)))
            e_str = _format_mmss(float(u.get("end", 0.0)))
            nick = str(u.get("nickname") or u.get("mc_id") or "未知").strip()
            mc_id = str(u.get("mc_id") or "").strip()
            who = f"{nick} ({mc_id})" if (mc_id and mc_id != nick) else nick
            txt = str(u.get("text") or "").strip()
            if txt:
                lines.append(f"- `{uid_tag}` `[{s_str} - {e_str}]` **{who}**: {txt}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path


def run_transcribe_core(
    manifest_path: Path,
    output_path: Path,
    project_path: Path | None = None,
    backend: str = "",
    model: str = "",
    model_dir: str = "",
    sherpa_type: str = "",
    language: str = "",
    device: str = "",
    compute_type: str = "",
    extra_hotwords: list[str] | None = None,
    hotwords_score: float = 1.5,
    threads: int = 4,
    config_path: Path | None = None,
    script_out: Path | None = None,
) -> dict[str, Any]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    resolved_project = _resolve_project_path(project_path, hint_dirs=[manifest_path.parent, output_path.parent])
    cfg = load_asr_config(config_path, project_dir=resolved_project.parent if resolved_project else None)

    eff_model = model or os.environ.get("MINECUT_ASR_MODEL", "") or str(cfg.get("model") or "")
    eff_model_dir = model_dir or os.environ.get("MINECUT_ASR_MODEL_DIR", "") or str(cfg.get("modelDir") or "")
    eff_lang = language or os.environ.get("MINECUT_ASR_LANGUAGE", "") or str(cfg.get("language") or "zh")
    eff_device = device or os.environ.get("MINECUT_ASR_DEVICE", "") or str(cfg.get("device") or "cpu")
    eff_compute = compute_type or os.environ.get("MINECUT_ASR_COMPUTE_TYPE", "") or str(cfg.get("computeType") or "int8")
    eff_sherpa_type = sherpa_type or str(cfg.get("sherpaType") or "auto")
    eff_backend = resolve_asr_backend(backend, cfg)

    cfg_words = cfg.get("customWords") if isinstance(cfg.get("customWords"), list) else []
    vocab = build_vocab_context(
        resolved_project,
        extra_words=[*cfg_words, *(extra_hotwords or [])],
        manifest=manifest,
    )
    by_uuid, by_key = load_project_player_lookup(resolved_project)

    runner = _ASRRunner(
        backend=eff_backend,
        model=eff_model,
        model_dir=eff_model_dir,
        sherpa_type=eff_sherpa_type,
        language=eff_lang,
        device=eff_device,
        compute_type=eff_compute,
        vocab=vocab,
        hotwords_score=hotwords_score,
        threads=threads,
    )

    utterances: list[dict[str, Any]] = []
    try:
        for track in manifest.get("tracks", []):
            uid = str(track.get("uuid") or "")
            mc_id = str(track.get("mc_id") or "")
            p_info = by_uuid.get(uid.lower()) or by_key.get(mc_id.lower()) or {}
            nickname = str(p_info.get("nickname") or track.get("nickname") or mc_id or "未知")

            segs = track.get("segments") or []
            if segs and any(s.get("wav_path") for s in segs):
                clips = [(Path(s["wav_path"]), float(s["start_sec"]), float(s["end_sec"])) for s in segs if s.get("wav_path")]
            elif track.get("wav_path") and Path(track["wav_path"]).exists():
                clips = [(Path(track["wav_path"]), 0.0, float(manifest.get("duration_sec") or 0.0))]
            else:
                clips = []

            for clip_path, s_sec, e_sec in clips:
                if not clip_path.exists():
                    continue
                for item in runner.transcribe_clip(clip_path, s_sec, e_sec):
                    utterances.append(
                        {
                            "start": item["start"],
                            "end": item["end"],
                            "speaker": mc_id or uid,
                            "uuid": uid,
                            "mc_id": mc_id,
                            "nickname": nickname,
                            "color": "",
                            "text": item["text"],
                        }
                    )
    finally:
        runner.close()

    utterances.sort(key=lambda u: (float(u["start"]), float(u["end"]), u["nickname"]))
    for idx, u in enumerate(utterances, start=1):
        u["id"] = f"u{idx:04d}"
    eff_script = script_out if script_out is not None else (output_path.parent / "script.md")
    write_chronological_script(utterances, eff_script, replay=str(manifest.get("replay") or ""))
    result = {
        "replay": manifest.get("replay", ""),
        "backend": eff_backend,
        "model": runner.model or runner.model_dir,
        "language": eff_lang,
        "vocab_injected": vocab["priority_words"],
        "hotwords_text": vocab["hotwords_text"],
        "script_path": str(eff_script.resolve()),
        "utterance_count": len(utterances),
        "utterances": utterances,
    }
    save_json(output_path, result)
    return result


# ==================== 多人彩色 ASS 字幕生成 ====================

def hex_to_ass_bgr(hex_color: str) -> str:
    """将 #RRGGBB 转为 ASS 的 &H00BBGGRR 格式。"""
    c = hex_color.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6:
        return "&H00FFFFFF"
    return f"&H00{c[4:6]}{c[2:4]}{c[0:2]}".upper()


def format_ass_time(sec: float) -> str:
    total_cs = int(round(max(0.0, float(sec)) * 100))
    total_s, cs = divmod(total_cs, 100)
    total_m, s = divmod(total_s, 60)
    h, m = divmod(total_m, 60)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def escape_ass_text(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")


def generate_ass_from_entries(
    entries: list[dict[str, Any]],
    output_path: Path,
    project_path: Path | None = None,
    width: int = 1920,
    height: int = 1080,
    font_name: str = "Microsoft YaHei",
    font_size: int = 44,
) -> dict[str, Any]:
    """根据逐句字幕条目生成 ASS；颜色严格以每句话自带的 `color` 为准（未传时默认 #FFFFFF）。"""
    by_uuid, by_key = load_project_player_lookup(project_path)

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 1",
        "ScaledBorderAndShadow: yes",
        "Collisions: Normal",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H000000FF,&H00181818,&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,3.5,1.5,2,60,60,42,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    sorted_entries = sorted(entries, key=lambda item: (float(item.get("start", 0)), float(item.get("end", 0))))
    count = 0
    missing_color_count = 0
    for item in sorted_entries:
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        start = float(item.get("start", 0))
        end = float(item.get("end", start + 1.5))
        if end <= start:
            end = start + 0.8

        uid_raw = str(item.get("uuid") or "").strip()
        mc_id_raw = str(item.get("mc_id") or "").strip()
        speaker_raw = str(item.get("speaker") or mc_id_raw or uid_raw or "").strip()
        p_info = (
            (by_uuid.get(uid_raw.lower()) if uid_raw else None)
            or (by_key.get(mc_id_raw.lower()) if mc_id_raw else None)
            or by_uuid.get(speaker_raw.lower())
            or by_key.get(speaker_raw.lower())
            or {}
        )

        # Prefer latest display name from project.json (`names[0]`) so renaming players takes effect without re-running ASR
        nickname = str(p_info.get("nickname") or item.get("nickname") or speaker_raw or "未知").strip()
        raw_color = str(item.get("color") or "").strip()
        if not raw_color:
            missing_color_count += 1
            color_hex = "#FFFFFF"
        else:
            color_hex = raw_color if raw_color.startswith("#") else f"#{raw_color}"
        ass_color = hex_to_ass_bgr(color_hex)

        safe_nick = escape_ass_text(nickname)
        safe_text = escape_ass_text(text)
        formatted = f"{{\\3c{ass_color}}}{{\\c{ass_color}}}{safe_nick}：{{\\c&H00FFFFFF&}}{safe_text}"
        lines.append(f"Dialogue: 0,{format_ass_time(start)},{format_ass_time(end)},Default,{safe_nick},0,0,0,,{formatted}")
        count += 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return {
        "output": str(output_path.resolve()),
        "dialogue_count": count,
        "missing_color_count": missing_color_count,
    }


def load_subtitle_entries(json_path: Path) -> list[dict[str, Any]]:
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        if isinstance(raw.get("subtitles"), list):
            return raw["subtitles"]
        if isinstance(raw.get("utterances"), list):
            return raw["utterances"]
    return []


def generate_ass_core(
    transcript_path: Path,
    output_path: Path,
    project_path: Path | None = None,
    width: int = 1920,
    height: int = 1080,
    font_name: str = "Microsoft YaHei",
    font_size: int = 44,
) -> dict[str, Any]:
    entries = load_subtitle_entries(transcript_path)
    return generate_ass_from_entries(
        entries=entries,
        output_path=output_path,
        project_path=project_path,
        width=width,
        height=height,
        font_name=font_name,
        font_size=font_size,
    )


# ==================== CLI 子命令 ====================

def cmd_inspect(args: argparse.Namespace) -> None:
    info = analyze_replay(Path(args.replay))
    speakers: list[dict[str, Any]] = []
    for uid, pkts in info["voice_packets"].items():
        _, segs = packets_to_pcm_and_segments(pkts, info["total_ticks"])
        prof = info["profiles"].get(uid, {})
        speakers.append({"uuid": uid, "mc_id": prof.get("mc_id") or "", "packet_count": len(pkts), "segments": segs})
    out = {
        "ok": True,
        "zip_path": info["zip_path"],
        "owner": info["owner"],
        "mc_version": info["mc_version"],
        "world_name": info["world_name"],
        "total_ticks": info["total_ticks"],
        "duration_sec": info["duration_sec"],
        "record_voice_chat": info["arcade_meta"].get("settings", {}).get("record_voice_chat"),
        "compress_voice_chat_data": info["arcade_meta"].get("settings", {}).get("compress_voice_chat_data"),
        "players_in_replay": list(info["profiles"].values()),
        "voice_speakers": speakers,
        "encoded_voice_counts": info["encoded_voice_counts"],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def _track_levels(root: Path, track: dict[str, Any]) -> dict[str, Any]:
    """Count active 20 ms windows at the extractor's default PCM gate, excluding pauses."""
    import numpy as np

    full = root / (track.get("wav_path") or "")
    active_samples = 0
    energy = 0.0
    peak = 0
    missing = 0
    for seg in track.get("segments", []):
        path = root / (seg.get("wav_path") or "")
        separate = path.is_file()
        if not separate and not full.is_file():
            missing += 1
            continue
        source = path if separate else full
        with wave.open(str(source), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
                raise MineCutError(f"请使用 voice extract 导出的单声道 48 kHz PCM WAV: {source}")
            if separate:
                frames = wav.getnframes()
            else:
                start = int(seg["start_sec"] * SAMPLE_RATE)
                wav.setpos(start)
                frames = int(seg["end_sec"] * SAMPLE_RATE) - start
            samples = np.frombuffer(wav.readframes(frames), dtype="<i2").astype(np.float64)
        if not samples.size or samples.size != frames:
            missing += 1
            continue
        peak = max(peak, float(np.max(np.abs(samples))))
        starts = np.arange(0, samples.size, SAMPLE_RATE // 50)
        counts = np.diff(np.append(starts, samples.size))
        powers = np.add.reduceat(samples * samples, starts)
        active = powers >= 120**2 * counts
        active_samples += int(counts[active].sum())
        energy += float(powers[active].sum())

    rms_dbfs = None
    if active_samples and not missing:
        rms_dbfs = round(float(10 * np.log10(energy / active_samples / 32768**2)), 2)
    return {
        "active_sec": round(active_samples / SAMPLE_RATE, 3) if not missing else None,
        "active_rms_dbfs": rms_dbfs,
        "peak_dbfs": round(float(20 * np.log10(peak / 32768)), 2) if peak and not missing else None,
        "missing_segments": missing,
    }


def _report_windows(root: Path, data: dict[str, Any]) -> tuple[list, list[str]]:
    from . import edit, video

    windows = []
    unmapped = []
    for shot, layout in zip(data.get("shots", []), video.planned_layout(root, data)):
        if shot.get("replay_start_sec") is None and shot.get("start_tick") is None:
            unmapped.append(shot["id"])
            continue
        start = edit.source_start(shot)
        speed = shot.get("speed", 1)
        length = (shot["out_sec"] - (shot.get("in_sec") or 0)
                  if shot.get("out_sec") is not None else layout["duration"] * speed)
        windows.append((shot["id"], start, start + length, layout["out_start"], speed))
    return windows, unmapped


def cmd_report(args: argparse.Namespace) -> None:
    """Match original words, including fragments omitted by the subtitle renderer."""
    from . import rushes, video

    root = Path.cwd()
    manifest = rushes.read_json(root / args.manifest)
    data = video.load_timeline(root / args.timeline) if args.timeline else {}
    transcript = root / (args.transcript or data.get("transcript") or "voice/transcript.json")
    has_transcript = transcript.is_file()
    if not has_transcript and (args.find or args.transcript or data.get("transcript")):
        raise MineCutError(f"找不到转录文件: {transcript}")
    doc = rushes.read_json(transcript) if has_transcript else []
    lines = doc.get("utterances") if isinstance(doc, dict) else doc
    if not isinstance(lines, list):
        raise MineCutError("请传入原始 transcript.json")
    sources = {(root / item["replay"]).resolve() for item in (manifest, data, doc)
               if isinstance(item, dict) and item.get("replay")}
    if len(sources) > 1:
        raise MineCutError("分轨、台词和时间轴的主回放不一致，请先核对语音包")

    windows, unmapped = _report_windows(root, data)
    by_uuid, by_key = load_project_player_lookup(root / "project.json")
    names = {t["uuid"].lower(): t["mc_id"] for t in manifest["tracks"] if t.get("uuid")}
    totals: dict[str, int] = {}
    selected: dict[str, int] = {}
    matches = []
    for line in lines:
        uid = (line.get("uuid") or "").lower()
        name = names.get(uid) or line.get("mc_id") or line.get("speaker")
        totals[name] = totals.get(name, 0) + 1
        # A sentence may span several cameras. Count it once and retain every cut for review.
        uses = []
        for shot_id, start, end, at, speed in windows:
            first, last = max(start, line["start"]), min(end, line["end"])
            if first < last:
                uses.append({
                    "shot_id": shot_id,
                    "start": round(at + (first - start) / speed, 3),
                    "end": round(at + (last - start) / speed, 3),
                })
        if uses:
            selected[name] = selected.get(name, 0) + 1
        if args.find and args.find.casefold() in line["text"].casefold():
            matches.append({
                "id": line.get("id"), "speaker": name, "text": line["text"],
                "start": line["start"], "end": line["end"], "uses": uses if windows else None,
            })
    speakers = []
    for track in manifest["tracks"]:
        uid = (track.get("uuid") or "").lower()
        name = track["mc_id"]
        player = by_uuid.get(uid) or by_key.get(name.lower()) or track
        speakers.append({
            "mc_id": name,
            "nickname": player.get("nickname") or name,
            "segments": len(track.get("segments", [])),
            "utterances": totals.get(name, 0) if has_transcript else None,
            "selected_utterances": selected.get(name, 0) if windows and has_transcript else None,
            **_track_levels(root, track),
        })
    report = {
        "ok": True, "speakers": speakers, "mapped_shots": len(windows), "unmapped_shots": unmapped,
        "matches": sorted(matches, key=lambda m: m["start"]),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


def cmd_extract(args: argparse.Namespace) -> None:
    proj_path = Path(args.project) if args.project else None
    manifest, _ = run_extract_core(
        replay_path=Path(args.replay),
        output_dir=Path(args.output_dir),
        project_path=proj_path,
        split_segments=not args.no_split_segments,
        export_full_tracks=args.export_full_tracks,
        silence_gap=args.silence_gap,
        rms_threshold=args.rms_threshold,
        max_segment_sec=args.max_segment_sec,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


def cmd_transcribe(args: argparse.Namespace) -> None:
    proj_path = Path(args.project) if args.project else None
    manifest_path = Path(args.manifest).resolve()
    out_path = Path(args.output).resolve()
    res = run_transcribe_core(
        manifest_path=manifest_path,
        output_path=out_path,
        project_path=proj_path,
        backend=args.backend,
        model=args.model,
        model_dir=args.model_dir,
        sherpa_type=args.sherpa_type,
        language=args.language,
        device=args.device,
        compute_type=args.compute_type,
        extra_hotwords=args.hotwords,
        hotwords_score=args.hotwords_score,
        threads=args.threads,
        config_path=Path(args.config) if args.config else None,
    )
    if args.ass_out:
        res["ass"] = generate_ass_core(
            transcript_path=out_path,
            output_path=Path(args.ass_out).resolve(),
            project_path=proj_path,
            width=args.width,
            height=args.height,
            font_name=args.font_name,
            font_size=args.font_size,
        )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_pipeline(args: argparse.Namespace) -> None:
    proj_path = Path(args.project) if args.project else None
    out_dir = Path(args.output_dir).resolve()
    manifest, manifest_path = run_extract_core(
        replay_path=Path(args.replay),
        output_dir=out_dir,
        project_path=proj_path,
        split_segments=True,
        silence_gap=args.silence_gap,
        rms_threshold=args.rms_threshold,
    )
    transcript_path = Path(args.transcript_out).resolve() if args.transcript_out else (out_dir / "transcript.json")
    ass_path = Path(args.ass_out).resolve() if args.ass_out else (out_dir / "subtitles.ass")

    tr = run_transcribe_core(
        manifest_path=manifest_path,
        output_path=transcript_path,
        project_path=proj_path,
        backend=args.backend,
        model=args.model,
        model_dir=args.model_dir,
        sherpa_type=args.sherpa_type,
        language=args.language,
        device=args.device,
        compute_type=args.compute_type,
        extra_hotwords=args.hotwords,
        hotwords_score=args.hotwords_score,
        threads=args.threads,
        config_path=Path(args.config) if args.config else None,
    )
    ass_info = generate_ass_core(
        transcript_path=transcript_path,
        output_path=ass_path,
        project_path=proj_path,
        width=args.width,
        height=args.height,
        font_name=args.font_name,
        font_size=args.font_size,
    )
    print(
        json.dumps(
            {
                "manifest": str(manifest_path),
                "transcript": str(transcript_path),
                "script": tr.get("script_path", ""),
                "ass": ass_info,
                "backend": tr["backend"],
                "utterance_count": tr["utterance_count"],
                "tracks_count": len(manifest.get("tracks", [])),
                "vocab_injected": tr["vocab_injected"],
                "hotwords_text": tr.get("hotwords_text", ""),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_generate_ass(args: argparse.Namespace) -> None:
    proj_path = Path(args.project) if args.project else None
    out = generate_ass_core(
        transcript_path=Path(args.transcript),
        output_path=Path(args.output),
        project_path=proj_path,
        width=args.width,
        height=args.height,
        font_name=args.font_name,
        font_size=args.font_size,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))


def _add_asr_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--backend", default="", choices=["", "auto", "faster-whisper", "sherpa-onnx"], help="免费本地 ASR 后端（留空读取 config.json）")
    p.add_argument("--model", default="", help="faster-whisper 模型名（如 small / medium / large-v3-turbo，留空读取 config.json）")
    p.add_argument("--model-dir", default="", help="sherpa-onnx 本地模型目录路径（留空读取 config.json）")
    p.add_argument("--sherpa-type", default="", choices=["", "auto", "transducer", "sense-voice", "paraformer"], help="sherpa-onnx 模型类型（留空读取 config.json）")
    p.add_argument("--language", default="", help="语言代码（留空读取 config.json，默认 zh；auto 为自动检测）")
    p.add_argument("--device", default="", help="faster-whisper 设备（留空读取 config.json，默认 cpu）")
    p.add_argument("--compute-type", default="", help="faster-whisper 量化精度（留空读取 config.json，默认 int8）")
    p.add_argument("--hotwords", nargs="*", default=[], help="额外注入的热词/专有名词（可逗号分隔）")
    p.add_argument("--hotwords-score", type=float, default=1.5, help="sherpa-onnx Transducer 全局热词权重（默认 1.5）")
    p.add_argument("--threads", type=int, default=4, help="CPU 推理线程数（默认 4）")
    p.add_argument("--config", default="", help="可选 MineCut 配置文件路径")


def register_subcommands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_ins = sub.add_parser("inspect", help="检测录制包中的玩家列表与 Simple Voice Chat 发言区间")
    p_ins.add_argument("replay", help="Flashback .zip 路径")
    p_ins.set_defaults(func=cmd_inspect)

    report = sub.add_parser("report", help="统计原始分轨的活跃时长和电平，核对剪入的台词及旧称呼")
    report.add_argument("--manifest", default="voice/voice_manifest.json")
    report.add_argument("--transcript", help="原始转录 JSON，默认使用时间轴指定的转录")
    report.add_argument("--timeline", help="可选时间轴 JSON，按回放时间核对入选台词")
    report.add_argument("--find", help="在原始台词中查找称呼并列出对应的成片区间")
    report.set_defaults(func=cmd_report)

    p_ext = sub.add_parser("extract", help="按说话人 UUID 无串音拆出分段 48kHz WAV 语音（避免生成巨型空白整轨）")
    p_ext.add_argument("replay", help="Flashback .zip 路径")
    p_ext.add_argument("-o", "--output-dir", default="voice", help="输出目录（默认 voice）")
    p_ext.add_argument("--project", default="project.json", help="可选 project.json（默认 project.json）")
    p_ext.add_argument("--export-full-tracks", action="store_true", help="可选：额外导出与整局等长的完整单人 WAV 音轨")
    p_ext.add_argument("--no-split-segments", action="store_true", help="不写出单句短 WAV 切片")
    p_ext.add_argument("--silence-gap", type=float, default=0.65, help="断句静默间隔秒数（默认 0.65）")
    p_ext.add_argument("--max-segment-sec", type=float, default=10.0, help="连续说话单句最长秒数（默认 10.0，0 表示不限）")
    p_ext.add_argument("--rms-threshold", type=int, default=120, help="有效人声 RMS 阈值（默认 120）")
    p_ext.set_defaults(func=cmd_extract)

    p_tr = sub.add_parser("transcribe", help="对 voice_manifest.json 中的分人语音段运行免费本地 ASR 转录")
    p_tr.add_argument("--manifest", default="voice/voice_manifest.json", help="voice_manifest.json 路径")
    p_tr.add_argument("--project", default="project.json", help="可选 project.json，用于自动注入玩家昵称/别名热词")
    p_tr.add_argument("-o", "--output", default="voice/transcript.json", help="输出转录 JSON 路径")
    p_tr.add_argument("--ass-out", default="", help="可选：顺便直接输出彩色 ASS 字幕路径")
    p_tr.add_argument("--width", type=int, default=1920)
    p_tr.add_argument("--height", type=int, default=1080)
    p_tr.add_argument("--font-name", default="Microsoft YaHei")
    p_tr.add_argument("--font-size", type=int, default=44)
    _add_asr_args(p_tr)
    p_tr.set_defaults(func=cmd_transcribe)

    p_pipe = sub.add_parser("pipeline", help="一键执行：分人语音提取 -> 免费本地 ASR 转录 -> 彩色多人 ASS 字幕")
    p_pipe.add_argument("replay", help="Flashback .zip 路径")
    p_pipe.add_argument("-o", "--output-dir", default="voice", help="语音与中间产物输出目录（默认 voice）")
    p_pipe.add_argument("--project", default="project.json", help="可选 project.json")
    p_pipe.add_argument("--transcript-out", default="", help="转录 JSON 输出路径（默认 <output-dir>/transcript.json）")
    p_pipe.add_argument("--ass-out", default="", help="ASS 字幕输出路径（默认 <output-dir>/subtitles.ass）")
    p_pipe.add_argument("--silence-gap", type=float, default=0.65)
    p_pipe.add_argument("--rms-threshold", type=int, default=120)
    p_pipe.add_argument("--width", type=int, default=1920)
    p_pipe.add_argument("--height", type=int, default=1080)
    p_pipe.add_argument("--font-name", default="Microsoft YaHei")
    p_pipe.add_argument("--font-size", type=int, default=44)
    _add_asr_args(p_pipe)
    p_pipe.set_defaults(func=cmd_pipeline)

    p_ass = sub.add_parser("generate-ass", aliases=["ass"], help="将逐句带 color 的字幕 JSON（或转录 JSON）转为彩色 ASS 字幕")
    p_ass.add_argument("--transcript", default="subtitles.json", help="逐句字幕 JSON 或转录 JSON 路径（默认 subtitles.json）")
    p_ass.add_argument("--project", default="project.json", help="可选 project.json（用于解析说话人显示昵称）")
    p_ass.add_argument("-o", "--output", default="voice/subtitles.ass", help="输出 .ass 路径")
    p_ass.add_argument("--width", type=int, default=1920)
    p_ass.add_argument("--height", type=int, default=1080)
    p_ass.add_argument("--font-name", default="Microsoft YaHei")
    p_ass.add_argument("--font-size", type=int, default=44)
    p_ass.set_defaults(func=cmd_generate_ass)
