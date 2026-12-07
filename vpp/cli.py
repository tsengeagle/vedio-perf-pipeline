"""Command line entry point: `vpp doctor`, `vpp probe`."""
from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import sys
import urllib.error
import urllib.request

from . import media
from .config import load_config


def _utf8_console() -> None:
    # Windows consoles default to a legacy code page (cp950 on zh-TW).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _check_backend(api_base: str, api_key: str, model: str) -> tuple[bool, str]:
    req = urllib.request.Request(
        api_base.rstrip("/") + "/models", headers={"Authorization": f"Bearer {api_key}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            ids = [m.get("id") for m in json.load(resp).get("data", [])]
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, f"unreachable: {exc}"
    if model not in ids:
        return False, f"reachable, but model '{model}' is not listed"
    return True, f"model '{model}' available"


def doctor(config_path: str) -> int:
    checks: list[tuple[str, bool, str]] = []
    checks.append(("python >= 3.11", sys.version_info >= (3, 11), sys.version.split()[0]))
    for tool in ("ffmpeg", "ffprobe"):
        try:
            checks.append((tool, True, media.find_tool(tool)))
        except media.ToolNotFound as exc:
            checks.append((tool, False, str(exc)))
    try:
        cfg = load_config(config_path)
    except Exception as exc:  # report any config problem, do not crash
        checks.append(("config", False, f"{type(exc).__name__}: {exc}"))
        cfg = None
    else:
        checks.append(("config", True, config_path))
    if cfg is not None:
        ok, detail = _check_backend(cfg.llm.api_base, cfg.llm.api_key, cfg.llm.model)
        checks.append(("llm backend", ok, detail))
        if cfg.audio.enabled:
            has = importlib.util.find_spec("faster_whisper") is not None
            checks.append(("faster-whisper", has, "installed" if has else "pip install 'vpp[audio]'"))
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    return 0 if all(ok for _, ok, _ in checks) else 1


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    parser = argparse.ArgumentParser(prog="vpp")
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doctor", help="check tools, config and backend")
    d.add_argument("--config", default="config.yaml")
    p = sub.add_parser("probe", help="print source video metadata")
    p.add_argument("video")
    args = parser.parse_args(argv)
    if args.cmd == "doctor":
        return doctor(args.config)
    try:
        print(json.dumps(dataclasses.asdict(media.probe(args.video)), indent=2))
    except media.MediaError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
