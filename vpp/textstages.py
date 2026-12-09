"""Text-only stages on a finished run: the performance narrative and the consistency review."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Callable

from pydantic import BaseModel, ConfigDict, field_validator

from . import corrections, llm, media, store
from .config import PipelineConfig
from .pipeline import PROMPT_DIR, ask_json

BEATS_PER_CALL = 40


class Issue(BaseModel):
    model_config = ConfigDict(extra="ignore")
    beats: list[int] = []
    issue: str

    @field_validator("beats", mode="before")
    @classmethod
    def _ints(cls, value):
        return [v for v in value if isinstance(v, int) and not isinstance(v, bool)] if isinstance(value, list) else []


class Review(BaseModel):
    model_config = ConfigDict(extra="ignore")
    spatial_issues: list[Issue]
    temporal_issues: list[Issue]


def observation_sha(observation: dict) -> str:
    """Identity of the observed content; later stages record it so stale results can be detected."""
    content = {k: observation.get(k) for k in ("characters", "setting", "shots", "beats")}
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def load_run(run_dir: Path, cfg: PipelineConfig) -> tuple[dict, dict]:
    try:
        observation = json.loads((Path(run_dir) / "observation.json").read_text(encoding="utf-8"))
        source = json.loads((Path(run_dir) / "source.json").read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"{run_dir} is not a finished run (run `vpp run` first): {exc}") from exc
    if source["prompt_mode"] != cfg.prompt_mode:
        raise ValueError(f"run was observed in {source['prompt_mode']} but config says {cfg.prompt_mode}")
    return corrections.overlay(Path(run_dir), observation), source


def _read(rel: str) -> str:
    return (PROMPT_DIR / rel).read_text(encoding="utf-8").strip()


def _header(observation: dict) -> list[str]:
    lines = [f"場景：{observation.get('setting') or 'unknown'}", "", "角色："]
    lines += [f"- {c['id']}：{c['desc']}" for c in observation.get("characters", [])] or ["- unknown"]
    cuts = ", ".join(f"{c:.2f}s" for c in observation.get("shots", [])) or "無"
    return lines + ["", f"剪接點：{cuts}", ""]


def _beat_lines(numbered: list[tuple[int, dict]]) -> list[str]:
    lines = []
    for n, beat in numbered:
        lines += [
            f"Beat {n}｜{beat['start']:.2f}s–{beat['end']:.2f}s｜主動者 {beat['initiator'] or 'unknown'}"
            f"｜攝影 {beat.get('camera') or 'unknown'}",
            beat["desc"],
        ]
        if beat.get("mood"):
            lines.append(f"氣氛（模型判斷）：{beat['mood']}")
        lines += [f"對話 [{d['start']:.2f}s–{d['end']:.2f}s] {d['text']}" for d in beat.get("dialogue", [])]
        lines.append("")
    return lines


def _chunks(beats: list[dict]) -> list[list[tuple[int, dict]]]:
    numbered = list(enumerate(beats, 1))
    return [numbered[i:i + BEATS_PER_CALL] for i in range(0, len(numbered), BEATS_PER_CALL)]


def _key(system: str, model_cfg, sha: str) -> str:
    blob = json.dumps([system, model_cfg.api_base, model_cfg.model, model_cfg.temperature, sha], ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _cached(path: Path, key: str):
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    return record if record["key"] == key and record["status"] == llm.OK else None


def narrative(
    run_dir: Path, cfg: PipelineConfig, log: Callable[[str], None] = print, backoff: float = 2.0
) -> dict:
    """Write narrative.md: one continuous essay built only from the observations."""
    run_dir = Path(run_dir)
    observation, source = load_run(run_dir, cfg)
    model_cfg = cfg.cards.llm or cfg.llm
    system = _read(f"modes/{source['prompt_mode']}.md") + "\n\n" + _read("narrative.md")
    sha = observation_sha(observation)
    key = _key(system, model_cfg, sha)
    cache, target = run_dir / "narrative.json", run_dir / "narrative.md"
    def publish(parts: list[str]) -> None:
        store.write_text(target, f"# 完整表演短文：{source['file']}\n\n" + "\n\n".join(parts) + "\n")

    record = _cached(cache, key)
    if record is not None:
        if not target.is_file():  # restore a deleted file from the checkpoint
            publish(record["parts"])
        return {**record, "llm_calls": 0}

    record = {"key": key, "observation_sha": sha, "status": llm.OK, "detail": "", "parts": []}
    calls = 0
    if not observation["beats"]:
        record.update(status=llm.FAILED, detail="no beats to describe")
    for part in _chunks(observation["beats"]):
        log(f"[narrative] beats {part[0][0]}-{part[-1][0]}")
        lines = _header(observation)
        if record["parts"]:
            lines += ["前文結尾：", record["parts"][-1][-300:], ""]
        text = "\n".join(lines + ["觀察記錄："] + _beat_lines(part))
        result = llm.chat(model_cfg, llm.build_messages(system, text, []), backoff=backoff)
        calls += 1
        if result.status != llm.OK:
            record.update(status=result.status, detail=result.detail)
            break
        record["parts"].append(result.text.strip())
    if record["status"] == llm.OK:
        publish(record["parts"])
    else:
        target.unlink(missing_ok=True)
    store.write_json(cache, record)
    log(f"[narrative] {record['status']}")
    return {**record, "llm_calls": calls}


def _evidence(run_dir: Path, beat: dict, limit: int) -> list[dict]:
    """The beat's evidence frames that exist on disk, at most `limit`."""
    found = [kf for kf in beat.get("keyframes", []) if kf.get("file") and (run_dir / kf["file"]).is_file()]
    return found[:limit]


def _frame_groups(run_dir: Path, beats: list[dict], limit: int) -> tuple[list[list[tuple[int, dict, list[dict]]]], int]:
    """Beats grouped so that one call carries at most `limit` frames; also how many beats have no frame."""
    groups: list[list[tuple[int, dict, list[dict]]]] = []
    count, missing = 0, 0
    for n, beat in enumerate(beats, 1):
        frames = _evidence(run_dir, beat, limit)
        if not frames:
            missing += 1
            continue
        if not groups or count + len(frames) > limit:
            groups.append([])
            count = 0
        groups[-1].append((n, beat, frames))
        count += len(frames)
    return groups, missing


def _frame_request(run_dir: Path, observation: dict, group, width: int) -> tuple[str, list[tuple[str, Path]]]:
    lines = _header(observation) + ["節拍記錄（各節拍的證據影格附在後面）："]
    images = []
    for n, beat, frames in group:
        lines += _beat_lines([(n, beat)])[:-1]
        for kf in frames:
            lines.append(f"- {kf['frame']}（{kf['time']:.2f}s，{kf['role']}）：{kf.get('desc') or 'unknown'}")
            small = media.downscale(run_dir / kf["file"], run_dir / "frames" / "review" / f"{kf['frame']}.jpg", width)
            images.append((f"[Beat {n} | {kf['frame']} | {kf['time']:.2f}s | {kf['role']}]", small))
        lines.append("")
    return "\n".join(lines), images


def review(
    run_dir: Path, cfg: PipelineConfig, log: Callable[[str], None] = print, backoff: float = 2.0
) -> dict:
    """Ask a model to look for spatial and temporal contradictions between beats. Feeds G4 and G5.

    With `review.frames` a second pass shows the reviewer each beat's evidence frames and asks whether
    the text matches them; its findings land in the same two lists, marked `basis: frames`.
    """
    run_dir = Path(run_dir)
    observation, source = load_run(run_dir, cfg)
    model_cfg = cfg.review.llm or cfg.cards.llm or cfg.llm
    system = _read("review.md")
    frames_system = _read("review_frames.md") if cfg.review.frames else ""
    width = cfg.sampling.vlm_image_max_width
    sha = observation_sha(observation)
    key = _key(system, model_cfg, sha)
    if cfg.review.frames:
        key = _key(json.dumps([system, frames_system, width, model_cfg.max_frames_per_call]), model_cfg, sha)
    cache = run_dir / "review.json"
    record = _cached(cache, key)
    if record is not None:
        return {**record, "llm_calls": 0}

    total = len(observation["beats"])
    parts = _chunks(observation["beats"])
    record = {
        "key": key, "observation_sha": sha, "status": llm.OK, "detail": "", "model": model_cfg.model,
        "chunks": len(parts), "spatial_issues": [], "temporal_issues": [], "dropped": 0,
        "frames": cfg.review.frames, "frames_shown": 0, "beats_without_frames": 0,
    }
    calls = 0

    def ask(prompt: str, text: str, images, allowed: set[int], basis: str) -> bool:
        nonlocal calls
        answer = ask_json(model_cfg, prompt, text, images, Review, backoff)
        calls += answer["attempts"]
        if answer["status"] != llm.OK:
            record.update(status=answer["status"], detail=answer["detail"])
            return False
        for field in ("spatial_issues", "temporal_issues"):
            for issue in getattr(answer["value"], field):
                # An issue must point at beats that exist; otherwise it cannot be checked by a person.
                if issue.beats and set(issue.beats) <= allowed and issue.issue.strip():
                    record[field].append({"beats": issue.beats, "issue": issue.issue.strip(), "basis": basis})
                else:
                    record["dropped"] += 1
        return True

    for part in parts:
        log(f"[review] beats {part[0][0]}-{part[-1][0]}")
        text = "\n".join(_header(observation) + ["節拍記錄："] + _beat_lines(part))
        if not ask(system, text, [], {n for n, _ in part}, "record"):
            break
    if cfg.review.frames and record["status"] == llm.OK:
        groups, record["beats_without_frames"] = _frame_groups(
            run_dir, observation["beats"], model_cfg.max_frames_per_call)
        for group in groups:
            log(f"[review] frames of beats {group[0][0]}-{group[-1][0]}")
            text, images = _frame_request(run_dir, observation, group, width)
            if not ask(frames_system, text, images, {n for n, _, _ in group}, "frames"):
                break
            record["frames_shown"] += len(images)
    store.write_json(cache, record)
    log(f"[review] {record['status']}: {len(record['spatial_issues'])} spatial, "
        f"{len(record['temporal_issues'])} temporal issue(s) across {total} beat(s)")
    return {**record, "llm_calls": calls}
