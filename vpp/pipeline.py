"""Observation pipeline: plan -> sample frames -> ask the VLM -> assemble evidence-backed output."""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

from pydantic import ValidationError

from . import audio, camera, cast, castpage, llm, people, media, phases, pose, report, store
from .assemble import merge_beats, merge_cuts, resolve_observation
from .config import PipelineConfig, fingerprint
from .keyframes import index_frames
from .parsing import ParseError, extract_json
from .planning import (
    Interval,
    coverage_gaps,
    fixed_chunks_by_shot,
    frame_timestamps,
    normalize_intervals,
    plan_two_tier,
    shot_spans,
    split_at_cuts,
    split_by_frame_budget,
)
from .schema import CoarseScan, Observation
from .timeline import build_timeline, slice_timeline, sound_activity

PROMPT_DIR = Path(__file__).parent / "prompts"
Transcriber = Callable[[Path, object], list]
# Part of the run fingerprint: a change to how segments are laid out must not reuse an older plan.
PLANNER = "per-shot"


@dataclass
class Segment:
    n: int
    interval: Interval
    fps: float
    frames: dict[str, float]


def load_prompts(mode: str) -> dict[str, str]:
    read = lambda rel: (PROMPT_DIR / rel).read_text(encoding="utf-8").strip()  # noqa: E731
    mode_text = read(f"modes/{mode}.md")
    prompts = {"observe": mode_text + "\n\n" + read("observe.md"), "pass1": read("pass1.md")}
    blob = json.dumps(prompts, sort_keys=True, ensure_ascii=False).encode("utf-8")
    prompts["sha"] = hashlib.sha256(blob).hexdigest()
    # Hashed apart from the rest, and only used when the scan is on, so runs without it keep their fingerprint.
    # The mode text is about describing action; in front of the cast rules it makes the model list one
    # person of a two-person shot twice (measured on clip02), so the scan goes without it.
    prompts["cast"] = read("cast.md")
    prompts["cast_sha"] = hashlib.sha256(prompts["cast"].encode("utf-8")).hexdigest()
    role, rules = read("people.md").split("\n---\n")
    prompts["people"] = (mode_text + "\n\n" + role, rules)
    prompts["people_sha"] = hashlib.sha256(json.dumps(prompts["people"], ensure_ascii=False).encode("utf-8")).hexdigest()
    role, rules = read("locate.md").split("\n---\n")
    # Without the mode text: with it in front, the model returns no boxes for most frames (measured on clip02).
    prompts["locate"] = (role, rules)
    # Read only when their switches are on, and part of what a segment was told, not of the run's fingerprint:
    # turning them on asks the segments again and keeps the cast and its review.
    prompts["look"] = tuple(read("look.md").split("\n---\n"))
    prompts["details"] = read("people_details.md")
    return prompts


def build_segments(plan: list[Interval], cfg: PipelineConfig) -> list[Segment]:
    """Split the plan into requests that fit the frame budget. Frame IDs are global and stable."""
    budget = cfg.llm.max_frames_per_call
    segments: list[Segment] = []
    counter = 1
    for iv in plan:
        fps = cfg.sampling.fine_fps if iv.tier == "fine" else cfg.sampling.coarse_fps
        overlap = min(round(cfg.sampling.overlap_seconds * fps), budget - 1)
        for part in split_by_frame_budget(iv, fps, budget, overlap):
            stamps = frame_timestamps(part.start, part.end, fps)
            segments.append(Segment(len(segments) + 1, part, fps, index_frames(stamps, counter)))
            counter += len(stamps)
    return segments


MAX_FEEDBACK_ANSWER = 6000


def _problems(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        lines = []
        for err in exc.errors()[:8]:
            where = ".".join(str(part) for part in err["loc"])
            what = err["msg"].removeprefix("Value error, ")
            lines.append(f"- {where}: {what}" if where else f"- {what}")
        return "\n".join(lines)
    return f"- {exc}"


def _with_feedback(messages: list[dict], raw: str, exc: Exception) -> list[dict]:
    """The original request, the answer that failed, and what was wrong with it.

    Only the latest failed answer is carried, so the request does not grow with every attempt.
    """
    return messages + [
        {"role": "assistant", "content": raw[:MAX_FEEDBACK_ANSWER] or "(empty answer)"},
        {"role": "user", "content": "上一次的回覆未通過檢查：\n" + _problems(exc)
            + "\n請修正上述問題，重新輸出完整的 JSON 物件，不要輸出其他文字。"},
    ]


def ask_json(cfg, system: str, user_text: str, images, model_cls, backoff: float) -> dict:
    """Ask until the answer parses and validates, up to max_retries extra attempts.

    A retry tells the model what was wrong with its last answer instead of repeating the request.
    """
    request = messages = llm.build_messages(system, user_text, images)
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    detail, raw, attempts = "", "", 0
    for _ in range(cfg.max_retries + 1):
        attempts += 1
        result = llm.chat(cfg, messages, model_cls.__name__.lower(), model_cls.model_json_schema(), backoff)
        for key in usage:
            usage[key] += int(result.usage.get(key) or 0)
        raw = result.text
        if result.status != llm.OK:
            # Refusals and truncation are outcomes, not glitches: record them, do not rephrase and retry.
            return {"status": result.status, "detail": result.detail, "raw": raw, "attempts": attempts, "usage": usage}
        try:
            value = model_cls.model_validate(extract_json(raw))
        except (ParseError, ValueError) as exc:
            detail = f"{type(exc).__name__}: {exc}"[:500]
            messages = _with_feedback(request, raw, exc)
            continue
        return {"status": llm.OK, "detail": "", "raw": raw, "attempts": attempts, "usage": usage, "value": value}
    return {"status": llm.INVALID, "detail": detail, "raw": raw, "attempts": attempts, "usage": usage}


MAX_SPLIT_DEPTH = 2
MIN_FRAMES_TO_SPLIT = 4


ROSTER_LABELS = "ABCDEFGH"


def extend_roster(roster: list[dict], reported: list[dict]) -> list[dict]:
    """Add characters whose label is new. A known label keeps its first description, so the
    roster stays the same for every later segment even when the model rewords it."""
    known = {c["id"].strip().upper() for c in roster}
    merged = list(roster)
    for character in reported:
        label = character["id"].strip().upper()
        if label and label not in known:
            known.add(label)
            merged.append({"id": label, "desc": character["desc"]})
    return merged


def next_label(roster: list[dict]) -> Optional[str]:
    known = {c["id"].strip().upper() for c in roster}
    return next((label for label in ROSTER_LABELS if label not in known), None)


def _merge_halves(first: Observation, second: Observation, shared: str) -> Observation:
    """Join two half-segment observations that overlap by one frame."""
    starts = {b.start_frame.strip().upper() for b in first.beats}
    later = [
        b for b in second.beats
        if not (b.start_frame.strip().upper() == shared and shared in starts)  # reported by both halves
    ]
    return Observation(
        characters=first.characters + [
            c for c in second.characters
            if c.id.strip().upper() not in {known.id.strip().upper() for known in first.characters}
        ],
        setting=first.setting or second.setting,
        shot_cuts=first.shot_cuts + second.shot_cuts,
        beats=first.beats + later,
        summary=second.summary or first.summary,
    )


def _observe(cfg, system: str, make_text, frames: dict[str, float], paths: dict, previous: str,
             backoff: float, depth: int = 0) -> dict:
    """Observe a set of frames. A truncated answer is retried as two halves with fewer frames each."""
    answer = ask_json(cfg, system, make_text(frames, previous), _labels(frames, paths), Observation, backoff)
    answer["splits"] = 1
    if answer["status"] != llm.TRUNCATED or len(frames) < MIN_FRAMES_TO_SPLIT or depth >= MAX_SPLIT_DEPTH:
        return answer
    ids = list(frames)
    mid = len(ids) // 2
    halves = []
    for part in (ids[: mid + 1], ids[mid:]):
        carried = halves[0]["value"].summary if halves else previous
        half = _observe(cfg, system, make_text, {f: frames[f] for f in part}, paths, carried or previous,
                        backoff, depth + 1)
        halves.append(half)
        if half["status"] != llm.OK:
            break
    merged = {
        "attempts": answer["attempts"] + sum(h["attempts"] for h in halves),
        "usage": {k: answer["usage"][k] + sum(h["usage"][k] for h in halves) for k in answer["usage"]},
        "splits": sum(h["splits"] for h in halves),
        "raw": "\n\n".join(h["raw"] for h in halves),
    }
    failed = next((h for h in halves if h["status"] != llm.OK), None)
    if failed is not None:
        return {**merged, "status": failed["status"], "detail": f"after splitting: {failed['detail']}"}
    value = _merge_halves(halves[0]["value"], halves[1]["value"], ids[mid])
    return {**merged, "status": llm.OK, "detail": "", "value": value}


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _adopt_former_names(run_dir: Path) -> None:
    """A run made before segments got their name keeps its checkpoints: move them to where they are read now."""
    old, new = run_dir / "windows", run_dir / "segments"
    if old.is_dir() and not new.exists():
        old.rename(new)
        for path in new.glob("w[0-9]*.json"):
            path.rename(path.with_name("s" + path.name[1:]))
    frames = run_dir / "frames"
    for path in frames.glob("w[0-9]*") if frames.is_dir() else []:
        if not (frames / ("s" + path.name[1:])).exists():
            path.rename(frames / ("s" + path.name[1:]))


def _labels(frames: dict[str, float], paths: dict[str, Path]) -> list[tuple[str, Path]]:
    return [(f"[{fid} | {ts:.2f}s]", paths[fid]) for fid, ts in frames.items() if fid in paths]


def _audio_timeline(video, info, cfg, run_dir: Path, transcriber: Optional[Transcriber]):
    """Returns (speech timeline or None, sound activity or None, status text for the report)."""
    wanted = cfg.audio.enabled or cfg.audio.sound_activity
    if not wanted:
        return None, None, "未讀取"
    if not info.has_audio:
        return None, None, "原片無音軌"
    speech = sounds = None
    if cfg.audio.enabled:
        cache = run_dir / "audio_timeline.json"
        speech = _read_json(cache)
        if speech is None:
            wav = media.extract_wav(video, run_dir / "audio.wav")
            segments = (transcriber or audio.transcribe)(wav, cfg.audio)
            speech = build_timeline(segments, cfg.audio.min_pause_seconds, info.duration)
            store.write_json(cache, speech)
    if cfg.audio.sound_activity:
        cache = run_dir / "sound_activity.json"
        sounds = _read_json(cache)
        if sounds is None:
            silences = media.detect_silences(video, cfg.audio.silence_db, cfg.audio.min_silence_seconds)
            sounds = sound_activity(silences, info.duration)
            store.write_json(cache, sounds)
    parts = (["語音逐字稿與停頓"] if speech is not None else []) + (["聲音活動（有無聲音）"] if sounds is not None else [])
    missing = "聲音的內容未分析" if speech is not None else "未轉錄語音，聲音的內容未分析"
    return speech, sounds, f"已讀取：{'、'.join(parts)}；{missing}"


def _same_cuts(a: list[float], b: list[float]) -> bool:
    return len(a) == len(b) and all(abs(x - y) <= 0.05 for x, y in zip(a, b))


def _found_cuts(video, cfg, out_root: Path) -> Optional[list[float]]:
    """What the detection finds in this video, kept beside the runs: asked before a run directory is chosen."""
    if not cfg.sampling.scene_detection:
        return None
    cache = Path(out_root) / f"cuts-{cfg.sampling.scene_threshold:g}.json"
    cached = _read_json(cache)
    if cached is None:
        cached = {"threshold": cfg.sampling.scene_threshold, "cuts": media.detect_cuts(video, cfg.sampling.scene_threshold)}
        store.write_json(cache, cached)
    return cached["cuts"]


def _detected_cuts(video, cfg, run_dir: Path, confirmed: Optional[list[float]] = None) -> Optional[list[float]]:
    """None when detection is switched off (the model's own cut reports are used instead).

    `confirmed`: cuts a person settled that are not the ones the detection finds; they are used as they are.
    """
    cache = run_dir / "shots.json"
    if confirmed is not None:
        if (_read_json(cache) or {}).get("cuts") != confirmed:
            store.write_json(cache, {"source": "annotation", "cuts": confirmed})
        return confirmed
    if not cfg.sampling.scene_detection:
        return None
    cached = _read_json(cache)
    if cached is None:
        cached = {"threshold": cfg.sampling.scene_threshold,
                  "cuts": media.detect_cuts(video, cfg.sampling.scene_threshold)}
        store.write_json(cache, cached)
    return cached["cuts"]


def _plan(video, info, cfg, prompts, run_dir: Path, stats: dict, log, backoff, cuts) -> list[Interval]:
    cache = run_dir / "plan.json"
    cached = _read_json(cache)
    if cached is not None:
        return [Interval(**item) for item in cached]
    samp = cfg.sampling
    if samp.strategy == "fixed":
        plan = fixed_chunks_by_shot(info.duration, samp.chunk_seconds, samp.overlap_seconds, cuts or [])
    else:
        whole = Interval(0.0, round(info.duration, 3), "", "coarse")
        raw: list[dict] = []
        parts = split_by_frame_budget(whole, samp.coarse_fps, cfg.llm.max_frames_per_call, 0)
        for n, part in enumerate(parts, 1):
            frames = index_frames(frame_timestamps(part.start, part.end, samp.coarse_fps), 1)
            paths = media.extract_frames(video, run_dir / "frames" / "pass1", frames, samp.vlm_image_max_width)
            log(f"[pass 1] {n}/{len(parts)} {part.start:.1f}s-{part.end:.1f}s")
            text = f"全片粗掃區段：{part.start:.2f}s 至 {part.end:.2f}s"
            answer = ask_json(cfg.llm, prompts["pass1"], text, _labels(frames, paths), CoarseScan, backoff)
            stats["llm_calls"] += answer["attempts"]
            if answer["status"] != llm.OK:
                # Unknown territory is read closely rather than skipped.
                raw.append({"start": part.start, "end": part.end, "reason": f"pass 1 {answer['status']}"})
                continue
            for item in answer["value"].intervals:
                start = frames.get(item.start_frame.strip().upper())
                end = frames.get(item.end_frame.strip().upper())
                if start is not None and end is not None:
                    raw.append({"start": start, "end": end + 1.0 / samp.coarse_fps, "reason": item.reason})
        # A cut is always worth a close look on both sides.
        raw += [{"start": cut - 1.0, "end": cut + 1.0, "reason": "剪接點"} for cut in cuts or []]
        fine, _ = normalize_intervals(raw, info.duration, samp.chunk_seconds)
        # One request never spans a cut, so a beat cannot run from one shot into the next.
        plan = split_at_cuts(plan_two_tier(fine, info.duration, samp.chunk_seconds), cuts or [])
    store.write_json(cache, [asdict(iv) for iv in plan])
    return plan


def _user_text(
    segment: Segment, frames: dict[str, float], cuts, characters: list[dict], previous: str,
    timeline, sounds, audio_status: str, present: Optional[list[dict]] = None, settled: bool = False,
    measured: Optional[Callable[[float, float], list[str]]] = None,
    filmed: Optional[Callable[[float, float], list[str]]] = None,
) -> str:
    """`settled` means the cast came from the cast scan and may not grow; `present` is who that scan
    found in this segment's shot (None when it could not tell)."""
    iv = segment.interval
    stamps = list(frames.values())
    if stamps and len(frames) < len(segment.frames):  # a half of a split segment
        iv = Interval(max(iv.start, stamps[0]), min(iv.end, round(stamps[-1] + 1.0 / segment.fps, 3)), iv.reason, iv.tier)
    lines = [f"## 分析區間：{iv.start:.2f}s 至 {iv.end:.2f}s"]
    if iv.reason:
        lines.append(f"定位原因：{iv.reason}")
    inside = []
    for cut in cuts or []:
        first = next((fid for fid, ts in frames.items() if ts >= cut - 1e-6), None)
        if iv.start < cut < iv.end and first:
            inside.append(f"- {cut:.2f}s（{first} 起為新鏡頭）")
    if inside:
        lines += ["", "### 已偵測到的剪接點（beat 不得跨越）"] + inside
    if characters and settled:
        lines += ["", "### 已知角色（已由前一個步驟確認；沿用這些代號，characters 照這份清單填）"] + [f"- {c['id']}：{c['desc']}" for c in characters]
        known = {c["id"] for c in characters}
        here = [p for p in present or [] if p["id"] in known]
        if present is not None and here:
            lines += ["", "### 這個鏡頭中的人（已確認；只描述這些人，不要描述名單以外的人）"]
            lines += [f"- {p['id']}（{p['position'] or '位置不明'}）" for p in here]
        elif present is not None:
            lines += ["", "### 這個鏡頭中的人", "（沒有辨識出已知角色）"]
    elif characters:
        spare = next_label(characters)
        rule = "同一個人沿用同一個代號" + (f"；畫面中的人不符合其中任何一位時，使用新的代號 {spare}" if spare else "")
        lines += ["", f"### 已知角色（{rule}）"] + [f"- {c['id']}：{c['desc']}" for c in characters]
    told = measured(iv.start, iv.end) if measured else []
    if told:
        lines += ["", pose.HEADER] + told
    moved = filmed(iv.start, iv.end) if filmed else []
    if moved:
        lines += ["", camera.HEADER] + moved
    if previous:
        lines += ["", "### 前一區間結束時的狀態", previous]
    fmt = lambda entries: [f"[{e['start']:.2f}s - {e['end']:.2f}s] {e['text']}" for e in entries]  # noqa: E731
    if timeline is None and sounds is None:
        lines += ["", "### 音訊時間軸", f"（{audio_status}）"]
    if timeline is not None:
        lines += ["", "### 音訊時間軸"] + (fmt(slice_timeline(timeline, iv.start, iv.end)) or ["（此區間無語音）"])
    if sounds is not None:
        lines += ["", "### 聲音活動（只表示有無聲音，不代表內容）"]
        lines += fmt(slice_timeline(sounds, iv.start, iv.end)) or ["（無資料）"]
    return "\n".join(lines)


def run(
    video: Path,
    cfg: PipelineConfig,
    out_root: Optional[Path] = None,
    transcriber: Optional[Transcriber] = None,
    log: Callable[[str], None] = print,
    backoff: float = 2.0,
    cuts: Optional[list[float]] = None,
    beats: Optional[list[tuple[float, float]]] = None,
    stage: Callable[[str], None] = lambda name: None,
) -> tuple[Path, dict]:
    """Run (or resume) the observation pipeline. Returns the run directory and health metrics.

    `cuts`: the cuts a person confirmed (an annotation's). Without them the detection's are used as they are.
    `beats`: the beats a person marked, as (start, end). The observation is cut at their edges and its records
    are merged into exactly these beats, across cuts where the person said so; elsewhere the model's own apply.
    `stage`: told "scan" once the run directory is there, and "observe" when the run has the cast it needs
    and goes on to the segments.
    """
    started = time.monotonic()
    video = Path(video).resolve()
    info = media.probe(video)
    prompts = load_prompts(cfg.prompt_mode)
    video_sha = store.sha256_file(video)
    extra = {"video_sha": video_sha, "prompt_sha": prompts["sha"], "planner": PLANNER}
    if cfg.cast.scan:
        extra["cast"] = f"{prompts['cast_sha']}:{cfg.cast.frames_per_shot}" + (":reviewed" if cfg.cast.review else "")
    if cfg.observe.per_person:
        extra["observe"] = f"people:{prompts['people_sha']}"
    out_root = Path(out_root) if out_root else video.parent / f"{video.stem}_output"
    confirmed, by_person = None, cuts is not None   # `cuts` is used for the model's own reports further down
    if cuts is not None:
        cuts = sorted(round(float(c), 3) for c in cuts)
        found = _found_cuts(video, cfg, out_root)
        # Confirming what the detection found changes nothing: it is the same run. Other cuts make other shots,
        # and everything after is per shot, so they are another run.
        if found is None or not _same_cuts(found, cuts):
            confirmed = cuts
            extra["cuts"] = hashlib.sha256(json.dumps(cuts).encode("utf-8")).hexdigest()[:12]
    fp = fingerprint(cfg, **extra)
    run_dir = store.open_run(out_root, fp, {"video": video.name, "video_sha256": video_sha})
    _adopt_former_names(run_dir)
    store.remember_video(video)
    stage("scan")   # the run directory is there: the cast first
    log(f"[init] {video.name} {info.duration:.2f}s -> {run_dir}")

    stats = {"llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    timeline, sounds, audio_status = _audio_timeline(video, info, cfg, run_dir, transcriber)
    detected = _detected_cuts(video, cfg, run_dir, confirmed)
    plan = _plan(video, info, cfg, prompts, run_dir, stats, log, backoff, detected)
    seen_camera: Optional[dict] = None   # what the camera does in each shot, measured; None when it was not
    if cfg.camera.enabled and detected is not None:
        try:
            seen_camera = camera.measure(video, run_dir, cfg.camera, shot_spans(info.duration, detected),
                                         (info.width, info.height), log)
        except camera.CameraUnavailable as exc:
            log(f"[camera] skipped: {exc}")

    def filmed_in(start: float, end: float) -> list[str]:
        return camera.lines(seen_camera, start, end)
    units = sorted((round(float(s), 3), round(float(e), 3)) for s, e in beats or [])
    if units:
        # A request ends where a marked beat ends, so that no record belongs to two of them. An edge next to
        # a cut or to another edge would leave a sliver nothing can be seen in.
        edges: list[float] = []
        for edge in sorted({t for unit in units for t in unit}):
            if all(abs(edge - other) >= 0.5 for other in [0.0, info.duration, *(detected or []), *edges]):
                edges.append(edge)
        plan = split_at_cuts(plan, edges)
    segments = build_segments(plan, cfg)

    records: list[dict] = []
    characters: list[dict] = []
    previous = setting = ""
    scanned, cast_stats = None, None
    measured: dict = {}   # what the pose model measured of each named person, per shot
    if cfg.cast.scan:
        scanned, cast_stats = cast.scan(
            video, run_dir, cfg.llm, prompts["cast"], shot_spans(info.duration, detected or []),
            min(cfg.cast.frames_per_shot, cfg.llm.max_frames_per_call), cfg.sampling.vlm_image_max_width,
            ask_json, log, backoff)
        stats["llm_calls"] += cast_stats["calls"]
        for key in ("prompt_tokens", "completion_tokens"):
            stats[key] += cast_stats[key]
        boxes, joints = None, None
        looks: dict = {}

        def look_at(cast_now: dict) -> None:
            if cfg.cast.look:
                found, look_stats = cast.describe(run_dir, cfg.llm, prompts["look"], cast_now, ask_json, log, backoff)
                looks.update(found)
                stats["llm_calls"] += look_stats["calls"]
                for key in ("prompt_tokens", "completion_tokens"):
                    stats[key] += look_stats[key]
        if cfg.pose.enabled:
            try:
                joints = pose.detect(video, run_dir, cfg.pose, scanned["shots"], (info.width, info.height), log)
            except pose.PoseUnavailable as exc:
                log(f"[pose] skipped: {exc}")
        if cfg.cast.review:
            review = cast.read_review(run_dir / cast.REVIEW_FILE)
            # Asked about the cast as it stands: the confirmed one once there is a review, whose boxes say where each is.
            look_at(cast.apply_review(scanned, review) if review else scanned)
            for c in (review or {}).get("characters") or []:
                # A review saved before the clothing was asked about goes on with what the model wrote, until corrected.
                c["look"] = c.get("look") or looks.get(c["id"]) or {}
            if cfg.cast.boxes:
                boxes, box_stats = cast.locate(run_dir, cfg.llm, prompts["locate"], scanned, ask_json, log, backoff)
                stats["llm_calls"] += box_stats["calls"]
                for key in ("prompt_tokens", "completion_tokens"):
                    stats[key] += box_stats[key]
            shown = review
            if joints is not None:
                boxes = pose.page_boxes(joints, boxes, review)
                shown = pose.carry_review(review, boxes) if review else None
            page = castpage.build(video, info.duration, run_dir, scanned, shown, boxes, looks)
            # Clothing the model has just described, on top of a review saved before it was asked: what the
            # observation is told about each person has to be seen by the person first, like the cast itself.
            unseen = review is not None and bool(looks) and not review.get("looked")
            if review is None or unseen:
                if unseen:
                    store.write_text(run_dir / cast.PENDING_FILE, "服裝欄位是新填的，請在角色覆核頁確認後存檔")
                    log("[cast] the clothing fields are new and nobody has checked them yet")
                log(f"[cast] waiting for review: {page}")
                raise cast.ReviewPending(page, run_dir / cast.REVIEW_FILE)
            (run_dir / cast.PENDING_FILE).unlink(missing_ok=True)
            scanned = cast.apply_review(scanned, review)
        else:
            look_at(scanned)
            for c in scanned["characters"]:
                if looks.get(c["id"]):
                    c["look"] = looks[c["id"]]
        if joints is not None:
            # Names come from the boxes a person confirmed; without a review, from the model's own.
            named = [b for b in scanned.get("boxes") or [] if not b["wrong"]] if scanned["source"] == "human" else \
                [{"frame": fid, **b} for fid, found in (boxes or {}).items() for b in found]
            measured = pose.identify(joints, named)
        characters = cast.leads(scanned["characters"])
    settled = bool(characters) and scanned is not None
    # Segments are told the cast, so a segment answered under another cast (the review was changed) is asked again.
    # Where the reviewer confirmed each person to be; told to the per-person observation, so part of what was told.
    places = cast.confirmed_places(scanned) if settled and cfg.observe.per_person else {}
    more = prompts["details"] if cfg.observe.per_person and cfg.observe.details else None
    told = hashlib.sha256(json.dumps(
        [characters, [s["present"] for s in scanned["shots"]]] + ([places] if places else [])
        + ([measured] if any(measured.values()) else [])
        + ([["camera", [s["summary"] for s in seen_camera["shots"]]]] if seen_camera else [])
        + ([["details", more]] if more else []), sort_keys=True).encode("utf-8")).hexdigest()[:12] if settled else (
        hashlib.sha256(json.dumps([s["summary"] for s in seen_camera["shots"]]).encode("utf-8")).hexdigest()[:12] if seen_camera else None)

    def shot_at(start: float) -> Optional[dict]:
        if not settled:
            return None
        return next((s for s in scanned["shots"] if s["start"] - 1e-6 <= start < s["end"] - 1e-6), None)

    def measured_in(start: float, end: float) -> list[str]:
        shot = shot_at(start)
        return pose.lines(measured, shot["shot"], start, end, cfg.pose.joint) if shot and measured else []

    def present_in(start: float) -> Optional[list[dict]]:
        shot = shot_at(start)
        return shot["present"] if shot else None

    stage("observe")
    for segment in segments:
        iv = segment.interval
        cache = run_dir / "segments" / f"s{segment.n:04d}.json"
        record = _read_json(cache)
        # The requests are numbered in order; marking beats moves their edges, and an answer about another stretch is no answer.
        if record is None or record["status"] != llm.OK or record.get("cast") != told or (record["start"], record["end"]) != (iv.start, iv.end):
            log(f"[observe] {segment.n}/{len(segments)} {iv.start:.1f}s-{iv.end:.1f}s ({iv.tier})")
            paths = media.extract_frames(
                video, run_dir / "frames" / f"s{segment.n:04d}", segment.frames, cfg.sampling.vlm_image_max_width
            )
            frames = {fid: segment.frames[fid] for fid in paths}
            make_text = lambda part, prev: _user_text(  # noqa: E731
                segment, part, detected, characters, prev, timeline, sounds, audio_status,
                present_in(segment.interval.start), settled, measured_in, filmed_in)
            call_started = time.perf_counter()  # monotonic() ticks every ~16 ms on Windows
            here = [p for p in present_in(iv.start) or [] if p["id"] in {c["id"] for c in characters}]
            if cfg.observe.per_person and here and frames:
                header = _user_text(segment, frames, detected, [], previous, timeline, sounds, audio_status,
                                    measured=measured_in, filmed=filmed_in)
                answer = people.observe(cfg.llm, prompts["people"], header, frames, _labels(frames, paths), here,
                                        characters, ask_json, backoff, places.get(shot_at(iv.start)["shot"]), more)
            else:
                answer = _observe(cfg.llm, prompts["observe"], make_text, frames, paths, previous, backoff)
            stats["llm_calls"] += answer["attempts"]
            for key in ("prompt_tokens", "completion_tokens"):
                stats[key] += answer["usage"][key]
            record = {
                "n": segment.n, "start": iv.start, "end": iv.end, "tier": iv.tier, "fps": segment.fps,
                "status": answer["status"], "detail": answer["detail"], "attempts": answer["attempts"],
                "splits": answer["splits"], "elapsed": round(time.perf_counter() - call_started, 4),
                "frames": frames, "raw": answer["raw"], "cast": told, "people": answer.get("people"),
                "observation": answer["value"].model_dump() if answer["status"] == llm.OK else None,
            }
            store.write_json(cache, record)
        records.append(record)
        if record["status"] == llm.OK:
            if not settled:  # a scanned cast is final; what a segment says about it is not taken over
                characters = extend_roster(characters, record["observation"]["characters"])
            previous = record["observation"]["summary"] or previous
            setting = setting or record["observation"].get("setting", "")

    beats, cuts, rejected = [], [], 0
    for record in records:
        if record["status"] != llm.OK:
            continue
        observed = Observation.model_validate(record["observation"])
        here = [p for p in present_in(record["start"]) or [] if p["id"] in {c["id"] for c in characters}]
        if record.get("people") and here:  # read again from the model's answer, so a change in how it is read applies
            observed = people.to_observation(record["people"], record["frames"], here, characters)
        resolved = resolve_observation(
            observed, record["frames"], record["fps"], record["n"],
            limit=record["end"],
        )
        beats += resolved["beats"]
        cuts += resolved["shots"]
        rejected += len(resolved["rejected"])
    beats = merge_beats(beats)
    model_cuts = merge_cuts(cuts)
    shots = detected if detected is not None else model_cuts
    for beat in beats:
        beat["shot"] = 1 + sum(cut <= beat["start"] + 1e-6 for cut in shots)

    segment_beats, phase_stats = beats, None
    if (cfg.beats.unit == "phase" or units) and beats:
        system = (PROMPT_DIR / "merge.md").read_text(encoding="utf-8").strip()
        beats, phase_stats = phases.consolidate(
            run_dir, cfg.llm, system, (PROMPT_DIR / "merge_people.md").read_text(encoding="utf-8").strip(), segment_beats, characters, setting, timeline,
            cfg.beats.similarity, cfg.beats.max_seconds, ask_json, log, backoff, units)
        stats["llm_calls"] += phase_stats["calls"]
        for key in ("prompt_tokens", "completion_tokens"):
            stats[key] += phase_stats[key]
    phases.attach_dialogue(beats, timeline)
    for beat in beats:
        # Beside the description: what was measured of the camera, and what each person's details were said to be.
        moved = [line[2:] for line in filmed_in(beat["start"], beat["end"])]
        if moved:
            beat["camera_measured"] = moved
        found = people.details(records, beat["start"], beat["end"])
        if found:
            beat["details"] = found

    written = failed = 0
    for beat in beats:
        for kf in beat["keyframes"]:
            name = f"{kf['frame']}_{kf['time']:07.2f}s.png"
            try:
                media.extract_png(video, kf["time"], run_dir / "keyframes" / name)
                kf["file"] = f"keyframes/{name}"
                written += 1
            except media.MediaError:
                kf["file"] = None
                failed += 1

    measured_any = settled and any(measured.values())
    observation = {
        # What the pose model measured, for the person who reviews the descriptions; absent when nothing was.
        **({"pose": pose.for_review(measured, scanned["shots"], beats, cfg.pose.joint)} if measured_any else {}),
        **({"camera": [{k: s[k] for k in ("shot", "start", "end", "summary")} for s in seen_camera["shots"]]} if seen_camera else {}),
        "video": video.stem, "characters": characters, "setting": setting, "shots": shots,
        "shots_source": "標註（人工確認，與偵測結果不同）" if confirmed is not None else "model" if detected is None
        else f"ffmpeg scene score > {cfg.sampling.scene_threshold:g}" + ("，經人工確認" if by_person else ""),
        "model_shots": model_cuts, "beat_unit": "annotation" if units else cfg.beats.unit, "beats": beats,
    }
    if scanned is not None:
        observation["cast"] = scanned
    if phase_stats is not None:
        # Kept so every phase can be traced back to what the model wrote for each segment.
        observation["segment_beats"] = [
            {k: b[k] for k in ("start", "end", "initiator", "tags", "desc", "segment", "shot")} for b in segment_beats
        ]
    by_status: dict[str, int] = {}
    for record in records:
        by_status[record["status"]] = by_status.get(record["status"], 0) + 1
    ok = [Interval(r["start"], r["end"]) for r in records if r["status"] == llm.OK]
    uncovered = sum(e - s for s, e in coverage_gaps(ok, info.duration))
    elapsed = time.monotonic() - started
    health = {
        "segments_total": len(records),
        "segments_by_status": by_status,
        "complete": by_status.get(llm.OK, 0) == len(records),
        "coverage_ok": max(0.0, 1.0 - uncovered / info.duration),
        "fine_seconds": sum(iv.end - iv.start for iv in plan if iv.tier == "fine"),
        "coarse_seconds": sum(iv.end - iv.start for iv in plan if iv.tier == "coarse"),
        "answer_retries": sum(r["attempts"] - r.get("splits", 1) - (r.get("splits", 1) > 1) for r in records),
        "segments_split": sum(r.get("splits", 1) > 1 for r in records),
        # Model time summed over all segments, including ones finished in earlier invocations.
        "model_seconds": round(sum(r.get("elapsed", 0.0) for r in records), 4),
        "rejected_references": rejected,
        "beats": len(beats),
        "beat_unit": cfg.beats.unit,
        "segment_beats": len(segment_beats),
        # A phase whose rewrite failed is described in its first segment beat's words.
        "phase_rewrites_by_status": phase_stats["by_status"] if phase_stats else {},
        "cast_shots_by_status": cast_stats["by_status"] if cast_stats else {},
        "cast_source": scanned["source"] if scanned else None,
        "keyframes_written": written,
        "keyframes_failed": failed,
        # The three below describe this invocation only; a resumed run reports less work.
        "llm_calls": stats["llm_calls"],
        "tokens": {"prompt": stats["prompt_tokens"], "completion": stats["completion_tokens"]},
        "elapsed_seconds": round(elapsed, 2),
    }
    source = {
        "file": video.name, "sha256": video_sha, "duration": info.duration, "width": info.width,
        "height": info.height, "fps": info.fps, "audio_status": audio_status,
        "fine_fps": cfg.sampling.fine_fps, "coarse_fps": cfg.sampling.coarse_fps,
        "prompt_mode": cfg.prompt_mode, "model": cfg.llm.model, "fingerprint": fp,
    }
    store.write_json(run_dir / "source.json", source)
    store.write_json(run_dir / "observation.json", observation)
    store.write_json(run_dir / "health.json", health)
    store.write_text(run_dir / "report.md", report.render(source, health, observation, records))
    log(f"[done] {health['beats']} beats, segments {by_status}, report: {run_dir / 'report.md'}")
    return run_dir, health


INTERMEDIATE = ("frames", "audio.wav")


def clean(run_dir: Path) -> int:
    """Delete files that can be regenerated (downscaled frames, extracted audio). Returns bytes freed.

    Checkpoints, evidence PNGs and reports are kept, so a cleaned run still resumes and still passes its gates.
    """
    import shutil

    run_dir = Path(run_dir)
    if not (run_dir / "manifest.json").is_file():
        raise ValueError(f"{run_dir} is not a run directory")
    freed = 0
    for name in INTERMEDIATE:
        target = run_dir / name
        if target.is_dir():
            freed += sum(f.stat().st_size for f in target.rglob("*") if f.is_file())
            shutil.rmtree(target)
        elif target.is_file():
            freed += target.stat().st_size
            target.unlink()
    return freed
