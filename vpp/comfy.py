"""Hand each generation card to a ComfyUI server and keep what it makes.

ComfyUI runs a workflow: a graph of nodes saved as JSON. Which model, sampler and output (still image or
video) is used is all in that graph, so this stage does not know or care: it takes a workflow the person
exported from ComfyUI ("Export (API)"), puts the card's values where the workflow has placeholders, queues
it, waits, and downloads the outputs into `generated/` in the run directory.

Placeholders, written into the workflow's text fields:

    {{prompt}}    the card's prompt, all sections        {{seed}}     the configured seed plus the card's number
    {{title}}     the card's title                       {{width}}    {{height}}    from the card's aspect ratio
    {{seconds}}   the card's duration                    {{frames}}   seconds x configured frames a second, plus one
    {{image}}     the card's first evidence frame, uploaded to the server first (for image-to-video)
    {{name}}      the card's id, e.g. card_003 (for a save node's file name prefix)

A field that is nothing but one placeholder takes the value's own type (a number stays a number).
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Callable, Optional

from . import store

FOLDER = "generated"
FILE = "generated.json"
PAGE = "generated.md"
OK, FAILED = "OK", "FAILED"
_VIDEO = {".mp4", ".webm", ".mov", ".mkv"}


class ComfyError(Exception):
    """The server could not be used, or refused the workflow; the message is for the person."""


def _call(url: str, data: Optional[bytes] = None, headers: Optional[dict] = None, timeout: float = 30) -> bytes:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers or {}), timeout=timeout) as reply:
            return reply.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:600]
        raise ComfyError(f"ComfyUI 回了 {exc.code}：{detail}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise ComfyError(f"連不上 ComfyUI（{url.split('/', 3)[2]}）：{getattr(exc, 'reason', exc)}") from exc


def load_workflow(path: str) -> dict:
    """The exported workflow. The editor's own save format is told apart: it cannot be queued."""
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ComfyError(f"讀不到工作流程檔 {path}：{exc.strerror or exc}") from exc
    except ValueError as exc:
        raise ComfyError(f"工作流程檔 {path} 不是 JSON：{exc}") from exc
    if not isinstance(data, dict) or "nodes" in data or not all(isinstance(n, dict) and "class_type" in n for n in data.values()):
        raise ComfyError(f"{path} 不是 API 格式的工作流程；在 ComfyUI 用「Export (API)」匯出（選單 Workflow → Export (API)）")
    if "{{prompt}}" not in json.dumps(data):
        raise ComfyError(f"{path} 裡沒有 {{{{prompt}}}}；把正向提示詞那個文字欄位的內容改成 {{{{prompt}}}} 再匯出")
    return data


def size(aspect: str, width: int) -> tuple[int, int]:
    """Width and height for the card's aspect ratio ("640:267"), both multiples of 16 as video models want."""
    try:
        w, h = (float(v) for v in aspect.split(":"))
        ratio = w / h
    except (ValueError, ZeroDivisionError):
        ratio = 16 / 9
    snap = lambda v: max(16, int(round(v / 16)) * 16)  # noqa: E731
    return snap(width), snap(width / ratio)


def fill(workflow, values: dict):
    """The workflow with its placeholders replaced."""
    if isinstance(workflow, dict):
        return {key: fill(value, values) for key, value in workflow.items()}
    if isinstance(workflow, list):
        return [fill(value, values) for value in workflow]
    if not isinstance(workflow, str):
        return workflow
    for name, value in values.items():
        if workflow.strip() == "{{" + name + "}}":
            return value
    for name, value in values.items():
        workflow = workflow.replace("{{" + name + "}}", str(value))
    return workflow


def _upload(base: str, image: Path) -> str:
    """Send a picture to the server's input folder; returns the name the workflow refers to it by."""
    boundary = uuid.uuid4().hex
    name = f"vpp_{hashlib.sha256(image.read_bytes()).hexdigest()[:16]}{image.suffix}"
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n").encode() + image.read_bytes() + (
        f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n--{boundary}--\r\n').encode()
    reply = json.loads(_call(f"{base}/upload/image", body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}, 120))
    return "/".join(p for p in (reply.get("subfolder"), reply["name"]) if p)


def _outputs(entry: dict) -> list[dict]:
    """Every file the finished workflow reports, whatever its nodes call the list (images, gifs, videos...)."""
    found = []
    for node in (entry.get("outputs") or {}).values():
        for items in node.values():
            if isinstance(items, list):
                found += [i for i in items if isinstance(i, dict) and i.get("filename") and i.get("type") != "temp"]
    return found


def run_one(base: str, graph: dict, target: Path, timeout: float, wait: float = 2.0) -> list[str]:
    """Queue one filled workflow, wait for it and download its outputs into `target`. Returns the file names."""
    client = uuid.uuid4().hex
    reply = json.loads(_call(f"{base}/prompt", json.dumps({"prompt": graph, "client_id": client}).encode("utf-8"),
                             {"Content-Type": "application/json"}))
    if reply.get("node_errors"):
        raise ComfyError("ComfyUI 不接受這個工作流程：" + json.dumps(reply["node_errors"], ensure_ascii=False)[:600])
    prompt_id = reply["prompt_id"]
    deadline = time.monotonic() + timeout
    while True:
        entry = json.loads(_call(f"{base}/history/{prompt_id}")).get(prompt_id)
        if entry:
            break
        if time.monotonic() > deadline:
            raise ComfyError(f"等了 {timeout:g} 秒 ComfyUI 還沒做完（可以調高 comfyui.timeout）")
        time.sleep(wait)
    status = entry.get("status") or {}
    if status.get("status_str") == "error":
        said = next((m[1].get("exception_message") for m in status.get("messages") or [] if m and m[0] == "execution_error"), "")
        raise ComfyError(f"ComfyUI 執行失敗：{str(said).strip()[:600] or '沒有說明，請看 ComfyUI 的視窗'}")
    files = _outputs(entry)
    if not files:
        raise ComfyError("工作流程跑完了，但沒有輸出檔；它需要一個存檔的節點（Save Image、Save Video 之類）")
    target.mkdir(parents=True, exist_ok=True)
    for stale in target.iterdir():
        if stale.is_file():
            stale.unlink()
    names = []
    for item in files:
        query = urllib.parse.urlencode({"filename": item["filename"], "subfolder": item.get("subfolder", ""), "type": item.get("type", "output")})
        name = Path(item["filename"]).name
        (target / name).write_bytes(_call(f"{base}/view?{query}", timeout=300))
        names.append(name)
    return names


def _page(run_dir: Path, records: list[dict]) -> None:
    lines = ["# 生成結果", "", "每張生成卡交給 ComfyUI 產出的檔案，存在執行目錄的 `generated/`。", ""]
    for record in records:
        lines += [f"## {record['card']}：{record['title']}", ""]
        if record["status"] == OK:
            lines += [f"![{record['card']}]({FOLDER}/{record['card']}/{name})" for name in record["files"]]
        else:
            lines.append(f"沒有產出：{record['detail']}")
        lines.append("")
    store.write_text(run_dir / PAGE, "\n".join(lines))


def generate(run_dir: Path, cfg, log: Callable[[str], None] = print, wait: float = 2.0) -> dict:
    """One ComfyUI job per finished card. A card already made with the same filled workflow is kept."""
    run_dir = Path(run_dir)
    if not cfg.workflow:
        raise ComfyError("還沒指定 ComfyUI 的工作流程；在設定檔的 comfyui.workflow 填上 API 格式工作流程檔的路徑")
    base = cfg.api_base.rstrip("/")
    workflow = load_workflow(cfg.workflow)
    _call(f"{base}/system_stats", timeout=10)   # say so now if the server is not there, not after reading every card
    wants_image = "{{image}}" in json.dumps(workflow)
    cards = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((run_dir / "cards").glob("card_*.json"))]
    cards = [c for c in cards if c.get("status") == "OK"]
    if not cards:
        raise ComfyError("這次執行還沒有生成卡；先做「生成卡與短文」")
    kept = {r["card"]: r for r in (json.loads((run_dir / FILE).read_text(encoding="utf-8"))["cards"] if (run_dir / FILE).is_file() else [])}
    records = []
    for n, card in enumerate(cards, 1):
        prompt = (run_dir / "cards" / f"{card['id']}.prompt.txt").read_text(encoding="utf-8").strip()
        width, height = size(card.get("aspect_ratio") or "", cfg.width)
        values = {"prompt": prompt, "title": card["title"], "name": card["id"], "seed": cfg.seed + n, "width": width, "height": height,
                  "seconds": card["duration_seconds"], "frames": int(round(card["duration_seconds"] * cfg.fps)) + 1}
        record = {"card": card["id"], "title": card["title"], "status": FAILED, "detail": "", "files": []}
        try:
            first = next((e.get("file") for e in card.get("evidence") or [] if e.get("file") and (run_dir / e["file"]).is_file()), None)
            if wants_image and not first:
                raise ComfyError("工作流程要一張起始畫面（{{image}}），但這張卡沒有關鍵幀")
            key = hashlib.sha256(json.dumps([base, fill(workflow, {**values, "image": first or ""})], sort_keys=True,
                                            ensure_ascii=False).encode("utf-8")).hexdigest()
            old = kept.get(card["id"])
            if old and old.get("key") == key and old["status"] == OK and all((run_dir / FOLDER / card["id"] / f).is_file() for f in old["files"]):
                records.append(old)
                continue
            log(f"[comfyui] {n}/{len(cards)} {card['id']} {width}x{height} {card['duration_seconds']:g}s")
            if wants_image:
                values["image"] = _upload(base, run_dir / first)
            record.update(key=key, files=run_one(base, fill(workflow, values), run_dir / FOLDER / card["id"], cfg.timeout, wait), status=OK)
        except ComfyError as exc:
            record["detail"] = str(exc)
            log(f"[comfyui] {card['id']} failed: {exc}")
        records.append(record)
        store.write_json(run_dir / FILE, {"cards": records})
    store.write_json(run_dir / FILE, {"cards": records})
    _page(run_dir, records)
    made = sum(r["status"] == OK for r in records)
    return {"cards": len(records), "made": made, "failed": len(records) - made}


def is_video(name: str) -> bool:
    return Path(name).suffix.lower() in _VIDEO
