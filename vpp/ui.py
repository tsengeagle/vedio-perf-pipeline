"""Local web interface: one page that runs the commands and hosts the annotation and review pages.

Served on this machine only. The pages it hosts are the same ones the commands write as files;
opened through the interface they are rebuilt on every visit and save straight to where the
pipeline reads them, so there is no file dialog and no stale page.
"""
from __future__ import annotations

import html
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import url2pathname

import yaml

from . import cast, castpage, golden, humanreview, media, store
from .annotate import build_page
from .config import load_config

_PAGE = Path(__file__).with_name("ui.html")
VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
LOG_LINES = 400
# Tried in turn when the configured threshold finds no cut at all, so a quiet video is not shown as one shot.
FALLBACK_THRESHOLDS = (0.2, 0.1)


class UiError(ValueError):
    """Something the person can fix; shown to them as it is."""


class Job:
    """One command at a time: the model takes the whole GPU."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.process: Optional[subprocess.Popen] = None
        self.kind = self.video = ""
        self.lines: list[str] = []
        self.code: Optional[int] = None
        self.started = 0.0

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self, kind: str, video: str, args: list[str], cwd: Path) -> None:
        with self.lock:
            if self.running():
                raise UiError("另一個工作還在執行，請等它結束或先按停止")
            env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
            command = [sys.executable, "-c", "import sys; from vpp.cli import main; sys.exit(main())", *args]
            self.kind, self.video, self.lines, self.code, self.started = kind, video, [], None, time.time()
            self.process = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            text=True, encoding="utf-8", errors="replace")
            threading.Thread(target=self._read, args=(self.process,), daemon=True).start()

    def _read(self, process: subprocess.Popen) -> None:
        for line in process.stdout:  # type: ignore[union-attr]
            self.lines.append(line.rstrip())
            del self.lines[:-LOG_LINES]
        self.code = process.wait()

    def stop(self) -> None:
        if self.running():
            self.process.terminate()  # type: ignore[union-attr]

    def state(self) -> dict:
        return {"kind": self.kind, "video": self.video, "running": self.running(), "code": self.code,
                "lines": self.lines[-LOG_LINES:], "seconds": round(time.time() - self.started) if self.started else 0}


class Workspace:
    """The videos being worked on, and where their files are."""

    def __init__(self, root: Path, config: Path, state: Optional[Path] = None) -> None:
        self.root = Path(root).resolve()
        self.config = Path(config).resolve()
        self.golden = self.root / "golden"
        self.state_path = Path(state) if state else self.root / ".vpp-ui.json"
        self.job = Job()
        self.lock = threading.Lock()
        try:
            self.data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {"videos": []}

    # ---- the list of videos ----
    def _write(self) -> None:
        store.write_json(self.state_path, self.data)

    def entry(self, vid: str) -> dict:
        for video in self.data["videos"]:
            if video["id"] == vid:
                return video
        raise UiError(f"沒有這支影片：{vid}")

    def add(self, path: str) -> dict:
        video = Path(path.strip().strip('"')).expanduser()
        if not video.is_file():
            raise UiError(f"找不到檔案：{video}")
        if video.suffix.lower() not in VIDEO_SUFFIXES:
            raise UiError(f"不是影片檔：{video.name}")
        video = video.resolve()
        with self.lock:
            if any(v["id"] == video.stem for v in self.data["videos"]):
                raise UiError(f"已經有一支叫 {video.stem} 的影片；檔名（不含副檔名）不能重複")
            info = media.probe(video)
            entry = {"id": video.stem, "path": str(video), "duration": info.duration, "codec": info.video_codec,
                     "threshold": None, "cuts": None}
            self.data["videos"].append(entry)
            self._write()
        return entry

    def remove(self, vid: str) -> None:
        with self.lock:
            self.data["videos"] = [v for v in self.data["videos"] if v["id"] != vid]
            self._write()

    def detect(self, vid: str, threshold: Optional[float]) -> dict:
        """Find the cuts. Without a threshold: the configured one, then lower ones while nothing is found."""
        entry = self.entry(vid)
        configured = load_config(self.config).sampling.scene_threshold
        tries = [threshold] if threshold else [configured, *[t for t in FALLBACK_THRESHOLDS if t < configured]]
        for value in tries:
            cuts = media.detect_cuts(Path(entry["path"]), value)
            if cuts:
                break
        with self.lock:
            entry["threshold"], entry["cuts"] = value, cuts
            self._write()
        return entry

    # ---- where things are ----
    def out_root(self, entry: dict) -> Path:
        video = Path(entry["path"])
        return video.with_name(video.stem + "_output")

    def run_dir(self, entry: dict) -> Optional[Path]:
        """The run last worked on: the newest of this video's run directories."""
        runs = [d for d in self.out_root(entry).glob("run-*") if (d / "manifest.json").is_file()]
        return max(runs, key=lambda d: max(p.stat().st_mtime for p in d.iterdir()), default=None)

    def annotation(self, entry: dict) -> Path:
        return self.golden / f"{entry['id']}.yaml"

    def reviews(self, entry: dict) -> Path:
        return self.golden / "reviews" / f"{entry['id']}.yaml"

    def eval_dir(self, entry: dict) -> Path:
        return self.out_root(entry) / "eval"

    def allowed(self, path: Path) -> bool:
        """Files may be read only where the videos and their outputs are."""
        path = path.resolve()
        roots = [self.golden]
        for entry in self.data["videos"]:
            video = Path(entry["path"])
            roots += [video, self.out_root(entry), video.with_name(video.stem + "_annotate")]
        return any(path == root or root in path.parents for root in roots)

    # ---- what has been done ----
    def status(self, entry: dict) -> dict:
        out = {**entry, "annotation": None, "run": None, "score": None, "review": None}
        ann = self.annotation(entry)
        if ann.is_file():
            try:
                loaded = golden.load_annotation(ann)
                out["annotation"] = {"beats": len(loaded.beats), "shots": len(loaded.shots) + 1}
            except ValueError as exc:
                out["annotation"] = {"error": str(exc).splitlines()[0]}
        run = self.run_dir(entry)
        if run is not None:
            observed, reviewed = run / "observation.json", run / cast.REVIEW_FILE
            state = {"dir": str(run), "name": run.name, "stage": "started", "beats": None, "segments": None,
                     "cast_page": (run / "cast_review.html").is_file(), "cast_saved": reviewed.is_file()}
            if observed.is_file() and not (reviewed.is_file() and reviewed.stat().st_mtime > observed.stat().st_mtime):
                state["stage"] = "done"
                state["beats"] = len(_read(observed).get("beats", []))
                state["segments"] = (_read(run / "health.json") or {}).get("segments_by_status")
            elif reviewed.is_file():
                state["stage"] = "reviewed"   # the cast is confirmed (again); the observation has to follow
            elif state["cast_page"]:
                state["stage"] = "review"     # waiting for the person
            out["run"] = state
        metrics = _read(self.eval_dir(entry) / "metrics.json")
        if metrics:
            keys = ("shot_precision", "shot_recall", "beat_precision", "beat_recall", "beat_start_mae", "initiator_accuracy",
                    "description_correct_rate", "description_reviewed", "description_pending", "label_map")
            out["score"] = {k: metrics.get(k) for k in keys}
            out["score"]["missed"] = metrics.get("missed", [])
        return out

    def state(self) -> dict:
        try:
            cfg = load_config(self.config)
            config = {"path": str(self.config), "model": cfg.llm.model, "scene_threshold": cfg.sampling.scene_threshold,
                      "per_person": cfg.observe.per_person, "unit": cfg.beats.unit, "error": None}
        except (OSError, ValueError) as exc:
            config = {"path": str(self.config), "error": str(exc).splitlines()[0]}
        return {"config": config, "golden": str(self.golden), "job": self.job.state(),
                "videos": [self.status(v) for v in self.data["videos"]]}

    # ---- commands ----
    def run(self, vid: str, full: bool) -> None:
        entry = self.entry(vid)
        self.job.start("run", vid, ["run", entry["path"], "--config", str(self.config)] + (["--full"] if full else []), self.root)

    def score_args(self, entry: dict) -> list[str]:
        run = self.run_dir(entry)
        if run is None or not (run / "observation.json").is_file():
            raise UiError("還沒有執行結果可以評分")
        if not self.annotation(entry).is_file():
            raise UiError("還沒有標註；先做「標註」再評分")
        return ["eval", "score", "--golden", str(self.annotation(entry)), "--pred", str(run / "observation.json"),
                "--out", str(self.eval_dir(entry)), "--video", entry["path"], "--reviews", str(self.reviews(entry))]

    def doctor(self) -> None:
        self.job.start("doctor", "", ["doctor", "--config", str(self.config)], self.root)

    def score(self, vid: str) -> None:
        self.job.start("score", vid, self.score_args(self.entry(vid)), self.root)

    # ---- pages ----
    def page(self, kind: str, vid: str) -> str:
        entry = self.entry(vid)
        if kind == "annotate":
            if entry["cuts"] is None:
                self.detect(vid, None)
            out = Path(entry["path"]).with_name(entry["id"] + "_annotate")
            target, _ = build_page(Path(entry["path"]), out, entry["id"], self.annotation(entry), entry["threshold"])
        elif kind == "cast":
            run = self.run_dir(entry)
            target = run / "cast_review.html" if run else None
            if target is None or not target.is_file():
                raise UiError("還沒有角色掃描的結果；先按「執行」")
        elif kind == "review":
            # Scored again on every visit, so the page always shows the descriptions of the latest run.
            from .cli import main
            if main(self.score_args(entry)) != 0:
                raise UiError("評分失敗")
            target = self.eval_dir(entry) / "review.html"
        else:
            raise UiError(f"沒有這種頁面：{kind}")
        # "files": the cast page names its pictures relative to the run directory.
        hook = {"save": f"/save/{kind}?id={_quote(vid)}", "video": f"/file?path={_quote(entry['path'])}",
                "files": f"/run/{_quote(vid)}/", "back": "/"}
        script = f"<script>window.VPP_UI = {json.dumps(hook)};</script>\n<script>"
        text = target.read_text(encoding="utf-8")
        if kind == "cast":
            # That file was written when the scan ended, by whatever version ran then. Its data goes into
            # today's page, so that it saves through the interface.
            line = next((l for l in text.splitlines() if l.startswith("const DATA = ") and l.endswith(";")), None)
            if line is None:
                raise UiError("角色覆核頁的內容讀不出來；再按一次「執行」讓它重新產生")
            text = (castpage._TEMPLATE.read_text(encoding="utf-8")
                    .replace("__TITLE__", html.escape(Path(entry["path"]).name))
                    .replace("__DATA__", line[len("const DATA = "):-1]))
        return text.replace("<script>", script, 1)

    def save(self, kind: str, vid: str, text: str) -> str:
        """Write what a page sends to where the pipeline reads it, after checking that it can be read back."""
        entry = self.entry(vid)
        if kind == "annotate":
            target = self.annotation(entry)
            golden.Annotation.model_validate(yaml.safe_load(text))
        elif kind == "cast":
            run = self.run_dir(entry)
            if run is None:
                raise UiError("找不到執行目錄")
            target = run / cast.REVIEW_FILE
            cast._Review.model_validate(json.loads(text))
        elif kind == "review":
            target = self.reviews(entry)
            humanreview.ReviewFile.model_validate(yaml.safe_load(text))
        else:
            raise UiError(f"沒有這種頁面：{kind}")
        store.write_text(target, text)
        if kind == "review":  # the verdicts change the description metrics
            from .cli import main
            main(self.score_args(entry))
        return str(target)

    def browse(self, folder: str) -> dict:
        here = Path(folder).expanduser() if folder else Path.home()
        if not here.is_dir():
            raise UiError(f"不是資料夾：{here}")
        here = here.resolve()
        folders, videos = [], []
        try:
            for child in sorted(here.iterdir(), key=lambda p: p.name.lower()):
                if child.name.startswith((".", "$")):
                    continue
                if child.is_dir():
                    folders.append(child.name)
                elif child.suffix.lower() in VIDEO_SUFFIXES:
                    videos.append(child.name)
        except OSError as exc:
            raise UiError(f"無法讀取：{exc}") from exc
        parent = str(here.parent) if here.parent != here else None
        return {"dir": str(here), "parent": parent, "folders": folders, "videos": videos}


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _quote(path: str) -> str:
    from urllib.parse import quote
    return quote(path, safe="")


def _local_path(value: str) -> Path:
    """A path, or the file:// address a page was built with."""
    if value.startswith("file:"):
        return Path(url2pathname(unquote(urlparse(value).path)))
    return Path(value)


def make_handler(ws: Workspace) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:  # the terminal is for the commands' own output
            pass

        # ---- replies ----
        def _send(self, body: bytes, kind: str, status: int = 200, extra: Optional[dict] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, data, status: int = 200) -> None:
            self._send(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

        def _file(self, path: Path) -> None:
            if not path.is_file() or not ws.allowed(path):
                return self._json({"error": "找不到檔案，或不在允許的位置"}, HTTPStatus.NOT_FOUND)
            size = path.stat().st_size
            start, end = 0, size - 1
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if match and (match.group(1) or match.group(2)):  # the video player asks for parts
                if match.group(1):
                    start, end = int(match.group(1)), min(int(match.group(2) or end), end)
                else:
                    start = max(0, size - int(match.group(2)))
                if start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
            self.send_response(HTTPStatus.PARTIAL_CONTENT if match else HTTPStatus.OK)
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if match:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            with path.open("rb") as handle:
                handle.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = handle.read(min(1 << 16, left))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except OSError:  # the player stopped reading
                        return
                    left -= len(chunk)

        # ---- requests ----
        def _local(self) -> bool:
            """Only this machine's browser, and only pages this server gave it, may ask for anything."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            origin = self.headers.get("Origin")
            return host in ("127.0.0.1", "localhost") and (origin is None or urlparse(origin).hostname in ("127.0.0.1", "localhost"))

        def do_GET(self) -> None:
            if not self._local():
                return self._json({"error": "只接受本機的請求"}, HTTPStatus.FORBIDDEN)
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path == "/":
                    return self._send(_PAGE.read_bytes(), "text/html; charset=utf-8")
                if url.path == "/api/state":
                    return self._json(ws.state())
                if url.path == "/api/browse":
                    return self._json(ws.browse(query.get("dir", "")))
                if url.path == "/api/report":
                    run = ws.run_dir(ws.entry(query.get("id", "")))
                    report = run / "report.md" if run else None
                    text = report.read_text(encoding="utf-8") if report and report.is_file() else ""
                    return self._json({"text": text})
                if url.path.startswith("/page/"):
                    text = ws.page(url.path.split("/")[2], query.get("id", ""))
                    return self._send(text.encode("utf-8"), "text/html; charset=utf-8")
                if url.path == "/file":
                    return self._file(_local_path(query.get("path", "")))
                if url.path.startswith("/run/"):
                    _, _, vid, *rest = url.path.split("/")
                    run = ws.run_dir(ws.entry(unquote(vid)))
                    return self._file(run.joinpath(*[unquote(p) for p in rest]) if run else Path("missing"))
                return self._json({"error": "沒有這個位址"}, HTTPStatus.NOT_FOUND)
            except UiError as exc:
                return self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except (ValueError, OSError) as exc:  # an unreadable config or annotation, or ffmpeg failed
                return self._json({"error": str(exc).splitlines()[0]}, HTTPStatus.BAD_REQUEST)

        do_HEAD = do_GET

        def do_POST(self) -> None:
            # The custom header cannot be sent by another site's page without asking first, which is never answered.
            if not self._local() or self.headers.get("X-VPP") != "1":
                return self._json({"error": "只接受這個介面的請求"}, HTTPStatus.FORBIDDEN)
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8")
            try:
                if url.path.startswith("/save/"):
                    return self._json({"saved": ws.save(url.path.split("/")[2], query.get("id", ""), body)})
                data = json.loads(body or "{}")
                if url.path == "/api/add":
                    entry = ws.add(data.get("path", ""))
                    ws.detect(entry["id"], None)
                elif url.path == "/api/remove":
                    ws.remove(data.get("id", ""))
                elif url.path == "/api/detect":
                    ws.detect(data.get("id", ""), float(data["threshold"]) if data.get("threshold") else None)
                elif url.path == "/api/run":
                    ws.run(data.get("id", ""), bool(data.get("full")))
                elif url.path == "/api/score":
                    ws.score(data.get("id", ""))
                elif url.path == "/api/doctor":
                    ws.doctor()
                elif url.path == "/api/stop":
                    ws.job.stop()
                else:
                    return self._json({"error": "沒有這個位址"}, HTTPStatus.NOT_FOUND)
                return self._json(ws.state())
            except UiError as exc:
                return self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except (ValueError, OSError) as exc:  # a page sent something that cannot be read back, or ffmpeg failed
                return self._json({"error": str(exc).splitlines()[0]}, HTTPStatus.BAD_REQUEST)

    return Handler


def make_server(ws: Workspace, port: int = 8770) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(ws))
    server.daemon_threads = True
    return server


def serve(root: Path, config: Path, port: int, open_browser: bool) -> int:
    ws = Workspace(root, config)
    server = make_server(ws, port)
    address = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"vpp ui: {address}  (Ctrl+C to stop)")
    print(f"config: {ws.config}\ngolden: {ws.golden}")
    if open_browser:
        import webbrowser
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        ws.job.stop()
        server.server_close()
    return 0
