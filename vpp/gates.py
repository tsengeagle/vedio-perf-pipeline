"""G1-G7 gate summary, computed only from files in the run directory.

PASS means the stated check ran and passed. BLOCKED means it could not be decided
(a backend refusal, or a stage that has not been run). Nothing is assumed to pass.
"""
from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from . import corrections, store
from .cards import Card
from .textstages import observation_sha

PASS, FAIL, BLOCKED = "PASS", "FAIL", "BLOCKED"
_PNG = b"\x89PNG\r\n\x1a\n"
_TOLERANCE = 1.0
NAMES = {
    "G1": "Source Integrity", "G2": "Performance Coverage", "G3": "Evidence Integrity",
    "G4": "Spatial Consistency", "G5": "Temporal Consistency", "G6": "Prompt Independence",
    "G7": "Verification Readiness",
}


def _json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _g1(source: dict, health: dict) -> tuple[str, str]:
    missing = [k for k in ("file", "sha256", "duration", "width", "height", "audio_status", "fine_fps") if not source.get(k)]
    if missing:
        return FAIL, f"來源資訊缺少：{', '.join(missing)}"
    fps = "unknown" if source.get("fps") is None else f"{source['fps']:.3f}"
    return PASS, (
        f"{source['file']}，{source['duration']:.2f}s，{source['width']}x{source['height']}，FPS {fps}；"
        f"抽樣畫格；音訊：{source['audio_status']}；成功分析覆蓋率 {health['coverage_ok']:.1%}"
    )


def _g2(health: dict, observation: dict) -> tuple[str, str]:
    bad = {k: v for k, v in health["segments_by_status"].items() if k != "OK"}
    summary = ", ".join(f"{k} {v}" for k, v in sorted(bad.items()))
    if set(bad) - {"BLOCKED"}:
        return FAIL, f"有區間未完成（{summary}），重跑 vpp run 可重試"
    if bad:
        return BLOCKED, f"後端拒答的區間：{summary}；覆蓋率 {health['coverage_ok']:.1%}"
    if not observation["beats"]:
        return FAIL, "所有區間都已分析，但沒有記錄到任何 beat"
    return PASS, (
        f"{health['segments_total']} 個區間全部完成，覆蓋率 {health['coverage_ok']:.1%}，"
        f"{len(observation['beats'])} 個 beat。本項只檢查覆蓋率，不檢查各角色的描述粒度是否相同"
    )


def _g3(run_dir: Path, observation: dict, health: dict) -> tuple[str, str]:
    problems, count = [], 0
    for n, beat in enumerate(observation["beats"], 1):
        good = 0
        for kf in beat["keyframes"]:
            path = run_dir / kf["file"] if kf.get("file") else None
            try:
                ok = path is not None and path.read_bytes()[:8] == _PNG
            except OSError:
                ok = False
            if ok:
                good += 1
            else:
                problems.append(f"Beat {n} 的 {kf['frame']} 無法開啟")
        count += good
        if not good:
            problems.append(f"Beat {n} 沒有可用的關鍵幀")
    if problems:
        return FAIL, "；".join(problems[:3]) + (f"…等 {len(problems)} 項" if len(problems) > 3 else "")
    if not count:
        return FAIL, "沒有任何關鍵幀"
    return PASS, f"{count} 張原片 PNG 皆存在且可開啟，檔名含影格 ID 與時間碼；觀察階段拒絕了 {health['rejected_references']} 個無效引用"


def _review_state(run_dir: Path, sha: str):
    review = _json(run_dir / "review.json")
    if review is None:
        return None, "尚未執行一致性審查（vpp review）"
    if review.get("observation_sha") != sha:
        return None, "一致性審查結果已過期，請重跑 vpp review"
    if review["status"] != "OK":
        return None, f"一致性審查未完成（{review['status']}）"
    return review, ""


def _with_review(rule_problems: list[str], review, why: str, field: str, beats: int) -> tuple[str, str]:
    if rule_problems:
        return FAIL, "；".join(rule_problems[:3]) + (f"…等 {len(rule_problems)} 項" if len(rule_problems) > 3 else "")
    if review is None:
        return BLOCKED, f"規則檢查通過；{why}"
    issues = review[field]
    scope = ""
    if review.get("frames"):
        scope = f"，並對照 {review['frames_shown']} 張證據影格"
        if review["beats_without_frames"]:
            scope += f"（{review['beats_without_frames']} 個 beat 沒有影格可對照）"
    if issues:
        shown = "；".join(
            f"Beat {'/'.join(map(str, i['beats']))}{'（與畫面不符）' if i.get('basis') == 'frames' else ''}：{i['issue']}"
            for i in issues[:3])
        return FAIL, f"模型審查（{review['model']}{scope}）指出 {len(issues)} 項矛盾：{shown}"
    return PASS, (f"規則檢查通過；模型審查（{review['model']}{scope}）對 {beats} 個 beat 未指出矛盾。"
                  "審查為模型判斷，非人工確認")


def _g4_rules(observation: dict) -> list[str]:
    ids = {c["id"].strip().upper() for c in observation.get("characters", [])}
    if not ids:
        return ["未建立角色基線"]
    return [
        f"Beat {n} 的主動者 {b['initiator']} 不在角色清單"
        for n, b in enumerate(observation["beats"], 1)
        if b["initiator"] and b["initiator"] not in ids
    ]


def _g5_rules(observation: dict, duration: float) -> list[str]:
    problems, last = [], 0.0
    order = {"before": 0, "transition": 1, "after": 2}
    for n, beat in enumerate(observation["beats"], 1):
        if beat["end"] <= beat["start"]:
            problems.append(f"Beat {n} 的結束不晚於開始")
        if beat["start"] < last:
            problems.append(f"Beat {n} 未依時間排序")
        last = beat["start"]
        if beat["end"] > duration + _TOLERANCE:
            problems.append(f"Beat {n} 超出片長")
        # A beat a person marked may run through a cut: that is their reading of the performance.
        if beat.get("unit") != "annotation" and any(beat["start"] < cut < beat["end"] for cut in observation["shots"]):
            problems.append(f"Beat {n} 跨越剪接點")
        roled = [(order[k["role"]], k["time"]) for k in beat["keyframes"] if k["role"] in order]
        if any(a[0] < b[0] and a[1] > b[1] for a in roled for b in roled):
            problems.append(f"Beat {n} 的 before/transition/after 關鍵幀時間順序顛倒")
        if any(not beat["start"] - _TOLERANCE <= k["time"] <= beat["end"] + _TOLERANCE for k in beat["keyframes"]):
            problems.append(f"Beat {n} 的關鍵幀落在節拍時間範圍之外")
    return problems


def _cards(run_dir: Path, observation: dict):
    """Returns (cards aligned to beats, or None when the stage was never run; problems; blocked count)."""
    if not (run_dir / "cards" / "health.json").is_file():
        return None, [], 0
    cards, problems, blocked = [], [], 0
    for n, beat in enumerate(observation["beats"], 1):
        record = _json(run_dir / "cards" / f"card_{n:03d}.json")
        if record is None:
            problems.append(f"Beat {n} 沒有生成卡")
        elif record["status"] == "BLOCKED":
            blocked += 1
        elif record["status"] != "OK":
            problems.append(f"Beat {n} 的卡未產出（{record['status']}）")
        elif (record["source_start"], record["source_end"]) != (beat["start"], beat["end"]) or record["evidence"] != beat["keyframes"]:
            problems.append(f"Beat {n} 的卡與目前的觀察不一致，請重跑 vpp cards")
        else:
            cards.append((n, record))
    return cards, problems, blocked


def _g6(run_dir: Path, cards, problems: list[str], blocked: int) -> tuple[str, str]:
    if cards is None:
        return BLOCKED, "尚未產生生成卡（vpp cards）"
    problems = list(problems)
    for n, record in cards:
        try:
            Card.model_validate(record)
        except ValidationError as exc:
            problems.append(f"card_{n:03d} 不符規則：{exc.errors()[0]['msg']}")
        if not (run_dir / "cards" / f"card_{n:03d}.prompt.txt").is_file():
            problems.append(f"card_{n:03d} 缺少 prompt.txt")
    if problems:
        return FAIL, "；".join(problems[:3]) + (f"…等 {len(problems)} 項" if len(problems) > 3 else "")
    if blocked:
        return BLOCKED, f"{blocked} 張卡被後端拒答，其餘 {len(cards)} 張通過"
    return PASS, f"{len(cards)} 張卡皆有完整 11 區塊的英文 Prompt，未引用其他卡或鏡頭"


def _g7(cards, problems: list[str], blocked: int) -> tuple[str, str]:
    if cards is None:
        return BLOCKED, "尚未產生生成卡（vpp cards）"
    problems = list(problems)
    for n, record in cards:
        items = record.get("acceptance", [])
        if not 3 <= len(items) <= 5:
            problems.append(f"card_{n:03d} 的驗收條件不是三到五項")
        if any(not a.get("time_range") for a in items):
            problems.append(f"card_{n:03d} 有驗收條件缺核對時間範圍")
        if not any(a.get("evidence") for a in items):
            problems.append(f"card_{n:03d} 沒有任何驗收條件對應到原片證據幀")
    if problems:
        return FAIL, "；".join(problems[:3]) + (f"…等 {len(problems)} 項" if len(problems) > 3 else "")
    if blocked:
        return BLOCKED, f"{blocked} 張卡被後端拒答，其餘 {len(cards)} 張通過"
    return PASS, f"{len(cards)} 張卡各有三到五項含時間範圍的驗收條件，且至少一項對應原片證據幀。生成驗收狀態皆為待驗證"


def evaluate(run_dir: Path) -> dict:
    run_dir = Path(run_dir)
    source, health, observation = (_json(run_dir / f"{n}.json") for n in ("source", "health", "observation"))
    if source is None or health is None or observation is None:
        raise ValueError(f"{run_dir} is not a finished run (run `vpp run` first)")
    # Cards, narrative and review are written from the observation with the reviewer's corrections applied,
    # so that is what they are held against. The rules below check the observation as the model wrote it.
    written = corrections.overlay(run_dir, observation)
    sha = observation_sha(written)
    review, why = _review_state(run_dir, sha)
    cards, card_problems, blocked = _cards(run_dir, written)
    beats = len(observation["beats"])
    results = {
        "G1": _g1(source, health),
        "G2": _g2(health, observation),
        "G3": _g3(run_dir, observation, health),
        "G4": _with_review(_g4_rules(observation), review, why, "spatial_issues", beats),
        "G5": _with_review(_g5_rules(observation, source["duration"]), review, why, "temporal_issues", beats),
        "G6": _g6(run_dir, cards, card_problems, blocked),
        "G7": _g7(cards, card_problems, blocked),
    }
    story = _json(run_dir / "narrative.json")
    story_ok = bool(story and story["status"] == "OK" and story.get("observation_sha") == sha
                    and (run_dir / "narrative.md").is_file())
    deliverables = {
        "report.md": (run_dir / "report.md").is_file(),
        "keyframes/": results["G3"][0] == PASS,
        "narrative.md": story_ok,
        "cards/": cards is not None and not card_problems and not blocked and len(cards) == beats and beats > 0,
    }
    gates = [{"id": g, "name": NAMES[g], "status": s, "reason": r} for g, (s, r) in results.items()]
    return {
        "gates": gates,
        "deliverables": deliverables,
        "dod": all(g["status"] == PASS for g in gates) and all(deliverables.values()),
        "generation_verification": "待驗證",
    }


def render(result: dict, source_file: str) -> str:
    out = [f"# Gate 檢查結果：{source_file}", "", "| Gate | 名稱 | 狀態 | 理由 |", "|---|---|---|---|"]
    cell = lambda t: str(t).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    out += [f"| {g['id']} | {g['name']} | {g['status']} | {cell(g['reason'])} |" for g in result["gates"]]
    out += ["", "## 交付項目", "", "| 項目 | 狀態 |", "|---|---|"]
    out += [f"| `{name}` | {'已交付' if ok else '未交付或不完整'} |" for name, ok in result["deliverables"].items()]
    out += [
        "",
        f"**DoD：{'達成' if result['dod'] else '未達成'}**（條件：G1–G7 全部 PASS，且交付項目齊全）",
        "",
        f"生成影片的驗收狀態另計：{result['generation_verification']}。",
    ]
    return "\n".join(out) + "\n"


def write(run_dir: Path) -> dict:
    run_dir = Path(run_dir)
    result = evaluate(run_dir)
    store.write_json(run_dir / "gates.json", result)
    store.write_text(run_dir / "gates.md", render(result, _json(run_dir / "source.json")["file"]))
    return result
