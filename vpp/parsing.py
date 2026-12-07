"""Extract a JSON object from untrusted model output."""
from __future__ import annotations

import json
import re
from typing import Any

_FENCE = re.compile(r"```(?:json)?[ \t]*\n(.*?)```", re.DOTALL | re.IGNORECASE)


class ParseError(ValueError):
    pass


def _as_object(value: Any) -> dict:
    if not isinstance(value, dict):
        raise ParseError("top-level JSON value is not an object")
    return value


def extract_json(text: Any) -> dict:
    """Return the JSON object in `text`.

    Preference: the last fenced block, then the whole text, then the last
    top-level object embedded in prose. Raises ParseError instead of
    returning an empty result, so callers must handle failure explicitly.
    """
    if not isinstance(text, str) or not text.strip():
        raise ParseError("empty response")
    blocks = _FENCE.findall(text)
    if blocks:
        try:
            return _as_object(json.loads(blocks[-1]))
        except json.JSONDecodeError as exc:
            raise ParseError(f"invalid JSON in fenced block: {exc}") from exc
    try:
        return _as_object(json.loads(text))
    except json.JSONDecodeError:
        pass
    decoder, found, pos = json.JSONDecoder(), None, text.find("{")
    while pos != -1:
        try:
            value, end = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            pos = text.find("{", pos + 1)
            continue
        if isinstance(value, dict):
            found = value
        pos = text.find("{", end)
    if found is None:
        raise ParseError("no JSON object found")
    return found
