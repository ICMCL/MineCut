from __future__ import annotations

import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from minecut import studio


def shot(name: str, start: float, end: float) -> dict:
    return {
        "id": name, "label": name, "out_start": start, "out_end": end, "duration": end - start,
        "file": "renders/secret.mp4", "view_type": "pov", "pov_player": "Alice",
        "signature": name, "source_start": 75, "in_sec": 75, "speed": 1,
    }


def line(start: float, text: str) -> dict:
    return {
        "id": "s01", "source_id": "u01", "shot_id": "b", "mc_id": "Alice",
        "start": start, "end": start + 1, "text": text,
    }


class TestStudioReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = studio.StudioState("test")
        self.output = self.root / "review_feedback.json"

    def push(self, name: str, keep: bool = False) -> dict:
        args = argparse.Namespace(
            project=str(self.root), video=name, output="", timeline="", title="", port=8765,
            keep_annotations=keep, no_browser=True, wait=False,
        )
        with (
            mock.patch.object(studio, "ensure_studio_running", return_value={"url": "local"}),
            mock.patch.object(studio, "_control_request", return_value={"revision": 1}) as request,
            mock.patch("builtins.print"),
        ):
            studio.cmd_review(args)
        self.state.push(**request.call_args.kwargs["json_body"])
        return self.state.public_state()["data"]

    def render(self, name: str, shots: list[dict], lines: list[dict]) -> None:
        (self.root / name).write_bytes(name.encode())
        (self.root / f"{name}.review.json").write_text(
            json.dumps({"shots": shots, "subtitles": lines}), encoding="utf-8"
        )

    def test_submission_uses_render_snapshot_and_recovers_only_same_version(self):
        self.render("one.mp4", [shot("b", 0, 4)], [line(1, "hello")])
        self.render("two.mp4", [shot("b", 0, 4)], [line(1, "world")])
        (self.root / "timeline.json").write_text('{"shots": []}', encoding="utf-8")
        one = self.push("one.mp4")
        self.assertNotIn("secret.mp4", json.dumps(one))
        self.assertNotIn("video_path", one)
        self.assertEqual(one["subtitles"], [line(1, "hello")])
        annotations = [
            {"action": "switch_pov", "player": "Bob", "shot_id": "b", "comment": "换视角"},
            {"action": "subtitle", "source_id": "u01", "text": "world", "shot_id": "b"},
        ]
        self.state.record_submission({
            "revision": self.state.revision, "preview_id": one["preview_id"],
            "annotations": annotations, "shots": [],
        })
        saved = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(saved["shots"], [shot("b", 0, 4)])
        self.assertEqual(saved["annotations"], annotations)
        self.assertEqual(saved["preview_id"], one["preview_id"])
        two = self.push("two.mp4", keep=True)
        self.assertEqual(two["existing_annotations"], [])
        self.assertEqual(two["comparison"]["changed_ids"], ["b"])
        self.assertTrue(two["comparison"]["available"])
        self.state.record_submission({"decision": "approve"})
        self.assertEqual(self.push("one.mp4", keep=True)["existing_annotations"], annotations)

    def test_rejects_stale_tabs_and_in_place_overwrite(self):
        self.render("one.mp4", [shot("a", 0, 4)], [])
        self.render("two.mp4", [shot("a", 0, 6)], [])
        one = self.push("one.mp4")
        self.push("two.mp4")
        for payload in ({"revision": 1}, {"preview_id": one["preview_id"]}):
            with self.assertRaises(HTTPException) as error:
                self.state.record_submission(payload)
            self.assertEqual(error.exception.status_code, 409)
        (self.root / "two.mp4").write_bytes(b"replaced")
        with self.assertRaises(HTTPException):
            self.state.record_submission({})
        self.assertFalse(self.output.exists())
        self.assertEqual(self.state.mode, "review")

    def test_diff_ignores_shifted_offsets_and_legacy_fallback(self):
        (self.root / "one.mp4").write_bytes(b"video")
        (self.root / "subtitles.json").write_text(json.dumps([line(5, "hello")]), encoding="utf-8")
        with mock.patch.object(studio.video, "compute_timeline_segments",
                               return_value=[shot("a", 0, 4), shot("b", 4, 8)]):
            self.push("one.mp4")
        self.state.record_submission({"decision": "revise"})
        self.render("two.mp4", [shot("a", 0, 2), shot("b", 2, 6)], [line(3, "hello")])
        (self.root / "one.mp4").unlink()
        comparison = self.push("two.mp4")["comparison"]
        self.assertEqual(comparison["changed_ids"], ["a"])
        self.assertFalse(comparison["available"])

    def test_removed_shot_marks_only_the_new_join_even_without_latest_output(self):
        self.render("one.mp4", [shot("a", 0, 2), shot("b", 2, 4), shot("c", 4, 6)], [])
        self.push("one.mp4")
        self.state.record_submission({"decision": "revise"})
        self.output.unlink()
        self.render("two.mp4", [shot("a", 0, 2), shot("c", 2, 4)], [])
        comparison = self.push("two.mp4")["comparison"]
        self.assertEqual(comparison["changed_ids"], ["c"])
        self.assertEqual(comparison["removed_ids"], ["b"])
        self.assertTrue(comparison["available"])
