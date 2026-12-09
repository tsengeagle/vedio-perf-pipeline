"""What was done to a video and when: one line per event in `history.jsonl`, beside its run directories.

The files of a run say what there is now. They do not say that a step was run three times, that the second
time was stopped half way, or which run directory an earlier result went to. This does. It is a record for
the person to read; nothing decides anything from it.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

FILE = "history.jsonl"
# The steps of the interface, by the names used here.
STEPS = ("detect", "annotate", "scan", "cast", "observe", "review", "score", "text", "generate")
_paused = False


def _append(out_root: Path, events: list[dict], make: bool) -> bool:
    """Never stops the work itself: a history that cannot be written is a history that is missing.

    Without `make` nothing is written until the folder is there: a video that could not be read leaves no folder.
    """
    try:
        path = Path(out_root) / FILE
        if make:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.parent.is_dir():
            return False
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.writelines(json.dumps(event, ensure_ascii=False) + "\n" for event in events)
    except OSError:
        pass
    return True


@contextmanager
def paused() -> Iterator[None]:
    """For work done as part of another step, which is what gets recorded."""
    global _paused
    before, _paused = _paused, True
    try:
        yield
    finally:
        _paused = before


def root_of(run_dir: Path) -> Optional[Path]:
    """Where the history of a run directory's video is kept; None when the directory is not a run."""
    run_dir = Path(run_dir).resolve()
    return run_dir.parent if (run_dir / "manifest.json").is_file() else None


class Entry:
    """One run of a step, from its start to its end. A start without an end was stopped or crashed."""

    def __init__(self, out_root: Optional[Path], step: str, make: bool = False, **detail) -> None:
        self.out_root, self.id, self.result = out_root, uuid.uuid4().hex[:12], {}
        self.make, self.waiting = make, []   # events kept back until the folder of the runs is there
        self._write({"event": "start", "step": step, "pid": os.getpid(), **detail})

    def _write(self, event: dict) -> None:
        if self.out_root is None or _paused:
            return
        self.waiting.append({"id": self.id, "at": round(time.time(), 3), **event})
        if _append(self.out_root, self.waiting, self.make):
            self.waiting = []

    def step(self, step: str) -> None:
        """Which step the run is at: one command does the cast scan and then the observation."""
        self._write({"event": "step", "step": step})

    def end(self, outcome: str, **detail) -> None:
        self._write({"event": "end", "outcome": outcome, **self.result, **detail})


@contextmanager
def entry(out_root: Optional[Path], step: str, **detail) -> Iterator[Entry]:
    """Record a step that is run here. What the caller puts in `result`, and the outcome it sets there, is
    kept with the end; an exception is kept as an error and passed on."""
    record = Entry(out_root, step, **detail)
    try:
        yield record
    except BaseException as exc:
        record.end("stopped" if isinstance(exc, KeyboardInterrupt) else "error", detail=str(exc)[:300])
        raise
    record.end(record.result.pop("outcome", "ok"))


def note(out_root: Path, step: str, outcome: str = "ok", **detail) -> None:
    """A step that takes no time to speak of: a person saved something. Kept also before there is any run."""
    Entry(out_root, step, make=True, **detail).end(outcome)


def _alive(pid) -> bool:
    if not isinstance(pid, int):
        return False
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def read(out_root: Path, limit: int = 20) -> dict[str, list[dict]]:
    """The runs of each step, newest first, at most `limit` a step. Lines that cannot be read are left out.

    A run without an end is "running" while its process is there, and "interrupted" after.
    """
    runs: dict[str, dict] = {}
    try:
        lines = (Path(out_root) / FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for line in lines:
        try:
            event = json.loads(line)
            kind, key = event.pop("event"), event.pop("id")
            at = float(event.pop("at"))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if kind == "start":
            runs[key] = {**event, "started": at, "ended": None, "outcome": None}
        elif key in runs and kind == "step":
            runs[key]["step"] = event.get("step", runs[key]["step"])
        elif key in runs and kind == "end":
            runs[key].update({**event, "ended": at, "seconds": round(at - runs[key]["started"], 1)})
    by_step: dict[str, list[dict]] = {}
    # Started at the same moment, as far as the clock tells: the one written later is the newer.
    for _, run in sorted(enumerate(runs.values()), key=lambda item: (-item[1]["started"], -item[0])):
        if run["outcome"] is None:
            run["outcome"] = "running" if _alive(run.get("pid")) else "interrupted"
        run.pop("pid", None)
        by_step.setdefault(str(run.get("step")), []).append(run)
    return {step: found[:limit] for step, found in by_step.items()}
