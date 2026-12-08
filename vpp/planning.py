"""Pure interval planning: which time ranges get analysed, at which tier."""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Literal

Tier = Literal["fine", "coarse"]
_EPS = 1e-6


@dataclass(frozen=True)
class Interval:
    start: float
    end: float
    reason: str = ""
    tier: Tier = "fine"


def _r(x: float) -> float:
    return round(x, 3)


def fixed_chunks(duration: float, chunk: float, overlap: float) -> list[Interval]:
    if duration <= 0 or chunk <= 0 or overlap < 0 or overlap >= chunk:
        raise ValueError("need duration > 0 and 0 <= overlap < chunk")
    out: list[Interval] = []
    step = chunk - overlap
    cur = 0.0
    while True:
        end = min(duration, cur + chunk)
        out.append(Interval(_r(cur), _r(end), f"fixed chunk {len(out) + 1}"))
        if end >= duration - _EPS:
            return out
        cur += step


def shot_spans(duration: float, cuts: list[float]) -> list[tuple[float, float]]:
    """The video as consecutive shots: [0, cut), [cut, next cut), ... up to the end."""
    edges = [0.0]
    for cut in sorted(cuts):
        if cut - edges[-1] > _EPS and duration - cut > _EPS:
            edges.append(cut)
    edges.append(duration)
    return [(_r(a), _r(b)) for a, b in zip(edges, edges[1:])]


def fixed_chunks_by_shot(duration: float, chunk: float, overlap: float, cuts: list[float]) -> list[Interval]:
    """Fixed chunks laid out inside each shot, so no chunk shows the model two shots.

    Overlap applies between chunks of the same shot only. Without cuts this is `fixed_chunks`.
    """
    out: list[Interval] = []
    for start, end in shot_spans(duration, cuts):
        for iv in fixed_chunks(end - start, chunk, overlap):
            out.append(Interval(_r(start + iv.start), _r(start + iv.end), f"fixed chunk {len(out) + 1}"))
    return out


def split_at_cuts(plan: list[Interval], cuts: list[float]) -> list[Interval]:
    """Cut every interval at the shot boundaries that fall strictly inside it."""
    out: list[Interval] = []
    for iv in plan:
        edges = [iv.start] + [c for c in sorted(cuts) if iv.start + _EPS < c < iv.end - _EPS] + [iv.end]
        out += [replace(iv, start=_r(a), end=_r(b)) for a, b in zip(edges, edges[1:])]
    return out


def _split(iv: Interval, max_len: float) -> list[Interval]:
    out, cur = [], iv.start
    while iv.end - cur > max_len + _EPS:
        out.append(replace(iv, start=_r(cur), end=_r(cur + max_len)))
        cur += max_len
    out.append(replace(iv, start=_r(cur), end=iv.end))
    return out


def normalize_intervals(
    raw: Any, duration: float, max_len: float
) -> tuple[list[Interval], list[dict]]:
    """Turn untrusted model output into sorted, in-range, non-overlapping intervals."""
    if not isinstance(raw, list):
        return [], [{"item": raw, "reason": "not_a_list"}]
    rejected: list[dict] = []
    valid: list[Interval] = []
    for item in raw:
        if not isinstance(item, dict):
            rejected.append({"item": item, "reason": "not_an_object"})
            continue
        try:
            start, end = float(item["start"]), float(item["end"])
        except (KeyError, TypeError, ValueError):
            rejected.append({"item": item, "reason": "bad_time"})
            continue
        if not (math.isfinite(start) and math.isfinite(end)):
            rejected.append({"item": item, "reason": "bad_time"})
            continue
        start, end = max(0.0, start), min(duration, end)
        if end - start <= _EPS:
            rejected.append({"item": item, "reason": "empty_or_out_of_range"})
            continue
        valid.append(Interval(_r(start), _r(end), str(item.get("reason", ""))))

    valid.sort(key=lambda i: (i.start, i.end))
    merged: list[Interval] = []
    for iv in valid:
        if merged and iv.start <= merged[-1].end + _EPS:
            last = merged[-1]
            reason = "; ".join(r for r in (last.reason, iv.reason) if r)
            merged[-1] = replace(last, end=max(last.end, iv.end), reason=reason)
        else:
            merged.append(iv)
    return [p for iv in merged for p in _split(iv, max_len)], rejected


def coverage_gaps(intervals: list[Interval], duration: float) -> list[tuple[float, float]]:
    gaps, cur = [], 0.0
    for iv in sorted(intervals, key=lambda i: i.start):
        if iv.start > cur + _EPS:
            gaps.append((_r(cur), iv.start))
        cur = max(cur, iv.end)
    if duration > cur + _EPS:
        gaps.append((_r(cur), _r(duration)))
    return gaps


def plan_two_tier(
    fine: list[Interval], duration: float, max_len: float, min_gap: float = 1.0
) -> list[Interval]:
    """Fine intervals plus coarse filler so every second is accounted for.

    Gaps shorter than `min_gap` are absorbed into the neighbouring fine interval
    rather than becoming a useless one-frame coarse segment.
    """
    fine = sorted((replace(i, tier="fine") for i in fine), key=lambda i: i.start)
    absorbed: list[Interval] = []
    for iv in fine:
        if absorbed and iv.start - absorbed[-1].end < min_gap:
            last = absorbed[-1]
            reason = "; ".join(r for r in (last.reason, iv.reason) if r)
            absorbed[-1] = replace(last, end=max(last.end, iv.end), reason=reason)
        else:
            absorbed.append(iv)
    if absorbed and absorbed[0].start < min_gap:
        absorbed[0] = replace(absorbed[0], start=0.0)
    if absorbed and duration - absorbed[-1].end < min_gap:
        absorbed[-1] = replace(absorbed[-1], end=_r(duration))

    filler = [Interval(s, e, "low activity", "coarse") for s, e in coverage_gaps(absorbed, duration)]
    plan = sorted(absorbed + filler, key=lambda i: i.start)
    return [p for iv in plan for p in _split(iv, max_len)]


def frame_timestamps(start: float, end: float, fps: float) -> list[float]:
    n = max(1, math.floor((end - start) * fps + _EPS))
    return [_r(start + i / fps) for i in range(n)]


def split_by_frame_budget(
    iv: Interval, fps: float, max_frames: int, overlap_frames: int
) -> list[Interval]:
    """Split an interval so no single request exceeds `max_frames` images."""
    if not 0 <= overlap_frames < max_frames:
        raise ValueError("need 0 <= overlap_frames < max_frames")
    if len(frame_timestamps(iv.start, iv.end, fps)) <= max_frames:
        return [iv]
    segment, step = max_frames / fps, (max_frames - overlap_frames) / fps
    out, cur = [], iv.start
    while True:
        end = min(iv.end, cur + segment)
        out.append(replace(iv, start=_r(cur), end=_r(end)))
        if end >= iv.end - _EPS:
            return out
        cur += step
