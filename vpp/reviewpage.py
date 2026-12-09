"""Review page: a local HTML page for judging model descriptions against the golden notes."""
from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
from typing import Optional, get_args

from . import store
from .humanreview import _HEADER, ErrorType, ReviewFile

_TEMPLATE = Path(__file__).with_name("review.html")


def _uri(base: Path, relative: str) -> Optional[str]:
    path = (base / relative).resolve()
    return path.as_uri() if path.is_file() else None


def build_page(
    reviews: ReviewFile, reviews_path: Path, pairs: list[dict], out_dir: Path,
    gold_beats: Optional[list[dict]] = None, video: Optional[Path] = None,
    label_map: Optional[dict] = None, labels_rewritten: bool = False,
    characters: Optional[list[dict]] = None, cast_source: Optional[str] = None,
) -> Path:
    """Write the page for the review file as it is now; `pairs` says which entries are current."""
    reviews_path = Path(reviews_path).resolve()
    current = {pair["key"]: pair for pair in pairs}
    ends = {round(b["start"], 3): b.get("end") for b in gold_beats or []}
    entries = []
    for entry in reviews.entries:
        item = entry.model_dump()
        item["current"] = entry.key in current
        pair = current.get(entry.key) or {}
        # Without an annotated beat the stretch to play is the one the description is about.
        item["matched"] = pair.get("matched", True)
        item["gold_end"] = ends.get(round(entry.gold_start, 3)) if item["matched"] else pair.get("pred_end")
        item["images"] = [u for u in (_uri(reviews_path.parent, k) for k in entry.keyframes) if u]
        item["measured"] = pair.get("pred_measured")
        item["camera"] = pair.get("pred_camera") or []
        item["details"] = pair.get("pred_details") or []
        people = pair.get("pred_people")
        item["people"] = people if people and len(people) == len(item["images"]) else None
        # What was said of the same stretch the time before, and what the person made of it: the new text is read against it.
        before = [e for e in reviews.entries if e.key not in current and e.verdict and round(e.gold_start, 2) == round(entry.gold_start, 2)]
        item["previous"] = {"desc": before[-1].pred_desc, "verdict": before[-1].verdict, "comment": before[-1].comment,
                            "errors": before[-1].errors} if before and item["current"] else None
        entries.append(item)
    data = {
        "video": reviews.video,
        "target": str(reviews_path),
        "file_name": reviews_path.name,
        "header": _HEADER,
        "error_types": list(get_args(ErrorType)),
        "source": Path(video).resolve().as_uri() if video is not None and Path(video).is_file() else None,
        "entries": entries,
        # Where the run names the characters differently from the annotation, the reviewer is told.
        "label_map": label_map or {},
        "labels_rewritten": labels_rewritten,
        # Who is who in this run, to read the descriptions against. Named as the descriptions name them.
        "characters": [{"id": (label_map or {}).get(c["id"], c["id"]) if labels_rewritten else c["id"],
                        "run_id": c["id"], "desc": c.get("desc", "")} for c in characters or []],
        "cast_source": cast_source,
        "joint": 0.5,
        "posed": any(pair.get("pred_measured") is not None for pair in pairs),
    }
    # A changed review file gets a fresh browser-side draft instead of a stale one.
    data["stamp"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = _TEMPLATE.read_text(encoding="utf-8").replace("__TITLE__", html.escape(reviews.video))
    target = Path(out_dir) / "review.html"
    store.write_text(target, page.replace("__DATA__", blob))
    return target
