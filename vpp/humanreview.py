"""Human verdicts on model descriptions. The file lives in the repo and is edited by hand.

A verdict is about one specific description text for one golden beat, so it carries
over to a later evaluation only when the model produced exactly the same text.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import store
from .golden import GoldenError

Verdict = Literal["correct", "partial", "wrong"]
ErrorType = Literal["direction", "body_part", "contact", "expression", "gaze", "order", "invented", "missing"]
_HEADER = (
    "# 人工覆核檔：逐筆判定模型描述是否正確。\n"
    "# verdict: correct | partial | wrong（留空表示待覆核）\n"
    "# errors（選填）: direction, body_part, contact, expression, gaze, order, invented, missing\n"
    "# 註解請寫在 comment 欄位；本檔由 vpp eval score 重寫，行內 # 註解不會保留。\n"
)


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1)
    gold_start: float
    gold_note: str = ""
    pred_start: float
    pred_desc: str = ""
    keyframes: list[str] = []
    verdict: Optional[Verdict] = None
    errors: list[ErrorType] = []
    comment: str = ""


class ReviewFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    video: str = Field(min_length=1)
    entries: list[Entry] = []


def pair_key(video: str, gold_start: float, pred_desc: str) -> str:
    return hashlib.sha256(f"{video}|{gold_start:.2f}|{pred_desc}".encode("utf-8")).hexdigest()[:12]


def load(path: Path, video: str) -> ReviewFile:
    path = Path(path)
    if not path.is_file():
        return ReviewFile(video=video)
    try:
        data = ReviewFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise GoldenError(f"{path}: {exc}") from exc
    if data.video != video:
        raise GoldenError(f"{path}: review file is for '{data.video}', not '{video}'")
    return data


def save(path: Path, reviews: ReviewFile) -> None:
    body = yaml.safe_dump(reviews.model_dump(), allow_unicode=True, sort_keys=False, width=1000)
    store.write_text(Path(path), _HEADER + body)


def sync(reviews: ReviewFile, pairs: list[dict], keyframe_dir: str = "") -> dict:
    """Attach verdicts to `pairs` (in place), queue unreviewed pairs, and return review metrics.

    Entries with a verdict are history and are always kept. Unanswered entries that no
    longer correspond to a current pair are dropped.
    """
    by_key = {e.key: e for e in reviews.entries}
    current = []
    for pair in pairs:
        key = pair_key(reviews.video, pair["gold_start"], pair["pred_desc"])
        entry = by_key.get(key)
        if entry is None:
            entry = Entry(
                key=key, gold_start=pair["gold_start"], gold_note=pair["gold_note"],
                pred_start=pair["pred_start"], pred_desc=pair["pred_desc"],
                keyframes=[f"{keyframe_dir}/{f}" if keyframe_dir else f for f in pair.get("pred_keyframes", [])],
            )
            by_key[key] = entry
        pair["key"], pair["verdict"] = key, entry.verdict
        current.append(entry)
    keep = {e.key for e in current}
    reviews.entries = [e for e in by_key.values() if e.verdict is not None or e.key in keep]

    judged = [e for e in current if e.verdict is not None]
    errors: dict[str, int] = {}
    for entry in judged:
        for kind in entry.errors:
            errors[kind] = errors.get(kind, 0) + 1
    counts = {v: sum(e.verdict == v for e in judged) for v in ("correct", "partial", "wrong")}
    return {
        "description_reviewed": len(judged),
        "description_pending": len(current) - len(judged),
        "description_correct_rate": counts["correct"] / len(judged) if judged else None,
        "description_verdicts": counts,
        "description_errors": dict(sorted(errors.items())),
    }
