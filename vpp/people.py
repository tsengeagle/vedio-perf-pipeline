"""Per-person observation: with the people of a shot already known, ask what each one does.

Asked for one description of everything, the model mixes the two people up and invents a second
one. Asked for one entry per known person, it writes about each of them separately. Who moved first
is then read off the frames the entries name instead of being asked.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, create_model

from . import llm
from .schema import Observation

UNREPORTED = "（模型沒有回報這個人）"
# Posture is asked as a choice: described freely, the model writes "face down" for a man on his back and
# "crouching" for one sitting on a bed. The last one is the way out when it cannot be seen.
UNSEEN = "看不出來"
POSES = ("站著", "坐著", "蹲著", "跪著", "趴著", "仰躺", "側躺", UNSEEN)


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


# Asked of each person beside the description, and kept beside it: what a reader looks up, not what a beat is told by.
DETAILS = {"face": "表情", "limbs": "手腳", "skin": "肌肉與皮膚", "outfit": "服裝"}
_NOTHING = {"", UNSEEN, "同登記", "unknown", "無", "沒有"}
# What a character wears and looks like, field by field; the names the review page and the prompts show.
LOOK = {"gender": "性別", "top": "上身", "bottom": "下身", "feet": "鞋襪", "extras": "配件與手持物", "hair": "頭髮", "build": "體型與膚色"}
# Asked as a choice, and how the person looks, not who they are. Unseen is the way out, and is not kept.
GENDERS = ("男性", "女性")
CHOICES = {"gender": GENDERS}


def clean_look(look: Optional[dict]) -> dict:
    """The fields of a look that say something: known keys, no blanks, a choice only when it is one of its options."""
    found = {k: str(v).strip() for k, v in (look or {}).items() if k in LOOK and str(v).strip()}
    return {k: v for k, v in found.items() if k not in CHOICES or v in CHOICES[k]}


def look_text(look: Optional[dict]) -> str:
    """The fields that say something, on one line; empty when there are none."""
    return "；".join(f"{name}：{look[key]}" for key, name in LOOK.items() if (look or {}).get(key))


def details(records: list[dict], start: float, end: float) -> list[dict]:
    """What the segments of a stretch said of each person's details, in time order, a repeated answer once:
    [{"who", "face": [text], "limbs": [...], "skin": [...], "outfit": [...]}]. People with nothing said are left out."""
    found: dict[str, dict[str, list[str]]] = {}
    for record in sorted(records, key=lambda r: r["start"]):
        if not record.get("people") or min(end, record["end"]) - max(start, record["start"]) <= 0.2:
            continue
        for person in record["people"].get("people") or []:
            for key in DETAILS:
                text = str(person.get(key) or "").strip().rstrip("。")
                said = found.setdefault(person["who"], {k: [] for k in DETAILS})[key]
                if text not in _NOTHING and text not in said:
                    said.append(text)
    return [{"who": who, **said} for who, said in sorted(found.items()) if any(said.values())]


def details_text(found: list[dict]) -> list[str]:
    """One line per person and kind, for the report, the cards and the review page."""
    return [f"{d['who']} 的{name}：{' → '.join(d[key])}" for d in found for key, name in DETAILS.items() if d.get(key)]


def answer_model(who: list[str], frame_ids: list[str], detailed: bool = False) -> type[BaseModel]:
    label = Literal[tuple(who)]  # type: ignore[valid-type]
    frame = Literal[tuple(frame_ids)]  # type: ignore[valid-type]
    person = create_model(
        "PersonAction", __base__=_Lenient,
        who=(label, ...), start_pose=(Literal[POSES], ...), end_pose=(Literal[POSES], ...),  # asked before the wording
        moves=(bool, ...), desc=(str, ...), start_frame=(frame, ...), end_frame=(frame, ...),
        end_state=(str, ...),
        **({key: (str, ...) for key in DETAILS} if detailed else {}),
    )
    return create_model("PeopleObservation", __base__=_Lenient, people=(list[person], ...),
                        contact=(str, ...), camera=(str, ...), setting=(str, ...))


_FRAME_ID = re.compile(r"\[?\b([A-Z]\d{3,5})\b(?:\s*\|\s*[\d.]+\s*s)?\]?")


def plain(text: str, frames: dict[str, float]) -> str:
    """Frame IDs mean nothing to a reader: say the time instead, and drop an ID that is not a frame."""
    return _FRAME_ID.sub(lambda m: f"{frames[m.group(1)]:.1f}s" if m.group(1) in frames else "", text).strip()


_CHANGE = re.compile(r"^從(.+?)[，,；;、\s]*(?:變成|轉為|變為|轉變為|轉成)(.+)$", re.S)
_FILLER = re.compile(r"的狀態|的姿勢|狀態|姿勢|[\s，,。；;、：:]")
SAME_STATE = 0.8
_DIRECTIONS = set("左右上下前後內外正側")


def _pairs(text: str) -> set[str]:
    text = _FILLER.sub("", text)
    return {text[i:i + 2] for i in range(len(text) - 1)} or {text}


def unchanged(desc: str) -> Optional[str]:
    """A description that says "from X to X" is of someone holding still: return it as a held pose, else None.

    The model sometimes answers that a person moves and then describes the same state before and after;
    taken at its word, that cuts a beat where nothing happens.
    """
    match = _CHANGE.match(desc.strip())
    if not match:
        return None
    before, after = _pairs(match.group(1)), _pairs(match.group(2))
    if len(before & after) / len(before | after) < SAME_STATE:
        return None
    # Nearly the same words can still be a movement: "head to the left" against "head to the right".
    one, other = _FILLER.sub("", match.group(1)), _FILLER.sub("", match.group(2))
    differing = "".join(one[a:b] + other[c:d] for tag, a, b, c, d in SequenceMatcher(None, one, other).get_opcodes() if tag != "equal")
    if set(differing) & _DIRECTIONS:
        return None
    return "維持" + match.group(2).strip()


def pose_mark(person: dict) -> str:
    """The chosen postures in front of the wording, e.g. 〔仰躺→坐著〕; nothing when they were not seen or not asked."""
    seen = [p for p in dict.fromkeys((person.get("start_pose"), person.get("end_pose"))) if p and p != UNSEEN]
    return f"〔{'→'.join(seen)}〕" if seen else ""


def roster_text(rules: str, present: list[dict], characters: list[dict], places: Optional[dict] = None) -> str:
    """Who is in the shot. `places` adds where a person confirmed each of them to be, and at which moment."""
    desc = {c["id"]: c["desc"] for c in characters}
    lines = [rules, "", "### 這個鏡頭中的人"]
    for p in present:
        lines.append(f"- {p['id']}（{p['position'] or '位置不明'}）：{desc[p['id']]}")
        worn = look_text(next((c.get("look") for c in characters if c["id"] == p["id"]), None))
        if worn:
            lines.append(f"  登記的服裝與外觀：{worn}")
        seen = (places or {}).get(p["id"])
        if seen:
            lines.append(f"  人工確認過他在這個鏡頭中的位置（之後可能移動）：{'；'.join(seen)}")
    return "\n".join(lines)


def to_observation(value: dict, frames: dict[str, float], present: list[dict], characters: list[dict]) -> Observation:
    """One beat for the segment, in the shape the rest of the pipeline reads.

    A segment in which nobody moves still gives a beat: a held pose is part of the performance, and
    neighbouring segments that say the same are merged into one long beat later.
    """
    ids = list(frames)
    order = {fid: i for i, fid in enumerate(ids)}
    people: dict[str, dict] = {}
    for person in value["people"]:
        people.setdefault(person["who"], person)  # the same person listed twice counts once
    entries = []
    for p in present:
        person = people.get(p["id"])
        if person is None:
            entries.append({"who": p["id"], "moves": False, "desc": UNREPORTED, "start": 0, "end": len(ids) - 1, "end_state": ""})
            continue
        start, end = sorted((order[person["start_frame"]], order[person["end_frame"]]))
        desc, held = plain(person["desc"], frames), None
        if person["moves"]:
            held = unchanged(desc)
        entries.append({"who": p["id"], "moves": person["moves"] and held is None, "desc": pose_mark(person) + (held or desc), "start": start,
                        "end": end, "end_state": plain(person["end_state"], frames)})
    movers = sorted((e for e in entries if e["moves"]), key=lambda e: e["start"])
    first = movers[0]["start"] if movers else 0
    last = max((e["end"] for e in movers), default=len(ids) - 1)
    # Who moved first is read off the frames; two people starting on the same frame leave it open.
    initiator = movers[0]["who"] if movers and (len(movers) == 1 or movers[1]["start"] > first) else None
    still = [e for e in entries if not e["moves"]]
    desc = "；".join(f"{e['who']}：{e['desc']}" for e in movers + still)
    contact = plain(value["contact"], frames)
    if contact:
        desc += f"；接觸：{contact}"
    middle = (first + last) // 2
    keyframes = [{"frame": ids[i], "role": role, "desc": ""} for i, role in
                 dict([(first, "before"), (middle, "transition"), (last, "after")]).items()]
    summary = "；".join(f"{e['who']}：{e['end_state']}" for e in entries if e["end_state"])
    return Observation.model_validate({
        "characters": [{"id": c["id"], "desc": c["desc"]} for c in characters],
        "setting": value["setting"].strip(),
        "beats": [{
            "start_frame": ids[first], "end_frame": ids[last], "initiator": initiator,
            "tags": ["contact"] if contact else [], "desc": desc, "camera": value["camera"].strip(), "keyframes": keyframes,
            "movers": [e["who"] for e in movers],
            "people": [{"who": e["who"], "moves": e["moves"], "desc": e["desc"]} for e in entries],
        }],
        "summary": summary,
    })


def observe(cfg, prompt: tuple[str, str], header: str, frames: dict[str, float], images: list, present: list[dict],
            characters: list[dict], ask_json: Callable, backoff: float, places: Optional[dict] = None,
            more: Optional[str] = None) -> dict:
    """Same result shape as the combined observation, so the caller treats both alike.
    `more` are the rules for the detail fields; given, each person is asked for them too."""
    system, rules = prompt
    if more:
        rules = rules.replace("\n\n再回答整個畫面：", "\n\n" + more + "\n\n再回答整個畫面：") if "\n\n再回答整個畫面：" in rules else rules + "\n\n" + more
    model = answer_model([p["id"] for p in present], list(frames), bool(more))
    answer = ask_json(cfg, system, header + "\n\n" + roster_text(rules, present, characters, places), images, model, backoff)
    answer["splits"] = 1
    if answer["status"] == llm.OK:
        answer["people"] = answer["value"].model_dump()
        answer["value"] = to_observation(answer["people"], frames, present, characters)
    return answer
