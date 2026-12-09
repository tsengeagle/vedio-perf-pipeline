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

from . import cast, castpage, comfy, configedit, corrections, golden, humanreview, media, reader, store, textstages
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
        self.data.setdefault("hidden", [])  # taken off the list by the person: not to be found again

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
            self.data["hidden"] = [p for p in self.data["hidden"] if p != str(video)]
            self._write()
        store.remember_video(video)
        return entry

    def remove(self, vid: str) -> None:
        with self.lock:
            self.data["hidden"] += [v["path"] for v in self.data["videos"] if v["id"] == vid and v["path"] not in self.data["hidden"]]
            self.data["videos"] = [v for v in self.data["videos"] if v["id"] != vid]
            self._write()

    def discover(self, places: Optional[list[Path]] = None) -> int:
        """Put on the list the videos this machine has worked on before; returns how many were new.

        A video counts when a command noted it, or when it has an annotation, an annotation page or a run
        beside it. Looked for next to the videos already known, where the golden manifest points, and in
        `places` with the folders directly inside them (the user's Videos folder unless told otherwise).
        """
        folders: list[Path] = []
        noted = [Path(p) for p in store.remembered_videos()]

        def consider(folder: Path) -> None:
            try:
                folder = folder.expanduser().resolve()
                if folder.is_dir() and folder not in folders:
                    folders.append(folder)
            except OSError:
                pass

        for path in [Path(v["path"]) for v in self.data["videos"]] + noted:
            consider(path.parent)
        try:
            for listed in golden.load_manifest(self.golden / "manifest.yaml").videos:
                if listed.path:
                    consider(Path(listed.path).parent)
        except ValueError:
            pass
        # Where videos are kept by default: "Videos" on Windows and Linux, "Movies" on a Mac.
        for place in [Path.home() / "Videos", Path.home() / "Movies"] if places is None else places:
            consider(place)
            try:
                for child in sorted(Path(place).iterdir()):
                    if child.is_dir() and not child.name.startswith((".", "$")):
                        consider(child)
            except OSError:
                pass

        def worked_on(video: Path) -> bool:
            stem, folder = video.stem, video.parent
            return (video in noted or (self.golden / f"{stem}.yaml").is_file()
                    or (folder / f"{stem}_annotate" / "index.html").is_file()
                    or any((folder / f"{stem}_output").glob("run-*/manifest.json")))

        found = []
        skip = {v["path"] for v in self.data["videos"]} | set(self.data["hidden"])
        taken = {v["id"] for v in self.data["videos"]}
        for folder in folders:
            try:
                videos = sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_SUFFIXES and p.is_file())
            except OSError:
                continue
            for video in videos:
                if str(video) in skip or video.stem in taken or not worked_on(video):
                    continue
                try:
                    info = media.probe(video)
                except (media.MediaError, OSError, ValueError):
                    continue
                taken.add(video.stem)
                found.append({"id": video.stem, "path": str(video), "duration": info.duration, "codec": info.video_codec,
                              "threshold": None, "cuts": None})
        with self.lock:
            found = [e for e in found if all(v["id"] != e["id"] for v in self.data["videos"])]
            if found:
                self.data["videos"] += found
                self._write()
        return len(found)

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
        out = {**entry, "annotation": None, "run": None, "score": None, "review": None, "times": {},
               "missing": not Path(entry["path"]).is_file()}
        ann = self.annotation(entry)
        worked = [_mtime(ann), _mtime(self.eval_dir(entry) / "metrics.json")]
        if ann.is_file():
            try:
                loaded = golden.load_annotation(ann)
                out["annotation"] = {"beats": len(loaded.beats), "shots": len(loaded.shots) + 1, "cuts": loaded.shots,
                                     # Detected candidates nobody said yes or no to: the page asks about them again.
                                     "pending": sum(not any(abs(c - d) < 0.05 for d in loaded.shots + loaded.not_cuts)
                                                    for c in entry.get("cuts") or [])}
            except ValueError as exc:
                out["annotation"] = {"error": str(exc).splitlines()[0]}
        run = self.run_dir(entry)
        if run is not None:
            observed, reviewed = run / "observation.json", run / cast.REVIEW_FILE
            state = {"dir": str(run), "name": run.name, "stage": "started", "beats": None, "segments": None,
                     "cast_page": (run / "cast_review.html").is_file(), "cast_saved": reviewed.is_file()}
            page = run / "cast_review.html"
            waiting = run / cast.PENDING_FILE
            if waiting.is_file() and _mtime(reviewed) <= _mtime(waiting):
                # A review is saved, and the run still waits: something new on the page has to be checked.
                state["stage"], state["why"] = "review", waiting.read_text(encoding="utf-8").strip()
            elif reviewed.is_file():
                # Confirmed after the observation was written: the observation has to follow.
                state["stage"] = "done" if _mtime(observed) >= _mtime(reviewed) else "reviewed"
            elif state["cast_page"] and _mtime(page) > _mtime(observed):
                state["stage"] = "review"     # waiting for the person (also after the cast was scanned again)
            elif observed.is_file():
                state["stage"] = "done"
            if state["stage"] == "done":
                state["beats"] = len(_read(observed).get("beats", []))
                state["segments"] = (_read(run / "health.json") or {}).get("segments_by_status")
            out["run"] = state
            # When each step was done, so that work of an earlier day is not taken for a step that was skipped.
            out["times"] = {"scan": _mtime(run / "cast.json") or None, "cast": _mtime(reviewed) or None,
                            "run": _mtime(observed) or None, "text": _mtime(run / "narrative.md") or None}
            # Written from the observation: of an earlier observation they are not this one's. Told by what the
            # observation says, not by when its file was written: every run writes it again, also unchanged.
            story = _read(run / "narrative.json")
            fresh = ((run / "narrative.md").is_file() and story.get("status") == "OK"
                     and story.get("observation_sha") == _observed(run)[1])
            used = corrections.summary(run)
            state["text"] = {"cards": len(list((run / "cards").glob("card_*.md"))), "narrative": (run / "narrative.md").is_file(),
                             "fresh": fresh, "dod": (_read(run / "gates.json") or {}).get("dod"),
                             "corrected": used and used["corrected"], "uncorrected": used and used["uncorrected"],
                             # The description review was changed since: what was written is of the earlier verdicts.
                             "reviewed_since": fresh and self._review_digest(entry, observed) not in (None, used and used["digest"])}
            cut = _read(run / "shots.json") or {}
            state["threshold"], state["cuts"] = cut.get("threshold"), cut.get("cuts")
            made = (_read(run / comfy.FILE) or {}).get("cards")
            if made is not None:
                state["generated"] = {"made": sum(c["status"] == comfy.OK for c in made), "cards": len(made),
                                      "failed": next((c["detail"] for c in made if c["status"] != comfy.OK), ""),
                                      # Cards written again since: what was made is of the earlier cards.
                                      "stale": _mtime(run / comfy.FILE) < max((_mtime(p) for p in (run / "cards").glob("card_*.json")), default=0)}
                out["times"]["generated"] = _mtime(run / comfy.FILE) or None
            worked += [_mtime(p) for p in run.iterdir()]
        out["times"] = {**out["times"], "annotation": worked[0] or None, "score": worked[1] or None}
        out["worked"] = max(worked) or None  # when it was last worked on, for the order of the list
        metrics = _read(self.eval_dir(entry) / "metrics.json")
        # Of an earlier observation, the numbers say nothing about this one.
        if metrics and run is not None and not _scored(metrics, self.eval_dir(entry) / "metrics.json", run):
            metrics = {}
        if metrics:
            keys = ("shot_precision", "shot_recall", "beat_precision", "beat_recall", "beat_start_mae", "initiator_accuracy",
                    "description_correct_rate", "description_reviewed", "description_pending", "label_map", "annotated")
            out["score"] = {k: metrics.get(k) for k in keys}
            out["score"]["missed"] = metrics.get("missed", [])
        return out

    def state(self) -> dict:
        try:
            cfg = load_config(self.config)
            config = {"path": str(self.config), "model": cfg.llm.model, "scene_threshold": cfg.sampling.scene_threshold,
                      "per_person": cfg.observe.per_person, "unit": cfg.beats.unit, "error": None,
                      "comfyui": cfg.comfyui.workflow, "fine_fps": cfg.sampling.fine_fps, "pose": cfg.pose.enabled, "fields": configedit.fields(cfg)}
        except (OSError, ValueError) as exc:
            config = {"path": str(self.config), "error": str(exc).splitlines()[0]}
        return {"config": config, "golden": str(self.golden), "job": self.job.state(),
                "videos": sorted((self.status(v) for v in list(self.data["videos"])), key=lambda v: -(v["worked"] or 0))}

    # ---- commands ----
    def run(self, vid: str, full: bool) -> None:
        entry = self.entry(vid)
        args = ["run", entry["path"], "--config", str(self.config)] + (["--full"] if full else [])
        if entry.get("threshold"):
            # The threshold the cuts on this page were found with is the one the run uses: one place to set it.
            args += ["--scene-threshold", f"{entry['threshold']:g}"]
        try:   # the cuts the person confirmed, when there is an annotation that can be read
            marked = golden.load_annotation(self.annotation(entry))
            args += ["--cuts-from", str(self.annotation(entry))]
            if marked.beats:   # marked after the cast review; until then the model cuts the beats
                args += ["--beats-from", str(self.annotation(entry))]
        except ValueError:
            pass
        self.job.start("run", vid, args, self.root)

    def rescan(self, vid: str) -> None:
        """Ask the model again who is in each shot. The saved review was of the earlier answer, so it is set aside."""
        entry = self.entry(vid)
        if self.job.running():
            raise UiError("另一個工作還在執行，請等它結束或先按停止")
        run = self.run_dir(entry)
        if run is not None:
            for old in [*run.glob("cast/*.json"), run / "cast.json", run / "cast_review.html"]:
                old.unlink(missing_ok=True)
            if (run / cast.REVIEW_FILE).is_file():
                os.replace(run / cast.REVIEW_FILE, run / "cast_review.previous.json")
        self.run(vid, False)

    def _review_digest(self, entry: dict, observed: Path) -> Optional[str]:
        """What the description review says about this observation now; None when it says nothing."""
        try:
            observation = json.loads(observed.read_text(encoding="utf-8"))
            reviews = humanreview.load(self.reviews(entry), entry["id"])
            return corrections.digest(observation, reviews) if corrections.matches(observation, reviews) else None
        except (OSError, ValueError, KeyError):
            return None

    def text(self, vid: str) -> None:
        """Cards, narrative and review from the observation there is; the observation itself is not run again."""
        entry = self.entry(vid)
        run = self.run_dir(entry)
        if run is None or not (run / "observation.json").is_file():
            raise UiError("還沒有觀察結果；先做完「觀察」")
        args = ["text", str(run), "--config", str(self.config)]
        if self.reviews(entry).is_file():
            args += ["--reviews", str(self.reviews(entry))]
        self.job.start("text", vid, args, self.root)

    def confirmed_cast(self, entry: dict) -> list[dict]:
        """The characters of the saved cast review of the run last worked on; none before that review."""
        run = self.run_dir(entry)
        try:
            review = cast.read_review(run / cast.REVIEW_FILE) if run else None
        except ValueError:
            review = None
        return [{"id": c["id"], "desc": c["desc"]} for c in sorted((review or {}).get("characters", []), key=lambda c: c["id"])
                if not c.get("minor")]

    def generate(self, vid: str) -> None:
        """Hand the cards of the run to ComfyUI."""
        entry = self.entry(vid)
        run = self.run_dir(entry)
        if run is None or not list((run / "cards").glob("card_*.json")):
            raise UiError("還沒有生成卡；先做「生成卡與短文」")
        self.job.start("generate", vid, ["generate", str(run), "--config", str(self.config)], self.root)

    def score_args(self, entry: dict) -> list[str]:
        run = self.run_dir(entry)
        if run is None or not (run / "observation.json").is_file():
            raise UiError("還沒有觀察結果；先做完「觀察」")
        # The annotation is optional: without it the descriptions are still put up for review.
        with_annotation = ["--golden", str(self.annotation(entry))] if self.annotation(entry).is_file() else []
        try:   # one with only the cuts confirmed has nothing to score against yet
            if with_annotation and not golden.load_annotation(self.annotation(entry)).beats:
                with_annotation = []
        except ValueError:
            pass
        return ["eval", "score", *with_annotation, "--pred", str(run / "observation.json"),
                "--out", str(self.eval_dir(entry)), "--video", entry["path"], "--reviews", str(self.reviews(entry))]

    def configure(self, changes: dict) -> list[str]:
        """Change settings in the config file. Not while something runs: it was started under the old ones."""
        if self.job.running():
            raise UiError("有工作在執行；等它結束或先按停止，再改設定")
        try:
            return configedit.apply(self.config, changes)
        except configedit.ConfigEditError as exc:
            raise UiError(str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise UiError(f"設定檔改不了：{str(exc).splitlines()[0]}") from exc

    def doctor(self) -> None:
        self.job.start("doctor", "", ["doctor", "--config", str(self.config)], self.root)

    def score(self, vid: str) -> None:
        self.job.start("score", vid, self.score_args(self.entry(vid)), self.root)

    # ---- pages ----
    def page(self, kind: str, vid: str, doc: Optional[str] = None) -> str:
        entry = self.entry(vid)
        if kind == "report":
            run = self.run_dir(entry)
            if run is None or not (run / "report.md").is_file():
                raise UiError("還沒有報告；先做完「觀察」")
            return reader.page(run, vid, doc, f"/run/{_quote(vid)}/")
        if kind == "annotate":
            if entry["cuts"] is None:
                self.detect(vid, None)
            out = Path(entry["path"]).with_name(entry["id"] + "_annotate")
            target, _ = build_page(Path(entry["path"]), out, entry["id"], self.annotation(entry), entry["threshold"],
                                   self.confirmed_cast(entry))
        elif kind == "cast":
            run = self.run_dir(entry)
            target = run / "cast_review.html" if run else None
            if target is None or not target.is_file():
                raise UiError("還沒有角色掃描的結果；先按「開始掃描角色」")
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
                raise UiError("角色覆核頁的內容讀不出來；按「重新掃描角色」讓它重新產生")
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


def _observed(run: Path) -> tuple[Optional[str], Optional[str]]:
    """What the observation of a run says, as two hashes: as the model wrote it (what is scored), and with the
    reviewer's corrections applied (what cards, narrative and review are written from). None when there is none."""
    try:
        observation = json.loads((run / "observation.json").read_text(encoding="utf-8"))
        return textstages.observation_sha(observation), textstages.observation_sha(corrections.overlay(run, observation))
    except (OSError, ValueError, KeyError, AttributeError):
        return None, None


def _scored(metrics: dict, path: Path, run: Path) -> bool:
    """Are these the numbers of the observation the run has now?"""
    if metrics.get("observation_sha"):
        return metrics["observation_sha"] == _observed(run)[0]
    return _mtime(path) >= _mtime(run / "observation.json")   # scored before the observation was recorded with it


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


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
                if url.path.startswith("/page/"):
                    text = ws.page(url.path.split("/")[2], query.get("id", ""), query.get("doc"))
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
                elif url.path == "/api/scan":
                    ws.discover()
                elif url.path == "/api/config":
                    ws.configure(data.get("values") or {})
                elif url.path == "/api/remove":
                    ws.remove(data.get("id", ""))
                elif url.path == "/api/detect":
                    ws.detect(data.get("id", ""), float(data["threshold"]) if data.get("threshold") else None)
                elif url.path == "/api/run":
                    ws.run(data.get("id", ""), bool(data.get("full")))
                elif url.path == "/api/rescan":
                    ws.rescan(data.get("id", ""))
                elif url.path == "/api/text":
                    ws.text(data.get("id", ""))
                elif url.path == "/api/generate":
                    ws.generate(data.get("id", ""))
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


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address) -> None:
        # A browser drops connections it no longer needs (a spare one it opened, a video it stopped loading).
        # That is not an error of ours, and a traceback in the terminal looks like one.
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def make_server(ws: Workspace, port: int = 8770) -> ThreadingHTTPServer:
    server = Server(("127.0.0.1", port), make_handler(ws))
    server.daemon_threads = True
    return server


def serve(root: Path, config: Path, port: int, open_browser: bool) -> int:
    ws = Workspace(root, config)
    found = ws.discover()
    server = make_server(ws, port)
    address = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"vpp ui: {address}  (Ctrl+C to stop)")
    print(f"config: {ws.config}\ngolden: {ws.golden}")
    print(f"videos: {len(ws.data['videos'])}" + (f" ({found} found on this machine since last time)" if found else ""))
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
