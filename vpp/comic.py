"""Comic feasibility experiment: can the video pipeline's pieces read comic pages? See docs/experiments/COMIC_FEASIBILITY.md.

Read-only beside the video pipeline: it writes nothing into run directories and changes no fingerprint.
Four questions, each answered by a person in judgments.yaml, never by this code:
H1 panels and their reading order, H2 the unchanged cast scan across panels, H3 RTMO on drawn people,
H4 performance turns across panels, with what is drawn kept apart from what is inferred between panels.
"""
from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
from typing import Callable, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, conlist, create_model, field_validator, model_validator

from . import cast as castscan
from . import llm, pose, store
from .pipeline import PROMPT_DIR, ask_json

DIRECTIONS = {"rtl": "右到左", "ltr": "左到右"}
PANEL_SOURCES = ("cv", "vlm", "whole")
WHOLE = [0.0, 0.0, 1.0, 1.0]
WHITE = 235          # grey level from which a pixel counts as paper (gutter)
MIN_PANEL = 0.02     # of the page's area: anything smaller is a speck, not a panel
MIN_SIDE = 0.02      # of the page's side: a model box thinner than this is dropped
SAME_ROW = 0.5       # vertical overlap, of the shorter height, for two panels to share a row
PAGE_WIDTH = 1024    # pages are shown to the model at most this wide for panel finding
POSE_SIZE = 640
SKELETON = [(5, 7), (7, 9), (6, 8), (8, 10), (5, 6), (5, 11), (6, 12), (11, 12), (11, 13), (13, 15), (12, 14),
            (14, 16), (0, 1), (0, 2), (1, 3), (2, 4)]

# Verdicts a person may give, and the thresholds proposed in the spec (to be confirmed by the user).
VERDICTS = {
    "panels": {"verdict": ("ok", "wrong_count", "wrong_box", "wrong_order")},
    "cast": {"verdict": ("ok", "wrong")},
    "pose": {"verdict": ("ok", "partial", "wrong", "no_people")},
    "beats": {"verdict": ("ok", "partial", "wrong"), "separated": ("yes", "no")},
}
THRESHOLDS = {"H1": 0.8, "H2": 0.8, "H3": 0.7, "H4a": 0.6, "H4b": 0.9}
PASS, FAIL, INCOMPLETE = "PASS", "FAIL", "INCOMPLETE"


class ComicError(ValueError):
    """The experiment cannot run as asked; the message says why."""


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


# --- images -----------------------------------------------------------------------------------------------------

def _cv2():
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise ComicError(f'{exc.name} is not installed; run: pip install -e ".[camera]"') from exc
    return cv2, np


def read_image(path: Path):
    """BGR pixels. Read through bytes so that non-ASCII paths work on Windows too."""
    cv2, np = _cv2()
    path = Path(path)
    if not path.is_file():
        raise ComicError(f"image not found: {path}")
    image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ComicError(f"not an image OpenCV can read: {path}")
    return image


def write_image(image, path: Path, max_width: Optional[int] = None) -> Path:
    cv2, _ = _cv2()
    h, w = image.shape[:2]
    if max_width and w > max_width:
        image = cv2.resize(image, (max_width, max(1, round(h * max_width / w))), interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(Path(path).suffix or ".jpg", image)
    if not ok:
        raise ComicError(f"could not encode {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.tobytes())
    return path


def crop(image, box: list[float]):
    h, w = image.shape[:2]
    x1, y1 = min(w - 1, int(box[0] * w)), min(h - 1, int(box[1] * h))
    x2, y2 = max(x1 + 1, round(box[2] * w)), max(y1 + 1, round(box[3] * h))
    return image[y1:y2, x1:x2]


# --- H1: panels -------------------------------------------------------------------------------------------------

def reading_order(boxes: list[list[float]], direction: str) -> list[list[float]]:
    """Rows top to bottom; two panels share a row when they overlap by more than half the shorter height."""
    rows: list[dict] = []
    for box in sorted(boxes, key=lambda b: (b[1], b[0])):
        for row in rows:
            overlap = min(row["bottom"], box[3]) - max(row["top"], box[1])
            if overlap > SAME_ROW * min(box[3] - box[1], row["bottom"] - row["top"]):
                row["boxes"].append(box)
                row["top"], row["bottom"] = min(row["top"], box[1]), max(row["bottom"], box[3])
                break
        else:
            rows.append({"top": box[1], "bottom": box[3], "boxes": [box]})
    ordered = []
    for row in sorted(rows, key=lambda r: r["top"]):
        ordered += sorted(row["boxes"], key=lambda b: (b[0] + b[2]) / 2, reverse=direction == "rtl")
    return ordered


def cv_panels(image, direction: str) -> list[list[float]]:
    """Panels as the regions between light gutters, in reading order. No gutter found: the page is one panel."""
    cv2, np = _cv2()
    h, w = image.shape[:2]
    mask = (cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) < WHITE).astype(np.uint8) * 255
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    for contour in contours:
        x, y, bw, bh = cv2.boundingRect(contour)
        if bw * bh >= MIN_PANEL * w * h:
            boxes.append([round(x / w, 4), round(y / h, 4), round((x + bw) / w, 4), round((y + bh) / h, 4)])
    return reading_order(boxes, direction) if boxes else [list(WHOLE)]


def clean_boxes(raw: list[list[float]]) -> list[list[float]]:
    """Model boxes on 0-1000 to 0-1, clipped; boxes turned inside out or thinner than MIN_SIDE are dropped."""
    out = []
    for box in raw:
        x1, y1, x2, y2 = (min(1.0, max(0.0, v / 1000)) for v in box)
        if x2 - x1 >= MIN_SIDE and y2 - y1 >= MIN_SIDE:
            out.append([round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)])
    return out


class _Panel(_Lenient):
    box: conlist(float, min_length=4, max_length=4)


class PanelAnswer(_Lenient):
    count: int
    panels: list[_Panel]


def panel_id(page: int, n: int) -> str:
    if not (1 <= page <= 99 and 1 <= n <= 99):
        raise ComicError(f"page {page}, panel {n}: the experiment takes at most 99 pages of at most 99 panels")
    return f"C{page:02d}{n:02d}"


# --- H4: the answer shape ---------------------------------------------------------------------------------------

def observe_model(ids: list[str]) -> type[BaseModel]:
    """Beats may name only the panels sent (not the context panel) and must run forwards."""
    panel = Literal[tuple(ids)]  # type: ignore[valid-type]
    seen = create_model("ComicSeen", __base__=_Lenient, panel=(panel, ...), desc=(str, ...))

    def _label(cls, value):
        return value.strip().upper() if isinstance(value, str) and value.strip() else None

    def _forwards(self):
        if ids.index(self.start_panel) > ids.index(self.end_panel):
            raise ValueError(f"start_panel {self.start_panel} comes after end_panel {self.end_panel}")
        return self

    beat = create_model(
        "ComicBeat", __base__=_Lenient,
        __validators__={"label": field_validator("initiator", mode="before")(_label),
                        "forwards": model_validator(mode="after")(_forwards)},
        # All required: with structured output, a field that may be left out is left out.
        start_panel=(panel, ...), end_panel=(panel, ...), initiator=(Optional[str], ...),
        observed=(list[seen], ...), between=(str, ...), desc=(str, ...),
    )
    return create_model("ComicPage", __base__=_Lenient, beats=(list[beat], ...), summary=(str, ...))


# --- prompts and model calls ------------------------------------------------------------------------------------

def load_prompts(mode: str) -> dict[str, str]:
    read = lambda rel: (PROMPT_DIR / rel).read_text(encoding="utf-8").strip()  # noqa: E731
    prompts = {
        "panels": read("comic_panels.md"),
        # As in the video pipeline: the cast scan goes without the mode text, the observation with it.
        "cast": read("cast.md"),
        "observe": read(f"modes/{mode}.md") + "\n\n" + read("comic_observe.md"),
    }
    prompts["sha"] = hashlib.sha256(json.dumps(prompts, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return prompts


def _stats() -> dict:
    return {"calls": 0, "by_status": {}}


def _ask(out: Path, name: str, cfg, system: str, text: str, images: list[tuple[str, Path]], model_cls,
         backoff: float, stats: dict, ask: Callable):
    """One checkpointed question: reused while the prompt, model, text and images are the same and it succeeded."""
    key = hashlib.sha256(json.dumps([
        system, text, cfg.api_base, cfg.model, cfg.temperature, model_cls.model_json_schema(),
        [[label, store.sha256_file(path)] for label, path in images]], ensure_ascii=False, sort_keys=True,
    ).encode("utf-8")).hexdigest()
    cache = out / "checkpoints" / f"{name}.json"
    record = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else None
    if record is None or record.get("key") != key or record.get("status") != llm.OK:
        answer = ask(cfg, system, text, images, model_cls, backoff)
        stats["calls"] += answer["attempts"]
        record = {"key": key, "status": answer["status"], "detail": answer["detail"], "raw": answer["raw"],
                  "value": answer["value"].model_dump() if answer["status"] == llm.OK else None}
        store.write_json(cache, record)
    stats["by_status"][record["status"]] = stats["by_status"].get(record["status"], 0) + 1
    return record["status"], (model_cls.model_validate(record["value"]) if record["status"] == llm.OK else None)


# --- H3: pose ---------------------------------------------------------------------------------------------------

def _pose_people(image, detector: Callable, joint: float) -> list[dict]:
    """Everyone RTMO finds in one panel, letterboxed into 640x640 from the top-left as in pose._decode."""
    cv2, np = _cv2()
    h, w = image.shape[:2]
    scale = POSE_SIZE / max(w, h)
    sw, sh = max(2, round(w * scale)), max(2, round(h * scale))
    frame = np.full((POSE_SIZE, POSE_SIZE, 3), 0x72, np.uint8)
    frame[:sh, :sw] = cv2.resize(image, (sw, sh), interpolation=cv2.INTER_AREA)
    found: list[dict] = []
    for box, joints in sorted(detector(frame), key=lambda d: -(d[0][2] - d[0][0]) * (d[0][3] - d[0][1])):
        box = [round(min(1.0, max(0.0, v / d)), 4) for v, d in zip(box, (sw, sh, sw, sh))]
        if box[2] - box[0] < 0.01 or box[3] - box[1] < 0.01 or any(pose.iou(box, p["box"]) > 0.6 for p in found):
            continue
        points = [[round(x / sw, 4), round(y / sh, 4), round(s, 2)] for x, y, s in joints]
        found.append({"box": box, "joints": points, "sure_joints": sum(s >= joint for _, _, s in points)})
    return found


def _draw_pose(image, people: list[dict], joint: float):
    cv2, _ = _cv2()
    canvas = image.copy()
    h, w = canvas.shape[:2]
    thick = max(1, round(max(w, h) / 300))
    for person in people:
        b = person["box"]
        cv2.rectangle(canvas, (int(b[0] * w), int(b[1] * h)), (int(b[2] * w), int(b[3] * h)), (0, 200, 255), thick)
        pts = [(int(x * w), int(y * h), s) for x, y, s in person["joints"]]
        for a, c in SKELETON:
            if pts[a][2] >= joint and pts[c][2] >= joint:
                cv2.line(canvas, pts[a][:2], pts[c][:2], (0, 255, 0), thick)
        for x, y, s in pts:
            if s >= joint:
                cv2.circle(canvas, (x, y), thick + 1, (0, 0, 255), -1)
    return canvas


def _draw_panels(image, boxes: list[list[float]], colour: tuple[int, int, int]):
    cv2, _ = _cv2()
    canvas = image.copy()
    h, w = canvas.shape[:2]
    thick = max(2, round(max(w, h) / 250))
    for n, b in enumerate(boxes, 1):
        x1, y1 = int(b[0] * w), int(b[1] * h)
        cv2.rectangle(canvas, (x1, y1), (int(b[2] * w), int(b[3] * h)), colour, thick)
        cv2.putText(canvas, str(n), (x1 + 3 * thick, y1 + 14 * thick), cv2.FONT_HERSHEY_SIMPLEX, thick / 2, colour, thick)
    return canvas


# --- the run ----------------------------------------------------------------------------------------------------

def _identity(direction: str, panels: str, shas: list[str], cfg, prompts: dict) -> dict:
    return {"direction": direction, "panels_from": panels, "images": shas, "model": cfg.llm.model,
            "prompt_mode": cfg.prompt_mode, "prompt_sha": prompts["sha"]}


def _cast_text(page: int, n: int, pid: str, cast: list[dict]) -> str:
    lines = [f"## 第 {page} 頁第 {n} 格（{pid}）", ""]
    if cast:
        lines.append("到目前為止，這本漫畫已經出現過這些角色：")
        lines += [f"- {c['id']}：{c['desc']}" for c in cast]
    else:
        lines.append("這是第一個有人出現的格，還沒有已知的角色。")
    return "\n".join(lines)


def _observe_text(page: int, ids: list[str], direction: str, cast: list[dict], present: dict) -> str:
    lines = [f"## 第 {page} 頁：{'、'.join(ids)}，閱讀方向：{DIRECTIONS[direction]}", "", "已經認出的角色："]
    lines += [f"- {c['id']}：{c['desc']}" for c in cast] or ["（還沒有認出任何角色）"]
    lines += ["", "各格中認出的角色："]
    lines += [f"- {pid}：{'、'.join(present.get(pid) or []) or '沒有認出的角色'}" for pid in ids]
    return "\n".join(lines)


def run(images: list[Path], cfg, out: Path, direction: str, panels: str = "cv", skip_pose: bool = False,
        log: Callable[[str], None] = print, backoff: float = 2.0, detector: Optional[Callable] = None,
        ask: Callable = ask_json) -> dict:
    if direction not in DIRECTIONS:
        raise ComicError(f"--direction must be one of {', '.join(DIRECTIONS)}")
    if panels not in PANEL_SOURCES:
        raise ComicError(f"--panels must be one of {', '.join(PANEL_SOURCES)}")
    if not images:
        raise ComicError("no images given")
    out = Path(out)
    prompts = load_prompts(cfg.prompt_mode)
    paths = [Path(p) for p in images]
    pixels = [read_image(p) for p in paths]
    shas = [store.sha256_file(p) for p in paths]
    identity = _identity(direction, panels, shas, cfg, prompts)
    previous = out / "experiment.json"
    if previous.is_file():
        before = json.loads(previous.read_text(encoding="utf-8"))
        changed = [k for k, v in identity.items() if before.get(k) != v]
        if changed:
            raise ComicError(f"{out} holds an experiment on other pages or settings ({', '.join(changed)}); "
                             "its judgments would not fit: use another --out")
    calls = {"panels": _stats(), "cast": _stats(), "observe": _stats()}

    # H1: both ways of finding panels, on every page, so that both can be judged.
    pages, all_panels = [], []
    for n, (path, image, sha) in enumerate(zip(paths, pixels, shas), 1):
        h, w = image.shape[:2]
        page_image = write_image(image, out / "pages" / f"p{n:02d}.jpg", PAGE_WIDTH)
        log(f"[panels] page {n}/{len(paths)} {path.name}")
        found_cv = cv_panels(image, direction)
        status, answer = _ask(out, f"panels-p{n:02d}", cfg.llm, prompts["panels"],
                              f"閱讀方向：{DIRECTIONS[direction]}", [(f"[第 {n} 頁]", page_image)], PanelAnswer,
                              backoff, calls["panels"], ask)
        found_vlm = clean_boxes([p.box for p in answer.panels]) if answer else []
        write_image(_draw_panels(image, found_cv, (0, 0, 230)), out / "overlays" / f"p{n:02d}-cv.jpg", PAGE_WIDTH)
        write_image(_draw_panels(image, found_vlm, (230, 90, 0)), out / "overlays" / f"p{n:02d}-vlm.jpg", PAGE_WIDTH)
        used = {"cv": found_cv, "vlm": found_vlm, "whole": [list(WHOLE)]}[panels]
        fallback = not used
        used = used or [list(WHOLE)]
        record = {"n": n, "file": path.name, "sha256": sha, "size": [w, h], "image": f"pages/p{n:02d}.jpg",
                  "panels": {"cv": found_cv, "vlm": found_vlm}, "vlm_status": status, "fallback_to_whole": fallback,
                  "used": []}
        for k, box in enumerate(used, 1):
            pid = panel_id(n, k)
            piece = crop(image, box)
            write_image(piece, out / "panels" / f"{pid}.jpg", cfg.sampling.vlm_image_max_width)
            record["used"].append(pid)
            all_panels.append({"id": pid, "page": n, "order": k, "box": box, "image": f"panels/{pid}.jpg",
                               "_pixels": piece})
        pages.append(record)

    # H2: the video pipeline's cast scan, unchanged, panel by panel in reading order.
    cast: list[dict] = []
    for i, p in enumerate(all_panels, 1):
        log(f"[cast] {i}/{len(all_panels)} {p['id']}")
        status, answer = _ask(out, f"cast-{p['id']}", cfg.llm, prompts["cast"],
                              _cast_text(p["page"], p["order"], p["id"], cast), [(f"[{p['id']}]", out / p["image"])],
                              castscan.answer_model([c["id"] for c in cast]), backoff, calls["cast"], ask)
        p["cast_status"] = status
        p["present"] = None
        if answer is not None:
            p["present"], p["unlabelled"] = castscan.absorb(cast, i, answer.model_dump()["people"], {p["id"]: float(i)})
    castscan.mark_minor(cast, all_panels)

    # H3: RTMO on every panel, at the panel's full resolution.
    pose_state = {"status": "skipped", "detail": "--skip-pose"}
    if not skip_pose:
        try:
            detector = detector or pose.load_detector(cfg.pose.model, cfg.pose.person)
            pose_state = {"status": "ok", "detail": f"{cfg.pose.model} (person {cfg.pose.person}, joint {cfg.pose.joint})"}
        except pose.PoseUnavailable as exc:
            pose_state = {"status": "skipped", "detail": str(exc)}
            log(f"[pose] skipped: {exc}")
    for p in all_panels:
        p["pose"] = None
        if pose_state["status"] == "ok":
            people = _pose_people(p["_pixels"], detector, cfg.pose.joint)
            p["pose"] = {"people": people, "image": f"overlays/{p['id']}-pose.jpg"}
            write_image(_draw_pose(p["_pixels"], people, cfg.pose.joint), out / p["pose"]["image"],
                        max(cfg.sampling.vlm_image_max_width, 512))

    # H4: turns across panels, page by page, in batches that fit one call, each with the panel before as context.
    present = {p["id"]: [x["id"] for x in p["present"]] if p["present"] else [] for p in all_panels}
    size = max(1, cfg.llm.max_frames_per_call - 1)
    beats, batches = [], []
    for record in pages:
        ids = record["used"]
        count = 0
        for b, start in enumerate(range(0, len(ids), size), 1):
            chunk = ids[start:start + size]
            at = next(i for i, p in enumerate(all_panels) if p["id"] == chunk[0])
            context = all_panels[at - 1]["id"] if at > 0 else None
            shown = ([(f"[{context} | 銜接用]", out / "panels" / f"{context}.jpg")] if context else [])
            shown += [(f"[{pid}]", out / "panels" / f"{pid}.jpg") for pid in chunk]
            log(f"[observe] page {record['n']} batch {b}")
            status, answer = _ask(out, f"observe-p{record['n']:02d}-{b}", cfg.llm, prompts["observe"],
                                  _observe_text(record["n"], chunk, direction, cast, present), shown,
                                  observe_model(chunk), backoff, calls["observe"], ask)
            batches.append({"page": record["n"], "batch": b, "panels": chunk, "context": context, "status": status,
                            "summary": answer.summary if answer else ""})
            for beat in answer.beats if answer else []:
                count += 1
                beats.append({"id": f"p{record['n']:02d}-b{count:02d}", "page": record["n"], **beat.model_dump()})

    for p in all_panels:
        p.pop("_pixels")
    result = {"experiment": "comic-feasibility", "version": 1, **identity, "api_base": cfg.llm.api_base,
              "pages": pages, "panels": all_panels, "cast": {"characters": cast}, "pose": pose_state,
              "beats": beats, "observe": batches, "calls": calls}
    _merge_judgments(out, result)
    store.write_json(previous, result)
    store.write_text(out / "report.html", render(result))
    log(f"[done] {out / 'report.html'}; judge in {out / 'judgments.yaml'}, then: vpp experiment comic-score {out}")
    return result


# --- what a person judges ---------------------------------------------------------------------------------------

JUDGMENTS_HEADER = """\
# 漫畫可行性實驗的判定表。對照 report.html 逐筆填 verdict（beats 另填 separated），note 可留空。
# panels.verdict : ok / wrong_count（格數不對）/ wrong_box（框歪或切到內容）/ wrong_order（順序不對）
# cast.verdict   : ok（每個人都標對、沒有多或少）/ wrong
# pose.verdict   : ok（每個人骨架大致對）/ partial（有人或部分關節對）/ wrong / no_people（這格沒有人）
# beats.verdict  : ok / partial / wrong（對照畫面，轉折與動作描述是否正確）
# beats.separated: yes（observed 與 desc 只寫畫出來的，推測只出現在 between）/ no
# 重跑實驗時，已填的判定會保留。
"""


def _template(result: dict) -> dict[str, list[dict]]:
    sections: dict[str, list[dict]] = {"panels": [], "cast": [], "pose": [], "beats": []}
    for page in result["pages"]:
        for method in ("cv", "vlm"):
            sections["panels"].append({"page": page["n"], "method": method, "found": len(page["panels"][method]),
                                       "verdict": "", "note": ""})
    for p in result["panels"]:
        said = "、".join(x["id"] for x in p["present"]) if p["present"] else ("（沒有認出人）" if p["present"] == [] else "（失敗）")
        sections["cast"].append({"panel": p["id"], "model_said": said, "verdict": "", "note": ""})
        if p["pose"] is not None:
            sections["pose"].append({"panel": p["id"], "people_found": len(p["pose"]["people"]), "verdict": "", "note": ""})
    for beat in result["beats"]:
        sections["beats"].append({"beat": beat["id"], "panels": f"{beat['start_panel']}–{beat['end_panel']}",
                                  "verdict": "", "separated": "", "note": ""})
    return sections


def _key(section: str, item: dict):
    return (item["page"], item["method"]) if section == "panels" else item.get("panel") or item.get("beat")


def _merge_judgments(out: Path, result: dict) -> None:
    """Write the template, keeping every verdict already given. Refuses to drop an item already judged."""
    path = out / "judgments.yaml"
    old = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}
    new = _template(result)
    for section, items in new.items():
        kept = {_key(section, item): item for item in old.get(section) or []}
        keys = {_key(section, item) for item in items}
        lost = [k for k, item in kept.items() if k not in keys and any(item.get(f) for f in VERDICTS[section])]
        if lost:
            raise ComicError(f"judgments.yaml has judged {section} items this run no longer has ({lost}); "
                             "move the file away or use another --out")
        for item in items:
            before = kept.get(_key(section, item)) or {}
            for field in (*VERDICTS[section], "note"):
                if before.get(field):
                    item[field] = before[field]
    store.write_text(path, JUDGMENTS_HEADER + yaml.safe_dump(new, allow_unicode=True, sort_keys=False))


def score(out: Path) -> tuple[str, str]:
    """PASS / FAIL / INCOMPLETE from the person's judgments alone; also written to score.md."""
    out = Path(out)
    result = json.loads((out / "experiment.json").read_text(encoding="utf-8"))
    judged = yaml.safe_load((out / "judgments.yaml").read_text(encoding="utf-8")) or {}
    problems = []
    for section, fields in VERDICTS.items():
        for item in judged.get(section) or []:
            for field, allowed in fields.items():
                value = item.get(field)
                if value in ("", None):
                    problems.append(f"{section} {_key(section, item)}：{field} 未判定")
                elif value not in allowed:
                    problems.append(f"{section} {_key(section, item)}：{field} 的值 {value!r} 不是 {'/'.join(allowed)} 之一")

    def ratio(items: list[dict], field: str, good: tuple[str, ...], skip: tuple[str, ...] = ()):
        counted = [i for i in items if i.get(field) not in skip]
        hits = sum(i.get(field) in good for i in counted)
        return hits, len(counted)

    def verdict(name: str, hits: int, total: int) -> tuple[str, str]:
        if total == 0:
            return "N/A", "沒有可判定的項目"
        rate = hits / total
        return (PASS if rate >= THRESHOLDS[name] else FAIL), f"{hits}/{total} = {rate:.0%}"

    rows = []
    panels = judged.get("panels") or []
    per_method = {m: ratio([i for i in panels if i["method"] == m], "verdict", ("ok",)) for m in ("cv", "vlm")}
    outcomes = {m: verdict("H1", *per_method[m]) for m in per_method}
    h1 = PASS if any(o[0] == PASS for o in outcomes.values()) else FAIL
    rows.append(("H1", "分格與閱讀順序（任一方法）", "；".join(f"{m} {outcomes[m][1]}" for m in outcomes), h1))
    rows.append(("H2", "角色掃描跨格一致", *verdict("H2", *ratio(judged.get("cast") or [], "verdict", ("ok",)))[::-1]))
    if result["pose"]["status"] != "ok":
        rows.append(("H3", "姿態（不擋）", f"沒有執行：{result['pose']['detail']}", "SKIPPED"))
    else:
        rows.append(("H3", "姿態（不擋）",
                     *verdict("H3", *ratio(judged.get("pose") or [], "verdict", ("ok", "partial"), ("no_people",)))[::-1]))
    beats = judged.get("beats") or []
    h4a = verdict("H4a", *ratio(beats, "verdict", ("ok",)))
    h4b = verdict("H4b", *ratio(beats, "separated", ("yes",)))
    rows.append(("H4a", "跨格轉折描述正確", h4a[1], h4a[0] if beats else FAIL))
    rows.append(("H4b", "觀察與推測分開", h4b[1], h4b[0] if beats else FAIL))
    status = {r[0]: r[3] for r in rows}
    overall = INCOMPLETE if problems else (PASS if all(status[k] == PASS for k in ("H1", "H2", "H4a", "H4b")) else FAIL)

    lines = [f"# 漫畫可行性實驗：{overall}", "",
             f"模型 `{result['model']}`，提示詞 `{result['prompt_sha'][:12]}`，閱讀方向 {result['direction']}，"
             f"後續步驟使用的分格 {result['panels_from']}，{len(result['pages'])} 頁、{len(result['panels'])} 格、"
             f"{len(result['beats'])} 個 beat。", "",
             "| 代號 | 問題 | 結果 | 門檻 | 判定 |", "|---|---|---|---|---|"]
    for name, question, detail, outcome in rows:
        lines.append(f"| {name} | {question} | {detail} | ≥ {THRESHOLDS[name]:.0%} | {outcome} |")
    lines += ["", "決策規則：H1、H2、H4a、H4b 都 PASS 才算通過；H3 只決定漫畫流程要不要接姿態，不擋。",
              "樣本少時，比例只能當方向參考。"]
    if not beats:
        lines.append("沒有任何 beat：H4 無法判定，記為 FAIL。")
    if problems:
        lines += ["", f"## 未完成（{len(problems)} 筆）", ""] + [f"- {p}" for p in problems]
    text = "\n".join(lines) + "\n"
    store.write_text(out / "score.md", text)
    return overall, text


# --- report -----------------------------------------------------------------------------------------------------

def render(result: dict) -> str:
    e = lambda v: html.escape(str(v))  # noqa: E731  model text is untrusted
    cast = {c["id"]: c for c in result["cast"]["characters"]}
    parts = [
        "<!DOCTYPE html><html lang='zh-Hant'><head><meta charset='utf-8'><title>漫畫可行性實驗</title><style>"
        "body{font-family:sans-serif;margin:24px;max-width:1400px}img{max-width:100%;border:1px solid #ccc}"
        ".row{display:flex;gap:16px;flex-wrap:wrap}.row>div{flex:1;min-width:280px}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:4px 8px;vertical-align:top}"
        ".panel img{max-height:320px}.muted{color:#666}</style></head><body>",
        f"<h1>漫畫可行性實驗</h1><p class='muted'>模型 {e(result['model'])}；閱讀方向 {e(result['direction'])}；"
        f"後續使用的分格 {e(result['panels_from'])}；姿態 {e(result['pose']['status'])}：{e(result['pose']['detail'])}</p>",
        "<p>判定寫在同一目錄的 <code>judgments.yaml</code>，填完執行 <code>vpp experiment comic-score</code>。</p>",
        "<h2>H1 分格（紅：cv，藍：vlm；數字是閱讀順序）</h2>",
    ]
    for page in result["pages"]:
        parts.append(f"<h3>第 {page['n']} 頁：{e(page['file'])}</h3><div class='row'>"
                     f"<div><b>cv</b>（{len(page['panels']['cv'])} 格）<br><img src='overlays/p{page['n']:02d}-cv.jpg'></div>"
                     f"<div><b>vlm</b>（{len(page['panels']['vlm'])} 格，{e(page['vlm_status'])}）"
                     f"<br><img src='overlays/p{page['n']:02d}-vlm.jpg'></div></div>")
        if page["fallback_to_whole"]:
            parts.append("<p>所選的分格方法沒有找到格，後續步驟把整頁當成一格。</p>")
    parts.append("<h2>H2 角色名單（模型認的，未經人工覆核）</h2><table><tr><th>代號</th><th>外觀</th><th>首次出現</th></tr>")
    for c in cast.values():
        parts.append(f"<tr><td>{e(c['id'])}</td><td>{e(c['desc'])}</td><td>{e(c.get('frame', ''))}</td></tr>")
    parts.append("</table><h2>H2 每格的角色、H3 姿態</h2><table><tr><th>格</th><th>原圖</th><th>姿態</th><th>模型認的人</th></tr>")
    for p in result["panels"]:
        people = "<br>".join(f"<b>{e(x['id'])}</b>（{e(x['position'])}）{e(x['appearance'])}" for x in p["present"] or [])
        people = people or ("沒有認出人" if p["present"] == [] else f"失敗：{e(p['cast_status'])}")
        posed = (f"<img src='{e(p['pose']['image'])}'><br>{len(p['pose']['people'])} 人" if p["pose"] else "—")
        parts.append(f"<tr class='panel'><td>{e(p['id'])}</td><td><img src='{e(p['image'])}'></td>"
                     f"<td>{posed}</td><td>{people}</td></tr>")
    parts.append("</table><h2>H4 跨格的表演轉折</h2>")
    for batch in result["observe"]:
        parts.append(f"<p class='muted'>第 {batch['page']} 頁第 {batch['batch']} 批 {e('、'.join(batch['panels']))}"
                     f"（銜接用：{e(batch['context'] or '無')}）：{e(batch['status'])}　{e(batch['summary'])}</p>")
    for beat in result["beats"]:
        ids = [p["id"] for p in result["panels"]]
        span = ids[ids.index(beat["start_panel"]):ids.index(beat["end_panel"]) + 1]
        observed = "".join(f"<li><b>{e(o['panel'])}</b>：{e(o['desc'])}</li>" for o in beat["observed"])
        parts.append(
            f"<h3>{e(beat['id'])}：{e(beat['start_panel'])}–{e(beat['end_panel'])}，主動者 {e(beat['initiator'] or '未判斷')}</h3>"
            "<div class='row'>" + "".join(f"<div class='panel'><img src='panels/{e(pid)}.jpg'><br>{e(pid)}</div>" for pid in span)
            + f"</div><p><b>轉折</b>：{e(beat['desc'])}</p><p><b>畫出來的</b></p><ul>{observed}</ul>"
            f"<p><b>格間推測</b>：{e(beat['between'] or '（無）')}</p>")
    if not result["beats"]:
        parts.append("<p>沒有任何 beat。</p>")
    parts.append("</body></html>")
    return "\n".join(parts)
