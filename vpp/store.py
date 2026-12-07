"""Atomic file writes and fingerprint-keyed run directories."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any


def write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json(path: Path, data: Any) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def open_run(out_root: Path, fingerprint: str, meta: dict) -> Path:
    """Directory for one (video, config, prompt) combination. Reused on resume."""
    run = Path(out_root) / f"run-{fingerprint[:12]}"
    manifest = run / "manifest.json"
    if not manifest.exists():
        write_json(manifest, {"fingerprint": fingerprint, **meta})
    return run
