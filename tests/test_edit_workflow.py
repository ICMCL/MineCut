"""Exercise the agent workflow with staggered recordings, distinct pictures and tones."""

import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

from minecut import config, prepare, rushes, video
from test_minecut import _make_synthetic_replay_zip, _mcut_json


class TestEditWorkflow(unittest.TestCase):
    def test_animation_inputs_and_joint_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config.save_json(root / "project.json", {"players": [{"mc_id": "Host"}]})
            (root / "skins").mkdir()
            Image.new("RGBA", (64, 64), "cyan").save(root / "skins/Host.png")
            init = _mcut_json(root, "anim", "init", "hi", "--player", "Host", "--slim")
            self.assertEqual(init["skin"], "skins/Host.png")
            spec = Path(init["source"])
            scene = rushes.read_json(spec)
            scene["blocks"] = [dict(name="flag", parent="hero.arm_l", size=[4, 1, 3], color="#EE3366")]
            scene["tracks"] = {"flag": [dict(at=0, rotation=[0, 0, 30])]}
            config.save_json(spec, scene)
            self.assertEqual(_mcut_json(root, "anim", "check", "hi")["blocks"], 1)
            _mcut_json(root, "anim", "init", "hi", exit_code=1)
            self.assertEqual(rushes.read_json(spec), scene)
            scene["blocks"][0]["parent"] = "hero.typo"
            config.save_json(spec, scene)
            error = _mcut_json(root, "anim", "check", "hi", exit_code=1)
            self.assertIn("flag.parent", error["error"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_animation_intro_and_replay_cutaway_use_different_clocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video.run_cmd(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=320x180:r=30:d=1",
                           "-an", "-c:v", "libx264", str(root / "anim.mp4")], capture=True)
            config.save_json(root / "timeline.json", video.default_timeline_data(
                width=320, height=180, fps=30, transcript="tr.json"))
            config.save_json(root / "tr.json", {"utterances": [
                dict(id="u0001", speaker="A", start=0, end=.6, text="opening"),
                dict(id="u0002", speaker="A", start=5.2, end=5.8, text="reaction"),
            ]})
            (root / "edit.yaml").write_text("""
audio: A
scenes:
  - id: test
    shots:
      - {id: intro, animation: anim.mp4}
      - {id: insert, animation: anim.mp4, from: 5, to: 6, audio: pov}
""", encoding="utf-8")
            self.assertEqual(_mcut_json(root, "timeline", "build")["subtitle_count"], 1)
            self.assertEqual(_mcut_json(root, "timeline", "check")["duration_sec"], 2)
            lines = rushes.read_json(root / "subtitles.json")["subtitles"]
            self.assertEqual((lines[0]["shot_id"], lines[0]["start"]), ("insert", 1.2))
            result = _mcut_json(root, "preview", "--shot", "intro", "--context", "0")
            self.assertEqual(result["layout"][0]["view_type"], "animation")
            self.assertIsNone(result["layout"][0]["source_start"])
            error = _mcut_json(root, "timeline", "switch-pov", "--id", "intro", "--player", "A", exit_code=1)
            self.assertIn("独立动画", error["error"])

    def test_packet_agreement_and_drift(self):
        anchors = {("a", bytes([n])): n * 10 for n in range(10)}
        reference = {k: v + 160 for k, v in anchors.items()}
        self.assertEqual(rushes._match(reference, anchors)["offset_sec"], 8)
        drift = {k: (v if v < 40 else v + 20) for k, v in anchors.items()}
        self.assertIsNone(rushes._match(reference, drift)["offset_sec"])
        self.assertIsNone(rushes._match(reference, {})["offset_sec"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_silent_replay_visual_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            replay = root / "Silent.zip"
            with zipfile.ZipFile(replay, "w") as z:
                z.writestr("metadata.json", json.dumps({"total_ticks": 80}))
            config.save_json(root / "project.json", {"players": [{"mc_id": "Silent", "replay_zip": replay.name}]})
            master = root / "renders" / "spectate_tick0_Silent.mp4"
            master.parent.mkdir()
            video.run_cmd(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                           "color=black:s=320x180:d=2[b];color=white:s=320x180:d=2[w];[b][w]concat=n=2",
                           "-f", "lavfi", "-i", "anullsrc=d=4", "-c:v", "libx264", "-c:a", "aac", str(master)], capture=True)
            result = prepare.run_prepare_project(root, spectate=["Silent=0"], width=320, height=180, fps=25)
            self.assertTrue(result["asr"]["skipped"])
            self.assertEqual(result["asr"]["utterance_count"], 0)
            event = _mcut_json(root, "analyze")["candidates"][0]
            self.assertEqual(event["anchor"], 2)
            self.assertEqual(event["utterances"], [])
            self.assertIn("Silent", event["signals"][0])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_staggered_povs_build_edit_and_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def run(*args, exit_code=0):
                return _mcut_json(root, *args, exit_code=exit_code)

            players = []
            (root / "renders").mkdir()
            for name, color, hz in [("A", "red", 440), ("B", "blue", 800)]:
                raw = root / "renders" / f"spectate_tick0_{name}.mp4"
                replay = root / f"{name}.zip"
                uid = _make_synthetic_replay_zip(replay, name, ticks=100)
                Image.new("RGB", (64, 64), color).save(root / f"{name}.png")
                players.append(dict(mc_id=name, uuid=uid, names=[name], replay_zip=replay.name,
                                    avatar_path=f"{name}.png"))
                video.run_cmd(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=960x540:r=30:d=5",
                               "-f", "lavfi", "-i", f"sine=frequency={hz}:duration=5", "-c:v", "libx264",
                               "-preset", "ultrafast", "-c:a", "aac", str(raw)], capture=True)
            config.save_json(root / "project.json", {"players": players})
            run("prepare", "--spectate", "A=0", "--spectate", "B=0", "--skip-asr",
                "--width", "960", "--height", "540", "--fps", "30")
            config.save_json(root / "timeline.json", video.default_timeline_data(
                width=960, height=540, fps=30, replay="A.zip", transcript="tr.json"))
            config.save_json(root / "tr.json", {"utterances": [
                dict(id="u0001", speaker="A", start=1.25, end=1.75, text="start"),
                dict(id="u0002", speaker="B", start=2.3, end=2.7, text="end"),
            ]})
            self.assertEqual(run("sync", exit_code=1)["unresolved"], ["B"])
            run("sync", "--offset", "B=1")
            event = run("analyze")["candidates"][0]
            sheet = run("inspect", "--event", event["id"], "--step", "2")
            self.assertEqual(sheet["times"], [0, 2, 4])
            self.assertEqual(len(sheet["dialogue"]), 2)
            with Image.open(sheet["output"]) as image:
                self.assertEqual(image.size, (960, 416))
                pixels = np.asarray(image)
                self.assertGreater(pixels[100, 400, 0], 230)
                self.assertGreater(pixels[320, 400, 2], 230)
                self.assertLess(pixels[320, 30, 2], 60)
            manual = run("timeline", "add-shot", "--id", "test", "--pov-player", "B", "--from", "1", "--to", "2")
            self.assertEqual((manual["added"]["in_sec"], manual["added"]["replay_offset_sec"]), (0, 1))
            run("timeline", "remove-shot", "--id", "test")
            (root / "edit.yaml").write_text("""
phases:
  r1:
    colors: {A: '#FF0000', B: '#0000FF'}
  r2:
    colors: {A: '#0000FF', B: '#FF0000'}
audio: A
scenes:
  - id: intro
    phase: r1
    shots:
      - {id: one, pov: A, from: u0001.start-0.25, to: '00:02'}
      - {id: two, pov: B, from: 2, to: 3, phase: r2}
      - id: repeat
        pov: B
        from: 2
        to: 3
        subtitle_overrides:
          u0002: {text: replay}
""", encoding="utf-8")
            self.assertEqual(run("timeline", "build")["missing_color_count"], 0)
            self.assertEqual(run("timeline", "check")["duration_sec"], 3)
            before = (root / "timeline.json").read_bytes()
            preview = run("preview", "--shot", "two", "--context", "0.2")
            self.assertEqual((preview["proxy_hits"], preview["rendered"]["width"]), (3, 640))
            self.assertAlmostEqual(preview["rendered"]["duration_sec"], 1.4, delta=0.09)
            self.assertEqual(before, (root / "timeline.json").read_bytes())
            review = rushes.read_json(root / "outputs" / "preview.mp4.review.json")
            self.assertAlmostEqual(review["subtitles"][0]["start"], 0.5, delta=.05)
            self.assertAlmostEqual(review["shots"][1]["source_start"], 2)
            cuts = run("inspect", "--shot", "two", "--cut-points")
            with Image.open(cuts["output"]) as image:
                pixels = np.asarray(image)
                self.assertGreater(pixels[120, 2 * 320 + 120, 0], 225)
                self.assertGreater(pixels[120, 4 * 320 + 120, 2], 225)
            run("timeline", "switch-pov", "--id", "one", "--player", "B")
            tl = video.load_timeline(root / "timeline.json")
            shot = tl["shots"][0]
            self.assertEqual((shot["file"], shot["in_sec"], shot["out_sec"]), ("renders/native_B.mp4", 0, 1))
            self.assertIn("badge_B_0000FF", shot["badge"])
            run("timeline", "split", "--id", "one", "--at", "0.5", "--as", "half")
            subs = rushes.read_json(root / "subtitles.json")["subtitles"]
            self.assertEqual([(u["text"], u["color"]) for u in subs[-2:]], [("end", "#FF0000"), ("replay", "#0000FF")])
            blocked = run("timeline", "render", "-o", "renders/native_A.mp4", exit_code=1)
            self.assertIn("不能覆盖镜头源文件", blocked["error"])
            final = run("timeline", "render", "-o", "final.mp4")
            self.assertEqual((final["proxy_hits"], final["rendered"]["width"]), (0, 960))
            audio = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(root / "final.mp4"),
                                             "-t", "1", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"])
            samples = np.frombuffer(audio, dtype="<f4")
            peak = np.fft.rfftfreq(len(samples), 1 / 8000)[np.argmax(abs(np.fft.rfft(samples)))]
            self.assertAlmostEqual(peak, 440, delta=4)
            failed = run("timeline", "trim", "--id", "two", "--end-delta", "20", exit_code=1)
            self.assertIn("切片越界", failed["error"])
            self.assertEqual(run("timeline", "check")["shot_count"], 4)
            run("timeline", "replace-shot", "--id", "two", "--pov-player", "A")
            changed = video.load_timeline(root / "timeline.json")["shots"][2]
            self.assertEqual((changed["file"], changed["in_sec"]), ("renders/native_A.mp4", 2))
            self.assertIn("字幕已过期", run("timeline", "check", exit_code=1)["errors"][0])
            self.assertIn("字幕已过期", run("preview", exit_code=1)["error"])
