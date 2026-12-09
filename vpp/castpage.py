"""Cast review page: a local HTML page for checking, shot by shot, who the cast scan says is on screen."""
from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
from typing import Optional

from . import store
from .cast import CHOICES, LABELS, LOOK, REVIEW_FILE

_TEMPLATE = Path(__file__).with_name("cast.html")
PAGE = "cast_review.html"


def build(video: Path, duration: float, run_dir: Path, scanned: dict, review: Optional[dict] = None,
          boxes: Optional[dict] = None, looks: Optional[dict] = None) -> Path:
    """Write the page into the run directory. It starts from the saved review when there is one, else from the scan.
    `looks` is what the model wrote of each character's clothing, by the scan's label: shown where the person has
    not written their own."""
    looks = looks or {}
    run_dir = Path(run_dir).resolve()
    shots = [{
        "shot": s["shot"], "start": s["start"], "end": s["end"], "status": s["status"], "count": s.get("count"),
        # Relative to the page, which sits in the run directory next to cast/.
        # `boxes` are where the model placed each character of the scan, as fractions of the frame.
        "frames": [{"id": fid, "time": ts, "src": f"cast/s{s['shot']:04d}/{fid}.jpg", "boxes": (boxes or {}).get(fid, [])}
                   for fid, ts in (s.get("frames") or {}).items()],
    } for s in scanned["shots"]]
    said = {s["shot"]: s.get("present") or [] for s in scanned["shots"]}
    marks: dict[str, str] = {}
    added: list[dict] = []
    if review is not None:
        characters = [{"id": c["id"], "desc": c["desc"], "minor": c["minor"], "frame": c.get("frame"),
                       "origin": c.get("origin") or [],
                       "look": c.get("look") or looks.get(c["id"]) or {}}
                      for c in review["characters"]]
        confirmed = {s["shot"]: s["present"] for s in review["shots"]}
        # What the person said about a box, where it differs from the character that stands for the scan's label.
        stands_for = {label: c["id"] for c in characters for label in c["origin"]}
        verdicts = {(b["frame"], tuple(b["box"])): b for b in review.get("boxes") or [] if not b.get("added")}
        # Boxes the person drew around someone the model missed come back as they were saved.
        added = [{"frame": b["frame"], "box": b["box"], "id": b["id"]} for b in review.get("boxes") or [] if b.get("added")]
        for shot in shots:
            for frame in shot["frames"]:
                for i, box in enumerate(frame["boxes"]):
                    verdict = verdicts.get((frame["id"], tuple(box["box"])))
                    if verdict and verdict["wrong"]:
                        marks[f"{frame['id']}#{i}"] = "x"
                    elif verdict and verdict["id"] and verdict["id"] != stands_for.get(box["id"]):
                        marks[f"{frame['id']}#{i}"] = verdict["id"]
        present = [{"shot": s["shot"], "ok": s["shot"] in confirmed,
                    "present": [{"id": p["id"], "position": p["position"], "appearance": ""}
                                for p in confirmed.get(s["shot"], [])]} for s in shots]
    else:
        characters = [{"id": c["id"], "desc": c["desc"], "minor": bool(c.get("minor")), "frame": c.get("frame"),
                       "origin": [c["id"]], "look": looks.get(c["id"], {})} for c in scanned["characters"]]
        present = [{"shot": s["shot"], "ok": False,
                    "present": [{"id": p["id"], "position": p["position"], "appearance": p.get("appearance", "")}
                                for p in said[s["shot"]]]} for s in shots]
    data = {
        "name": Path(video).name,
        "video": Path(video).resolve().as_uri(),
        "duration": duration,
        "target": str(run_dir / REVIEW_FILE),
        "file_name": REVIEW_FILE,
        "labels": LABELS,
        # The clothing fields are offered once the model was asked for them, or a saved review has them.
        "look": LOOK if looks or any(c["look"] for c in characters) else None,
        # Fields answered by picking one; left empty when it cannot be told.
        "choices": {key: list(options) for key, options in CHOICES.items()},
        "saved": review is not None,
        "boxed": boxes is not None,
        "posed": any("joints" in b for found in (boxes or {}).values() for b in found),
        "shots": shots,
        "characters": characters,
        "present": present,
        "marks": marks,
        "added": added,
    }
    # A new scan or a newly saved review gets a fresh browser-side draft instead of a stale one.
    data["stamp"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = _TEMPLATE.read_text(encoding="utf-8").replace("__TITLE__", html.escape(Path(video).name))
    target = run_dir / PAGE
    store.write_text(target, page.replace("__DATA__", blob))
    return target
