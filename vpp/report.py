"""Human-readable run report."""
from __future__ import annotations

from .cast import look_text
from .people import details_text


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _statuses(counts: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "無"


def _ranges(numbers: list[int]) -> str:
    """[3, 4, 5, 9] -> "3–5, 9"."""
    parts, start = [], None
    for i, n in enumerate(numbers):
        start = n if start is None else start
        if i + 1 == len(numbers) or numbers[i + 1] != n + 1:
            parts.append(str(n) if start == n else f"{start}–{n}")
            start = None
    return ", ".join(parts)


def render(source: dict, health: dict, observation: dict, segments: list[dict]) -> str:
    out = [f"# 影像表演觀察報告：{source['file']}", ""]
    out += ["## 來源", "", "| 項目 | 值 |", "|---|---|"]
    fps = source["fps"]
    out += [
        f"| 片長 | {source['duration']:.2f}s |",
        f"| 解析度 | {source['width']}x{source['height']} |",
        f"| FPS | {'unknown' if fps is None else format(fps, '.3f')} |",
        f"| 讀取方式 | 抽樣畫格（精讀 {source['fine_fps']:g} FPS，粗讀 {source['coarse_fps']:g} FPS） |",
        f"| 音訊狀態 | {source['audio_status']} |",
        f"| 模式 | {source['prompt_mode']} |",
        f"| 模型 | {source['model']} |",
        f"| sha256 | `{source['sha256']}` |",
        "",
    ]
    out += ["## 執行狀態", "", "| 項目 | 值 |", "|---|---|"]
    statuses = ", ".join(f"{k} {v}" for k, v in sorted(health["segments_by_status"].items()))
    out += [
        f"| 區間 | {health['segments_total']}（{statuses}） |",
        f"| 成功分析覆蓋率 | {health['coverage_ok']:.1%} |",
        f"| 精讀 / 粗讀秒數 | {health['fine_seconds']:.1f}s / {health['coarse_seconds']:.1f}s |",
        f"| 被拒絕的引用 | {health['rejected_references']} |",
        *([f"| Beat 單位 | 動作階段：{health['segment_beats']} 筆逐段記錄合併為 {health['beats']} 個 beat"
           f"（改寫描述 {_statuses(health['phase_rewrites_by_status'])}） |"]
          if health.get("beat_unit") == "phase" else []),
        f"| 關鍵幀 | {health['keyframes_written']} 張已擷取，{health['keyframes_failed']} 張擷取失敗 |",
        "",
    ]
    bad = [w for w in segments if w["status"] != "OK"]
    if bad:
        out += ["## 未完成的區間", "", "| 區間 | 時間 | 狀態 | 原因 |", "|---|---|---|---|"]
        out += [
            f"| {w['n']} | {w['start']:.2f}s–{w['end']:.2f}s | {w['status']} | {_cell(w['detail'])[:200]} |"
            for w in bad
        ]
        out.append("")
    cuts = ", ".join(f"{c:.2f}s" for c in observation["shots"]) or "無"
    worn = [(c["id"], look_text(c.get("look"))) for c in observation.get("characters") or []]
    if any(text for _, text in worn):
        out += ["## 角色的服裝與外觀", "", *[f"- {who}：{text}" for who, text in worn if text], ""]
    if observation.get("camera"):
        out += ["## 鏡頭運動（量測）", "", "| 鏡頭 | 時間 | 鏡頭運動 |", "|---|---|---|"]
        out += [f"| {s['shot']} | {s['start']:.2f}s–{s['end']:.2f}s | {s['summary'] or '太短，沒有量'} |" for s in observation["camera"]]
        out.append("")
    out += [f"## 剪接點（來源：{observation['shots_source']}）", "", cuts, "", "## 表演節拍", ""]
    if not observation["beats"]:
        out.append("未記錄到節拍。")
    for i, beat in enumerate(observation["beats"], 1):
        tags = ", ".join(beat["tags"]) or "-"
        out += [
            f"### Shot {beat['shot']:02d} / Beat {i:03d}：{beat['start']:.2f}s – {beat['end']:.2f}s",
            "",
            f"- 主動者：{beat['initiator'] or 'unknown'}　標籤：{tags}",
        ]
        if beat.get("sources"):
            out.append(f"- 合併自逐段記錄：{_ranges(beat['sources'])}")
        if beat.get("mood"):
            out.append(f"- 氣氛（模型判斷，非觀察）：{beat['mood']}")
        for line in beat.get("camera_measured") or []:
            out.append(f"- 鏡頭運動（量測）：{line}")
        out += ["", beat["desc"], ""]
        if beat.get("details"):
            out += ["細節（模型逐人回答，未經覆核）：", *[f"- {line}" for line in details_text(beat["details"])], ""]
        if beat.get("dialogue"):
            out += ["對話（語音轉錄）："]
            out += [f"- [{d['start']:.2f}s–{d['end']:.2f}s] {d['text']}" for d in beat["dialogue"]]
            out.append("")
        for kf in beat["keyframes"]:
            label = f"{kf['frame']} @ {kf['time']:.2f}s" + (f"（{kf['role']}）" if kf["role"] else "")
            if kf.get("file"):
                out += [f"**{label}** {kf['desc']}", "", f"![{kf['frame']}]({kf['file']})", ""]
            else:
                out += [f"**{label}** 關鍵幀未交付（擷取失敗）", ""]
    return "\n".join(out) + "\n"
