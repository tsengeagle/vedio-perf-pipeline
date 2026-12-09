"""Cast scan: go through the video shot by shot and settle who is who before anything is described.

Asked on its own, a small model can tell people apart; asked while it also describes the action,
it hands every action to the first label. So the cast is built first, one call per shot, and later
stages are told who is in each shot instead of working it out again.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, conlist, create_model

from . import llm, media, store
from .people import CHOICES, LOOK, UNSEEN, clean_look, look_text  # noqa: F401
from .phases import similarity

LABELS = "ABCDEFGH"
NEW = "新角色"
OTHER = "其他"
# A "new" person described almost word for word like a known one is that known person.
SAME_APPEARANCE = 0.8
# How much more alike (in `similarity`) a description has to be before a label moves to another person.
CLEARLY_MORE_ALIKE = 0.25
# What the review page saves into the run directory. With it there, the run goes on with the human's cast.
REVIEW_FILE = "cast_review.json"
# Written while the run waits for the person although a review is saved, with the reason; the interface reads it.
PENDING_FILE = "cast_review.pending"


class ReviewPending(Exception):
    """The scan is done and waits for a person: open `page`, save `target`, run again."""

    def __init__(self, page: Path, target: Path):
        super().__init__(f"cast review pending: open {page}, save {target}, then run the same command again")
        self.page, self.target = page, target


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


def answer_model(known: list[str]) -> type[BaseModel]:
    """The answer shape for one shot. `who` may only name a known label or say the person is new.

    The count comes first: asked for the list alone, the model repeats one person several times.
    """
    options = Literal[tuple(known + [NEW])]  # type: ignore[valid-type]
    person = create_model(
        "CastPerson", __base__=_Lenient,
        # All required: with structured output, a field that may be left out is left out.
        appearance=(str, ...), position=(str, ...), frame=(str, ...), who=(options, ...),
    )
    return create_model("CastScan", __base__=_Lenient, count=(int, ...), people=(list[person], ...))


def sample_times(start: float, end: float, count: int) -> list[float]:
    """`count` moments spread over the shot, none of them on a cut."""
    span = end - start
    return [round(start + span * (i + 0.5) / count, 3) for i in range(count)]


def frame_ids(shot: int, count: int) -> list[str]:
    return [f"C{shot:03d}{i + 1}" for i in range(count)]


def settle(cast: list[dict], people: list[dict]) -> list[str]:
    """Who each person of one shot is, after checking the model's labels against its own descriptions.

    The model describes the people of a shot correctly and then hands the first label to the wrong one,
    or to two of them. Its description is the better evidence: a known label goes to the person in the
    shot who is described most like that character, and whoever else was given it while being described
    clearly less like that character counts as new.
    """
    who = [p["who"] for p in people]
    for character in cast:
        label = character["id"]
        claimants = [i for i, w in enumerate(who) if w == label]
        if not claimants:
            continue
        score = [similarity(p["appearance"], character["desc"]) for p in people]
        keep = max(claimants, key=score.__getitem__)
        # Someone the model called new is described far more like this character than the one it named.
        rival = max((i for i, w in enumerate(who) if w == NEW), key=score.__getitem__, default=None)
        if rival is not None and score[rival] - score[keep] >= CLEARLY_MORE_ALIKE:
            keep = rival
        for i in claimants:
            # Two descriptions that fit about equally are taken as one person seen twice, not two people.
            if score[keep] - score[i] >= CLEARLY_MORE_ALIKE:
                who[i] = NEW
        who[keep] = label
    return who


def absorb(cast: list[dict], shot: int, people: list[dict], frames: dict[str, float]) -> tuple[list[dict], int]:
    """Fold one shot's answer into the cast (in place). Returns who is in the shot and how many could not be labelled."""
    present: list[dict] = []
    seen_text: set[str] = set()
    unlabelled = 0

    def add(label: str, position: str, appearance: str) -> None:
        if label not in {p["id"] for p in present}:
            # The appearance is what the model wrote this time; the review page shows it next to the label it chose.
            present.append({"id": label, "position": position, "appearance": appearance})

    distinct = []
    for person in people:
        appearance = person["appearance"].strip()
        if appearance and appearance not in seen_text:  # the same person listed twice
            seen_text.add(appearance)
            distinct.append(person)
    for person, who in zip(distinct, settle(cast, distinct)):
        appearance, position = person["appearance"].strip(), person.get("position", "").strip()
        if who != NEW:
            add(who, position, appearance)
            continue
        alike = max(cast, key=lambda c: similarity(appearance, c["desc"]), default=None)
        if alike is not None and similarity(appearance, alike["desc"]) >= SAME_APPEARANCE:
            add(alike["id"], position, appearance)
            continue
        label = next((c for c in LABELS if c not in {k["id"] for k in cast}), None)
        if label is None:
            unlabelled += 1
            continue
        named = re.search(r"C\d+", person.get("frame", "").upper())  # tolerates "[C0012 | 6.00s]"
        frame = named.group(0) if named and named.group(0) in frames else next(iter(frames))
        cast.append({"id": label, "desc": appearance, "first_shot": shot, "frame": frame, "time": frames[frame]})
        add(label, position, appearance)
    return present, unlabelled


def mark_minor(cast: list[dict], shots: list[dict]) -> None:
    """A person seen once, in the background, is not a lead. Usually someone too small or dark to match."""
    for character in cast:
        sightings = [p for s in shots for p in s.get("present") or [] if p["id"] == character["id"]]
        character["minor"] = len(cast) > 1 and len(sightings) == 1 and "背景" in sightings[0]["position"]


def leads(cast: list[dict]) -> list[dict]:
    return [{"id": c["id"], "desc": c["desc"], **({"look": c["look"]} if c.get("look") else {})} for c in cast if not c.get("minor")]


def user_text(shot: int, start: float, end: float, cast: list[dict]) -> str:
    lines = [f"## 鏡頭 {shot}：{start:.2f}s 至 {end:.2f}s", ""]
    if cast:
        lines.append("到目前為止，這支影片已經出現過這些角色：")
        lines += [f"- {c['id']}：{c['desc']}" for c in cast]
    else:
        lines.append("這是第一個有人出現的鏡頭，還沒有已知的角色。")
    return "\n".join(lines)


def scan(
    video: Path, run_dir: Path, cfg, system: str, spans: list[tuple[float, float]], per_shot: int, width: int,
    ask_json: Callable, log: Callable[[str], None], backoff: float,
) -> tuple[dict, dict]:
    """One call per shot, in order, each told the cast so far. Finished shots are kept for a resumed run."""
    stats = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "by_status": {}}
    cast: list[dict] = []
    shots: list[dict] = []
    for n, (start, end) in enumerate(spans, 1):
        cache = run_dir / "cast" / f"s{n:04d}.json"
        record = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else None
        if record is None or record["status"] != llm.OK:
            ids = frame_ids(n, per_shot)
            wanted = dict(zip(ids, sample_times(start, end, per_shot)))
            # Kept next to the checkpoints, not under frames/: the review page shows them, also after a clean.
            paths = media.extract_frames(video, run_dir / "cast" / f"s{n:04d}", wanted, width)
            frames = {fid: wanted[fid] for fid in paths}
            record = {"shot": n, "start": start, "end": end, "frames": frames, "present": None, "unlabelled": 0}
            if not frames:
                record.update(status=llm.FAILED, detail="no frame could be read from this shot", raw="")
            else:
                log(f"[cast] {n}/{len(spans)} {start:.1f}s-{end:.1f}s")
                images = [(f"[{fid} | {ts:.2f}s]", paths[fid]) for fid, ts in frames.items()]
                answer = ask_json(cfg, system, user_text(n, start, end, cast), images,
                                  answer_model([c["id"] for c in cast]), backoff)
                stats["calls"] += answer["attempts"]
                for key in ("prompt_tokens", "completion_tokens"):
                    stats[key] += answer["usage"][key]
                record.update(status=answer["status"], detail=answer["detail"], raw=answer["raw"])
                if answer["status"] == llm.OK:
                    value = answer["value"].model_dump()
                    record["count"] = value["count"]
                    record["present"], record["unlabelled"] = absorb(cast, n, value["people"], frames)
            record["cast_after"] = [dict(c) for c in cast]
            store.write_json(cache, record)
        cast = [dict(c) for c in record["cast_after"]]
        stats["by_status"][record["status"]] = stats["by_status"].get(record["status"], 0) + 1
        shots.append({k: record.get(k) for k in ("shot", "start", "end", "status", "count", "present", "unlabelled", "frames")})
    mark_minor(cast, shots)
    result = {"source": "model", "characters": cast, "shots": shots}
    store.write_json(run_dir / "cast.json", result)
    return result, stats


def _cut_out(image: Path, box: list[float], target: Path) -> Path:
    """The part of a frame inside a box (fractions of the frame), with some room around it. The whole frame when it fails."""
    x1, y1, x2, y2 = box
    mx, my = 0.15 * (x2 - x1), 0.1 * (y2 - y1)
    x1, y1, x2, y2 = max(0.0, x1 - mx), max(0.0, y1 - my), min(1.0, x2 + mx), min(1.0, y2 + my)
    target.parent.mkdir(parents=True, exist_ok=True)
    crop = f"crop=iw*{x2 - x1:.4f}:ih*{y2 - y1:.4f}:iw*{x1:.4f}:ih*{y1:.4f}"
    done = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(image), "-vf", crop, "-q:v", "3", str(target)], capture_output=True)
    return target if done.returncode == 0 and target.is_file() else image


def describe(run_dir: Path, cfg, prompt: tuple[str, str], scanned: dict, ask_json: Callable, log: Callable[[str], None],
             backoff: float) -> tuple[dict, dict]:
    """What each leading character wears and looks like (gender included, as a choice), from the frame the scan saw them best in:
    {label: {field: text}}. One call per character, kept in cast/looks.json while the question stays the same."""
    stats = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    system, rules = prompt
    model = create_model("Look", __base__=_Lenient, **{
        key: (Literal[(*CHOICES[key], UNSEEN)] if key in CHOICES else str, ...) for key in LOOK})  # type: ignore[misc]
    cache = run_dir / "cast" / "looks.json"
    kept = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else {}
    looks, changed = {}, False
    for c in scanned["characters"]:
        if c.get("minor"):
            continue
        # Best: the largest box a person confirmed to be this character, cut out, so that nobody else is in the picture.
        boxes = [b for b in scanned.get("boxes") or [] if b.get("id") == c["id"] and not b.get("wrong")]
        box = max(boxes, key=lambda b: (b["box"][2] - b["box"][0]) * (b["box"][3] - b["box"][1]), default=None)
        fid = box["frame"] if box else c.get("frame")
        shot = next((s for s in scanned["shots"] if fid in (s.get("frames") or {})), None)
        if shot is None:   # a character the person added: the first shot they are said to be in
            shot = next((s for s in scanned["shots"] if s.get("frames") and any(p["id"] == c["id"] for p in s.get("present") or [])), None)
            fid = next(iter(shot["frames"])) if shot else None
        image = run_dir / "cast" / f"s{shot['shot']:04d}" / f"{fid}.jpg" if shot else None
        if image is None or not image.is_file():
            continue
        where = next((p["position"] for p in shot.get("present") or [] if p["id"] == c["id"]), "")
        text = rules + f"\n\n要記錄的人：{c['desc']}" + (
            "\n這張圖是從畫面中把他裁出來的，邊緣可能帶到別人的一部分。" if box else f"\n他在畫面中的位置：{where}" if where else "")
        key = hashlib.sha256(json.dumps([system, cfg.api_base, cfg.model, text, fid, box and box["box"]], ensure_ascii=False).encode("utf-8")).hexdigest()
        record = kept.get(c["id"])
        if record is None or record["key"] != key or record["status"] != llm.OK:
            log(f"[cast] look of {c['id']}")
            if box:
                image = _cut_out(image, box["box"], run_dir / "cast" / "looks" / f"{c['id']}.jpg")
            answer = ask_json(cfg, system, text, [("", image)], model, backoff)
            stats["calls"] += answer["attempts"]
            for name in ("prompt_tokens", "completion_tokens"):
                stats[name] += answer["usage"][name]
            record = {"key": key, "status": answer["status"], "detail": answer["detail"], "raw": answer["raw"],
                      "look": clean_look(answer["value"].model_dump()) if answer["status"] == llm.OK else {}}
            kept[c["id"]] = record
            changed = True
        if record["look"]:
            looks[c["id"]] = record["look"]
    if changed:
        store.write_json(cache, kept)
    return looks, stats


def box_model(known: list[str]) -> type[BaseModel]:
    """Every visible person gets a box, then a name. Asked only for the listed characters, the model
    returns nothing for half the frames; with "someone else" allowed it boxes whoever is there."""
    who = Literal[tuple(known + [OTHER])]  # type: ignore[valid-type]
    person = create_model("BoxedPerson", __base__=_Lenient,
                          box=(conlist(int, min_length=4, max_length=4), ...), who=(who, ...))
    return create_model("FrameBoxes", __base__=_Lenient, people=(list[person], ...))


def clean_boxes(people: list[dict]) -> list[dict]:
    """Boxes as fractions of the frame, corners in order; one per character, and none without an area.
    A person the model could not name has the id None."""
    boxes: list[dict] = []
    for person in people:
        x1, y1, x2, y2 = (min(1000, max(0, v)) / 1000 for v in person["box"])
        box = [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]
        who = None if person["who"] == OTHER else person["who"]
        if box[2] - box[0] < 0.005 or box[3] - box[1] < 0.005 or (who and any(b["id"] == who for b in boxes)):
            continue
        boxes.append({"id": who, "box": box})
    return boxes


def locate(run_dir: Path, cfg, prompt: tuple[str, str], scanned: dict, ask_json: Callable, log: Callable[[str], None],
           backoff: float) -> tuple[dict, dict]:
    """Where the model sees each character, per sampled frame: {frame id: [{id, box}]}. Only for the review page.

    One call per frame, apart from the scan: asked for boxes in the same breath, the scan names people worse.
    """
    stats = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "by_status": {}}
    cast = scanned["characters"]
    found: dict[str, list[dict]] = {}
    if not cast:
        return found, stats
    # The rules travel with the frame in the user message; that is the form the box experiment was run in.
    system, rules = prompt
    roster = rules + "\n\n這支影片的角色：\n" + "\n".join(f"- {c['id']}：{c['desc']}" for c in cast)
    key = hashlib.sha256(json.dumps([system, cfg.api_base, cfg.model, roster], ensure_ascii=False).encode("utf-8")).hexdigest()
    model = box_model([c["id"] for c in cast])
    for shot in scanned["shots"]:
        n = shot["shot"]
        cache = run_dir / "cast" / f"b{n:04d}.json"
        record = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else None
        if record is None or record["key"] != key:
            record = {"key": key, "frames": {}}
        todo = [fid for fid in shot.get("frames") or {} if record["frames"].get(fid, {}).get("status") != llm.OK]
        if todo:
            log(f"[cast] boxes {n}/{len(scanned['shots'])}")
        for fid in todo:
            image = run_dir / "cast" / f"s{n:04d}" / f"{fid}.jpg"
            if not image.is_file():
                continue
            # No frame label either: there is one frame, and the label alone was enough to empty the answers.
            answer = ask_json(cfg, system, roster, [("", image)], model, backoff)
            stats["calls"] += answer["attempts"]
            for name in ("prompt_tokens", "completion_tokens"):
                stats[name] += answer["usage"][name]
            boxes = clean_boxes(answer["value"].model_dump()["people"]) if answer["status"] == llm.OK else []
            record["frames"][fid] = {"status": answer["status"], "detail": answer["detail"], "raw": answer["raw"], "boxes": boxes}
        if todo:
            store.write_json(cache, record)
        for fid, frame in record["frames"].items():
            stats["by_status"][frame["status"]] = stats["by_status"].get(frame["status"], 0) + 1
            found[fid] = frame["boxes"]
    return found, stats


class _Seen(_Lenient):
    id: str
    position: str = ""


class _ReviewedShot(_Lenient):
    shot: int
    present: list[_Seen]


class _ReviewedCharacter(_Lenient):
    id: str
    desc: str
    minor: bool = False
    frame: Optional[str] = None
    # The scan's labels this character stands for; the review page uses it to relabel the model's boxes.
    origin: list[str] = []
    look: dict[str, str] = {}


class _ReviewedBox(_Lenient):
    frame: str
    box: list[float]
    model: Optional[str] = None  # the scan's label the model gave this box
    id: Optional[str] = None     # who it is, as the person left it
    wrong: bool = False          # the box is around nobody, or in the wrong place
    added: bool = False          # drawn by the person around someone the model missed


class _Review(_Lenient):
    characters: list[_ReviewedCharacter]
    shots: list[_ReviewedShot]
    boxes: list[_ReviewedBox] = []
    looked: bool = False   # saved from a page that showed the clothing fields: the person has seen them


def read_review(path: Path) -> Optional[dict]:
    """The saved review, or None when there is none yet. A file that cannot be used is an error, not a missing review."""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        return _Review.model_validate(json.loads(path.read_text(encoding="utf-8-sig"))).model_dump()
    except ValueError as exc:  # bad JSON and a wrong shape both land here
        raise ValueError(f"{path}: not a usable cast review ({str(exc).splitlines()[0]})") from exc


def apply_review(scanned: dict, review: dict) -> dict:
    """The scan with its cast and who-is-where replaced by what the person confirmed."""
    ids = [c["id"] for c in review["characters"]]
    if len(set(ids)) != len(ids) or any(i not in LABELS for i in ids):
        raise ValueError(f"cast review: character labels must be distinct letters of {LABELS}, got {ids}")
    if any(not c["desc"].strip() for c in review["characters"]):
        raise ValueError("cast review: every character needs a description")
    by_shot = {s["shot"]: s["present"] for s in review["shots"]}
    if sorted(by_shot) != [s["shot"] for s in scanned["shots"]]:
        raise ValueError("cast review: its shots are not the shots of this run; open the review page again and save")
    times = {fid: ts for s in scanned["shots"] for fid, ts in (s.get("frames") or {}).items()}
    shots = []
    for shot in scanned["shots"]:
        present = [{"id": p["id"], "position": p["position"].strip()} for p in by_shot[shot["shot"]]]
        here = [p["id"] for p in present]
        if len(set(here)) != len(here) or any(i not in ids for i in here):
            raise ValueError(f"cast review: shot {shot['shot']} names {here}, the characters are {ids}")
        shots.append({**shot, "present": present})
    characters = []
    for c in sorted(review["characters"], key=lambda c: c["id"]):
        first = next((s["shot"] for s in shots if any(p["id"] == c["id"] for p in s["present"])), None)
        frame = c["frame"] if c["frame"] in times else None
        look = clean_look(c.get("look"))
        characters.append({"id": c["id"], "desc": c["desc"].strip(), "first_shot": first, "frame": frame,
                           "time": times.get(frame), "minor": c["minor"], **({"look": look} if look else {})})
    result = {"source": "human", "characters": characters, "shots": shots}
    if review.get("boxes"):
        # Kept with the verdicts: they say how far the model's boxes can be trusted, and where each person is.
        stands_for = {label: c["id"] for c in review["characters"] for label in c.get("origin") or []}
        boxes = [b for b in review["boxes"] if b["wrong"] or b["id"] is None or b["id"] in ids]
        result["boxes"] = boxes
        asked = [b for b in boxes if not b.get("added")]
        result["box_review"] = {
            "total": len(asked),
            "wrong": sum(b["wrong"] for b in asked),
            "renamed": sum(not b["wrong"] and b["id"] != stands_for.get(b["model"]) for b in asked),
            "added": len(boxes) - len(asked),
        }
    return result


def _where(box: list[float]) -> str:
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    across = "左側" if x < 1 / 3 else "中央" if x < 2 / 3 else "右側"
    down = "上方" if y < 1 / 3 else "中間高度" if y < 2 / 3 else "下方"
    return f"畫面{across}、{down}，約佔畫面寬 {round(100 * (box[2] - box[0]))}%、高 {round(100 * (box[3] - box[1]))}%"


def confirmed_places(reviewed: dict) -> dict[int, dict[str, list[str]]]:
    """Where a person confirmed each character to be, per shot: {shot: {id: ["4.76s 畫面右側、…", ...]}}.

    Only boxes a person stands behind: the model's that were left or renamed, and the ones drawn by hand.
    """
    places: dict[int, dict[str, list[str]]] = {}
    for shot in reviewed["shots"]:
        times = shot.get("frames") or {}
        here = {p["id"] for p in shot["present"]}
        for box in reviewed.get("boxes") or []:
            if box["frame"] in times and not box["wrong"] and box["id"] in here:
                places.setdefault(shot["shot"], {}).setdefault(box["id"], []).append(
                    (times[box["frame"]], f"{times[box['frame']]:.2f}s {_where(box['box'])}"))
    return {shot: {who: [text for _, text in sorted(seen)] for who, seen in by.items()} for shot, by in places.items()}
