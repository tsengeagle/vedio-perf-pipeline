"""Minimal OpenAI-compatible chat client (stdlib only) with explicit outcome statuses."""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .config import LLMConfig

OK, BLOCKED, TRUNCATED, FAILED, INVALID = "OK", "BLOCKED", "TRUNCATED", "FAILED", "INVALID"
_RETRYABLE_HTTP = {408, 409, 429, 500, 502, 503, 504}


@dataclass
class LLMResult:
    status: str
    text: str = ""
    detail: str = ""
    usage: dict = field(default_factory=dict)


def build_messages(system: str, user_text: str, images: list[tuple[str, Path]]) -> list[dict]:
    content: list[dict] = [{"type": "text", "text": user_text}]
    for label, path in images:
        b64 = base64.b64encode(Path(path).read_bytes()).decode("ascii")
        content.append({"type": "text", "text": label})
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    return [{"role": "system", "content": system}, {"role": "user", "content": content}]


def _response_format(cfg: LLMConfig, name: str, schema: Optional[dict]) -> Optional[dict]:
    if cfg.response_format == "json_schema" and schema is not None:
        return {"type": "json_schema", "json_schema": {"name": name, "schema": schema}}
    if cfg.response_format == "json_object":
        return {"type": "json_object"}
    return None


def _interpret(body: dict) -> LLMResult:
    usage = body.get("usage") or {}
    try:
        choice = body["choices"][0]
        message = choice.get("message") or {}
    except (KeyError, IndexError, TypeError, AttributeError):
        return LLMResult(FAILED, detail="response has no choices", usage=usage)
    finish = choice.get("finish_reason")
    text = message.get("content") or ""
    if finish == "content_filter" or message.get("refusal"):
        return LLMResult(BLOCKED, text, str(message.get("refusal") or "content_filter"), usage)
    if finish == "length":
        return LLMResult(TRUNCATED, text, "output hit max_tokens", usage)
    if not isinstance(text, str) or not text.strip():
        return LLMResult(FAILED, detail="empty response", usage=usage)
    return LLMResult(OK, text, usage=usage)


def chat(
    cfg: LLMConfig,
    messages: list[dict],
    schema_name: str = "result",
    schema: Optional[dict] = None,
    backoff: float = 2.0,
) -> LLMResult:
    """One logical request. Transport problems are retried; model outcomes are not."""
    payload = {
        "model": cfg.model,
        "messages": messages,
        "temperature": cfg.temperature,
        "max_tokens": cfg.max_tokens,
    }
    fmt = _response_format(cfg, schema_name, schema)
    if fmt:
        payload["response_format"] = fmt
    request = urllib.request.Request(
        cfg.api_base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {cfg.api_key}"},
    )
    detail = ""
    for attempt in range(cfg.max_retries + 1):
        if attempt:
            time.sleep(backoff * attempt)
        try:
            with urllib.request.urlopen(request, timeout=cfg.timeout) as resp:
                return _interpret(json.loads(resp.read().decode("utf-8")))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:500]
            detail = f"HTTP {exc.code}: {body}"
            if exc.code not in _RETRYABLE_HTTP:
                break
        except (urllib.error.URLError, OSError, ValueError) as exc:
            detail = f"{type(exc).__name__}: {exc}"
    return LLMResult(FAILED, detail=detail)
