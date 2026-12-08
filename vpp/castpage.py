"""Cast review page: a local HTML page for checking, shot by shot, who the cast scan says is on screen."""
from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
from typing import Optional

from . import store
from .cast import LABELS, REVIEW_FILE

_TEMPLATE = Path(__file__).with_name("cast.html")
PAGE = "cast_review.html"


def build(video: Path, duration: float, run_dir: Path, scanned: dict, review: Optional[dict] = None,
          boxes: Optional[dict] = None) -> Path:
    """Write the page into the run directory. It starts from the saved review when there is one, else from the scan."""
    run_dir = Path(run_dir).resolve()
    shots = [{
        "shot": s["shot"], "start": s["start"], "end": s["end"], "status": s["status"], "count": s.get("count"),
        # Relative to the page, which sits in the run directory next to cast/.
        # `boxes` are where the model placed each character of the scan, as fractions of the frame.
        "frames": [{"id": fid, "time": ts, "src": f"cast/s{s['shot']:04d}/{fid}.jpg", "boxes": (boxes or {}).get(fid, [])}
                   for fid, ts in (s.get("frames") or {}).items()],
    } for s in scanned["shots"]]
    said = {s["shot"]: s.get("present") or [] for s in scanned["shots"]}
    if review is not None:
        characters = [{"id": c["id"], "desc": c["desc"], "minor": c["minor"], "frame": c.get("frame"),
                       "origin": c.get("origin") or []} for c in review["characters"]]
        confirmed = {s["shot"]: s["present"] for s in review["shots"]}
        present = [{"shot": s["shot"], "ok": s["shot"] in confirmed,
                    "present": [{"id": p["id"], "position": p["position"], "appearance": ""}
                                for p in confirmed.get(s["shot"], [])]} for s in shots]
    else:
        characters = [{"id": c["id"], "desc": c["desc"], "minor": bool(c.get("minor")), "frame": c.get("frame"),
                       "origin": [c["id"]]} for c in scanned["characters"]]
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
        "saved": review is not None,
        "boxed": boxes is not None,
        "shots": shots,
        "characters": characters,
        "present": present,
    }
    # A new scan or a newly saved review gets a fresh browser-side draft instead of a stale one.
    data["stamp"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = _TEMPLATE.read_text(encoding="utf-8").replace("__TITLE__", html.escape(Path(video).name))
    target = run_dir / PAGE
    store.write_text(target, page.replace("__DATA__", blob))
    return target
