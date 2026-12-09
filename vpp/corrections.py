"""Descriptions rewritten from the description review, for the stages that write from the observation.

The observation itself is left as the model wrote it: it is what was scored and reviewed. Here the
reviewer's comment on a description judged partial or wrong is used to rewrite that description, and
cards, narrative and review are given the rewritten one. What was changed is written next to the run.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Callable, Optional

from pydantic import BaseModel, ConfigDict, Field

from . import humanreview, llm, store
from .config import PipelineConfig
from .scoring import _LABEL, relabel

FILE = "corrections.json"
_PROMPT = Path(__file__).parent / "prompts" / "correct.md"
KEYFRAME_NOTE = "（這個節拍的描述已依人工覆核更正，模型對這一格的說明不再採用）"


class Corrected(BaseModel):
    model_config = ConfigDict(extra="ignore")
    desc: str = Field(min_length=1)


def _labels(text: str) -> list[str]:
    return [m.group(1) for m in _LABEL.finditer(text)]


def matches(observation: dict, reviews: humanreview.ReviewFile) -> list[dict]:
    """The judged review entries that are about a description of this observation, one per beat.

    A review may show the descriptions under the annotation's character labels; such an entry is the
    same text with other letters, and its comment is put back into the run's labels.
    """
    found = []
    for n, beat in enumerate(observation.get("beats", []), 1):
        for entry in reviews.entries:
            if entry.verdict is None or abs(entry.pred_start - beat["start"]) > 0.01:
                continue
            if _LABEL.sub("?", entry.pred_desc) != _LABEL.sub("?", beat["desc"]):
                continue
            back = dict(zip(_labels(entry.pred_desc), _labels(beat["desc"])))
            if len(set(back.values())) != len(back):
                continue
            comment = relabel(entry.comment.strip(), back) if any(a != b for a, b in back.items()) else entry.comment.strip()
            found.append({"beat": n, "start": beat["start"], "end": beat["end"], "original": beat["desc"],
                          "verdict": entry.verdict, "errors": list(entry.errors), "comment": comment})
            break
    return found


def digest(observation: dict, reviews: humanreview.ReviewFile) -> str:
    """Changes when a verdict or a comment on one of this observation's descriptions changes."""
    return hashlib.sha256(json.dumps(matches(observation, reviews), sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _request(item: dict, observation: dict) -> str:
    lines = ["角色："]
    lines += [f"- {c['id']}：{c['desc']}" for c in observation.get("characters", [])] or ["- unknown"]
    lines += ["", f"時間：{item['start']:.2f}s–{item['end']:.2f}s", f"模型的原描述：{item['original']}", "",
              f"判定：{item['verdict']}"]
    if item["errors"]:
        lines.append(f"錯誤類型：{', '.join(item['errors'])}")
    lines.append(f"覆核者的更正：{item['comment']}")
    return "\n".join(lines)


def update(run_dir: Path, reviews_path: Path, cfg: PipelineConfig, log: Callable[[str], None] = print,
           backoff: float = 2.0) -> dict:
    """Rewrite the descriptions the review corrected; kept ones are not asked for again. Returns the record."""
    from .pipeline import ask_json  # the pipeline imports the stages; this one is only needed here

    run_dir = Path(run_dir)
    observation = json.loads((run_dir / "observation.json").read_text(encoding="utf-8"))
    reviews = humanreview.load(Path(reviews_path), observation["video"])
    model_cfg = cfg.cards.llm or cfg.llm
    system = _PROMPT.read_text(encoding="utf-8").strip()
    earlier = {r["key"]: r for r in (_read(run_dir) or {}).get("beats", []) if r.get("status") == llm.OK}
    records = []
    for item in matches(observation, reviews):
        if item["verdict"] == "correct":
            records.append({**item, "status": "CONFIRMED"})
            continue
        if not item["comment"]:
            # Judged not right, with nothing said about what is right: there is nothing to rewrite it from.
            records.append({**item, "status": "UNCORRECTED"})
            continue
        key = hashlib.sha256(json.dumps([system, model_cfg.api_base, model_cfg.model, item], sort_keys=True,
                                        ensure_ascii=False).encode("utf-8")).hexdigest()
        record = earlier.get(key)
        if record is None:
            log(f"[correct] beat {item['beat']} {item['start']:.1f}s-{item['end']:.1f}s")
            answer = ask_json(model_cfg, system, _request(item, observation), [], Corrected, backoff)
            record = {**item, "key": key, "status": answer["status"], "detail": answer["detail"],
                      "corrected": answer["value"].desc.strip() if answer["status"] == llm.OK else None}
        records.append({**record, "beat": item["beat"]})
    result = {"digest": digest(observation, reviews), "reviews": str(Path(reviews_path).resolve()), "beats": records}
    store.write_json(run_dir / FILE, result)
    store.write_text(run_dir / "corrections.md", _render(observation["video"], records))
    by_status: dict[str, int] = {}
    for record in records:
        by_status[record["status"]] = by_status.get(record["status"], 0) + 1
    log(f"[correct] {by_status or 'no reviewed description in this observation'}")
    return result


def _read(run_dir: Path) -> Optional[dict]:
    try:
        return json.loads((Path(run_dir) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def summary(run_dir: Path) -> Optional[dict]:
    """How many descriptions of the run were rewritten, confirmed, or judged not right and left as they were."""
    data = _read(run_dir)
    if data is None:
        return None
    count = lambda status: sum(r["status"] == status for r in data["beats"])  # noqa: E731
    failed = sum(r["status"] not in (llm.OK, "CONFIRMED", "UNCORRECTED") for r in data["beats"])
    return {"digest": data.get("digest"), "corrected": count(llm.OK), "confirmed": count("CONFIRMED"),
            "uncorrected": count("UNCORRECTED") + failed}


def overlay(run_dir: Path, observation: dict) -> dict:
    """The observation as the later stages are to read it: reviewed beats carry the verdict, corrected ones the rewritten text.

    A record about another text than the beat has now (the observation was run again) is not applied.
    """
    data = _read(run_dir)
    if data is None:
        return observation
    by_beat = {r["beat"]: r for r in data["beats"]}
    beats = []
    for n, beat in enumerate(observation.get("beats", []), 1):
        record = by_beat.get(n)
        if record is None or record["original"] != beat["desc"]:
            beats.append(beat)
            continue
        beat = {**beat, "review": {"verdict": record["verdict"], "status": record["status"], "comment": record["comment"]}}
        if record["status"] == llm.OK:
            # What the model said of each frame belongs to the description that was judged not right.
            beat.update(desc=record["corrected"], desc_model=record["original"],
                        keyframes=[{**k, "desc": KEYFRAME_NOTE} for k in beat["keyframes"]])
        beats.append(beat)
    return {**observation, "beats": beats}


def review_line(beat: dict) -> Optional[str]:
    """What a reader of a card or the narrative is told about where the beat's description comes from."""
    review = beat.get("review")
    if review is None:
        return None
    if review["status"] == llm.OK:
        return "描述已依人工覆核的更正改寫（不是模型的原描述）"
    if review["status"] == "CONFIRMED":
        return "描述經人工覆核判定為正確"
    return f"描述經人工覆核判定為{'部分正確' if review['verdict'] == 'partial' else '錯誤'}，沒有可用的更正，內容未修正"


def _render(video: str, records: list[dict]) -> str:
    cell = lambda t: str(t or "-").replace("|", "\\|").replace("\n", " ")  # noqa: E731
    state = {llm.OK: "已改寫", "CONFIRMED": "判定正確，沿用", "UNCORRECTED": "沒有更正可用，未修正"}
    out = [f"# 人工更正的描述：{video}", "",
           "描述覆核中判定為部分正確或錯誤、且寫了更正的描述，依更正改寫後交給生成卡、短文與一致性審查使用。",
           "觀察報告與評分用的仍是模型的原描述。", ""]
    if not records:
        return "\n".join(out + ["這次觀察的描述還沒有經過描述覆核。", ""])
    for r in records:
        out += [f"## Beat {r['beat']:03d}：{r['start']:.2f}s – {r['end']:.2f}s", "",
                "| 項目 | 內容 |", "|---|---|",
                f"| 判定 | {r['verdict']}" + (f"（{', '.join(r['errors'])}）" if r["errors"] else "") + " |",
                f"| 處理 | {state.get(r['status'], '改寫失敗（' + r['status'] + '），未修正')} |",
                f"| 模型的原描述 | {cell(r['original'])} |",
                f"| 覆核者的更正 | {cell(r['comment'])} |"]
        if r["status"] == llm.OK:
            out.append(f"| 改寫後的描述 | {cell(r['corrected'])} |")
        out.append("")
    return "\n".join(out)
