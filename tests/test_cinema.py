"""Regressions from cutting simultaneous Flashback POVs on the replay clock."""

import json
import math
import shutil
import subprocess
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image
from test_minecut import _mcut_json

from minecut import camera, config, edit, motion, rushes, video


class TestCameraPlan(unittest.TestCase):
    def test_installed_routes_keep_shoulder_cues_only_on_the_original_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = Path(_mcut_json(root, "install-skill")["target"])
            route = target / "references/routes.yaml"
            with zipfile.ZipFile(root / "game.zip", "w") as archive:
                archive.writestr("metadata.json", json.dumps({"total_ticks": 40000}))
            config.save_json(
                root / "project.json", {"players": [{"mc_id": "Steve", "replay_zip": "game.zip"}]}
            )
            config.save_json(root / "timeline.json", video.default_timeline_data())

            def poses(replay, players, wanted, *, root):
                return {key: (0, 65, 0, 0, 0) for key in wanted}

            with patch.object(motion, "sample_players", side_effect=poses):
                result = _mcut_json(root, "camera", "plan", str(route))
            plan = rushes.read_json(root / result["plan"])
            routes = {row["key"]: row for row in plan["cameras"]}
            outgoing = routes["rescue"]["path"][-1]
            incoming = routes["counter"]["path"][0]
            # Yaw is unwrapped independently on each path for the shortest rotation.
            self.assertAlmostEqual(math.remainder(outgoing[4] - incoming[4], 360), 0)
            self.assertEqual(outgoing[:4] + outgoing[5:], incoming[:4] + incoming[5:])
            shot = camera.storyboard_shot({"id": "move", "camera": "pass"}, routes, {})
            self.assertEqual((shot["origin"], shot["lift_from"], shot["land_on"]), (1108.55, "Steve", "Alex"))
            trimmed = camera.storyboard_shot({"id": "short", "camera": "pass", "to": 1113}, routes, {})
            self.assertNotIn("land_on", trimmed)
            self.assertEqual(trimmed["lift_from"], "Steve")
            with self.assertRaises(config.MineCutError):
                camera.storyboard_shot({"id": "early", "camera": "pass", "to": 1100}, routes, {})
            with self.assertRaises(config.MineCutError):
                camera.validate_plan(root, plan, {"Steve": 1})

    def test_voice_report_uses_raw_dialogue_and_counts_a_cut_sentence_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config.save_json(root / "project.json", {"players": [{"mc_id": "A", "names": ["New"]}]})
            with wave.open(str(root / "speech.wav"), "wb") as wav:
                wav.setparams((1, 2, 48000, 0, "NONE", "PCM"))
                wav.writeframes(np.repeat([0, 16384, 0], 960).astype("<i2").tobytes())
            track = {
                "mc_id": "A",
                "nickname": "Old",
                "wav_path": "speech.wav",
                "segments": [{"start_sec": 0, "end_sec": 0.06}],
            }
            config.save_json(root / "voice/voice_manifest.json", {"tracks": [track]})
            config.save_json(
                root / "voice/transcript.json",
                {
                    "utterances": [
                        {"id": "u0001", "speaker": "A", "start": 0.9, "end": 1.5, "text": "Hey Old"},
                        {"id": "u0002", "speaker": "A", "start": 4, "end": 5, "text": "elsewhere"},
                    ]
                },
            )
            data = video.default_timeline_data()
            data["shots"] = [
                {"id": "one", "in_sec": 0, "out_sec": 1, "replay_start_sec": 0},
                {"id": "two", "in_sec": 0, "out_sec": 1, "replay_start_sec": 1, "speed": 0.5},
                {"id": "outro", "view_type": "animation", "in_sec": 0, "out_sec": 1},
            ]
            data["subtitle_overrides"] = {"u0001": {"hidden": True}}
            config.save_json(root / "timeline.json", data)
            report = _mcut_json(root, "voice", "report", "--find", "old", "--timeline", "timeline.json")
            person = report["speakers"][0]
            self.assertEqual(person["nickname"], "New")
            self.assertEqual((person["utterances"], person["selected_utterances"]), (2, 1))
            self.assertEqual((person["active_sec"], person["active_rms_dbfs"]), (0.02, -6.02))
            self.assertEqual(report["unmapped_shots"], ["outro"])
            self.assertEqual(
                report["matches"][0]["uses"],
                [{"shot_id": "one", "start": 0.9, "end": 1}, {"shot_id": "two", "start": 1, "end": 2}],
            )

    def test_same_scene_handoff_and_continuous_sound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("red.mp4", "blue.mp4", "mix.wav"):
                (root / name).touch()
            config.save_json(
                root / "tr.json",
                {"utterances": [{"id": "u0001", "speaker": "A", "start": 0.7, "end": 1.3, "text": "pass"}]},
            )
            data = video.default_timeline_data(transcript="tr.json")
            first = {
                "id": "first",
                "scene": "play",
                "file": "red.mp4",
                "in_sec": 0,
                "out_sec": 1,
                "clip_player": "A",
                "audio_file": "mix.wav",
                "audio_offset_sec": 0,
            }
            second = dict(first, id="second", file="blue.mp4", in_sec=1, out_sec=2, clip_player="B")
            data["shots"] = [first, second]

            def warnings():
                info = {"duration_sec": 2, "has_video": True, "has_audio": True, "fps": 60}
                result = edit.check(root, data, probe=lambda _: info)
                self.assertTrue(result["ok"], result)
                return result["warnings"]

            self.assertEqual(len(warnings()), 1)
            self.assertIn("A → B", warnings()[0])
            first.pop("clip_player")
            first["land_on"] = "B"
            self.assertEqual(warnings(), [])
            second["in_sec"] = 1.5
            self.assertIn("接力时间不连续", warnings()[0])
            second["in_sec"] = 1
            second.pop("audio_file")
            self.assertIn("u0001", warnings()[0])

    def test_plan_handles_and_short_yaw_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with zipfile.ZipFile(root / "game.zip", "w") as archive:
                archive.writestr("metadata.json", json.dumps({"total_ticks": 100}))
            config.save_json(root / "project.json", {"players": [{"mc_id": "A", "replay_zip": "game.zip"}]})
            config.save_json(root / "timeline.json", video.default_timeline_data())
            route = root / "route.yaml"
            route.write_text(
                """
replay: A
shots:
  - id: pass
    fps: 240
    path:
      - {at: 1, eye: [0, 70, 0], look_at: [-1, 65, -8]}
      - {at: 4.9, eye: [0, 70, 0], look_at: [1, 65, -8]}
""",
                encoding="utf-8",
            )
            result = _mcut_json(root, "camera", "plan", "route.yaml")
            camera = rushes.read_json(root / result["plan"])["cameras"][0]
            self.assertEqual((camera["start"], camera["end"], camera["fps"]), (4, 100, 240))
            self.assertAlmostEqual(result["shots"][0]["origin"], 0.2)
            self.assertLess(abs(camera["path"][1][4] - camera["path"][0][4]), 20)
            route.write_text(route.read_text().replace("at: 4.9", "at: 1.01"))
            _mcut_json(root, "camera", "plan", "route.yaml", exit_code=1)
            self.assertEqual(rushes.read_json(root / result["plan"])["cameras"][0], camera)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class TestCinema(unittest.TestCase):
    @staticmethod
    def frames(path):
        raw = subprocess.check_output(
            ["ffmpeg", "-v", "error", "-i", str(path), "-an", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
        )
        return np.frombuffer(raw, np.uint8).reshape(-1, 180, 320, 3)

    def test_slow_motion_preserves_distinct_frames_and_animates_bars(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config.save_json(
                root / "timeline.json", video.default_timeline_data(width=320, height=180, fps=60)
            )
            source = root / "move.mp4"
            # Each source frame has a different luminance. A premature fps filter loses 75%.
            video.run_cmd(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "nullsrc=s=320x180:r=240:d=1,geq=lum='64+mod(N,140)':cb=128:cr=128",
                    "-c:v",
                    "libx264",
                    "-crf",
                    "0",
                    str(source),
                ],
                capture=True,
            )
            (root / "edit.yaml").write_text(
                """
scenes:
  - id: match
    shots:
      - {id: goal, file: move.mp4, origin: 9.8, from: 10, to: 10.5, speed: 0.25, letterbox: 2.39}
""",
                encoding="utf-8",
            )
            _mcut_json(root, "timeline", "build")
            result = _mcut_json(root, "timeline", "render", "-o", "slow.mp4")
            self.assertEqual(result["layout"][0]["source_start"], 10)
            frames = self.frames(root / "slow.mp4")
            self.assertEqual(len(frames), 120)
            self.assertGreater(len(np.unique(frames[:, 90, 160, 0])), 85)
            self.assertTrue((frames[[0, -1], 3, 100, 0] > 40).all())
            self.assertTrue((frames[60, [3, -3], 100, 0] < 8).all())

    def test_mattes_stay_closed_across_speed_changes_and_partial_previews(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config.save_json(
                root / "timeline.json", video.default_timeline_data(width=320, height=180, fps=30)
            )
            video.run_cmd(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=white:s=320x180:r=60:d=3",
                    "-c:v",
                    "libx264",
                    str(root / "take.mp4"),
                ],
                capture=True,
            )
            video.run_cmd(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=3", str(root / "bed.wav")],
                capture=True,
            )
            (root / "edit.yaml").write_text(
                """
scenes:
  - id: match
    audio: {file: bed.wav, origin: 10}
    shots:
      - {id: lift, file: take.mp4, origin: 10, from: 10, to: 11, letterbox: 2.39}
      - {id: hit, file: take.mp4, origin: 10, from: 11, to: 12, speed: 0.5, letterbox: 2.39}
      - {id: return, file: take.mp4, origin: 10, from: 12, to: 13, letterbox: 2.39}
""",
                encoding="utf-8",
            )
            _mcut_json(root, "timeline", "build")
            result = _mcut_json(root, "timeline", "render", "-o", "test.mp4")
            self.assertTrue(result["rendered"]["has_audio"])
            frames = self.frames(root / "test.mp4")
            self.assertTrue((frames[[0, -1], 3, 100, 0] > 210).all())
            self.assertTrue((frames[20:100, 3, 100, 0] < 8).all())
            preview = _mcut_json(root, "preview", "--shot", "hit")
            self.assertTrue((self.frames(Path(preview["rendered"]["path"]))[:, 3, 100, 0] < 8).all())
            sheet = _mcut_json(root, "inspect", "--shot", "hit", "--motion")
            self.assertEqual(len(sheet["times"]), 4)
            self.assertLess(sheet["times"][2][-1], preview["layout"][0]["out_end"])

    def test_quad_corners_audio_and_staggered_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            colors = {"A": "red", "B": "blue", "C": "green", "D": "yellow"}
            players = []
            for i, (name, color) in enumerate(colors.items()):
                Image.new("RGB", (32, 32), color).save(root / f"{name}.png")
                players.append({"mc_id": name, "avatar_path": f"{name}.png"})
                video.run_cmd(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        f"color={color}:s=320x180:r=30:d=4",
                        "-f",
                        "lavfi",
                        "-i",
                        f"sine=frequency={440 + i * 80}:duration=4",
                        "-c:v",
                        "libx264",
                        "-c:a",
                        "aac",
                        str(root / f"{name}.mp4"),
                    ],
                    capture=True,
                )
            config.save_json(root / "project.json", {"players": players})
            config.save_json(
                root / "timeline.json", video.default_timeline_data(width=320, height=180, fps=30)
            )
            spec = """
phases:
  game:
    colors: {A: '#ff0000', B: '#0000ff', C: '#00ff00', D: '#ffff00'}
scenes:
  - id: match
    phase: game
    shots:
      - id: follow
        from: 8
        to: 11
        enter: B
        exit: C
        quad:
          - {player: A, file: A.mp4, origin: 8}
          - {player: B, file: B.mp4, origin: 7.5}
          - {player: C, file: C.mp4, origin: 7}
          - {player: D, file: D.mp4, origin: 8}
"""
            (root / "edit.yaml").write_text(spec, encoding="utf8")
            _mcut_json(root, "timeline", "build")
            preview = _mcut_json(root, "preview", "--shot", "follow")
            self.assertEqual(preview["layout"][0]["source_start"], 8)
            result = _mcut_json(root, "timeline", "render", "-o", "test.mp4")
            self.assertEqual(result["layout"][0]["in_sec"], 0.5)
            frames = self.frames(root / "test.mp4")
            self.assertEqual(len(frames), 90)
            self.assertGreater(frames[0, 90, 160, 2], 210)
            self.assertGreater(frames[-1, 90, 160, 1], 95)
            self.assertGreater(frames[45, 45, 80, 0], 210)
            self.assertGreater(frames[45, 45, 240, 2], 210)
            self.assertGreater(frames[45, 135, 80, 1], 95)
            self.assertGreater(frames[45, 135, 240, 0], 210)
            pcm = subprocess.check_output(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(root / "test.mp4"),
                    "-ac",
                    "1",
                    "-ar",
                    "8000",
                    "-f",
                    "f32le",
                    "-",
                ]
            )
            signal = np.frombuffer(pcm, "<f4")
            peak = np.fft.rfftfreq(len(signal), 1 / 8000)[np.argmax(abs(np.fft.rfft(signal)))]
            self.assertAlmostEqual(peak, 520, delta=2)
            _mcut_json(root, "timeline", "render", "-o", "D.mp4", exit_code=1)
            self.assertEqual(_mcut_json(root, "timeline", "render", "-o", "test.mp4")["norm_cache_hits"], 1)
            (root / "D.mp4").touch()
            self.assertEqual(_mcut_json(root, "timeline", "render", "-o", "test.mp4")["norm_cache_hits"], 0)
            (root / "edit.yaml").write_text(spec.replace("origin: 7}", "origin: 6}"))
            result = _mcut_json(root, "timeline", "build", exit_code=1)
            self.assertIn("四屏 C", result["error"])
