"""Changing single settings in the config file from the interface, leaving its comments and layout alone."""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from . import store
from .config import PipelineConfig

# What a change costs: "run" starts a new run directory (cast scan and its review are done again),
# "observe" asks the observation again in the same run, "cast" only changes the next cast scan.
_NEW_RUN = "改了會另開一個執行目錄：角色掃描、角色覆核、觀察都要重做。"
_AGAIN = "改了之後按「重新觀察」，各區間會重新觀察；角色掃描不必重做。"
FIELDS = [
    {"name": "sampling.fine_fps", "kind": "number", "label": "觀察取樣（每秒幾格）",
     "hint": "2 是每 0.5 秒一格，4 是每 0.25 秒一格。格數越多，請求越多、越慢。" + _NEW_RUN},
    {"name": "llm.max_frames_per_call", "kind": "int", "label": "每次請求最多幾張圖",
     "hint": "和取樣一起決定一次請求看多長：8 張、每秒 2 格就是 4 秒。受顯示卡記憶體限制。" + _NEW_RUN},
    {"name": "sampling.vlm_image_max_width", "kind": "int", "label": "交給模型的圖寬（像素）",
     "hint": "越大看得越細，也越吃記憶體。" + _NEW_RUN},
    {"name": "sampling.scene_threshold", "kind": "number", "label": "剪接偵測門檻的預設值（0 到 1）",
     "hint": "新加入的影片先用這個值偵測。每支影片可以在它的「剪接偵測」那一步各自調，後面的步驟會跟著那個值，不必回來改這裡。"},
    {"name": "llm.model", "kind": "text", "label": "模型", "hint": "後端回報的模型 id。" + _NEW_RUN},
    {"name": "cast.frames_per_shot", "kind": "int", "label": "角色掃描每個鏡頭看幾張", "hint": "下一次「重新掃描角色」才會用到。"},
    {"name": "observe.per_person", "kind": "bool", "label": "逐人觀察", "hint": "每個在場的人各寫一段。" + _AGAIN},
    {"name": "beats.unit", "kind": "choice", "choices": ["segment", "phase"], "label": "beat 單位",
     "hint": "phase：同一個鏡頭裡描述相近的相鄰區間合併成一個 beat；segment：每個區間一個。只影響沒有標註的影片，重新觀察時生效。"},
    {"name": "pose.enabled", "kind": "bool", "label": "姿態偵測", "hint": "角色掃描時量每個人的關節，交給觀察當依據。" + _AGAIN},
    {"name": "camera.enabled", "kind": "bool", "label": "鏡頭偵測",
     "hint": "量每個鏡頭的橫移、俯仰、推近拉遠、手持晃動，不用模型。需要 OpenCV；沒裝會略過。" + _AGAIN},
    {"name": "cast.look", "kind": "bool", "label": "服裝分欄",
     "hint": "角色掃描後每個角色多問一次：上身、下身、鞋襪、配件、頭髮、體型與膚色。在角色覆核頁可以改；改了之後各區間會重新觀察。"},
    {"name": "observe.details", "kind": "bool", "label": "逐人細節",
     "hint": "逐人觀察時每個人多回答表情、手腳位置、肌肉與皮膚、服裝狀態，收在描述旁邊，不混進描述。模型要寫的字大約加倍。" + _AGAIN},
    {"name": "comfyui.api_base", "kind": "text", "label": "ComfyUI 的位址", "hint": "預設 http://127.0.0.1:8188。"},
    {"name": "comfyui.workflow", "kind": "text", "label": "ComfyUI 工作流程檔",
     "hint": "在 ComfyUI 用「Export (API)」匯出的 JSON 檔完整路徑，正向提示詞的欄位要寫成 {{prompt}}。產圖或產影片由這個檔決定。"},
    {"name": "comfyui.width", "kind": "int", "label": "生成的寬度（像素）", "hint": "高度依生成卡的畫面比例算，兩者都取 16 的倍數。"},
    {"name": "comfyui.seed", "kind": "int", "label": "生成的種子", "hint": "同一張卡用同一個種子會得到一樣的結果；想換一批就改這個數字。"},
    {"name": "pose.fps", "kind": "number", "label": "姿態偵測取樣（每秒幾格）", "hint": "預設 4。" + _AGAIN},
]
_BY_NAME = {f["name"]: f for f in FIELDS}


class ConfigEditError(ValueError):
    pass


def fields(cfg: PipelineConfig) -> list[dict]:
    """The settings the interface offers, each with its value now."""
    data = cfg.model_dump()
    return [{**f, "value": data[f["name"].split(".")[0]][f["name"].split(".")[1]]} for f in FIELDS]


def _coerce(field: dict, value):
    try:
        if field["kind"] == "bool":
            if not isinstance(value, bool):
                raise ValueError
            return value
        if field["kind"] == "int":
            if float(value) != int(float(value)):
                raise ValueError
            return int(float(value))
        if field["kind"] == "number":
            return float(value)
        value = str(value).strip()
        if field["name"] == "comfyui.workflow":
            value = value.strip('"')   # a path copied from the file manager comes with quotes
        if not value or (field["kind"] == "choice" and value not in field["choices"]):
            raise ValueError
        return value
    except (TypeError, ValueError):
        raise ConfigEditError(f"「{field['label']}」的值不能用：{value!r}") from None


def _written(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{value:g}" if isinstance(value, float) else str(value)
    return json.dumps(value, ensure_ascii=False)


def set_value(text: str, section: str, key: str, value) -> str:
    """The file's text with one `section: key:` set. Other lines, and a comment after the value, stay as they are."""
    lines = text.splitlines()
    head = next((i for i, line in enumerate(lines) if re.match(rf"{re.escape(section)}\s*:", line)), None)
    if head is None:
        return "\n".join(lines + ["", f"{section}:", f"  {key}: {_written(value)}"]) + "\n"
    end = next((i for i in range(head + 1, len(lines)) if lines[i].strip() and not lines[i][0].isspace() and not lines[i].startswith("#")),
               len(lines))
    for i in range(head + 1, end):
        found = re.match(rf"(\s+{re.escape(key)}\s*:\s*)(\"[^\"]*\"|'[^']*'|[^#\s]*)(.*)$", lines[i])
        if found:
            lines[i] = found.group(1) + _written(value) + found.group(3)
            break
    else:
        lines.insert(head + 1, f"  {key}: {_written(value)}")
    return "\n".join(lines) + "\n"


def apply(path: Path, changes: dict) -> list[str]:
    """Write the changed settings into the config file; nothing is written unless the result is a valid config.
    Returns the names that changed."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    before = {f["name"]: f["value"] for f in fields(PipelineConfig.model_validate(yaml.safe_load(text)))}
    changed = []
    for name, raw in changes.items():
        field = _BY_NAME.get(name)
        if field is None:
            raise ConfigEditError(f"不能從這裡改的設定：{name}")
        value = _coerce(field, raw)
        if value != before[name]:
            text = set_value(text, *name.split("."), value)
            changed.append(name)
    if not changed:
        return []
    try:
        after = {f["name"]: f["value"] for f in fields(PipelineConfig.model_validate(yaml.safe_load(text)))}
    except ValueError as exc:
        raise ConfigEditError("這樣改設定檔會不合規定：" + str(exc).splitlines()[-1].strip()) from exc
    if any(after[name] != _coerce(_BY_NAME[name], changes[name]) for name in changed):
        raise ConfigEditError("設定檔的寫法這裡改不動（例如同一個設定寫了兩次）；請直接編輯設定檔")
    store.write_text(path, text)
    return changed
