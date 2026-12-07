"""Audio timeline: speech segments plus explicit pause entries."""
from __future__ import annotations

from typing import Iterable


def _pause(start: float, end: float) -> dict:
    return {
        "start": round(start, 2),
        "end": round(end, 2),
        "type": "pause",
        "text": f"<無語音/停頓 {end - start:.2f}s>",
    }


def build_timeline(
    segments: Iterable[tuple[float, float, str]], min_pause: float, duration: float
) -> list[dict]:
    """`segments` are (start, end, text). Leading and trailing silences count as pauses."""
    timeline: list[dict] = []
    last_end = 0.0
    for start, end, text in segments:
        text = text.strip()
        if not text:
            continue
        if start - last_end >= min_pause:
            timeline.append(_pause(last_end, start))
        timeline.append({"start": round(start, 2), "end": round(end, 2), "type": "speech", "text": text})
        last_end = max(last_end, end)
    if duration - last_end >= min_pause:
        timeline.append(_pause(last_end, duration))
    return timeline


def slice_timeline(timeline: list[dict], start: float, end: float) -> list[dict]:
    return [e for e in timeline if e["end"] > start and e["start"] < end]
