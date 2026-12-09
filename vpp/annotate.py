"""Annotation page: a local HTML page for writing a golden annotation while watching the video."""
from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
from typing import Optional

import yaml

from . import media, store
from .golden import _LABELS

_TEMPLATE = Path(__file__).with_name("annotate.html")
_TAGS = ("gaze", "expression", "posture", "contact")
_PLAYABLE = {"h264", "vp8", "vp9", "av1"}
DEFAULT_FPS = 25.0


def _number(value) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def read_draft(path: Optional[Path]) -> dict:
    """Whatever is usable in an existing annotation file, even an unfinished one."""
    draft = {"characters": 2, "shots": [], "not_cuts": [], "beats": []}
    if path is None or not Path(path).is_file():
        return draft
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return draft
    if not isinstance(data, dict):
        return draft
    if isinstance(data.get("characters"), int) and 1 <= data["characters"] <= len(_LABELS):
        draft["characters"] = data["characters"]
    for key in ("shots", "not_cuts"):
        times = data.get(key) if isinstance(data.get(key), list) else []
        draft[key] = sorted({t for t in map(_number, times) if t is not None and t > 0})
    for beat in data.get("beats") if isinstance(data.get("beats"), list) else []:
        start = _number(beat.get("start")) if isinstance(beat, dict) else None
        if start is None or start < 0:
            continue
        initiator = beat.get("initiator")
        tags = beat.get("tags") if isinstance(beat.get("tags"), list) else []
        draft["beats"].append({
            "start": start,
            "end": _number(beat.get("end")),
            "initiator": initiator if isinstance(initiator, str) and initiator in _LABELS else None,
            "tags": [t for t in _TAGS if t in tags],
            "note": beat["note"] if isinstance(beat.get("note"), str) else "",
        })
    draft["beats"].sort(key=lambda b: b["start"])
    return draft


def build_page(
    video: Path, out_dir: Path, video_id: str, golden: Optional[Path] = None, threshold: float = 0.3,
    cast: Optional[list[dict]] = None,
) -> tuple[Path, list[str]]:
    """Write the page; returns its path and any notes the user should see.

    `cast`: the characters a person confirmed in the cast review ({id, desc}), when that has been done.
    The cuts are confirmed first (the shots they make are what the cast scan looks at); beats are marked after
    the cast review, so that who moves first is chosen from the characters a person confirmed.
    """
    video = Path(video).resolve()
    info = media.probe(video)
    notes = []
    if info.video_codec not in _PLAYABLE:
        notes.append(f"codec {info.video_codec} may not play in a browser; convert the video to H.264 mp4 if the page stays black")
    if info.fps is None:
        notes.append(f"frame rate unknown; stepping assumes {DEFAULT_FPS:g} FPS")
    draft = read_draft(golden)
    data = {
        "cast": [{"id": c["id"], "desc": c.get("desc", "")} for c in cast or []],
        "id": video_id,
        "video": video.as_uri(),
        "duration": info.duration,
        "fps": info.fps or DEFAULT_FPS,
        "detected": media.detect_cuts(video, threshold),
        # Shown on the page: the browser cannot write there by itself, the user picks it once.
        "target": str(Path(golden).resolve()) if golden is not None else None,
        **draft,
    }
    # A changed annotation file or video gets a fresh browser-side draft instead of a stale one.
    data["stamp"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = _TEMPLATE.read_text(encoding="utf-8")
    page = page.replace("__TITLE__", html.escape(video.name)).replace("__ID__", html.escape(video_id))
    target = Path(out_dir) / "index.html"
    store.write_text(target, page.replace("__DATA__", blob))
    return target, notes
