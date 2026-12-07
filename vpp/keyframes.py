"""Keyframes are referenced by frame ID, so evidence can only be a frame the model was shown."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

ROLES = {"before", "transition", "after"}


@dataclass(frozen=True)
class Keyframe:
    frame: str
    time: float
    role: Optional[str] = None
    desc: str = ""


def frame_id(number: int) -> str:
    return f"F{number:04d}"


def index_frames(timestamps: list[float], first_number: int) -> dict[str, float]:
    return {frame_id(first_number + i): ts for i, ts in enumerate(timestamps)}


def resolve_keyframes(raw: Any, frames: dict[str, float]) -> tuple[list[Keyframe], list[dict]]:
    if not isinstance(raw, list):
        return [], [{"item": raw, "reason": "not_a_list"}]
    ok: list[Keyframe] = []
    rejected: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            rejected.append({"item": item, "reason": "not_an_object"})
            continue
        fid = item.get("frame")
        if not isinstance(fid, str) or not fid.strip():
            rejected.append({"item": item, "reason": "missing_frame"})
            continue
        fid = fid.strip().upper()
        if fid not in frames:
            rejected.append({"item": item, "reason": "unknown_frame"})
            continue
        if fid in seen:
            rejected.append({"item": item, "reason": "duplicate"})
            continue
        seen.add(fid)
        role = item.get("role")
        role = role if role in ROLES else None
        ok.append(Keyframe(fid, frames[fid], role, str(item.get("desc", ""))))
    return ok, rejected
