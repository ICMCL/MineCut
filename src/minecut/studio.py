"""MineCut Studio — FastAPI + Uvicorn persistent Web review server & CLI controller.

Single persistent mode: keeps one local tab alive across Idle <-> Review rounds.
Static React/TS SPA is compiled from `web/` into `minecut/static/`.
"""

import argparse
import datetime
import hashlib
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psutil

from . import project, video
from .config import (
    EXIT_OK,
    EXIT_TIMEOUT,
    MineCutError,
)
from .voice import load_subtitle_entries

if TYPE_CHECKING:
    from fastapi import FastAPI


def _resolve_project_dir(raw: str) -> Path:
    return Path(raw).resolve() if raw else Path.cwd().resolve()

DEFAULT_PORT = 8765
STATIC_DIR = Path(__file__).resolve().parent / "static"


def studio_state_file() -> Path:
    d = Path.home() / ".minecut"
    d.mkdir(parents=True, exist_ok=True)
    return d / "studio_server.json"


def _now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _is_path_within(candidate: Path, allowed_dirs: list[Path]) -> bool:
    try:
        resolved = candidate.resolve()
    except OSError:
        return False
    for base in allowed_dirs:
        try:
            resolved.relative_to(base.resolve())
            return True
        except ValueError:
            continue
    return False


def _preview_id(path: Path) -> str:
    # Distinguish in-place re-renders without hashing a multi-GB video for each range request.
    stat = path.stat()
    key = f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def _read_object(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _review_snapshot(vp: Path, timeline: Path) -> dict[str, Any]:
    manifest = _read_object(Path(f"{vp}.review.json"))
    if isinstance(manifest.get("shots"), list) and all(
        isinstance(s, dict) and {"id", "out_start", "out_end", "duration"} <= s.keys()
        for s in manifest["shots"]
    ):
        shots = manifest["shots"]
        lines = manifest["subtitles"] if isinstance(manifest.get("subtitles"), list) else []
    else:
        manifest = {}
        try:
            shots = video.compute_timeline_segments(timeline)
        except Exception:
            shots = []
        sub_path = timeline.parent / (_read_object(timeline).get("subtitles") or "subtitles.json")
        try:
            lines = load_subtitle_entries(sub_path) if sub_path.suffix.lower() == ".json" else []
        except (OSError, ValueError):
            lines = []
    subtitles = []
    for i, line in enumerate(lines):
        if not isinstance(line, dict) or not isinstance(line.get("text"), str):
            continue
        try:
            start, end = float(line["start"]), float(line["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= start < end < float("inf"):
            continue
        item = {k: line[k] for k in ("source_id", "shot_id", "text", "mc_id",
                                      "nickname", "speaker", "color") if k in line}
        item.update(id=str(line.get("id") or f"line_{i}"), start=start, end=end)
        if not item.get("shot_id"):
            item["shot_id"] = next((s["id"] for s in reversed(shots)
                                    if s["out_start"] <= start < s["out_end"]), "")
        subtitles.append(item)
    return {
        "shots": shots, "subtitles": subtitles,
        "draft": manifest.get("draft", False), "timeline_start": manifest.get("timeline_start", 0),
    }


def _shot_keys(shots: list[dict[str, Any]], subtitles: list[dict[str, Any]]) -> dict[str, Any]:
    # Compare local timing, not output offsets: trimming one shot shifts all later shots.
    starts = {shot["id"]: shot["out_start"] for shot in shots}
    keys: dict[str, Any] = {}
    for shot in shots:
        keys[shot["id"]] = [
            shot.get(k) for k in ("signature", "file", "in_sec", "speed", "source_start",
                                  "duration", "view_type", "pov_player", "overlap_prev")
        ]
    for line in subtitles:
        sid = line.get("shot_id")
        if sid in keys:
            keys[sid].append((line.get("text"), line.get("mc_id"), line.get("color"),
                              round(line["start"] - starts[sid], 3),
                              round(line["end"] - starts[sid], 3)))
    return keys


def _comparison(current: dict[str, Any], previous: dict[str, Any], project_dir: Path) -> dict[str, Any]:
    if not previous.get("shots") or previous.get("preview_id") == current["preview_id"]:
        return {}
    old = _shot_keys(previous["shots"], previous.get("subtitles", []))
    new = _shot_keys(current["shots"], current["subtitles"])
    # Compare the order of retained shots so an insertion doesn't flag all following shots.
    retained_old = [sid for sid in old if sid in new]
    retained_new = [sid for sid in new if sid in old]
    moved = {sid for i, sid in enumerate(retained_new) if retained_old[i] != sid}
    # For deletions, let the reviewer check the new cut at the next surviving shot.
    cuts = set()
    removed_before = False
    for sid in old:
        if sid not in new:
            removed_before = True
        elif removed_before:
            cuts.add(sid)
            removed_before = False
    if removed_before and new:
        cuts.add(next(reversed(new)))
    changed = [sid for sid in new if old.get(sid) != new[sid] or sid in moved or sid in cuts]
    path = Path(previous.get("video_path") or "")
    available = (
        _is_path_within(path, [project_dir]) and path.is_file()
        and path.suffix.lower() in {".mp4", ".mov", ".webm", ".mkv"}
        and _preview_id(path) == previous.get("preview_id")
    )
    removed = [sid for sid in old if sid not in new]
    return {
        "video_filename": path.name, "available": available,
        "changed_ids": changed, "removed_count": len(removed), "removed_ids": removed,
        "shots": [{k: shot[k] for k in ("id", "out_start", "out_end")} for shot in previous["shots"]],
    }


class StudioState:
    """Thread-safe state container for the persistent Studio server."""

    def __init__(self, control_token: str) -> None:
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.control_token = control_token
        self.mode: str = "idle"
        self.revision: int = 0
        self.message: str = "MineCut Studio 已就绪，等待 Agent 推送任务..."
        self.updated_at: str = _now_iso()
        self.data: dict[str, Any] = {}
        self.output_path: str = ""
        self.project_dir: str = ""
        self.video_path: str = ""
        self.previous_path: str = ""
        self.previous_id: str = ""
        self.snapshot: list[dict[str, Any]] = []
        self.etag = secrets.token_hex(12)
        self.submission_seq: int = 0
        self.last_consumed_seq: int = 0
        self.last_submission: dict[str, Any] | None = None
        self.last_client_seen: float = 0.0

    def public_state(self) -> dict[str, Any]:
        with self.lock:
            return {
                "mode": self.mode,
                "revision": self.revision,
                "message": self.message,
                "updated_at": self.updated_at,
                "submission_seq": self.submission_seq,
                "data": self.data,
            }

    def touch_client(self) -> None:
        with self.lock:
            self.last_client_seen = time.time()

    def client_active(self, window_sec: float = 15.0) -> bool:
        with self.lock:
            return (time.time() - self.last_client_seen) <= window_sec

    def push(
        self,
        *,
        mode: str,
        data: dict[str, Any] | None = None,
        output_path: str = "",
        project_dir: str = "",
        video_path: str = "",
        message: str = "",
    ) -> dict[str, Any]:
        with self.lock:
            self.mode = mode
            self.revision += 1
            # Mark any prior submission as consumed so wait() never reads stale data
            self.last_consumed_seq = self.submission_seq
            self.data = data if data is not None else {}
            self.etag = secrets.token_hex(12)
            self.previous_path = self.data.get("_previous_path", "")
            self.previous_id = self.data.get("_previous_id", "")
            self.snapshot = self.data.get("shots", [])
            if mode == "review":
                self.data = {
                    **{k: v for k, v in self.data.items()
                       if k not in {"_previous_path", "_previous_id", "project_dir", "video_path"}},
                    "shots": [
                        {k: shot[k] for k in ("id", "label", "view_type", "pov_player", "note",
                                              "out_start", "out_end", "duration", "overlap_prev") if k in shot}
                        for shot in self.snapshot
                    ],
                    "players": [{k: p[k] for k in ("mc_id", "names", "uuid") if k in p}
                                for p in self.data.get("players", [])],
                }
            self.output_path = output_path
            if project_dir:
                self.project_dir = project_dir
            self.video_path = video_path
            self.message = message or (
                "请审片并提交批注。" if mode == "review" else "Agent 正在处理中..."
            )
            self.updated_at = _now_iso()
            self.cond.notify_all()
            return {
                "ok": True,
                "mode": self.mode,
                "revision": self.revision,
                "client_active": self.client_active(),
            }

    def record_submission(self, payload: dict[str, Any]) -> dict[str, Any]:
        from fastapi import HTTPException

        with self.lock:
            if self.mode != "review":
                raise HTTPException(status_code=409, detail="当前无待提交审片任务")
            preview_id = self.data.get("preview_id")
            if (payload.get("revision", self.revision) != self.revision
                    or payload.get("preview_id", preview_id) != preview_id):
                raise HTTPException(status_code=409, detail="审片版本已更新，请在新版中提交。")
            if preview_id and not self.video_matches(self.video_path, preview_id):
                raise HTTPException(status_code=409, detail="预览已被替换，请等待重新推送。")
            submit_mode = self.mode
            submit_rev = self.revision
            out_path_str = self.output_path

            decision = payload.get("decision", "revise")
            result = {
                "decision": decision,
                "video_path": self.video_path,
                "preview_id": preview_id,
                "shots": self.snapshot,
                "subtitles": self.data.get("subtitles", []),
                "draft": self.data.get("draft", False),
                "timeline_start": self.data.get("timeline_start", 0),
                "revision": submit_rev,
                "submitted_at": _now_iso(),
                "overall_note": payload.get("overall_note", ""),
                "annotations": payload.get("annotations", []),
            }
            if out_path_str:
                paths = [Path(out_path_str)]
                if self.project_dir and preview_id:
                    paths.append(Path(self.project_dir) / "cache" / "studio" / f"{preview_id}.json")
                content = json.dumps(result, ensure_ascii=False, indent=2)
                for out_p in paths:
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_text(content, encoding="utf-8")
            idle_msg = (
                "你已确认通过！Agent 正在收尾并输出最终成片..."
                if decision == "approve"
                else f"已收到 {len(result['annotations'])} 条修改批注，Agent 正在按意见重新剪辑..."
            )

            self.submission_seq += 1
            submission = {
                "seq": self.submission_seq,
                "revision": submit_rev,
                "mode": submit_mode,
                "submitted_at": _now_iso(),
                "output_path": out_path_str,
                "payload": result,
            }
            self.last_submission = submission
            self.mode = "idle"
            self.revision += 1
            self.etag = secrets.token_hex(12)
            self.message = idle_msg
            self.updated_at = _now_iso()
            self.cond.notify_all()
            return submission

    @staticmethod
    def video_matches(path: str, preview_id: str) -> bool:
        try:
            return _preview_id(Path(path)) == preview_id
        except OSError:
            return False

    def wait_for_feedback(
        self, expected_revision: int | None = None, timeout: float = 1800.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.1, timeout)
        with self.cond:
            while True:
                if (
                    self.last_submission is not None
                    and self.submission_seq > self.last_consumed_seq
                    and (
                        expected_revision is None
                        or self.last_submission.get("revision") == expected_revision
                    )
                ):
                    self.last_consumed_seq = self.submission_seq
                    return {"status": "submitted", **self.last_submission}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"status": "timeout", "mode": self.mode, "revision": self.revision}
                self.cond.wait(timeout=min(1.0, remaining))


def create_app(
    state: StudioState,
    port: int,
    server_ref: dict[str, Any] | None = None,
) -> "FastAPI":
    # Keep the server stack off the CLI startup path. FastAPI needs concrete route annotations.
    from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    app = FastAPI(title="MineCut Studio", docs_url=None, redoc_url=None)
    allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def verify_origin(request: Request) -> None:
        origin = request.headers.get("origin")
        if origin and origin not in allowed_origins:
            raise HTTPException(status_code=403, detail="Origin not allowed")

    def verify_token(x_minecut_token: str | None = Header(default=None)) -> None:
        if not x_minecut_token or not secrets.compare_digest(x_minecut_token, state.control_token):
            raise HTTPException(status_code=403, detail="Invalid control token")

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        with state.lock:
            return {
                "ok": True,
                "mode": state.mode,
                "revision": state.revision,
                "port": port,
                "pid": os.getpid(),
                "client_active": state.client_active(),
            }

    @app.get("/api/state")
    def api_state(request: Request, response: Response) -> Any:
        state.touch_client()
        with state.lock:
            etag = f'"{state.etag}"'
            if request.headers.get("if-none-match") == etag:
                return Response(status_code=304)
            response.headers["ETag"] = etag
            return state.public_state()

    @app.get("/video")
    def serve_video(rev: int | None = None, previous: bool = False) -> FileResponse:
        with state.lock:
            if rev is not None and rev != state.revision:
                raise HTTPException(status_code=409, detail="审片版本已更新")
            vp = state.previous_path if previous else state.video_path
            preview_id = state.previous_id if previous else state.data.get("preview_id")
            if preview_id and not state.video_matches(vp, preview_id):
                raise HTTPException(status_code=409, detail="预览已被替换")
        if not vp or not Path(vp).is_file():
            raise HTTPException(status_code=404, detail="Video not found")
        mime, _ = mimetypes.guess_type(vp)
        return FileResponse(vp, media_type=mime or "video/mp4", headers={"Cache-Control": "no-store"})

    @app.get("/api/avatar-file")
    def serve_avatar(path: str = Query(..., min_length=1)) -> FileResponse:
        with state.lock:
            proj_dir = Path(state.project_dir).resolve() if state.project_dir else None
        if proj_dir is None:
            raise HTTPException(status_code=404, detail="No active project")
        target = Path(path)
        if not target.is_absolute():
            target = (proj_dir / target).resolve()
        allowed = [proj_dir / "cache" / "avatars", proj_dir / "badges"]
        if not _is_path_within(target, allowed) or not target.is_file():
            raise HTTPException(status_code=403, detail="Avatar path outside allowed project directories")
        return FileResponse(str(target), media_type="image/png")

    @app.post("/api/submit", dependencies=[Depends(verify_origin)])
    async def api_submit(request: Request) -> dict[str, Any]:
        body = await request.json()
        submission = state.record_submission(body)
        result = submission["payload"]
        return {
            **submission, "output_path": Path(submission["output_path"]).name,
            "payload": {
                **{k: v for k, v in result.items() if k not in {"shots", "subtitles"}},
                "video_path": Path(result["video_path"]).name,
            },
        }

    @app.post("/api/control/push", dependencies=[Depends(verify_token)])
    async def api_control_push(request: Request) -> dict[str, Any]:
        body = await request.json()
        return state.push(
            mode=str(body.get("mode", "idle")),
            data=body.get("data", {}),
            output_path=str(body.get("output_path", "")),
            project_dir=str(body.get("project_dir", "")),
            video_path=str(body.get("video_path", "")),
            message=str(body.get("message", "")),
        )

    @app.get("/api/control/wait", dependencies=[Depends(verify_token)])
    def api_control_wait(
        timeout: float = Query(default=1800.0, ge=0.1, le=86400.0),
        expected_revision: int | None = Query(default=None),
    ) -> dict[str, Any]:
        return state.wait_for_feedback(expected_revision=expected_revision, timeout=timeout)

    @app.post("/api/control/shutdown", dependencies=[Depends(verify_token)])
    def api_control_shutdown() -> dict[str, Any]:
        if server_ref and server_ref.get("server") is not None:
            server_ref["server"].should_exit = True
        return {"ok": True, "status": "shutting_down"}

    # Mount compiled Vite SPA
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/")
    def serve_index() -> FileResponse:
        index_html = STATIC_DIR / "index.html"
        if not index_html.is_file():
            raise HTTPException(
                status_code=503,
                detail="MineCut Studio 前端未构建，请先在 web/ 目录执行 pnpm run build",
            )
        return FileResponse(str(index_html), media_type="text/html")

    return app


# ============================================================================
# Persistent daemon lifecycle & client helpers
# ============================================================================

def _read_server_info() -> dict[str, Any] | None:
    sf = studio_state_file()
    if not sf.is_file():
        return None
    try:
        return json.loads(sf.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_server_info(info: dict[str, Any]) -> None:
    studio_state_file().write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def probe_studio_server(port: int | None = None) -> dict[str, Any] | None:
    import requests

    info = _read_server_info()
    target_port = port or (info.get("port") if info else DEFAULT_PORT)
    token = (info or {}).get("token", "")
    url = f"http://127.0.0.1:{target_port}"
    try:
        r = requests.get(f"{url}/api/health", timeout=1.5)
        if r.status_code == 200:
            data = r.json()
            data["url"] = url
            data["token"] = token
            return data
    except requests.RequestException:
        pass
    return None


def ensure_studio_running(port: int = DEFAULT_PORT, open_browser: bool = True) -> dict[str, Any]:
    existing = probe_studio_server(port)
    if existing and existing.get("token"):
        if open_browser and not existing.get("client_active", False):
            webbrowser.open(existing["url"])
        return {**existing, "started_now": False}

    # If a stale process without valid token is listening, stop it first
    info = _read_server_info()
    if info and info.get("pid") and psutil.pid_exists(int(info["pid"])):
        try:
            psutil.Process(int(info["pid"])).terminate()
            time.sleep(0.5)
        except psutil.Error:
            pass

    token = secrets.token_urlsafe(24)
    cmd = [
        sys.executable,
        "-m",
        "minecut",
        "studio",
        "serve",
        "--port",
        str(port),
        "--token",
        token,
    ]
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )

    url = f"http://127.0.0.1:{port}"
    _write_server_info({
        "pid": proc.pid,
        "port": port,
        "url": url,
        "token": token,
        "started_at": _now_iso(),
    })

    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        health = probe_studio_server(port)
        if health:
            if open_browser:
                webbrowser.open(url)
            return {**health, "started_now": True}
        time.sleep(0.25)

    raise MineCutError(
        f"MineCut Studio 启动超时（端口 {port}）",
        hint="请检查端口是否被占用，或通过 --port 指定其他端口。",
    )


def _control_request(
    method: str,
    endpoint: str,
    server_info: dict[str, Any],
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    import requests

    headers = {"X-MineCut-Token": server_info["token"]}
    url = f"{server_info['url']}{endpoint}"
    r = requests.request(
        method,
        url,
        headers=headers,
        json=json_body,
        params=params,
        timeout=timeout,
    )
    if r.status_code >= 400:
        raise MineCutError(f"Studio 控制请求失败 ({r.status_code}): {r.text}")
    return r.json()


# ============================================================================
# CLI command handlers
# ============================================================================

def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    token = args.token or secrets.token_urlsafe(24)
    state = StudioState(control_token=token)
    server_ref: dict[str, Any] = {}
    app = create_app(state, args.port, server_ref=server_ref)
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    server_ref["server"] = server
    server.run()
    return EXIT_OK


def cmd_start(args: argparse.Namespace) -> int:
    info = ensure_studio_running(port=args.port, open_browser=not args.no_browser)
    print(json.dumps({
        "ok": True,
        "url": info["url"],
        "pid": info["pid"],
        "mode": info["mode"],
        "started_now": info["started_now"],
    }, ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    info = probe_studio_server(args.port)
    if not info:
        print(json.dumps({"running": False, "port": args.port}, ensure_ascii=False, indent=2))
        return EXIT_OK
    safe_info = {k: v for k, v in info.items() if k != "token"}
    print(json.dumps({"running": True, **safe_info}, ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_stop(args: argparse.Namespace) -> int:
    info = probe_studio_server(args.port)
    if not info:
        print(json.dumps({"ok": True, "status": "already_stopped"}, ensure_ascii=False, indent=2))
        return EXIT_OK
    try:
        if info.get("token"):
            _control_request("POST", "/api/control/shutdown", info, timeout=5.0)
    except Exception:
        pid = info.get("pid")
        if pid and psutil.pid_exists(int(pid)):
            try:
                psutil.Process(int(pid)).terminate()
            except psutil.Error:
                pass
    studio_state_file().unlink(missing_ok=True)
    print(json.dumps({"ok": True, "status": "stopped"}, ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_review(args: argparse.Namespace) -> int:
    proj_dir = _resolve_project_dir(args.project)
    vp = Path(args.video)
    if not vp.is_absolute():
        vp = (proj_dir / vp).resolve()
    if not vp.is_file():
        raise MineCutError(f"找不到审片视频文件：{vp}")

    existing_proj = project.load_project(proj_dir)
    out_path = (
        Path(args.output).resolve()
        if args.output
        else (proj_dir / "review_feedback.json").resolve()
    )

    tl_path = (
        Path(args.timeline).resolve()
        if args.timeline
        else (proj_dir / "timeline.json").resolve()
    )
    preview_id = _preview_id(vp)
    snapshot = _review_snapshot(vp, tl_path)
    prev = _read_object(out_path)
    archive = proj_dir / "cache" / "studio"
    kept = {}
    if args.keep_annotations:
        if prev.get("preview_id") == preview_id or (
            prev and not prev.get("preview_id") and Path(prev.get("video_path") or vp) == vp
        ):
            kept = prev
        else:
            kept = _read_object(archive / f"{preview_id}.json")
    if not prev.get("shots") or prev.get("preview_id") == preview_id:
        # A distinct --output per round should still offer comparison with the last review.
        candidates = (p for p in archive.glob("*.json") if p.stem != preview_id)
        latest = max(candidates, key=lambda p: p.stat().st_mtime_ns, default=None)
        if latest:
            prev = _read_object(latest)

    review_data = {
        "title": args.title or f"审片：{vp.name}",
        "video_filename": vp.name,
        "preview_id": preview_id,
        "players": existing_proj.get("players", []),
        **snapshot,
        "existing_annotations": kept.get("annotations", []),
        "overall_note": kept.get("overall_note", ""),
    }
    comparison = _comparison(review_data, prev, proj_dir)
    if comparison:
        review_data["comparison"] = comparison
        if comparison["available"]:
            review_data["_previous_path"] = prev["video_path"]
            review_data["_previous_id"] = prev["preview_id"]

    srv = ensure_studio_running(port=args.port, open_browser=False)
    pushed = _control_request(
        "POST",
        "/api/control/push",
        srv,
        json_body={
            "mode": "review",
            "project_dir": str(proj_dir),
            "video_path": str(vp),
            "output_path": str(out_path),
            "data": review_data,
            "message": f"新版本 {vp.name} 已就绪，请审片批注。",
        },
    )
    if not args.no_browser and (srv.get("started_now") or not pushed.get("client_active", False)):
        webbrowser.open(srv["url"])

    if not args.wait:
        print(json.dumps({
            "ok": True,
            "mode": "review",
            "url": srv["url"],
            "revision": pushed["revision"],
            "preview_id": preview_id,
            "shots_count": len(snapshot["shots"]),
            "subtitles_count": len(snapshot["subtitles"]),
            "changed_ids": comparison.get("changed_ids"),
        }, ensure_ascii=False, indent=2))
        return EXIT_OK

    res = _control_request(
        "GET",
        "/api/control/wait",
        srv,
        params={"timeout": args.timeout, "expected_revision": pushed["revision"]},
        timeout=args.timeout + 10.0,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return EXIT_OK if res.get("status") == "submitted" else EXIT_TIMEOUT


def cmd_wait(args: argparse.Namespace) -> int:
    srv = probe_studio_server(args.port)
    if not srv or not srv.get("token"):
        raise MineCutError("MineCut Studio 未运行", hint="请先执行 mcut studio review。")
    params: dict[str, Any] = {"timeout": args.timeout}
    if args.revision is not None:
        params["expected_revision"] = args.revision
    res = _control_request("GET", "/api/control/wait", srv, params=params, timeout=args.timeout + 10.0)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return EXIT_OK if res.get("status") == "submitted" else EXIT_TIMEOUT


def register_subcommands(sp: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    p_rev = sp.add_parser("review", help="推送视频预览与时间轴审片页到 Studio")
    p_rev.add_argument("--project", default="", help="剪辑项目目录（默认当前目录）")
    p_rev.add_argument("--video", required=True, help="待审核的视频路径")
    p_rev.add_argument("--timeline", default="", help="timeline.json 路径（默认读取项目根目录）")
    p_rev.add_argument("--output", default="", help="批注保存路径（默认 review_feedback.json）")
    p_rev.add_argument("--title", default="")
    p_rev.add_argument("--keep-annotations", action="store_true", help="保留该版本上次批注（默认清空）")
    p_rev.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_rev.add_argument("--wait", action="store_true", help="阻塞等待用户在网页提交")
    p_rev.add_argument("--timeout", type=float, default=1800.0)
    p_rev.add_argument("--no-browser", action="store_true")
    p_rev.set_defaults(func=cmd_review)

    p_w = sp.add_parser("wait", help="等待用户在 Studio 网页提交当前任务")
    p_w.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_w.add_argument("--timeout", type=float, default=1800.0)
    p_w.add_argument("--revision", type=int, default=None)
    p_w.set_defaults(func=cmd_wait)

    p_start = sp.add_parser("start", help="启动 MineCut Studio 后台服务")
    p_start.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_start.add_argument("--no-browser", action="store_true")
    p_start.set_defaults(func=cmd_start)

    p_st = sp.add_parser("status", help="查看 Studio 服务状态")
    p_st.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_st.set_defaults(func=cmd_status)

    p_stop = sp.add_parser("stop", help="停止 Studio 后台服务")
    p_stop.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_stop.set_defaults(func=cmd_stop)

    # Internal background daemon entrypoint
    p_srv = sp.add_parser("serve", help=argparse.SUPPRESS)
    p_srv.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_srv.add_argument("--token", default="")
    p_srv.set_defaults(func=cmd_serve)
