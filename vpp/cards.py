"""Generation cards: turn each observed beat into a standalone English video prompt.

Text-only stage. It reads observation.json from a finished run and never sees frames.
"""
from __future__ import annotations

import hashlib
import json
import re
from math import gcd
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import corrections, llm, store
from .config import PipelineConfig
from .people import details_text, look_text
from .pipeline import PROMPT_DIR, ask_json

SECTIONS = [
    ("character_definition", "Character Definition"),
    ("spatial_arrangement", "Spatial Arrangement"),
    ("initial_state", "Initial State"),
    ("action_reaction_sequence", "Action-Reaction Sequence"),
    ("contact_mechanics", "Contact Mechanics"),
    ("temporal_sequence", "Temporal Sequence"),
    ("facial_performance_and_gaze", "Facial Performance and Gaze"),
    ("camera_direction", "Camera Direction"),
    ("visual_style", "Visual Style"),
    ("continuity_constraints", "Continuity Constraints"),
    ("final_state", "Final State"),
]
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_FRAME_ID = re.compile(r"F\d+")
_CROSS_REF = re.compile(
    r"previous (shot|card|clip|scene)|same as (the )?(previous|above|last)|as (described )?above|see above|同上",
    re.IGNORECASE,
)


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


class PromptSections(_Lenient):
    character_definition: str
    spatial_arrangement: str
    initial_state: str
    action_reaction_sequence: str
    contact_mechanics: str
    temporal_sequence: str
    facial_performance_and_gaze: str
    camera_direction: str
    visual_style: str
    continuity_constraints: str
    final_state: str

    @model_validator(mode="after")
    def _check(self) -> "PromptSections":
        for key, _ in SECTIONS:
            text = getattr(self, key)
            if not text.strip():
                raise ValueError(f"prompt.{key} is empty")
            if _CJK.search(text):
                raise ValueError(f"prompt.{key} is not in English")
            if _CROSS_REF.search(text):
                raise ValueError(f"prompt.{key} refers to another card or shot")
        return self


class Acceptance(_Lenient):
    check: str = Field(min_length=1)
    expected: str = Field(min_length=1)
    time_range: str = ""
    evidence: str = ""

    @field_validator("evidence", "time_range", mode="before")
    @classmethod
    def _text(cls, value):
        return value.strip() if isinstance(value, str) else ""


class Card(_Lenient):
    title: str = Field(min_length=1)
    must_preserve: list[str] = Field(min_length=1)
    allowed_changes: list[str] = []
    design_choices: list[str] = []
    suggested_strategy: Literal["T2V", "I2V", "FLF"] = "T2V"
    duration_seconds: float = Field(gt=0, le=60)
    shot_size: str = ""
    prompt: PromptSections
    audio_post: list[str] = []
    acceptance: list[Acceptance] = Field(min_length=3, max_length=5)
    failure_modes: list[str] = Field(min_length=1)
    next_variable: str = Field(min_length=1)


class CardAnswer(Card):
    """What the model must answer. Stricter than Card so that an answer G7 would fail is retried
    instead of saved; stored cards are still checked against Card, after unknown frames are dropped."""

    @model_validator(mode="after")
    def _verifiable(self) -> "CardAnswer":
        if any(not a.time_range for a in self.acceptance):
            raise ValueError("every acceptance item needs a time_range")
        if not any(_FRAME_ID.search(a.evidence.upper()) for a in self.acceptance):
            raise ValueError("at least one acceptance item needs an evidence frame ID")
        return self


def known_evidence(text: str, known: set[str]) -> tuple[str, int]:
    """Keep the frame IDs the beat really has. Returns (kept IDs, number of references dropped).

    Models sometimes list several IDs in one field ("F0074, F0080"); each is checked on its own.
    Text without any frame ID counts as one dropped reference.
    """
    ids = list(dict.fromkeys(_FRAME_ID.findall(text.upper())))
    if not ids:
        return "", 1 if text.strip() else 0
    kept = [i for i in ids if i in known]
    return ", ".join(kept), len(ids) - len(kept)


def prompt_text(prompt: dict) -> str:
    return "\n\n".join(f"{title}:\n{prompt[key].strip()}" for key, title in SECTIONS) + "\n"


def load_card_prompt(mode: str) -> str:
    read = lambda rel: (PROMPT_DIR / rel).read_text(encoding="utf-8").strip()  # noqa: E731
    return read(f"modes/{mode}.cards.md") + "\n\n" + read("cards.md")


def _aspect(width: int, height: int) -> str:
    d = gcd(width, height) or 1
    return f"{width // d}:{height // d}"


def _beat_text(beat: dict, previous: dict | None, observation: dict, source: dict) -> str:
    lines = [
        "## 來源",
        f"畫幅：{_aspect(source['width'], source['height'])}（{source['width']}x{source['height']}）",
        f"場景：{observation.get('setting') or 'unknown'}",
        f"音訊狀態：{source['audio_status']}",
        "",
        "## 角色",
    ]
    for c in observation.get("characters", []):
        lines.append(f"- {c['id']}：{c['desc']}")
        if look_text(c.get("look")):
            lines.append(f"  服裝與外觀：{look_text(c.get('look'))}")
    if not observation.get("characters"):
        lines.append("- unknown")
    if previous:
        lines += ["", "## 前一個節拍（僅供推導初始狀態，不得在 Prompt 中引用）", previous["desc"]]
    lines += [
        "",
        "## 本卡要重現的節拍",
        f"原片時間：{beat['start']:.2f}s–{beat['end']:.2f}s（持續 {beat['end'] - beat['start']:.2f}s）",
        f"主動者：{beat['initiator'] or 'unknown'}",
        f"標籤：{', '.join(beat['tags']) or '-'}",
        f"攝影：{beat.get('camera') or 'unknown'}",
        f"描述：{beat['desc']}",
    ]
    if beat.get("camera_measured"):
        lines.append("鏡頭運動（逐格量測，運鏡以這裡為準）：" + "；".join(beat["camera_measured"]))
    if beat.get("details"):
        lines += ["各人的細節（模型逐人回答）："] + [f"- {line}" for line in details_text(beat["details"])]
    if beat.get("desc_model"):
        lines.append("（這段描述已由看過影片的人更正，以它為準。）")
    if beat.get("mood"):
        lines.append(f"氣氛（模型判斷）：{beat['mood']}")
    if beat.get("dialogue"):
        lines += ["對話（語音轉錄，可列入 audio_post）："]
        lines += [f"- [{d['start']:.2f}s–{d['end']:.2f}s] {d['text']}" for d in beat["dialogue"]]
    lines += ["", "## 可引用的證據幀"]
    lines += [f"- {k['frame']}（{k['role'] or '-'}，{k['time']:.2f}s）：{k['desc']}" for k in beat["keyframes"]]
    return "\n".join(lines)


def _render(card: dict) -> str:
    out = [
        f"# 生成卡 {card['id']}：{card['title']}",
        "",
        "| 項目 | 值 |",
        "|---|---|",
        f"| 來源 | {card['source_file']}，{card['source_start']:.2f}s–{card['source_end']:.2f}s（Beat {card['beat']:03d}） |",
        f"| 建議策略 | {card['suggested_strategy']} |",
        f"| 建議時長 | {card['duration_seconds']:g}s |",
        f"| 畫幅 | {card['aspect_ratio']} |",
        f"| 景別 | {card['shot_size'] or '-'} |",
        f"| 模式 | {card['prompt_mode']} |",
        "| 生成驗收狀態 | 待驗證 |",
    ]
    if card.get("description_source"):
        out.append(f"| 描述來源 | {card['description_source']} |")
    out.append("")
    for title, key in (
        ("必須保留", "must_preserve"), ("允許變更", "allowed_changes"),
        ("生成設計（非原片觀察）", "design_choices"), ("後製音訊", "audio_post"),
    ):
        out += [f"## {title}", ""] + ([f"- {x}" for x in card[key]] or ["- 無"]) + [""]
    out += ["## Video Prompt", "", "```text", prompt_text(card["prompt"]).rstrip(), "```", ""]
    out += ["## 驗收條件", "", "| 核對項目 | 預期結果 | 時間範圍 | 原片證據 | 狀態 |", "|---|---|---|---|---|"]
    cell = lambda t: str(t).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    out += [
        f"| {cell(a['check'])} | {cell(a['expected'])} | {cell(a['time_range']) or '-'} | {a['evidence'] or '-'} | 待驗證 |"
        for a in card["acceptance"]
    ]
    out += ["", "## 失敗模式與迭代", ""] + [f"- {x}" for x in card["failure_modes"]]
    out += ["", f"下一輪優先調整：{card['next_variable']}", "", "## 原片證據幀", ""]
    for kf in card["evidence"]:
        label = f"{kf['frame']} @ {kf['time']:.2f}s" + (f"（{kf['role']}）" if kf["role"] else "")
        out += [f"**{label}** {kf['desc']}", ""]
        out += [f"![{kf['frame']}](../{kf['file']})", ""] if kf.get("file") else ["關鍵幀未交付", ""]
    return "\n".join(out)


def _evidence_rank(card: dict) -> tuple:
    roles = {k["role"] for k in card["evidence"] if k.get("file")}
    return (
        {"before", "after"} <= roles,
        "transition" in roles,
        card["initiator"] is not None,
        -card["duration_seconds"],
    )


def _index(cards: list[dict], failed: list[dict]) -> str:
    out = ["# 生成卡索引", "", "| 卡 | 來源時間 | 策略 | 時長 | 標題 |", "|---|---|---|---|---|"]
    out += [
        f"| [{c['id']}]({c['id']}.md) | {c['source_start']:.2f}s–{c['source_end']:.2f}s | "
        f"{c['suggested_strategy']} | {c['duration_seconds']:g}s | {c['title']} |"
        for c in cards
    ]
    if failed:
        out += ["", "## 未產出的卡", "", "| Beat | 狀態 | 原因 |", "|---|---|---|"]
        out += [f"| {f['beat']:03d} | {f['status']} | {str(f['detail'])[:200]} |" for f in failed]
    out += ["", "## 建議最先測試", ""]
    if cards:
        best = max(cards, key=_evidence_rank)
        complete, transition, initiator, _ = _evidence_rank(best)
        reasons = [
            "有變化前後的證據幀" if complete else "證據幀不完整",
            "有轉折過程證據幀" if transition else "缺轉折過程證據幀",
            "主動者明確" if initiator else "主動者不明",
            f"時長 {best['duration_seconds']:g}s",
        ]
        out += [
            f"[{best['id']}]({best['id']}.md)：{best['title']}",
            "",
            "選擇依據（依證據完整度與時長排序的規則，不是對內容的判斷）：" + "、".join(reasons) + "。",
            "所有卡的生成驗收狀態皆為「待驗證」。",
        ]
    else:
        out.append("沒有可用的生成卡。")
    return "\n".join(out) + "\n"


def generate(
    run_dir: Path, cfg: PipelineConfig, log: Callable[[str], None] = print, backoff: float = 2.0
) -> dict:
    """Create (or resume) one card per beat of a finished run. Returns card-stage health."""
    run_dir = Path(run_dir)
    try:
        observation = json.loads((run_dir / "observation.json").read_text(encoding="utf-8"))
        source = json.loads((run_dir / "source.json").read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"{run_dir} is not a finished run (run `vpp run` first): {exc}") from exc
    mode = source["prompt_mode"]
    if mode != cfg.prompt_mode:
        raise ValueError(f"run was observed in {mode} but config says {cfg.prompt_mode}")
    observation = corrections.overlay(run_dir, observation)  # descriptions the review corrected
    model_cfg = cfg.cards.llm or cfg.llm
    system = load_card_prompt(mode)
    out_dir = run_dir / "cards"

    cards, failed = [], []
    calls = retries = dropped = 0
    beats = observation["beats"]
    for n, beat in enumerate(beats, 1):
        card_id = f"card_{n:03d}"
        text = _beat_text(beat, beats[n - 2] if n > 1 else None, observation, source)
        key = hashlib.sha256(
            json.dumps([system, model_cfg.api_base, model_cfg.model, model_cfg.temperature, text],
                       ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        cache = out_dir / f"{card_id}.json"
        record = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else None
        if record is None or record["key"] != key or record["status"] != llm.OK:
            log(f"[cards] {n}/{len(beats)} {beat['start']:.1f}s-{beat['end']:.1f}s")
            answer = ask_json(model_cfg, system, text, [], CardAnswer, backoff)
            calls += answer["attempts"]
            record = {
                "id": card_id, "key": key, "status": answer["status"], "detail": answer["detail"],
                "attempts": answer["attempts"], "raw": answer["raw"], "beat": n, "dropped_evidence": 0,
            }
            if answer["status"] == llm.OK:
                card = answer["value"].model_dump()
                known = {k["frame"] for k in beat["keyframes"]}
                for item in card["acceptance"]:
                    item["evidence"], lost = known_evidence(item["evidence"], known)
                    record["dropped_evidence"] += lost
                record.update(card)
                record.update({
                    "source_file": source["file"], "source_start": beat["start"], "source_end": beat["end"],
                    "initiator": beat["initiator"], "evidence": beat["keyframes"], "prompt_mode": mode,
                    "aspect_ratio": _aspect(source["width"], source["height"]),
                    "verification": "待驗證",
                    "description_source": corrections.review_line(beat),
                })
                store.write_text(out_dir / f"{card_id}.md", _render(record))
                store.write_text(out_dir / f"{card_id}.prompt.txt", prompt_text(record["prompt"]))
            else:
                for stale in (out_dir / f"{card_id}.md", out_dir / f"{card_id}.prompt.txt"):
                    stale.unlink(missing_ok=True)
            store.write_json(cache, record)
        retries += record["attempts"] - 1
        dropped += record["dropped_evidence"]
        (cards if record["status"] == llm.OK else failed).append(record)

    by_status: dict[str, int] = {}
    for record in cards + failed:
        by_status[record["status"]] = by_status.get(record["status"], 0) + 1
    health = {
        "cards_total": len(beats),
        "cards_by_status": by_status,
        "complete": not failed,
        "answer_retries": retries,
        "dropped_evidence_references": dropped,
        "llm_calls": calls,  # this invocation only
    }
    store.write_text(out_dir / "index.md", _index(cards, failed))
    store.write_json(out_dir / "health.json", health)
    log(f"[cards] {by_status}, index: {out_dir / 'index.md'}")
    return health
