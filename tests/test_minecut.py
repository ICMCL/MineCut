"""Comprehensive regression & E2E tests for MineCut (`mcut`)."""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import requests
import uvicorn

from minecut import badges, cli, config, launcher, prepare, studio, video, voice


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _make_synthetic_replay_zip(
    zip_path: Path,
    mc_id: str = "TestPlayer",
    uid: str | None = None,
    include_arcade_meta: bool = True,
    mc_version: str = "1.21.4",
    extra_profiles: list[tuple[str, str]] | None = None,
) -> str:
    """Create a minimal valid Flashback zip with metadata, embedded profile token, and voice PCM packets."""
    uid = uid or str(uuid.uuid4())
    uid_hex = uid.replace("-", "")
    tex_payload = json.dumps(
        {
            "profileId": uid_hex,
            "profileName": mc_id,
            "textures": {"SKIN": {"url": ""}},
        }
    ).encode("utf-8")
    tex_b64 = base64.b64encode(tex_payload)

    actions = [
        "flashback:action/next_tick",
        voice.VOICE_ACTION_RAW,
    ]
    buf = bytearray()
    buf.extend(struct.pack(">I", 0xD780E884))
    buf.extend(_varint(len(actions)))
    for a in actions:
        ab = a.encode("utf-8")
        buf.extend(_varint(len(ab)))
        buf.extend(ab)
    buf.extend(struct.pack(">I", 0))

    pcm_be = struct.pack(">960h", *([1200, -1200] * 480))
    voice_payload = uuid.UUID(uid).bytes + _varint(960) + pcm_be
    for _ in range(3):
        buf.extend(_varint(0))
        buf.extend(struct.pack(">I", 0))
    buf.extend(_varint(1))
    buf.extend(struct.pack(">I", len(voice_payload)))
    buf.extend(voice_payload)
    buf.extend(b" " + tex_b64 + b" ")
    for extra_id, extra_uid in extra_profiles or []:
        ex_payload = json.dumps(
            {
                "profileId": extra_uid.replace("-", ""),
                "profileName": extra_id,
                "textures": {"SKIN": {"url": ""}},
            }
        ).encode("utf-8")
        buf.extend(b" " + base64.b64encode(ex_payload) + b" ")

    meta = {
        "version_string": mc_version,
        "world_name": "TestWorld",
        "total_ticks": 40,
        "chunks": {"c0.flashback": 40},
    }
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("metadata.json", json.dumps(meta))
        if include_arcade_meta:
            arcade = {
                "name": mc_id,
                "location": f"players/{uid}",
                "settings": {"record_voice_chat": True, "compress_voice_chat_data": False},
            }
            zf.writestr("arcade_replay_meta.json", json.dumps(arcade))
        zf.writestr("c0.flashback", bytes(buf))
    return uid


def _run_mcut(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "minecut", *args],
        cwd=cwd,
        env={**os.environ, "MINECUT_CONFIG": str(cwd / "__isolated_global_config__.json")},
        text=True,
        encoding="utf-8",
        capture_output=True,
    )


def _mcut_json(cwd: Path, *args: str) -> dict:
    """Exercise the real parser and command offline, without restarting Python for each edit."""
    previous = Path.cwd()
    stdout, stderr = io.StringIO(), io.StringIO()
    with (
        mock.patch.dict(os.environ, MINECUT_CONFIG=str(cwd / "__isolated_global_config__.json")),
        mock.patch.object(badges, "http_get_bytes", side_effect=OSError("offline")),
        redirect_stdout(stdout), redirect_stderr(stderr),
    ):
        try:
            os.chdir(cwd)
            cli.main(list(args))
        except SystemExit as exc:
            raise AssertionError(f"mcut {' '.join(args)}: {stderr.getvalue() or stdout.getvalue()}") from exc
        finally:
            os.chdir(previous)
    return json.loads(stdout.getvalue())


class TestMineCutCore(unittest.TestCase):
    def test_format_ass_time_rollover(self) -> None:
        self.assertEqual(voice.format_ass_time(0.0), "0:00:00.00")
        self.assertEqual(voice.format_ass_time(59.999), "0:01:00.00")
        self.assertEqual(voice.format_ass_time(3599.999), "1:00:00.00")
        self.assertEqual(voice.format_ass_time(-1.5), "0:00:00.00")

    def test_voice_light_scan_date_prefix_guard_and_extract(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_voice_") as tmp:
            tdir = Path(tmp)
            zpath = tdir / "Alice_2026-01-01.zip"
            uid = _make_synthetic_replay_zip(zpath, mc_id="Alice")

            # Light scan should succeed without decoding voice chunks
            light = voice.inspect_replay_light(zpath)
            self.assertEqual(light["mc_version"], "1.21.4")
            self.assertEqual(light["world_name"], "TestWorld")
            self.assertEqual(light["arcade_meta"]["name"], "Alice")

            # Date-prefixed zip without arcade metadata must flag owner_unresolved
            date_zip = tdir / "2026-04-08_19-30-00.zip"
            _make_synthetic_replay_zip(date_zip, mc_id="Alice", uid=uid, include_arcade_meta=False)
            with zipfile.ZipFile(date_zip, "r") as zf:
                owner_res = voice.parse_owner_from_replay(zf, date_zip)
            self.assertEqual(owner_res["mc_id"], "")
            self.assertTrue(owner_res["owner_unresolved"])

            proj_path = tdir / "project.json"
            proj_path.write_text(
                json.dumps(
                    {
                        "players": [
                            {
                                "mc_id": "Alice",
                                "uuid": uid,
                                "nickname": "阿丽",
                                "aliases": ["丽丽"],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            # Default extract exports segmented WAVs (not full bloated tracks)
            manifest, manifest_path = voice.run_extract_core(
                replay_path=zpath,
                output_dir=tdir / "voice",
                project_path=proj_path,
            )
            self.assertTrue(manifest_path.exists())
            self.assertEqual(len(manifest["tracks"]), 1)
            self.assertEqual(manifest["tracks"][0]["nickname"], "阿丽")
            self.assertGreaterEqual(len(manifest["tracks"][0]["segments"]), 1)
            self.assertTrue(Path(manifest["tracks"][0]["segments"][0]["wav_path"]).exists())

            vocab = voice.build_vocab_context(proj_path, extra_words=["破壁"])
            self.assertIn("阿丽", vocab["priority_words"])
            self.assertIn("丽丽", vocab["priority_words"])
            self.assertIn("破壁", vocab["normal_words"])

            tr_path = tdir / "voice" / "subtitles.json"
            tr_path.write_text(
                json.dumps(
                    {
                        "subtitles": [
                            {
                                "start": 1.0,
                                "end": 3.0,
                                "speaker": uid,
                                "color": "#E53935",
                                "text": "快拿末影珍珠",
                            },
                            {
                                "start": 1.5,
                                "end": 3.5,
                                "speaker": "Bob",
                                "nickname": "小博",
                                "color": "#1E88E5",
                                "text": "来了来了",
                            },
                            {
                                "start": 4.0,
                                "end": 5.0,
                                "speaker": uid,
                                "text": "未指定颜色默认白色",
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            ass_path = tdir / "voice" / "subtitles.ass"
            res = voice.generate_ass_core(tr_path, ass_path, project_path=proj_path)
            self.assertEqual(res["dialogue_count"], 3)
            self.assertEqual(res["missing_color_count"], 1)
            ass_text = ass_path.read_text(encoding="utf-8-sig")
            self.assertIn("阿丽：", ass_text)
            self.assertIn("&H003539E5", ass_text)
            self.assertIn("小博：", ass_text)
            self.assertIn("&H00E5881E", ass_text)
            self.assertIn("&H00FFFFFF", ass_text)

    def test_external_project_lifecycle_and_safe_timeline_init(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_ext_") as tmp:
            tmp_root = Path(tmp)
            proj = tmp_root / "ep01"
            proj.mkdir()

            # 1. `mcut init -i <zip>` moves source zip by default, outputs full scan summary,
            #    and auto-includes co-playing teammates without their own zip
            ext_zip1 = tmp_root / "Steve_2026-01-01.zip"
            alex_uid = str(uuid.uuid4())
            _make_synthetic_replay_zip(
                ext_zip1,
                mc_id="Steve",
                mc_version="1.21.4",
                extra_profiles=[("Alex", alex_uid)],
            )
            init1 = _mcut_json(proj, "init", "-i", str(ext_zip1))
            self.assertFalse(ext_zip1.exists(), "default -i must move the source zip")
            self.assertTrue((proj / "replays" / "Steve_2026-01-01.zip").exists())
            self.assertEqual(init1["mc_version"], "1.21.4")
            self.assertEqual(init1["replay_count"], 1)
            self.assertEqual(init1["replays"][0]["owner_mc_id"], "Steve")
            self.assertEqual(init1["player_count"], 2)

            proj_json = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(set(proj_json.keys()), {"mc_version", "players", "notes"})
            self.assertTrue((proj / "config.json").is_file(), "mcut init must create isolated project config.json")
            proj_cfg1 = json.loads((proj / "config.json").read_text(encoding="utf-8"))
            self.assertIn("asr", proj_cfg1)
            by_id = {p["mc_id"]: p for p in proj_json["players"]}
            self.assertEqual(by_id["Steve"]["names"], ["Steve"])
            self.assertEqual(by_id["Steve"]["replay_zip"], "replays/Steve_2026-01-01.zip")
            self.assertEqual(by_id["Alex"]["replay_zip"], "")
            self.assertTrue((proj / by_id["Alex"]["avatar_path"]).exists())
            self.assertNotIn("skin_notes", by_id["Steve"])
            self.assertNotIn("badge_path", by_id["Steve"])
            self.assertEqual(list((proj / "badges").glob("*.png")), [])

            # 2. Agent edits project.json (`names`) & isolated project config.json (`gameDir`, `maxMemory`);
            #    re-running `mcut init -i <zip2> --copy` preserves both and keeps source zip
            by_id["Steve"]["names"] = ["阿史", "史蒂夫", "老史"]
            by_id["Alex"]["names"] = ["阿莱", "小莱"]
            (proj / "project.json").write_text(json.dumps(proj_json, ensure_ascii=False, indent=2), encoding="utf-8")

            fake_gd = tmp_root / "custom_mc_dir"
            fake_gd.mkdir()
            proj_cfg1["gameDir"] = str(fake_gd)
            proj_cfg1["maxMemory"] = "8G"
            (proj / "config.json").write_text(json.dumps(proj_cfg1, ensure_ascii=False, indent=2), encoding="utf-8")

            ext_zip2 = tmp_root / "Alex_2026-01-01.zip"
            _make_synthetic_replay_zip(ext_zip2, mc_id="Alex", uid=alex_uid, mc_version="1.21.4")
            _mcut_json(proj, "init", "-i", str(ext_zip2), "--copy")
            self.assertTrue(ext_zip2.exists(), "--copy must preserve source zip")
            self.assertTrue((proj / "replays" / "Alex_2026-01-01.zip").exists())

            proj_json2 = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            proj_cfg2 = json.loads((proj / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(proj_cfg2["gameDir"], str(fake_gd))
            self.assertEqual(proj_cfg2["maxMemory"], "8G")
            by_id2 = {p["mc_id"]: p for p in proj_json2["players"]}
            self.assertEqual(by_id2["Steve"]["names"], ["阿史", "史蒂夫", "老史"])
            self.assertEqual(by_id2["Alex"]["names"], ["阿莱", "小莱"])
            self.assertEqual(by_id2["Alex"]["replay_zip"], "replays/Alex_2026-01-01.zip")

            # Verify removed commands (scan / configure / config) are no longer registered
            for removed in ("scan", "configure", "config"):
                r_rem = _run_mcut(removed, cwd=proj)
                self.assertNotEqual(r_rem.returncode, 0)

            # On-demand badge render with explicit --player (matching mc_id or any name/alias) & --color
            b1_data = _mcut_json(proj, "badge", "render", "--player", "Steve", "--color", "#1E88E5")
            self.assertFalse(b1_data["cached"])
            self.assertEqual(b1_data["nickname"], "阿史")
            badge_path = Path(b1_data["output"])
            self.assertTrue(badge_path.exists())
            self.assertTrue(badge_path.is_relative_to(proj / "badges"))

            b2_data = _mcut_json(proj, "badge", "render", "--player", "老史", "--color", "#1E88E5")
            self.assertTrue(b2_data["cached"])
            self.assertEqual(b2_data["output"], b1_data["output"])

            # add-shot validates non-existent file and non-existent badge
            r_bad = _run_mcut(
                "timeline", "add-shot", "timeline.json",
                "--id", "bad_shot", "--file", "renders/missing.mp4",
                cwd=proj,
            )
            self.assertNotEqual(r_bad.returncode, 0)

            dummy_mp4 = proj / "renders" / "shot_01.mp4"
            dummy_mp4.write_bytes(b"fake")
            r_bad_badge = _run_mcut(
                "timeline", "add-shot", "timeline.json",
                "--id", "bad_badge", "--file", "renders/shot_01.mp4",
                "--badge", "badges/not_rendered_yet.png",
                cwd=proj,
            )
            self.assertNotEqual(r_bad_badge.returncode, 0)

            # add-shot attaches badge ONLY when explicitly passed via --badge
            _mcut_json(proj, "timeline", "add-shot", "--id", "shot_01", "--file", "renders/shot_01.mp4",
                       "--view-type", "pov", "--pov-player", "Steve", "--badge", b1_data["rel_output"],
                       "--start-tick", "200", "--end-tick", "240")
            tl_after_add = json.loads((proj / "timeline.json").read_text(encoding="utf-8"))
            self.assertEqual(len(tl_after_add["shots"]), 1)
            self.assertEqual(Path(tl_after_add["shots"][0]["badge"]).as_posix(), Path(b1_data["rel_output"]).as_posix())
            self.assertEqual(tl_after_add["shots"][0]["replay_start_sec"], 10.0)

            # timeline init WITHOUT --force must preserve existing shots (P0-4)
            _mcut_json(proj, "timeline", "init", "--fps", "30")
            tl_after_reinit = json.loads((proj / "timeline.json").read_text(encoding="utf-8"))
            self.assertEqual(tl_after_reinit["fps"], 30)
            self.assertEqual(len(tl_after_reinit["shots"]), 1)

            # timeline init WITH --force clears shots
            _mcut_json(proj, "timeline", "init", "--force")
            tl_forced = json.loads((proj / "timeline.json").read_text(encoding="utf-8"))
            self.assertEqual(len(tl_forced["shots"]), 0)

            r_sk = _run_mcut("install-skill", ".", cwd=proj)
            self.assertEqual(r_sk.returncode, 0, r_sk.stderr)
            self.assertTrue((proj / ".github" / "skills" / "mc-video-editing" / "SKILL.md").exists())
            self.assertFalse((config.REPO_ROOT / "work").exists())

    def test_ffmpeg_e2e_mixed_cut_xfade_remapped_subtitles_and_norm_cache(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_e2e_") as tmp:
            proj = Path(tmp)
            _mcut_json(proj, "init")
            for idx, freq in enumerate((440, 554, None), start=1):
                self._make_pov(proj / "renders" / f"shot_0{idx}.mp4", "640x360", 1.5, freq=freq)

            # Create a real badge PNG
            av = badges.generate_fallback_avatar("Steve", size=64)
            b_img, _ = badges.render_badge(av, nickname="阿史", outline_color="#1E88E5")
            badge_p = proj / "badges" / "badge_Steve.png"
            b_img.save(badge_p)

            config.save_json(proj / "project.json", {"players": [
                {"mc_id": "Steve", "uuid": "u-steve", "names": ["阿史"]},
            ]})
            config.save_json(proj / "voice" / "transcript.json", {"utterances": [
                {"id": "u0001", "start": 10.2, "end": 11.2, "speaker": "u-steve", "text": "镜头一台词"},
                {"id": "u0002", "start": 20.0, "end": 22.0, "speaker": "u-steve", "text": "被剪掉的废话"},
                {"id": "u0003", "start": 30.4, "end": 31.2, "speaker": "u-steve", "text": "镜头二台词"},
            ]})
            _mcut_json(proj, "timeline", "init", "--width", "640", "--height", "360", "--fps", "30",
                       "--transcript", "voice/transcript.json")
            # Shot 1: POV + explicit --badge + cut; Shot 2: GOD + fade 0.3s; Shot 3: POV + explicit --badge + cut
            for shot_args in [
                ["--id", "shot_01", "--file", "renders/shot_01.mp4", "--view-type", "pov", "--pov-player", "Steve", "--badge", "badges/badge_Steve.png", "--start-tick", "200", "--end-tick", "230", "--transition", "cut"],
                ["--id", "shot_02", "--file", "renders/shot_02.mp4", "--view-type", "god", "--start-tick", "600", "--end-tick", "630", "--transition", "fade", "--transition-duration", "0.3"],
                ["--id", "shot_03", "--file", "renders/shot_03.mp4", "--view-type", "pov", "--pov-player", "Steve", "--badge", "badges/badge_Steve.png", "--start-tick", "1000", "--end-tick", "1030", "--transition", "cut"],
            ]:
                _mcut_json(proj, "timeline", "add-shot", *shot_args)

            # Verify compute_timeline_segments for Studio UI (fade 0.3s is between shot_02 -> shot_03)
            segs = video.compute_timeline_segments(proj / "timeline.json")
            self.assertEqual(len(segs), 3)
            self.assertEqual(segs[0]["id"], "shot_01")
            self.assertAlmostEqual(segs[1]["out_start"], 1.5, places=1)
            self.assertAlmostEqual(segs[2]["out_start"], 2.7, places=1)

            # Render pass 1: tests mixed cut+xfade timebase fix + remapped ASS burn + norm cache creation
            out_mp4 = proj / "outputs" / "v1.mp4"
            render1_meta = _mcut_json(proj, "timeline", "render", "-o", "outputs/v1.mp4")
            self.assertEqual(render1_meta["subtitle_mode"], "transcript_remapped")
            # Cut middle utterance (20s) excluded -> only 2 remapped dialogues
            self.assertEqual(render1_meta["subtitle_dialogues"], 2)
            self.assertEqual(render1_meta["norm_cache_hits"], 0)
            info = video.probe_media(out_mp4)
            # 1.5 + 1.5 - 0.3 (fade) + 1.5 = ~4.2s
            self.assertAlmostEqual(info["duration_sec"], 4.2, delta=0.15)
            self.assertTrue(info["has_audio"])

            # Verify norm cache hit on pass 2
            norm_files = sorted((proj / "cache" / "norm").glob("*.mp4"))
            self.assertEqual(len(norm_files), 3)
            mtimes_before = [p.stat().st_mtime_ns for p in norm_files]
            render2_meta = _mcut_json(proj, "timeline", "render", "-o", "outputs/v2.mp4")
            self.assertEqual(render2_meta["norm_cache_hits"], 3)
            mtimes_after = [p.stat().st_mtime_ns for p in norm_files]
            self.assertEqual(mtimes_before, mtimes_after)

    def test_launcher_leaves_flashback_addons_disabled_unless_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp)
            mods = game / "mods"
            mods.mkdir()
            for name in ("Flashback-0.50.jar", "flashback-director-mcp-0.2.jar",
                         "flashback-extras-1.3.jar", "flashback-mcp-1.jar"):
                (mods / (name + ".disabled")).touch()
            with mock.patch.object(launcher, "active_mc_session_path", return_value=game / "session.json"):
                cfg = {"gameDir": str(game), "modPrefixes": ["flashback"]}
                state = launcher.prepare_environment(cfg, dry_run=True)
                self.assertEqual({Path(m["activePath"]).name for m in state["enabledMods"]},
                                 {"Flashback-0.50.jar", "flashback-director-mcp-0.2.jar"})
                cfg["modPrefixes"].append("flashback-extras")
                state = launcher.prepare_environment(cfg, dry_run=True)
                self.assertIn("flashback-extras-1.3.jar", [Path(m["activePath"]).name for m in state["enabledMods"]])

    def test_launcher_restores_exact_options_after_minecraft_rewrites_bindings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp)
            state = game / "session.json"
            opts = game / "options.txt"
            raw = b"lang:zh_cn\nfullscreen:true\n"
            opts.write_bytes(raw)
            cfg = {"gameDir": str(game)}
            with (mock.patch.object(launcher, "active_mc_session_path", return_value=state),
                  mock.patch.object(launcher, "MC_SESSION_STATE_PATH", state)):
                launcher.prepare_environment(cfg)
                opts.write_bytes(opts.read_bytes() + b"key_flashback.keybind.create_marker_1:key.keyboard.unknown\n")
                launcher.restore_environment(cfg)
            self.assertEqual(opts.read_bytes(), raw)

    def test_launcher_inherits_from_patches_and_argfile(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_mc_") as tmp:
            mc_root = Path(tmp) / ".minecraft"
            v_parent = mc_root / "versions" / "1.21.4"
            v_child = mc_root / "versions" / "1.21.4-fabric"
            v_parent.mkdir(parents=True)
            v_child.mkdir(parents=True)

            (v_parent / "1.21.4.json").write_text(
                json.dumps({
                    "id": "1.21.4",
                    "mainClass": "net.minecraft.client.main.Main",
                    "assetIndex": {"id": "19"},
                    "javaVersion": {"majorVersion": 21},
                    "libraries": [{"name": "com.mojang:base:1.0"}],
                    "arguments": {"jvm": ["-Dbase=1"], "game": ["--version", "${version_name}"]},
                }),
                encoding="utf-8",
            )
            (v_child / "1.21.4-fabric.json").write_text(
                json.dumps({
                    "id": "1.21.4-fabric",
                    "inheritsFrom": "1.21.4",
                    "patches": [
                        {
                            "id": "fabric",
                            "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
                            "libraries": [{"name": "net.fabricmc:fabric-loader:0.20.1"}],
                            "arguments": {"jvm": ["-DFabricMcEmu=1"]},
                        }
                    ],
                }),
                encoding="utf-8",
            )

            resolved, _jar = launcher.load_resolved_version_meta(v_child, mc_root, {})
            self.assertEqual(resolved["mainClass"], "net.fabricmc.loader.impl.launch.knot.KnotClient")
            self.assertEqual(resolved["assetIndex"]["id"], "19")
            self.assertEqual(resolved["javaVersion"]["majorVersion"], 21)
            lib_names = [lib["name"] for lib in resolved["libraries"]]
            self.assertIn("com.mojang:base:1.0", lib_names)
            self.assertIn("net.fabricmc:fabric-loader:0.20.1", lib_names)

            arg_txt = launcher.format_java_argfile(["-Xmx4G", r"-Ddir=C:\My Games\MC", "net.fabricmc.Main"])
            self.assertIn("-Xmx4G", arg_txt)
            self.assertIn(r'"-Ddir=C:\\My Games\\MC"', arg_txt)

    def test_vocab_hotwords_skips_raw_uuid_and_writes_chronological_script(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_vocab_") as tmp:
            root = Path(tmp)
            proj_path = root / "project.json"
            raw_uid = "11111111-2222-3333-4444-555555555555"
            proj_path.write_text(
                json.dumps(
                    {
                        "players": [
                            {
                                "mc_id": "madderscientist",
                                "uuid": raw_uid,
                                "names": ["老科", "科科", "科学"],
                            },
                            {
                                "mc_id": "22222222-3333-4444-5555-666666666666",
                                "uuid": "22222222-3333-4444-5555-666666666666",
                                "names": ["22222222"],
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            manifest = {
                "tracks": [
                    {"uuid": raw_uid, "mc_id": "madderscientist", "nickname": "老科"},
                    {"uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "mc_id": "Steve", "nickname": ""},
                    {"uuid": "99999999-8888-7777-6666-555555555555", "mc_id": "99999999", "nickname": "99999999"},
                ]
            }

            vocab = voice.build_vocab_context(proj_path, manifest=manifest)
            self.assertIn("老科", vocab["priority_words"])
            self.assertIn("madderscientist", vocab["priority_words"])
            self.assertIn("科科", vocab["priority_words"])
            self.assertIn("Steve", vocab["priority_words"])
            # Raw UUIDs and 8-char hex placeholders must NOT pollute Whisper hotwords
            self.assertNotIn(raw_uid, vocab["priority_words"])
            self.assertNotIn("22222222", vocab["priority_words"])
            self.assertNotIn("99999999", vocab["priority_words"])
            self.assertNotIn(raw_uid, vocab["hotwords_text"])
            self.assertNotIn("22222222", vocab["hotwords_text"])
            self.assertNotIn("99999999", vocab["hotwords_text"])
            self.assertIn("老科", vocab["hotwords_text"])
            self.assertIn("老科", vocab["prompt_text"])

            # Verify faster-whisper receives BOTH hotwords and initial_prompt
            captured_kwargs: dict[str, object] = {}

            class _FakeSegment:
                def __init__(self, start: float, end: float, text: str) -> None:
                    self.start = start
                    self.end = end
                    self.text = text

            class _FakeModel:
                def transcribe(
                    self,
                    audio_path: str,
                    language: str | None = None,
                    vad_filter: bool = False,
                    beam_size: int = 5,
                    initial_prompt: str | None = None,
                    hotwords: str | None = None,
                    condition_on_previous_text: bool = True,
                ):
                    captured_kwargs.update(
                        {
                            "audio_path": audio_path,
                            "language": language,
                            "initial_prompt": initial_prompt,
                            "hotwords": hotwords,
                        }
                    )
                    return ([_FakeSegment(0.1, 1.2, "老科救我")], None)

            with mock.patch.object(voice._ASRRunner, "_init_backend", return_value=None):
                runner = voice._ASRRunner(
                    backend="faster-whisper",
                    model="small",
                    model_dir="",
                    sherpa_type="auto",
                    language="zh",
                    device="cpu",
                    compute_type="int8",
                    vocab=vocab,
                )
            runner._engine = _FakeModel()
            segs = runner.transcribe_clip(root / "clip.wav", 10.0, 12.0)
            self.assertEqual(len(segs), 1)
            self.assertEqual(segs[0]["text"], "老科救我")
            self.assertEqual(captured_kwargs["hotwords"], vocab["hotwords_text"])
            self.assertEqual(captured_kwargs["initial_prompt"], vocab["prompt_text"])

            # Verify chronological script.md output
            script_md = root / "script.md"
            voice.write_chronological_script(
                [
                    {"start": 12.5, "end": 14.0, "nickname": "阿史", "text": "第二句"},
                    {"start": 3.0, "end": 4.2, "nickname": "老科", "text": "第一句"},
                ],
                script_md,
                replay="demo.zip",
            )
            md_txt = script_md.read_text(encoding="utf-8")
            self.assertLess(md_txt.index("第一句"), md_txt.index("第二句"))
            self.assertIn("**老科**", md_txt)
            self.assertIn("**阿史**", md_txt)

    def test_explicit_badge_render_and_per_sentence_subtitles_e2e(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_perline_") as tmp:
            proj = Path(tmp)
            _mcut_json(proj, "init")
            self._make_pov(proj / "renders" / "pov_Steve.mp4", "640x360", 6)
            config.save_json(proj / "project.json", {"players": [
                {"mc_id": "Steve", "uuid": "u-steve", "names": ["阿史"], "pov_video": "renders/pov_Steve.mp4"},
            ]})
            config.save_json(proj / "voice" / "transcript.json", {"utterances": [
                {"id": "u0001", "start": 0.3, "end": 0.8, "speaker": "u-steve", "text": "第一句红队喊话"},
                {"id": "u0002", "start": 0.9, "end": 1.4, "speaker": "u-steve", "text": "同一镜第二句强调黄色"},
                {"id": "u0003", "start": 4.2, "end": 5.0, "speaker": "u-steve", "text": "第二轮换到蓝队"},
            ]})
            _mcut_json(proj, "timeline", "init", "--width", "640", "--height", "360", "--fps", "30",
                       "--transcript", "voice/transcript.json")
            for sid, color, start, end in [("r1", "#E53935", "0.2", "1.6"), ("r2", "#1E88E5", "4.0", "5.4")]:
                badge = _mcut_json(proj, "badge", "render", "--player", "Steve", "--color", color)["rel_output"]
                self.assertEqual(Path(badge).name, f"badge_Steve_{color[1:]}.png")
                _mcut_json(proj, "timeline", "add-shot", "--id", sid, "--view-type", "pov", "--pov-player", "Steve",
                           "--in-sec", start, "--out-sec", end, "--badge", badge)

            _mcut_json(proj, "timeline", "extract-subtitles", "-o", "subtitles.json", "--bind")
            sub_path = proj / "subtitles.json"
            sub_doc = json.loads(sub_path.read_text(encoding="utf-8"))
            self.assertEqual(len(sub_doc["subtitles"]), 3)
            # Initially no colors are pre-populated from config
            self.assertTrue(all(item["color"] == "" for item in sub_doc["subtitles"]))

            # Agent assigns a distinct color per sentence (even within the same shot & speaker) and edits text
            sub_doc["subtitles"][0]["color"] = "#E53935"
            sub_doc["subtitles"][1]["color"] = "#FFD600"
            sub_doc["subtitles"][1]["text"] = "同一镜第二句校对后黄色"
            sub_doc["subtitles"][2]["color"] = "#1E88E5"
            sub_path.write_text(json.dumps(sub_doc, ensure_ascii=False, indent=2), encoding="utf-8")

            # Re-extracting preserves previously filled per-line colors and edited text
            _mcut_json(proj, "timeline", "extract-subtitles", "-o", "subtitles.json")
            sub_doc2 = json.loads(sub_path.read_text(encoding="utf-8"))
            self.assertEqual(sub_doc2["subtitles"][0]["color"], "#E53935")
            self.assertEqual(sub_doc2["subtitles"][1]["color"], "#FFD600")
            self.assertEqual(sub_doc2["subtitles"][1]["text"], "同一镜第二句校对后黄色")
            self.assertEqual(sub_doc2["subtitles"][2]["color"], "#1E88E5")

            ren_meta = _mcut_json(proj, "timeline", "render", "--subtitles", "subtitles.json", "-o", "outputs/dyn.mp4")
            self.assertEqual(ren_meta["subtitle_mode"], "per_line_json")
            self.assertEqual(ren_meta["subtitle_dialogues"], 3)
            self.assertEqual(ren_meta["subtitle_missing_color_count"], 0)
            self.assertTrue((proj / "outputs" / "dyn.mp4").exists())

            ass_out = proj / "cache" / "check_perline.ass"
            voice.generate_ass_core(sub_path, ass_out, project_path=proj / "project.json")
            ass_txt = ass_out.read_text(encoding="utf-8-sig")
            self.assertIn("&H003539E5", ass_txt)  # #E53935 -> BGR 3539E5
            self.assertIn("&H0000D6FF", ass_txt)  # #FFD600 -> BGR 00D6FF
            self.assertIn("&H00E5881E", ass_txt)  # #1E88E5 -> BGR E5881E
            self.assertIn("同一镜第二句校对后黄色", ass_txt)

    def _make_pov(self, path: Path, size: str = "320x180", seconds: float = 2, fps: int = 30,
                  *, freq: int | None = 440) -> None:
        ffmpeg, ffprobe = config.load_binary_paths()
        if not all(shutil.which(binary) for binary in (ffmpeg, ffprobe)):
            self.skipTest("prepare video tests require ffmpeg and ffprobe")
        audio = ["-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000"] if freq is not None else []
        subprocess.run([
            ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r={fps}",
            *audio, "-t", str(seconds),
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(path),
        ], check=True)

    def test_prepare_head_tracking_preserves_overlays_and_recorded_time(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_prep_") as tmp:
            proj = Path(tmp)
            uid = _make_synthetic_replay_zip(proj / "Steve.zip", mc_id="Steve")
            config.save_json(proj / "project.json", {"players": [
                {"mc_id": "Steve", "uuid": uid, "names": ["阿史"], "replay_zip": "Steve.zip"},
                {"mc_id": "Alex", "uuid": "u-alex", "names": ["阿莱"], "replay_zip": ""},
            ]})
            visuals = {
                "hideGui": True, "hideHud": True, "hideHotbar": True, "hideHand": True,
                "hideScoreboard": True, "hideSpectatorGui": True, "showScoreboard": False,
                "renderEntities": False, "renderPlayers": False, "overrideTimeOfDay": True,
                "overrideWeather": True, "overrideFov": True, "timeOfDay": 6000,
            }
            tool_calls: list[tuple[str, dict]] = []

            def bridge(tool: str, args: dict):
                tool_calls.append((tool, args))
                if tool == "status":
                    return {"state": "replay", "total_ticks": 40}
                if tool == "get_visuals":
                    return {"visuals": visuals.copy()}
                if tool == "set_visuals":
                    visuals.update(args["values"])
                if tool == "export_video":
                    self._make_pov(Path(args["output"]))
                return {}

            with mock.patch.object(prepare.voice, "_ASRRunner") as engine:
                engine.return_value.model = "test"
                engine.return_value.transcribe_clip.return_value = []
                res1 = prepare.run_prepare_project(proj, call_tool_override=bridge, width=320, height=180, fps=30)
                self.assertEqual(len(res1["pov_exports"]), 2)
                by_id_exp = {item["mc_id"]: item for item in res1["pov_exports"]}
                self.assertFalse(by_id_exp["Steve"]["skipped"])
                self.assertEqual(by_id_exp["Steve"]["camera"], "head_track_v2")
                self.assertTrue(by_id_exp["Alex"]["skipped"])
                self.assertIn("无独立录制包", by_id_exp["Alex"].get("reason", ""))
                export_calls = [a for t, a in tool_calls if t == "export_video"]
                self.assertEqual(len(export_calls), 1)
                self.assertIs(export_calls[0].get("no_gui"), False)
                settings = next(a["values"] for t, a in tool_calls if t == "set_visuals")
                self.assertEqual(settings, {
                    "hideGui": False, "hideHud": False, "hideHotbar": False, "hideHand": False,
                    "hideScoreboard": False, "showScoreboard": True, "renderEntities": True,
                    "renderPlayers": True, "overrideTimeOfDay": False, "overrideWeather": False, "overrideFov": False,
                })
                self.assertTrue(export_calls[0]["record_audio"] and export_calls[0]["stereo_audio"])
                self.assertEqual((export_calls[0]["start_tick"], export_calls[0]["end_tick"]), (0, 40))
                self.assertIn(("configure_entities", {"audio_source_entity": uid, "hide_entities": [uid]}), tool_calls)
                track = next(a for t, a in tool_calls if t == "set_keyframes")
                self.assertEqual(track["track_type"], "TRACK_ENTITY")
                self.assertEqual([(k["tick"], k["target"]) for k in track["keyframes"]], [(0, uid), (40, uid)])
                # Verify pov_video path persisted back to project.json
                saved_proj = json.loads((proj / "project.json").read_text(encoding="utf-8"))
                self.assertEqual(Path(saved_proj["players"][0]["pov_video"]).as_posix(), "renders/pov_Steve.mp4")
                self.assertEqual(saved_proj["players"][1]["pov_video"], "")
                master = proj / "renders" / "pov_Steve.mp4"
                self.assertEqual(by_id_exp["Steve"]["output"], str(master))
                proxy = master.parent / "proxy" / master.name
                self.assertEqual(prepare.proxies.find_proxy(master), proxy)
                self.assertTrue(video.probe_media(master)["has_audio"])
                info = video.probe_media(proxy)
                self.assertEqual((info["width"], info["height"], info["fps"]), (320, 180, 15))
                self.assertTrue(info["has_audio"])
                self.assertAlmostEqual(info["duration_sec"], 2, delta=0.1)

                # Re-running without force skips existing POV export too
                res2 = prepare.run_prepare_project(proj, auto_start_mc=False, width=320, height=180, fps=30)
                self.assertTrue(all(item.get("skipped") is True for item in res2["pov_exports"]))
                self.assertTrue(res2["proxy_exports"][0]["skipped"])
                self.assertTrue(res2["asr"]["skipped"])
                engine.assert_called_once()

    def test_prepare_resumes_masters_before_proxies_and_invalidates_stale_media(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_prep_media_") as tmp:
            proj = Path(tmp)
            players = []
            for name in ("Steve", "Alex"):
                replay = proj / f"{name}.zip"
                uid = _make_synthetic_replay_zip(replay, mc_id=name)
                players.append({"mc_id": name, "uuid": uid, "replay_zip": replay.name})
            config.save_json(proj / "project.json", {"players": players})
            exports = []
            short_export = 2

            def bridge(tool, args):
                if tool == "status":
                    return {"state": "replay", "total_ticks": 40}
                if tool == "export_video":
                    exports.append(args["framerate"])
                    duration = 0.5 if len(exports) == short_export else 2
                    self._make_pov(Path(args["output"]), "800x400", duration, int(args["framerate"]))
                return {}

            def run(fps=30, **kwargs):
                return prepare.run_prepare_project(proj, width=800, height=400, fps=fps, skip_asr=True,
                                                   call_tool_override=bridge, **kwargs)

            first = proj / "renders" / "pov_Steve.mp4"
            second = first.with_name("pov_Alex.mp4")
            with self.assertRaises(config.MineCutError):
                run()
            self.assertTrue(first.exists())
            self.assertFalse(second.exists())
            self.assertFalse((first.parent / "proxy").exists())
            self.assertFalse(list(first.parent.glob("*.partial.mp4")))

            run()
            self.assertEqual(len(exports), 3)
            first_proxy = first.parent / "proxy" / first.name
            self.assertEqual(prepare.proxies.find_proxy(first), first_proxy)
            info = video.probe_media(first_proxy)
            self.assertEqual((info["width"], info["height"], info["fps"]), (640, 320, 15))
            first_proxy.write_bytes(b"interrupted proxy")
            self.assertIsNone(prepare.proxies.find_proxy(first))
            run()
            self.assertEqual(len(exports), 3)
            self.assertEqual(prepare.proxies.find_proxy(first), first_proxy)
            with zipfile.ZipFile(proj / "Steve.zip", "a") as zf:
                zf.comment = b"changed replay"
            self.assertIsNone(prepare.proxies.find_proxy(first))
            run(skip_proxy=True)
            self.assertEqual(len(exports), 4)
            self.assertIsNone(prepare.proxies.find_proxy(first))
            self.assertIsNotNone(prepare.proxies.find_proxy(second))
            run(fps=24)
            self.assertEqual(exports, [30, 30, 30, 30, 24, 24])
            first.write_bytes(b"broken master")
            self.assertIsNone(prepare.proxies.find_proxy(first))
            run(fps=24)
            self.assertEqual(len(exports), 7)
            self.assertIsNotNone(prepare.proxies.find_proxy(first))
            previous = first.stat().st_mtime_ns
            short_export = 8
            with self.assertRaises(config.MineCutError):
                run(fps=24, force=True)
            self.assertEqual(first.stat().st_mtime_ns, previous)
            self.assertIsNotNone(prepare.proxies.find_proxy(first))

    def test_prepare_legacy_master_and_skip_proxy_cli(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_prep_legacy_") as tmp:
            proj = Path(tmp)
            uid = _make_synthetic_replay_zip(proj / "Steve.zip", mc_id="Steve")
            config.save_json(proj / "project.json", {
                "players": [{"mc_id": "Steve", "uuid": uid, "replay_zip": "Steve.zip"}],
            })
            master = proj / "renders" / "pov_Steve.mp4"
            master.parent.mkdir()
            self._make_pov(master)
            original = master.stat().st_mtime_ns
            res = _run_mcut("prepare", "--skip-asr", "--skip-proxy", "--no-auto-start-mc", cwd=proj)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(json.loads(res.stdout)["proxy_exports"], [])
            self.assertFalse((master.parent / "proxy").exists())
            prepare.run_prepare_project(proj, skip_asr=True, auto_start_mc=False)
            self.assertIsNotNone(prepare.proxies.find_proxy(master))
            self.assertEqual(master.stat().st_mtime_ns, original)
            with zipfile.ZipFile(proj / "Steve.zip", "a") as zf:
                zf.comment = b"different recording"
            with self.assertRaises(config.MineCutError) as error:
                prepare.run_prepare_project(proj, skip_asr=True, auto_start_mc=False)
            self.assertIn("--force", error.exception.hint)
            self.assertEqual(master.stat().st_mtime_ns, original)

    def test_native_spectate_takes_priority_and_is_not_replaced_on_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            _make_synthetic_replay_zip(proj / "Steve.zip", mc_id="Steve")
            config.save_json(proj / "project.json", {"players": [{"mc_id": "Steve", "replay_zip": "Steve.zip"}]})
            raw = proj / "renders" / "spectate_tick2_Steve.mp4"
            raw.parent.mkdir()
            self._make_pov(raw, "320x180", 1.9, 30)
            original = raw.stat().st_mtime_ns

            def run(**kwargs):
                return prepare.run_prepare_project(proj, skip_asr=True, auto_start_mc=False, require_spectate=True,
                                                   width=320, height=180, fps=30, **kwargs)

            with self.assertRaisesRegex(config.MineCutError, "原生玩家视角"):
                run()
            result = run(spectate=["Steve=2"])
            native = raw.with_name("native_Steve.mp4")
            self.assertEqual(result["pov_exports"][0]["camera"], "spectate")
            self.assertFalse(result["pov_exports"][0]["skipped"])
            self.assertAlmostEqual(result["pov_exports"][0]["duration_sec"], 2, places=3)
            self.assertEqual(video._lookup_pov_video_for_player(proj, "Steve"), native)
            self.assertIsNotNone(prepare.proxies.find_proxy(native))
            self.assertTrue(run(force=True)["pov_exports"][0]["skipped"])
            self.assertEqual(raw.stat().st_mtime_ns, original)
            with zipfile.ZipFile(proj / "Steve.zip", "a") as zf:
                zf.comment = b"different replay"
            with self.assertRaisesRegex(config.MineCutError, "录制包已更换"):
                run()

    def test_prepare_voice_replay_switch_updates_timeline_and_rebuilds_transcript(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_prep_voice_") as tmp:
            proj = Path(tmp)
            for name in ("Steve", "Alex"):
                _make_synthetic_replay_zip(proj / f"{name}.zip", mc_id=name)
            config.save_json(proj / "project.json", {"players": [{"mc_id": "Steve", "replay_zip": "Steve.zip"}]})
            timeline = proj / "timeline.json"
            config.save_json(timeline, {"shots": [{"id": "keep"}]})
            with mock.patch.object(voice, "_ASRRunner") as engine:
                engine.return_value.model = "test"
                engine.return_value.transcribe_clip.return_value = []
                prepare.run_prepare_project(proj, skip_pov=True)
                skipped = prepare.run_prepare_project(proj, skip_pov=True, skip_asr=True, voice_replay="Alex.zip")
                switched = json.loads(timeline.read_text(encoding="utf-8"))
                self.assertEqual(switched["replay"], str(proj / "Alex.zip"))
                self.assertFalse(switched["transcript"])
                self.assertFalse((proj / "voice" / "transcript.json").exists())
                self.assertTrue((Path(skipped["asr"]["backup"]) / "transcript.json").exists())
                self.assertEqual(switched["shots"], [{"id": "keep"}])
                prepare.run_prepare_project(proj, skip_pov=True, voice_replay="Alex.zip")
                updated = json.loads(timeline.read_text(encoding="utf-8"))
                transcript = json.loads((proj / updated["transcript"]).read_text(encoding="utf-8"))
                self.assertEqual(transcript["replay"], str(proj / "Alex.zip"))
                self.assertEqual(engine.call_count, 2)
                prepare.run_prepare_project(proj, skip_pov=True, skip_asr=True)
                self.assertEqual(json.loads(timeline.read_text(encoding="utf-8")), updated)
                with zipfile.ZipFile(proj / "Alex.zip", "a") as zf:
                    zf.comment = b"replacement"
                prepare.run_prepare_project(proj, skip_pov=True, voice_replay="Alex.zip")
                self.assertEqual(engine.call_count, 3)
                prepare.run_prepare_project(proj, skip_pov=True, voice_replay="Steve.zip")
                self.assertEqual(engine.call_count, 4)
                self.assertEqual(json.loads(timeline.read_text(encoding="utf-8"))["replay"], str(proj / "Steve.zip"))

    def test_auto_mc_version_matching_metadata_only_and_null_config_inheritance(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_vermatch_") as tmp:
            root = Path(tmp)
            mc_root = root / ".minecraft"
            v_vanilla = mc_root / "versions" / "1.21.4"
            v_fabric = mc_root / "versions" / "1.21.4-Fabric"
            v_old = mc_root / "versions" / "地下酒吧"
            v_jar = mc_root / "versions" / "神秘整合包"
            v_snap = mc_root / "versions" / "26.1-snapshot-1"
            v_fake = mc_root / "versions" / "1.21.4-FakeNameOnly"
            for vd in (v_vanilla, v_fabric, v_old, v_jar, v_snap, v_fake):
                (vd / "mods").mkdir(parents=True)

            # Pure official Mojang release JSON
            (v_vanilla / "1.21.4.json").write_text(
                json.dumps({
                    "id": "1.21.4",
                    "type": "release",
                    "downloads": {"client": {"url": "https://example.invalid/client.jar"}},
                }),
                encoding="utf-8",
            )
            # Modloader JSON inheriting from vanilla
            (v_fabric / "1.21.4-Fabric.json").write_text(
                json.dumps({"id": "MyFabricPack", "inheritsFrom": "1.21.4"}),
                encoding="utf-8",
            )
            (v_fabric / "mods" / "flashback-0.31.jar.disabled").write_bytes(b"jar")
            # HMCL custom-named pack using patches[id=='game'].version
            (v_old / "地下酒吧.json").write_text(
                json.dumps({"id": "地下酒吧", "patches": [{"id": "game", "version": "1.20.4"}]}),
                encoding="utf-8",
            )
            (v_old / "mods" / "flashback-0.25.jar").write_bytes(b"jar")
            # Custom-named pack with client JAR built-in version.json (no patches / no inheritsFrom)
            (v_jar / "神秘整合包.json").write_text(json.dumps({"id": "神秘整合包"}), encoding="utf-8")
            with zipfile.ZipFile(v_jar / "神秘整合包.jar", "w") as zf:
                zf.writestr("version.json", json.dumps({"id": "1.20.1", "name": "1.20.1"}))
            # Official Mojang snapshot must keep full id without regex truncation
            (v_snap / "26.1-snapshot-1.json").write_text(
                json.dumps({
                    "id": "26.1-snapshot-1",
                    "type": "snapshot",
                    "downloads": {"client": {"url": "https://example.invalid/snap.jar"}},
                }),
                encoding="utf-8",
            )
            # Instance with version-like folder/id name ONLY and NO metadata must NOT guess from name
            (v_fake / "1.21.4-FakeNameOnly.json").write_text(
                json.dumps({"id": "1.21.4-FakeNameOnly"}),
                encoding="utf-8",
            )

            self.assertEqual(config.extract_instance_mc_version(v_vanilla), "1.21.4")
            self.assertEqual(config.extract_instance_mc_version(v_fabric), "1.21.4")
            self.assertEqual(config.extract_instance_mc_version(v_old), "1.20.4")
            self.assertEqual(config.extract_instance_mc_version(v_jar), "1.20.1")
            self.assertEqual(config.extract_instance_mc_version(v_snap), "26.1-snapshot-1")
            self.assertEqual(config.extract_instance_mc_version(v_fake), "")

            # Must prioritize instance matching version AND having flashback* mod (even when disabled)
            fake_instances = [
                {"name": "1.21.4", "mc_version": "1.21.4", "gameDir": str(v_vanilla), "minecraftDir": str(mc_root), "has_flashback_mod": False},
                {"name": "1.21.4-Fabric", "mc_version": "1.21.4", "gameDir": str(v_fabric), "minecraftDir": str(mc_root), "has_flashback_mod": True},
                {"name": "地下酒吧", "mc_version": "1.20.4", "gameDir": str(v_old), "minecraftDir": str(mc_root), "has_flashback_mod": True},
            ]
            with (
                mock.patch.object(config, "discover_mc_instances", return_value=fake_instances),
                mock.patch.object(config, "resolve_global_config_path", return_value=root / "global_cfg.json"),
            ):
                m1 = config.match_mc_instance_for_version("1.21.4")
                self.assertEqual(m1["matched"]["gameDir"], str(v_fabric))

                proj = root / "proj"
                proj.mkdir()
                g_cfg_path = root / "global_cfg.json"
                g_cfg_path.write_text(
                    json.dumps({"gameDir": str(v_old), "maxMemory": "4G", "asr": {"backend": "faster-whisper", "model": "small"}}),
                    encoding="utf-8",
                )

                # Step A: Empty init creates a full-key null skeleton (gameDir is null, NOT polluted by v_old)
                c_empty = config.ensure_project_config(proj, detected_mc_version="")
                self.assertTrue(c_empty["created"])
                raw_empty = json.loads((proj / "config.json").read_text(encoding="utf-8"))
                self.assertIsNone(raw_empty["gameDir"])
                self.assertIsNone(raw_empty["maxMemory"])
                self.assertIsNone(raw_empty["asr"]["model"])
                # Effective config inherits global template values transparently
                self.assertEqual(c_empty["effective_config"]["maxMemory"], "4G")
                self.assertEqual(c_empty["effective_config"]["asr"]["model"], "small")

                # Changing global template propagates automatically while project key stays null
                g_cfg_path.write_text(
                    json.dumps({"gameDir": str(v_old), "maxMemory": "6G", "asr": {"backend": "faster-whisper", "model": "large-v3"}}),
                    encoding="utf-8",
                )
                self.assertEqual(config.load_asr_config(project_dir=proj)["model"], "large-v3")

                # Step B: Second init after adding 1.21.4 replays auto-fills matched gameDir
                c_res = config.ensure_project_config(proj, detected_mc_version="1.21.4", previous_mc_version="")
                self.assertEqual(c_res["config"]["gameDir"], str(v_fabric))
                self.assertIsNone(c_res["config"]["asr"]["model"])
                self.assertEqual(c_res["effective_config"]["asr"]["model"], "large-v3")

                # Editing project config.json to a non-null override stays isolated from global template
                p_cfg = json.loads((proj / "config.json").read_text(encoding="utf-8"))
                p_cfg["gameDir"] = str(v_vanilla)
                p_cfg["asr"]["model"] = "medium"
                (proj / "config.json").write_text(json.dumps(p_cfg), encoding="utf-8")
                self.assertEqual(config.load_asr_config(project_dir=proj)["model"], "medium")
                self.assertEqual(json.loads(g_cfg_path.read_text(encoding="utf-8"))["asr"]["model"], "large-v3")

                # Cross-version re-init keeps explicit override and appends mismatch warning
                c_warn = config.ensure_project_config(proj, detected_mc_version="1.20.4", previous_mc_version="1.21.4")
                self.assertEqual(c_warn["config"]["gameDir"], str(v_vanilla))
                self.assertTrue(any("1.20.4" in w and "不一致" in w for w in c_warn["warnings"]))

                # Tier 1: project-local config.json -> gameDir wins over auto-match & global template
                (proj / "project.json").write_text(
                    json.dumps({"mc_version": "1.21.4", "players": []}),
                    encoding="utf-8",
                )
                eff1, meta1 = config.resolve_effective_mc_config(None, proj, required=True)
                self.assertEqual(eff1["gameDir"], str(v_vanilla.resolve()))
                self.assertEqual(meta1["source"], "project.config.json")

                # Tier 2: null project config.json gameDir auto-matches by project mc_version
                p_cfg["gameDir"] = None
                (proj / "config.json").write_text(json.dumps(p_cfg), encoding="utf-8")
                eff2, meta2 = config.resolve_effective_mc_config(None, proj, required=True)
                self.assertEqual(eff2["gameDir"], str(v_fabric))
                self.assertEqual(meta2["source"], "auto_matched_version")

                mc_st = launcher.get_mc_status(None, proj)
                self.assertEqual(mc_st["effective_game_dir"], str(v_fabric))
                self.assertEqual(mc_st["game_dir_source"], "auto_matched_version")
                self.assertEqual(mc_st["mc_version"], "1.21.4")

                # Tier 3: no project mc_version & null project gameDir -> falls back to global template gameDir
                (proj / "project.json").write_text(
                    json.dumps({"mc_version": "", "players": []}),
                    encoding="utf-8",
                )
                eff3, meta3 = config.resolve_effective_mc_config(None, proj, required=True)
                self.assertEqual(eff3["gameDir"], str(v_old.resolve()))
                self.assertEqual(meta3["source"], "global_template")

                # Known project mc_version with NO matching local instance must fail cleanly (gameDir stays null)
                c_miss = config.ensure_project_config(proj, detected_mc_version="1.19.2", force_reset=True)
                self.assertIsNone(c_miss["config"]["gameDir"])
                (proj / "project.json").write_text(
                    json.dumps({"mc_version": "1.19.2", "players": []}),
                    encoding="utf-8",
                )
                with self.assertRaises(config.MineCutError):
                    config.resolve_effective_mc_config(None, proj, required=True)

    def test_fastapi_studio_security_and_stale_seq_immunity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_studio_api_") as tmp:
            proj = Path(tmp)
            (proj / "cache" / "avatars").mkdir(parents=True)
            av = proj / "cache" / "avatars" / "ok.png"
            badges.generate_fallback_avatar("Steve", size=32).save(av)

            port = _free_port()
            token = "test-secret-token"
            state = studio.StudioState(control_token=token)
            server_ref: dict[str, object] = {}
            app = studio.create_app(state, port=port, server_ref=server_ref)
            srv = uvicorn.Server(
                uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
            )
            server_ref["server"] = srv
            t = threading.Thread(target=srv.run, daemon=True)
            t.start()

            base = f"http://127.0.0.1:{port}"
            try:
                for _ in range(40):
                    try:
                        if requests.get(f"{base}/api/health", timeout=0.5).status_code == 200:
                            break
                    except requests.RequestException:
                        time.sleep(0.1)

                # 1. Control routes reject missing/wrong token
                r_unauth = requests.post(f"{base}/api/control/push", json={"mode": "review"}, timeout=5)
                self.assertEqual(r_unauth.status_code, 403)

                # 2. Push rev 1 (review) with valid token
                headers = {"X-MineCut-Token": token}
                r_p1 = requests.post(
                    f"{base}/api/control/push",
                    headers=headers,
                    json={
                        "mode": "review",
                        "project_dir": str(proj),
                        "output_path": str(proj / "review_feedback.json"),
                        "data": {"title": "v1", "shots": []},
                    },
                    timeout=5,
                )
                self.assertEqual(r_p1.status_code, 200)
                rev1 = r_p1.json()["revision"]

                # 3. Foreign Origin on browser POST is rejected
                r_csrf = requests.post(
                    f"{base}/api/submit",
                    headers={"Origin": "https://evil.example"},
                    json={"decision": "revise", "annotations": []},
                    timeout=5,
                )
                self.assertEqual(r_csrf.status_code, 403)

                # 4. Avatar file traversal outside allowed dir is blocked
                r_trav = requests.get(f"{base}/api/avatar-file", params={"path": str(proj / "project.json")}, timeout=5)
                self.assertEqual(r_trav.status_code, 403)
                r_ok_av = requests.get(f"{base}/api/avatar-file", params={"path": str(av)}, timeout=5)
                self.assertEqual(r_ok_av.status_code, 200)

                # 5. Submit rev 1 cleanly
                r_sub1 = requests.post(
                    f"{base}/api/submit",
                    headers={"Origin": base},
                    json={"decision": "revise", "overall_note": "rev1", "annotations": []},
                    timeout=5,
                )
                self.assertEqual(r_sub1.status_code, 200)
                self.assertTrue((proj / "review_feedback.json").exists())

                # 6. P0-5 stale-seq immunity: push rev 2 WITHOUT consuming rev 1 first -> wait(rev2) MUST timeout!
                r_p2 = requests.post(
                    f"{base}/api/control/push",
                    headers=headers,
                    json={
                        "mode": "review",
                        "project_dir": str(proj),
                        "output_path": str(proj / "review_feedback.json"),
                        "data": {"title": "v2", "shots": []},
                    },
                    timeout=5,
                )
                rev2 = r_p2.json()["revision"]
                self.assertGreater(rev2, rev1)

                r_timeout = requests.get(
                    f"{base}/api/control/wait",
                    headers=headers,
                    params={"timeout": 0.2, "expected_revision": rev2},
                    timeout=5,
                )
                self.assertEqual(r_timeout.json()["status"], "timeout")

                # 7. Submit rev 2 -> wait(rev2) immediately returns rev 2 payload!
                r_sub2 = requests.post(
                    f"{base}/api/submit",
                    headers={"Origin": base},
                    json={
                        "decision": "revise",
                        "overall_note": "tighter pacing",
                        "annotations": [
                            {
                                "id": "a1",
                                "start_sec": 1.0,
                                "end_sec": 2.0,
                                "shot_id": "shot_01",
                                "category": "节奏/剪辑",
                                "comment": "剪短一点",
                            }
                        ],
                    },
                    timeout=5,
                )
                self.assertEqual(r_sub2.status_code, 200)
                r_got2 = requests.get(
                    f"{base}/api/control/wait",
                    headers=headers,
                    params={"timeout": 1.0, "expected_revision": rev2},
                    timeout=5,
                )
                body2 = r_got2.json()
                self.assertEqual(body2["status"], "submitted")
                self.assertEqual(body2["revision"], rev2)
                self.assertEqual(body2["payload"]["annotations"][0]["shot_id"], "shot_01")
            finally:
                srv.should_exit = True
                t.join(timeout=5)

    def test_badge_render_fallback_and_color(self) -> None:
        av_img = badges.generate_fallback_avatar("OfflineTestUser_99999", size=64)
        self.assertEqual(av_img.size, (64, 64))
        dom = badges.extract_dominant_color(av_img)
        self.assertTrue(dom.startswith("#") and len(dom) == 7)

        img, color = badges.render_badge(av_img, nickname="小测", outline_color="#10B981")
        self.assertEqual(color, "#10B981")
        self.assertGreater(img.width, 64)
        self.assertEqual(img.mode, "RGBA")

        img_auto, auto_color = badges.render_badge(av_img, nickname="自动色", outline_color="")
        self.assertEqual(auto_color, dom)
        self.assertEqual(img_auto.mode, "RGBA")

    def test_corrected_replay_owner_and_edits_from_another_directory(self) -> None:
        with tempfile.TemporaryDirectory(prefix="minecut_reg_") as tmp:
            root = Path(tmp)
            proj = root / "nested" / "ep_reg"
            other_cwd = root / "elsewhere"
            other_cwd.mkdir()

            # 1. mcut init recursively creates nonexistent nested target dir;
            #    owner_unresolved fix survives re-init without zombie duplicate; duplicate owner warns
            z_date = root / "2026-04-08_19-30-00.zip"
            uid_alice = _make_synthetic_replay_zip(z_date, mc_id="Alice", include_arcade_meta=False)
            _mcut_json(other_cwd, "init", str(proj), "-i", str(z_date))
            self.assertTrue((proj / "project.json").is_file())
            self.assertTrue(_mcut_json(other_cwd, "status", str(proj))["initialized"])
            pdoc = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            unknown_entry = next(p for p in pdoc["players"] if p["replay_zip"].endswith("2026-04-08_19-30-00.zip"))
            self.assertTrue(unknown_entry["mc_id"].startswith("unknown_"))
            # User fixes mc_id & names in project.json and removes duplicate co-player row if needed
            unknown_entry["mc_id"] = "AliceFixed"
            unknown_entry["names"] = ["小丽", "阿丽"]
            (proj / "project.json").write_text(json.dumps(pdoc, ensure_ascii=False, indent=2), encoding="utf-8")

            _mcut_json(other_cwd, "init", str(proj))
            pdoc2 = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            self.assertFalse(any(p["mc_id"].startswith("unknown_") for p in pdoc2["players"]))
            fixed = next(p for p in pdoc2["players"] if p["mc_id"] == "AliceFixed")
            self.assertEqual(fixed["names"], ["小丽", "阿丽"])

            # Adding two zips for the same owner emits duplicate_owner_warnings
            z_bob1 = root / "Bob_part1.zip"
            z_bob2 = root / "Bob_part2.zip"
            uid_bob = _make_synthetic_replay_zip(z_bob1, mc_id="Bob")
            _make_synthetic_replay_zip(z_bob2, mc_id="Bob", uid=uid_bob)
            init3 = _mcut_json(other_cwd, "init", str(proj), "-i", str(z_bob1), str(z_bob2))
            self.assertTrue(any("Bob" in w for w in init3.get("warnings", [])))

            # --project <dir> works from an unrelated CWD and keeps outputs inside <proj>
            rb = _mcut_json(other_cwd, "badge", "render", "--project", str(proj), "--player", "AliceFixed", "--color", "#E53935")
            rb_out = Path(rb["output"])
            self.assertTrue(rb_out.is_relative_to(proj / "badges"))
            self.assertEqual(list(other_cwd.glob("*.png")), [])

            config.save_json(proj / "voice" / "transcript.json", {"utterances": [{
                "id": "u1", "start": 1.0, "end": 2.0, "speaker": uid_alice,
                "mc_id": "AliceFixed", "nickname": "旧昵称", "text": "原始错别字",
            }]})
            config.save_json(proj / "timeline.json", {"transcript": "voice/transcript.json", "shots": [{
                "id": "s1", "file": "renders/dummy.mp4", "in_sec": 0.0, "out_sec": 5.0,
                "replay_start_sec": 0.0, "view_type": "pov", "pov_player": "AliceFixed",
            }]})
            _mcut_json(other_cwd, "timeline", "extract-subtitles", str(proj))
            sub_file = proj / "subtitles.json"
            self.assertTrue(sub_file.exists())
            sub_doc = json.loads(sub_file.read_text(encoding="utf-8"))
            self.assertEqual(sub_doc["subtitles"][0]["nickname"], "小丽")
            # Edit text while leaving color="" (default white)
            sub_doc["subtitles"][0]["text"] = "人工校对正确文本"
            sub_file.write_text(json.dumps(sub_doc, ensure_ascii=False, indent=2), encoding="utf-8")

            _mcut_json(other_cwd, "timeline", "extract-subtitles", str(proj))
            sub_doc2 = json.loads(sub_file.read_text(encoding="utf-8"))
            self.assertEqual(sub_doc2["subtitles"][0]["text"], "人工校对正确文本")
            self.assertEqual(sub_doc2["subtitles"][0]["color"], "")

    def test_prepare_rejects_another_running_instance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            _make_synthetic_replay_zip(proj / "Steve.zip", mc_id="Steve")
            config.save_json(proj / "project.json", {"players": [{"mc_id": "Steve", "replay_zip": "Steve.zip"}]})
            inst_a, inst_b = proj / "mc_a", proj / "mc_b"
            inst_a.mkdir()
            inst_b.mkdir()
            fake_state = proj / "mc_session.json"
            config.save_json(fake_state, {"pid": 99999, "gameDir": str(inst_a)})
            active = ({"gameDir": str(inst_b)}, {"source": "project.config.json", "game_dir": str(inst_b)})
            with (
                mock.patch.object(launcher, "resolve_effective_mc_config", return_value=active),
                mock.patch.object(prepare, "resolve_effective_mc_config", return_value=active),
                mock.patch.object(launcher, "active_mc_session_path", return_value=fake_state),
                mock.patch.object(launcher, "is_pid_running", return_value=True),
                mock.patch.object(launcher, "query_bridge", return_value=None),
            ):
                status = launcher.get_mc_status(None, proj)
                self.assertTrue(status["instance_mismatch"])
                self.assertEqual(status["managed_game_dir"], str(inst_a))
                with self.assertRaisesRegex(config.MineCutError, "不一致"):
                    prepare.run_prepare_project(proj, auto_start_mc=False, skip_asr=True)

    def test_transcribe_uses_project_backend_and_language(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            config.save_json(proj / "config.json", {"asr": {"backend": "sherpa-onnx", "language": "en"}})
            mf = proj / "voice" / "voice_manifest.json"
            config.save_json(mf, {"replay": "demo.zip", "tracks": []})
            seen_runner: dict[str, str] = {}

            def _capture_init_backend(self_runner):
                seen_runner["backend"] = self_runner.backend
                seen_runner["language"] = self_runner.language
                self_runner._engine = None

            with mock.patch.object(voice._ASRRunner, "_init_backend", _capture_init_backend):
                voice.run_transcribe_core(
                    manifest_path=mf,
                    output_path=proj / "voice" / "t_out.json",
                    project_path=proj,
                )
            self.assertEqual(seen_runner["backend"], "sherpa-onnx")
            self.assertEqual(seen_runner["language"], "en")

    def test_studio_review_opens_browser_once_on_cold_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            (proj / "preview.mp4").write_bytes(b"mp4")
            with (
                mock.patch.object(studio, "ensure_studio_running", return_value={"url": "local", "started_now": True}) as m_ensure,
                mock.patch.object(studio, "_control_request", return_value={"revision": 1, "client_active": False}),
                mock.patch.object(studio.webbrowser, "open") as m_open,
            ):
                _mcut_json(proj, "studio", "review", "--video", "preview.mp4")
                self.assertIs(m_ensure.call_args.kwargs.get("open_browser"), False)
                m_open.assert_called_once()


if __name__ == "__main__":
    unittest.main()
