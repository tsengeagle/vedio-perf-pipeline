"""Turn per-segment observations (frame IDs) into one timeline (seconds). Pure functions."""
from __future__ import annotations

from .keyframes import resolve_keyframes
from .schema import Observation

BEAT_DEDUPE_SECONDS = 1.0
CUT_DEDUPE_SECONDS = 0.5


def _norm(fid) -> str:
    return fid.strip().upper() if isinstance(fid, str) else ""


def resolve_observation(
    obs: Observation, frames: dict[str, float], fps: float, segment: int, limit: float | None = None
) -> dict:
    """Map frame IDs to times. Anything referencing a frame the model was not shown is rejected.

    `limit` is where the segment ends. A one-frame beat lasts one sampling step, but never past it:
    the segment may stop at a cut, and the beat belongs to the shot the model saw.
    """
    beats, rejected = [], []
    for beat in obs.beats:
        start_id = _norm(beat.start_frame)
        if start_id not in frames:
            rejected.append({"kind": "beat", "reason": "unknown_start_frame", "item": beat.start_frame})
            continue
        start = frames[start_id]
        end = frames.get(_norm(beat.end_frame), start)
        if end <= start:
            end = round(start + 1.0 / fps, 3)
            if limit is not None and start < limit < end:
                end = limit
        keyframes, bad = resolve_keyframes(beat.keyframes, frames)
        rejected += [{"kind": "keyframe", **b} for b in bad]
        if not keyframes:
            keyframes, _ = resolve_keyframes([{"frame": start_id, "desc": "beat start (auto)"}], frames)
        extra = {"movers": beat.movers, "people": beat.people or []} if beat.movers is not None else {}
        beats.append({
            **extra,
            "start": start,
            "end": end,
            "initiator": beat.initiator,
            "tags": beat.tags,
            "desc": beat.desc,
            "camera": beat.camera,
            "segment": segment,
            "segment_end": max(frames.values()),
            "keyframes": [
                {"frame": k.frame, "time": k.time, "role": k.role, "desc": k.desc} for k in keyframes
            ],
        })
    cuts = []
    for fid in obs.shot_cuts:
        if _norm(fid) in frames:
            cuts.append(frames[_norm(fid)])
        else:
            rejected.append({"kind": "shot_cut", "reason": "unknown_frame", "item": fid})
    return {"beats": beats, "shots": cuts, "rejected": rejected}


def merge_beats(beats: list[dict]) -> list[dict]:
    """Drop a beat re-reported by a later segment.

    Only a beat that starts inside the earlier segment's time span can be a repeat;
    beats on either side of a boundary without overlap are always kept.
    """
    kept: list[dict] = []
    for beat in sorted(beats, key=lambda b: (b["start"], b["segment"])):
        duplicate = any(
            k["segment"] != beat["segment"]
            and beat["start"] <= k.get("segment_end", beat["start"])
            and abs(k["start"] - beat["start"]) <= BEAT_DEDUPE_SECONDS
            and (k["initiator"] == beat["initiator"] or None in (k["initiator"], beat["initiator"]))
            for k in kept
        )
        if not duplicate:
            kept.append(beat)
    return kept


def merge_cuts(cuts: list[float]) -> list[float]:
    kept: list[float] = []
    for cut in sorted(cuts):
        if cut > 0 and (not kept or cut - kept[-1] > CUT_DEDUPE_SECONDS):
            kept.append(cut)
    return kept
