"""Score pipeline output against a golden annotation. Pure functions on plain dicts."""
from __future__ import annotations

import re
from itertools import permutations
from typing import Optional

from .people import details_text

SHOT_TOLERANCE = 0.5
BEAT_TOLERANCE = 1.0
_EPS = 1e-9
# metric name -> True when a higher value is better
DIRECTION = {
    "shot_precision": True,
    "shot_recall": True,
    "beat_precision": True,
    "beat_recall": True,
    "beat_start_mae": False,
    "initiator_accuracy": True,
    "description_correct_rate": True,
    "segment_ok_rate": True,
    "coverage_ok": True,
    "answer_retries": False,
    "rejected_references": False,
    "model_seconds_per_video_minute": False,
}
# Summed across videos when aggregating; everything else is averaged.
_COUNTS = {"answer_retries", "rejected_references"}


def health_metrics(health: dict, duration: float) -> dict:
    """Pipeline health in the same flat shape as the accuracy metrics, so runs can be compared."""
    total = health["segments_total"]
    seconds = health.get("model_seconds")
    return {
        "segment_ok_rate": health["segments_by_status"].get("OK", 0) / total if total else None,
        "coverage_ok": health["coverage_ok"],
        "answer_retries": health["answer_retries"],
        "rejected_references": health["rejected_references"],
        "model_seconds_per_video_minute": seconds / (duration / 60.0) if seconds and duration else None,
    }


def aggregate(per_video: list[dict]) -> dict:
    """One row for a whole golden set: counts are summed, rates are averaged over videos that have them."""
    out: dict = {}
    for metric in DIRECTION:
        values = [m[metric] for m in per_video if m.get(metric) is not None]
        if not values:
            out[metric] = None
        elif metric in _COUNTS:
            out[metric] = sum(values)
        else:
            out[metric] = sum(values) / len(values)
    return out


def match_times(pred: list[float], gold: list[float], tol: float) -> list[tuple[int, int]]:
    """One-to-one matching of time points, nearest pairs first. Returns (pred_idx, gold_idx)."""
    candidates = sorted(
        (abs(p - g), pi, gi)
        for pi, p in enumerate(pred)
        for gi, g in enumerate(gold)
        if abs(p - g) <= tol + _EPS
    )
    used_p: set[int] = set()
    used_g: set[int] = set()
    pairs = []
    for _, pi, gi in candidates:
        if pi not in used_p and gi not in used_g:
            used_p.add(pi)
            used_g.add(gi)
            pairs.append((pi, gi))
    return sorted(pairs, key=lambda pg: pg[1])


def _ratio(hit: int, total: int) -> Optional[float]:
    return hit / total if total else None


def _initiator_accuracy(pairs: list[tuple[Optional[str], Optional[str]]]) -> tuple[Optional[float], int, dict]:
    """Model character labels are arbitrary, so score under the best label mapping.

    Also returns that mapping (the run's label -> the annotation's). The labels as they stand win a tie,
    so a mapping that renames anyone means the run really names the characters differently.
    """
    scored = [(p, g) for p, g in pairs if p and g]
    if not scored:
        return None, 0, {}
    pred_labels = sorted({p for p, _ in scored})
    gold_labels = sorted({g for _, g in scored})
    slots = gold_labels + [None] * max(0, len(pred_labels) - len(gold_labels))
    hits = lambda mapping: sum(mapping[p] == g for p, g in scored)  # noqa: E731
    chosen = {p: p if p in gold_labels else None for p in pred_labels}
    best = hits(chosen)
    for perm in sorted(set(permutations(slots, len(pred_labels))), key=str):
        mapping = dict(zip(pred_labels, perm))
        if hits(mapping) > best:
            best, chosen = hits(mapping), mapping
    return best / len(scored), len(scored), chosen


_LABEL = re.compile(r"(?<![A-Za-z0-9])([A-H])(?![A-Za-z0-9])")


def relabel(text: str, label_map: dict) -> str:
    """Write a description with the annotation's character labels instead of the run's."""
    return _LABEL.sub(lambda m: label_map.get(m.group(1)) or m.group(1), text)


def score(pred: dict, gold: dict) -> dict:
    p_shots, g_shots = list(pred.get("shots", [])), list(gold.get("shots", []))
    shot_hits = len(match_times(p_shots, g_shots, SHOT_TOLERANCE))

    p_beats, g_beats = list(pred.get("beats", [])), list(gold.get("beats", []))
    matched = match_times([b["start"] for b in p_beats], [b["start"] for b in g_beats], BEAT_TOLERANCE)
    errors = [abs(p_beats[pi]["start"] - g_beats[gi]["start"]) for pi, gi in matched]
    accuracy, scored, label_map = _initiator_accuracy(
        [(p_beats[pi].get("initiator"), g_beats[gi].get("initiator")) for pi, gi in matched]
    )
    # Only a clean renaming is applied to the text: every label of the run stands for one of the annotation's.
    renamed = {p: g for p, g in label_map.items() if p != g}
    usable = bool(renamed) and all(label_map.values()) and len(set(label_map.values())) == len(label_map)
    shown = (lambda text: relabel(text, label_map)) if usable else (lambda text: text)
    hit_p = {pi for pi, _ in matched}
    hit_g = {gi for _, gi in matched}
    gold_of = dict(matched)
    posed = pred.get("pose") or {}

    def pair(pi: int) -> dict:
        """What the reviewer judges: one description of the run, beside the annotated beat it was matched to, if any.

        How a stretch is cut into beats has no right answer, so a description is reviewed whether or not the
        annotation has a beat that starts where it does. Without one it is filed under its own start.
        """
        beat, gold = p_beats[pi], g_beats[gold_of[pi]] if pi in gold_of else None
        return {
            "gold_start": gold["start"] if gold else beat["start"],
            "pred_start": beat["start"],
            "pred_end": beat.get("end"),
            "gold_note": gold.get("note", "") if gold else "",
            "matched": gold is not None,
            "pred_desc": shown(beat.get("desc", "")),
            "pred_keyframes": [k["file"] for k in beat.get("keyframes", []) if k.get("file")],
            "pred_camera": beat.get("camera_measured") or [],
            "pred_details": [shown(line) for line in details_text(beat.get("details") or [])],
            # What the pose model measured for this beat and on its evidence frames, named as the description names people.
            "pred_measured": [shown(line) for line in (posed.get("beats") or [[]] * len(p_beats))[pi]] if posed else None,
            "pred_people": [[{**p, "id": shown(p["id"])} for p in (posed.get("keyframes") or {}).get(k["file"], [])]
                            for k in beat.get("keyframes", []) if k.get("file")] if posed else None,
        }

    return {
        "shot_precision": _ratio(shot_hits, len(p_shots)),
        "shot_recall": _ratio(shot_hits, len(g_shots)),
        "beat_precision": _ratio(len(matched), len(p_beats)),
        "beat_recall": _ratio(len(matched), len(g_beats)),
        "beat_start_mae": sum(errors) / len(errors) if errors else None,
        "initiator_accuracy": accuracy,
        "initiator_scored": scored,
        # The run's label -> the annotation's, where they differ. Descriptions in "pairs" are already
        # rewritten with the annotation's labels when "labels_rewritten" is true.
        "label_map": renamed,
        "labels_rewritten": usable,
        "pairs": [pair(pi) for pi in range(len(p_beats))],
        "missed": [b.get("note", "") or f"{b['start']}s" for i, b in enumerate(g_beats) if i not in hit_g],
        "spurious": [b.get("desc", "") or f"{b['start']}s" for i, b in enumerate(p_beats) if i not in hit_p],
    }


def compare(before: dict, after: dict) -> list[dict]:
    # A batch summary keeps its comparable numbers under "aggregate".
    before, after = before.get("aggregate", before), after.get("aggregate", after)
    rows = []
    for metric, higher_is_better in DIRECTION.items():
        a, b = before.get(metric), after.get(metric)
        if a is None or b is None:
            verdict = "n/a"
        elif abs(b - a) < _EPS:
            verdict = "same"
        else:
            verdict = "better" if (b > a) == higher_is_better else "worse"
        rows.append({"metric": metric, "before": a, "after": b, "verdict": verdict})
    return rows


def _fmt(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.3f}"


_VERDICT = {"correct": "正確", "partial": "部分正確", "wrong": "錯誤", None: "待覆核"}


def render_report(video: str, metrics: dict, image_base: str = "") -> str:
    """`image_base` is the path from the report to the run directory holding the keyframes."""
    lines = [f"# Eval report: {video}", "", "| metric | value |", "|---|---|"]
    lines += [f"| {m} | {_fmt(metrics.get(m))} |" for m in DIRECTION]
    if "description_reviewed" in metrics:
        lines += [
            "",
            f"人工覆核：已覆核 {metrics['description_reviewed']} 筆，待覆核 {metrics['description_pending']} 筆。",
        ]
    lines += ["", "## Descriptions", ""]
    for n, p in enumerate(metrics["pairs"], 1):
        lines += [
            (f"### {n}. gold {p['gold_start']:.2f}s / pred {p['pred_start']:.2f}s" if p.get("matched", True)
             else f"### {n}. pred {p['pred_start']:.2f}s（沒有對應的標註 beat）")
            + (f" — {_VERDICT[p.get('verdict')]}" if "verdict" in p else ""),
            "",
            f"- 標註：{p['gold_note'] or '-'}",
            f"- 模型：{p['pred_desc'] or '-'}",
        ]
        if p.get("key"):
            lines.append(f"- 覆核鍵：`{p['key']}`")
        lines.append("")
        if image_base:
            lines += [f"![]({image_base}/{f})" for f in p.get("pred_keyframes", [])] + [""]
    for title, key in (("Missed (in golden, not found)", "missed"), ("Spurious (found, not in golden)", "spurious")):
        lines += [f"## {title}", ""] + ([f"- {x}" for x in metrics[key]] or ["- none"]) + [""]
    return "\n".join(lines)


def render_compare(rows: list[dict]) -> str:
    lines = ["| metric | before | after | verdict |", "|---|---|---|---|"]
    lines += [f"| {r['metric']} | {_fmt(r['before'])} | {_fmt(r['after'])} | {r['verdict']} |" for r in rows]
    return "\n".join(lines) + "\n"


def render_summary(summary: dict) -> str:
    metrics = list(DIRECTION)
    lines = [
        f"# Golden set summary（{summary['model']}，{summary['prompt_mode']}）", "",
        "| video | status | " + " | ".join(metrics) + " |",
        "|---|---|" + "---|" * len(metrics),
    ]
    for row in summary["videos"]:
        if "metrics" in row:
            name = f"[{row['video']}]({row['report']})"
            status = row["status"] + (f"（{row['detail']}）" if row["detail"] else "")
            lines.append(f"| {name} | {status} | " + " | ".join(_fmt(row["metrics"][m]) for m in metrics) + " |")
        else:
            lines.append(f"| {row['video']} | {row['status']}：{row['detail']} |" + " |" * len(metrics))
    lines.append("| **aggregate** | | " + " | ".join(_fmt(summary["aggregate"][m]) for m in metrics) + " |")
    lines += ["", "次數類指標（answer_retries、rejected_references）為加總，其餘為有值影片的平均。"]
    return "\n".join(lines) + "\n"
