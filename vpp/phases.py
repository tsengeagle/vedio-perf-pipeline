"""Phases: merge the per-segment beats inside each shot into beats that follow the action.

A segment is a few seconds long and every segment reports a beat, so the raw beats have the shape of the
segments rather than of the performance, and neighbours mostly repeat each other. Grouping is done here
by rule: consecutive segment beats of one shot stay together while their descriptions stay alike. A model
then only rewrites each group as one description; times and evidence frames come from the members.

Grouping was first left to the model. A 7B model merged the first few records of every request and
returned the rest one by one, so the rule replaced it.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Optional

from pydantic import BaseModel, ConfigDict, field_validator

from . import llm, store
from .people import UNREPORTED
from .schema import TAGS
from .timeline import slice_timeline

_ROLES = ("before", "transition", "after")


class PhaseText(BaseModel):
    model_config = ConfigDict(extra="ignore")
    desc: str
    mood: str = ""
    initiator: Optional[str] = None
    tags: list[str] = []

    @field_validator("desc")
    @classmethod
    def _described(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("desc 不可空白")
        return value.strip()

    @field_validator("tags", mode="before")
    @classmethod
    def _known_tags(cls, value: Any) -> list[str]:
        return [t for t in value if t in TAGS] if isinstance(value, list) else []

    @field_validator("initiator", mode="before")
    @classmethod
    def _label(cls, value: Any) -> Optional[str]:
        return value.strip().upper() if isinstance(value, str) and value.strip() else None

    @field_validator("mood", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return value.strip() if isinstance(value, str) else ""


def similarity(a: str, b: str) -> float:
    """Share of two-character sequences the two texts have in common (0 to 1). Works without word breaks."""
    grams = lambda text: {text[i:i + 2] for i in range(len(text) - 1)}  # noqa: E731
    left, right = grams("".join(a.split())), grams("".join(b.split()))
    if not left or not right:
        return 1.0 if a.strip() == b.strip() else 0.0
    return len(left & right) / len(left | right)


def _within(members: list[tuple[int, dict]], max_seconds: float) -> list[list[tuple[int, dict]]]:
    """Cut a run of beats into parts no longer than `max_seconds` (a single beat is never cut)."""
    parts: list[list[tuple[int, dict]]] = [[]]
    for member in members:
        if parts[-1] and member[1]["end"] - parts[-1][0][1]["start"] > max_seconds + 1e-6:
            parts.append([])
        parts[-1].append(member)
    return parts


def _continues(previous: dict, beat: dict, threshold: float) -> bool:
    """Does this segment record carry on the phase of the one before it?

    Records made person by person say who moves, and that decides: while the same people keep moving it
    is one action, and a stretch in which nobody moves is one held pose. Their wording differs from
    segment to segment even then, so it cannot be compared. Other records are compared by their wording.
    """
    if previous.get("movers") is not None and beat.get("movers") is not None:
        return set(previous["movers"]) == set(beat["movers"])
    return similarity(previous["desc"], beat["desc"]) >= threshold


def group(numbered: list[tuple[int, dict]], threshold: float, max_seconds: float) -> list[list[tuple[int, dict]]]:
    """Consecutive beats of one shot stay together while each carries on the one before it."""
    runs: list[list[tuple[int, dict]]] = []
    for n, beat in numbered:
        previous = runs[-1][-1][1] if runs else None
        if previous is None or previous["shot"] != beat["shot"] or not _continues(previous, beat, threshold):
            runs.append([])
        runs[-1].append((n, beat))
    # A pose held by everyone is one beat however long it lasts; only action is cut at `max_seconds`.
    held = lambda run: all(beat.get("movers") == [] for _, beat in run)  # noqa: E731
    return [part for run in runs for part in ([run] if held(run) else _within(run, max_seconds))]


def group_units(numbered: list[tuple[int, dict]], units: list[tuple[float, float]], threshold: float,
                max_seconds: float) -> list[tuple[list[tuple[int, dict]], Optional[tuple[float, float]]]]:
    """Segment beats gathered into the beats a person marked, whatever shots those run through.

    Each record goes to the marked beat its middle falls in. What lies outside every marked beat is grouped
    the usual way. Returns the groups in order of time, each with the marked beat it stands for, if any.
    """
    def unit_of(beat: dict) -> Optional[int]:
        middle = (beat["start"] + beat["end"]) / 2
        return next((i for i, (start, end) in enumerate(units) if start - 1e-6 <= middle < end), None)

    out: list[tuple[list[tuple[int, dict]], Optional[tuple[float, float]]]] = []
    loose: list[tuple[int, dict]] = []
    current: Optional[int] = None
    for n, beat in numbered:
        index = unit_of(beat)
        if index is None:
            loose.append((n, beat))
            current = None
            continue
        if loose:
            out += [(part, None) for part in group(loose, threshold, max_seconds)]
            loose = []
        if index != current:
            out.append(([], units[index]))
            current = index
        out[-1][0].append((n, beat))
    return out + [(part, None) for part in group(loose, threshold, max_seconds)]


def pick_keyframes(members: list[dict], start: float, end: float) -> list[dict]:
    """Up to three evidence frames for a phase: its first, its last and the one nearest the middle."""
    seen: dict[str, dict] = {}
    for beat in members:
        for kf in beat["keyframes"]:
            if start - 1e-6 <= kf["time"] <= end + 1e-6:
                seen.setdefault(kf["frame"], kf)
    ordered = sorted(seen.values(), key=lambda k: k["time"])
    if not ordered:  # every frame fell outside after trimming; keep the phase traceable
        ordered = [min((kf for beat in members for kf in beat["keyframes"]), key=lambda k: abs(k["time"] - start))]
    picked = [ordered[0]]
    if len(ordered) > 2:
        middle = (start + end) / 2
        picked.append(min(ordered[1:-1], key=lambda k: abs(k["time"] - middle)))
    if len(ordered) > 1:
        picked.append(ordered[-1])
    roles = _ROLES if len(picked) == 3 else (_ROLES[0], _ROLES[2])
    return [{**{k: v for k, v in kf.items() if k != "file"}, "role": role} for kf, role in zip(picked, roles)]


def build_beat(members: list[tuple[int, dict]], text: Optional[PhaseText], labels: set[str]) -> dict:
    """One merged beat. Without a usable rewrite, the first member's own words stand for the group."""
    beats = [beat for _, beat in members]
    first = beats[0]
    timed = next((b for b in beats if b.get("movers")), None)
    if all(b.get("movers") is not None for b in beats):
        # Observed person by person: whoever moves in the first segment with movement, as read off the frames.
        initiator = timed["initiator"] if timed else None
    elif text is not None and text.initiator in labels:
        initiator = text.initiator
    else:  # the model named nobody, or somebody who is not in the cast: go by what the segments recorded
        votes = Counter(b["initiator"] for b in beats if b["initiator"])
        initiator = votes.most_common(1)[0][0] if votes else None
    tags = text.tags if text and text.tags else sorted({t for b in beats for t in b["tags"]})
    return {
        "start": first["start"],
        "end": max(b["end"] for b in beats),
        "initiator": initiator,
        "tags": tags,
        "desc": text.desc if text else first["desc"],
        "mood": text.mood if text and text.mood.lower() != "unknown" else "",
        "camera": first.get("camera", ""),
        "segment": first["segment"],
        "segment_end": max(b.get("segment_end", b["end"]) for b in beats),
        "shot": first["shot"],
        "sources": [n for n, _ in members],
        "members": beats,
    }


def finish(beats: list[dict]) -> list[dict]:
    """Make consecutive phases meet instead of overlap, then choose each one's evidence frames."""
    for current, following in zip(beats, beats[1:]):
        if current["start"] < following["start"] < current["end"]:
            current["end"] = following["start"]
    for beat in beats:
        beat["keyframes"] = pick_keyframes(beat.pop("members"), beat["start"], beat["end"])
    return beats


def attach_dialogue(beats: list[dict], timeline: Optional[list[dict]]) -> None:
    """Give every transcribed line to exactly one beat: the one it starts in, else the nearest."""
    if timeline is None:
        return
    for beat in beats:
        beat["dialogue"] = []
    for entry in timeline:
        if entry["type"] != "speech" or not beats:
            continue
        distance = lambda b: max(b["start"] - entry["start"], entry["start"] - b["end"], 0.0)  # noqa: E731
        owner = min(beats, key=lambda b: (distance(b), b["start"]))
        owner["dialogue"].append({"start": entry["start"], "end": entry["end"], "text": entry["text"].strip()})


def _heading(members: list[tuple[int, dict]]) -> str:
    shots = sorted({beat["shot"] for _, beat in members})
    if len(shots) == 1:
        return f"鏡頭 {shots[0]}，同一個階段的記錄："
    # Only a beat a person marked runs through a cut.
    return (f"鏡頭 {shots[0]} 到 {shots[-1]}，同一個 beat 的記錄（中間有剪接，但人指定這是同一段表演；"
            "寫成一段連續的描述，鏡頭換了要交代）：")


def _request(members: list[tuple[int, dict]], characters: list[dict], setting: str, timeline) -> str:
    lines = [f"場景：{setting or 'unknown'}", "", "角色："]
    lines += [f"- {c['id']}：{c['desc']}" for c in characters] or ["- unknown"]
    lines += ["", _heading(members)]
    spoken = set()
    for n, beat in members:
        lines.append(f"記錄 {n}｜{beat['start']:.2f}s–{beat['end']:.2f}s｜主動者 {beat['initiator'] or 'unknown'}"
                     f"｜標籤 {', '.join(beat['tags']) or '-'}")
        lines.append(beat["desc"])
        for entry in slice_timeline(timeline or [], beat["start"], beat["end"]):
            if entry["type"] == "speech" and entry["start"] not in spoken:
                spoken.add(entry["start"])
                lines.append(f"對話 [{entry['start']:.2f}s–{entry['end']:.2f}s] {entry['text'].strip()}")
        lines.append("")
    return "\n".join(lines)


def _request_people(members: list[tuple[int, dict]], characters: list[dict], setting: str, timeline) -> str:
    """The same records laid out person by person, so each one's course can be read straight through."""
    # A person the model skipped in one record is left out of it rather than quoted as a description.
    here = list(dict.fromkeys(p["who"] for _, beat in members for p in beat["people"] if p["desc"] != UNREPORTED))
    # Only the people of this shot are named: given the whole cast, the rewrite writes the absent ones in.
    lines = [f"場景：{setting or 'unknown'}", "", "在場的人："]
    lines += [f"- {c['id']}：{c['desc']}" for c in characters if c["id"] in here]
    lines += ["", _heading(members)[:-1] + "，依人分開："]
    for who in here:
        lines += ["", f"{who}："]
        for n, beat in members:
            for p in beat["people"]:
                if p["who"] == who and p["desc"] != UNREPORTED:
                    span = f"{beat['start']:.2f}s–{beat.get('segment_end', beat['end']):.2f}s"
                    lines.append(f"  記錄 {n}｜{span}｜{'有動作' if p['moves'] else '沒有動'}｜{p['desc']}")
    speech = [e for e in slice_timeline(timeline or [], members[0][1]["start"], max(b["end"] for _, b in members))
              if e["type"] == "speech"]
    if speech:
        lines += ["", "對話："] + [f"  [{e['start']:.2f}s–{e['end']:.2f}s] {e['text'].strip()}" for e in speech]
    return "\n".join(lines)


def consolidate(
    run_dir: Path,
    model_cfg,
    system: str,
    system_people: str,
    segment_beats: list[dict],
    characters: list[dict],
    setting: str,
    timeline: Optional[list[dict]],
    threshold: float,
    max_seconds: float,
    ask: Callable[..., dict],
    log: Callable[[str], None],
    backoff: float,
    units: Optional[list[tuple[float, float]]] = None,
) -> tuple[list[dict], dict]:
    """Merge segment beats into phases. Returns the merged beats and what the rewriting calls did.

    `units`: the beats a person marked. Inside them the records are merged into exactly those beats, across
    cuts where the person said so; the model's own grouping applies only outside them.

    A group whose rewrite failed is still one beat, described in its first member's words, and the
    next run asks again.
    """
    system_all = system
    labels = {c["id"].strip().upper() for c in characters}
    numbered = list(enumerate(segment_beats, 1))
    marked = group_units(numbered, units, threshold, max_seconds) if units else [(g, None) for g in group(numbered, threshold, max_seconds)]
    groups = [members for members, _ in marked]
    merged: list[dict] = []
    stats = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "by_status": {}}
    for index, members in enumerate(groups, 1):
        by_person = all(beat.get("people") for _, beat in members)
        request = (_request_people if by_person else _request)(members, characters, setting, timeline)
        system = system_people if by_person else system_all
        blob = json.dumps([system, model_cfg.api_base, model_cfg.model, model_cfg.temperature, request],
                          ensure_ascii=False)
        key = hashlib.sha256(blob.encode("utf-8")).hexdigest()
        cache = run_dir / "phases" / f"p{index:04d}.json"
        record = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else None
        if record is None or record["key"] != key or record["status"] != llm.OK:
            log(f"[phases] {index}/{len(groups)} shot {members[0][1]['shot']}, "
                f"{members[0][1]['start']:.1f}s-{members[-1][1]['end']:.1f}s ({len(members)} segment beats)")
            answer = ask(model_cfg, system, request, [], PhaseText, backoff)
            stats["calls"] += answer["attempts"]
            for name in ("prompt_tokens", "completion_tokens"):
                stats[name] += answer["usage"][name]
            record = {
                "key": key, "sources": [n for n, _ in members], "status": answer["status"],
                "detail": answer["detail"], "attempts": answer["attempts"], "raw": answer["raw"],
                "text": answer["value"].model_dump() if answer["status"] == llm.OK else None,
            }
            store.write_json(cache, record)
        stats["by_status"][record["status"]] = stats["by_status"].get(record["status"], 0) + 1
        text = PhaseText.model_validate(record["text"]) if record["status"] == llm.OK else None
        beat = build_beat(members, text, labels)
        unit = marked[index - 1][1]
        if unit:
            beat.update(start=unit[0], end=unit[1], unit="annotation")
        merged.append(beat)
    for stale in sorted((run_dir / "phases").glob("p*.json"))[len(groups):]:
        stale.unlink()
    return finish(merged), stats
