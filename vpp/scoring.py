"""Score pipeline output against a golden annotation. Pure functions on plain dicts."""
from __future__ import annotations

from itertools import permutations
from typing import Optional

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
}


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


def _initiator_accuracy(pairs: list[tuple[Optional[str], Optional[str]]]) -> tuple[Optional[float], int]:
    """Model character labels are arbitrary, so score under the best label mapping."""
    scored = [(p, g) for p, g in pairs if p and g]
    if not scored:
        return None, 0
    pred_labels = sorted({p for p, _ in scored})
    gold_labels = sorted({g for _, g in scored})
    slots = gold_labels + [None] * max(0, len(pred_labels) - len(gold_labels))
    best = 0
    for perm in set(permutations(slots, len(pred_labels))):
        mapping = dict(zip(pred_labels, perm))
        best = max(best, sum(mapping[p] == g for p, g in scored))
    return best / len(scored), len(scored)


def score(pred: dict, gold: dict) -> dict:
    p_shots, g_shots = list(pred.get("shots", [])), list(gold.get("shots", []))
    shot_hits = len(match_times(p_shots, g_shots, SHOT_TOLERANCE))

    p_beats, g_beats = list(pred.get("beats", [])), list(gold.get("beats", []))
    matched = match_times([b["start"] for b in p_beats], [b["start"] for b in g_beats], BEAT_TOLERANCE)
    errors = [abs(p_beats[pi]["start"] - g_beats[gi]["start"]) for pi, gi in matched]
    accuracy, scored = _initiator_accuracy(
        [(p_beats[pi].get("initiator"), g_beats[gi].get("initiator")) for pi, gi in matched]
    )
    hit_p = {pi for pi, _ in matched}
    hit_g = {gi for _, gi in matched}
    return {
        "shot_precision": _ratio(shot_hits, len(p_shots)),
        "shot_recall": _ratio(shot_hits, len(g_shots)),
        "beat_precision": _ratio(len(matched), len(p_beats)),
        "beat_recall": _ratio(len(matched), len(g_beats)),
        "beat_start_mae": sum(errors) / len(errors) if errors else None,
        "initiator_accuracy": accuracy,
        "initiator_scored": scored,
        "pairs": [
            {
                "gold_start": g_beats[gi]["start"],
                "pred_start": p_beats[pi]["start"],
                "gold_note": g_beats[gi].get("note", ""),
                "pred_desc": p_beats[pi].get("desc", ""),
            }
            for pi, gi in matched
        ],
        "missed": [b.get("note", "") or f"{b['start']}s" for i, b in enumerate(g_beats) if i not in hit_g],
        "spurious": [b.get("desc", "") or f"{b['start']}s" for i, b in enumerate(p_beats) if i not in hit_p],
    }


def compare(before: dict, after: dict) -> list[dict]:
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


def render_report(video: str, metrics: dict) -> str:
    lines = [f"# Eval report: {video}", "", "| metric | value |", "|---|---|"]
    lines += [f"| {m} | {_fmt(metrics.get(m))} |" for m in DIRECTION]
    lines += ["", "## Matched beats (judge the description by hand)", "",
              "| gold start | pred start | gold note | model description |", "|---|---|---|---|"]
    for p in metrics["pairs"]:
        cells = [f"{p['gold_start']:.2f}", f"{p['pred_start']:.2f}", p["gold_note"], p["pred_desc"]]
        lines.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in cells) + " |")
    for title, key in (("Missed (in golden, not found)", "missed"), ("Spurious (found, not in golden)", "spurious")):
        lines += ["", f"## {title}", ""] + ([f"- {x}" for x in metrics[key]] or ["- none"])
    return "\n".join(lines) + "\n"


def render_compare(rows: list[dict]) -> str:
    lines = ["| metric | before | after | verdict |", "|---|---|---|---|"]
    lines += [f"| {r['metric']} | {_fmt(r['before'])} | {_fmt(r['after'])} | {r['verdict']} |" for r in rows]
    return "\n".join(lines) + "\n"
