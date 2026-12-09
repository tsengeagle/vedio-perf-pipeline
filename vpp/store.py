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


def _history() -> Path:
    return Path(os.environ.get("VPP_HOME") or Path.home() / ".vpp") / "videos.json"


def remembered_videos() -> list[str]:
    """The videos this user has worked on with this machine, oldest first."""
    try:
        data = json.loads(_history().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [p for p in data if isinstance(p, str)] if isinstance(data, list) else []


def remember_video(video: Path) -> None:
    """Note that the video was worked on, so the interface can list it. Never stops the work itself."""
    try:
        path = str(Path(video).resolve())
        known = remembered_videos()
        if path not in known:
            write_json(_history(), known + [path])
    except OSError:
        pass
