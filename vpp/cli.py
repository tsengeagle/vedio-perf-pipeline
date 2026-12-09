"""Command line entry point: `vpp doctor`, `vpp probe`."""
from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import sys
import urllib.error
import urllib.request

import os
import tempfile
from pathlib import Path

from . import audio, cards, cast, gates, golden, history, humanreview, llm, media, pipeline, scoring, store, textstages
from .config import load_config
from .parsing import ParseError, extract_json
from .annotate import build_page
from . import comfy, corrections, reviewpage
from .sheet import build_sheet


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


_PROBE_SYSTEM = (
    "This is a vision test. Look at the image and answer with one JSON object only, "
    'in the form {"left": "<colour of the left half>", "right": "<colour of the right half>"}.'
)
_PROBE_SCHEMA = {
    "type": "object",
    "properties": {"left": {"type": "string"}, "right": {"type": "string"}},
    "required": ["left", "right"],
}


def _probe_once(cfg, image: Path) -> tuple[str, str]:
    """Returns (outcome, detail); outcome is ok / rejected / blind / unreadable / failed."""
    messages = llm.build_messages(_PROBE_SYSTEM, "Which colours do you see?", [("[test image]", image)])
    result = llm.chat(cfg, messages, "probe", _PROBE_SCHEMA, backoff=1.0)
    if result.status == llm.FAILED:
        return ("rejected" if "HTTP 400" in result.detail else "failed"), result.detail
    if result.status != llm.OK:
        return "failed", f"{result.status}: {result.detail}"
    try:
        answer = extract_json(result.text)
    except ParseError:
        return "unreadable", result.text.strip()[:120]
    seen = f"left={answer.get('left')!r}, right={answer.get('right')!r}"
    correct = "red" in str(answer.get("left")).lower() and "blue" in str(answer.get("right")).lower()
    return ("ok" if correct else "blind"), seen


def _check_model(cfg) -> tuple[bool, str]:
    """One real request: can the model see an image and answer in the requested format?"""
    with tempfile.TemporaryDirectory() as tmp:
        image = media.make_test_image(Path(tmp) / "probe.jpg")
        outcome, detail = _probe_once(cfg, image)
        fmt = cfg.response_format
        if outcome == "ok":
            return True, f"sees images and answers as JSON with response_format={fmt} ({detail})"
        if fmt != "none" and outcome in ("rejected", "unreadable"):
            retry, retry_detail = _probe_once(cfg.model_copy(update={"response_format": "none"}), image)
            if retry == "ok":
                return False, f'response_format={fmt} does not work here, but "none" does: set llm.response_format: "none"'
            outcome, detail = retry, retry_detail
    if outcome == "blind":
        return False, f"answered {detail}, expected left=red, right=blue: the model may not support image input"
    if outcome == "unreadable":
        return False, f"did not answer with JSON: {detail}"
    return False, detail


def doctor(config_path: str, test_model: bool = True) -> int:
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
        tools_ok = all(passed for name, passed, _ in checks if name in ("ffmpeg", "ffprobe"))
        if ok and tools_ok and test_model:
            checks.append(("model test", *_check_model(cfg.llm)))
        for name, text in (("cards backend", cfg.cards.llm), ("review backend", cfg.review.llm)):
            if text is not None:
                checks.append((name, *_check_backend(text.api_base, text.api_key, text.model)))
        if cfg.audio.enabled:
            has = importlib.util.find_spec("faster_whisper") is not None
            checks.append(("faster-whisper", has, "installed" if has else "pip install 'vpp[audio]'"))
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    return 0 if all(ok for _, ok, _ in checks) else 1


def golden_check(directory: str) -> int:
    """Validate the manifest and every annotation; verify local videos when present."""
    root = Path(directory)
    failures = 0

    def report(level: str, msg: str) -> None:
        nonlocal failures
        failures += level == "FAIL"
        print(f"[{level}] {msg}")

    try:
        manifest = golden.load_manifest(root / "manifest.yaml")
    except golden.GoldenError as exc:
        report("FAIL", str(exc))
        return 1
    entries = {v.id: v for v in manifest.videos}
    annotated = set()
    for path in sorted(root.glob("*.yaml")):
        if path.name == "manifest.yaml":
            continue
        try:
            ann = golden.load_annotation(path)
        except golden.GoldenError as exc:
            report("FAIL", str(exc))
            continue
        annotated.add(ann.video)
        entry = entries.get(ann.video)
        if entry is None:
            report("FAIL", f"{path.name}: video '{ann.video}' is not in manifest.yaml")
            continue
        local = Path(entry.path).expanduser() if entry.path else None
        if local is None or not local.is_file():
            report("WARN", f"{path.name}: annotation valid; video not available locally, times not checked")
            continue
        try:
            problems = golden.check_against_duration(ann, media.probe(local).duration)
        except media.MediaError as exc:
            report("FAIL", f"{path.name}: {exc}")
            continue
        if entry.sha256 and store.sha256_file(local) != entry.sha256:
            problems.append("sha256 does not match manifest")
        if not entry.sha256:
            report("WARN", f"{path.name}: no sha256 in manifest (sha256: {store.sha256_file(local)})")
        for problem in problems:
            report("FAIL", f"{path.name}: {problem}")
        if not problems:
            report("PASS", f"{path.name}: {len(ann.beats)} beats, {len(ann.shots)} cuts")
    for path in sorted((root / "reviews").glob("*.yaml")):
        try:
            reviews = humanreview.load(path, path.stem)
        except golden.GoldenError as exc:
            report("FAIL", str(exc))
            continue
        pending = sum(e.verdict is None for e in reviews.entries)
        report("PASS", f"reviews/{path.name}: {len(reviews.entries) - pending} reviewed, {pending} pending")
    for missing in sorted(set(entries) - annotated):
        report("WARN", f"manifest video '{missing}' has no annotation file")
    return 1 if failures else 0


def _relative(target: Path, start: Path) -> str:
    try:
        return Path(os.path.relpath(target.resolve(), start.resolve())).as_posix()
    except ValueError:  # different drives on Windows
        return target.resolve().as_posix()


# What an annotation is needed for; without one only the descriptions can be judged.
_NEEDS_ANNOTATION = ("shot_precision", "shot_recall", "beat_precision", "beat_recall", "beat_start_mae", "initiator_accuracy")


def _score_one(ann, pred_path: Path, out: Path, reviews_path: Path | None, video: Path | None = None) -> dict:
    """`ann`: the annotation, or None for a video nobody annotated: its descriptions are still put up for review."""
    pred = json.loads(pred_path.read_text(encoding="utf-8"))
    name = ann.video if ann is not None else pred["video"]
    metrics = scoring.score(pred, ann.model_dump() if ann is not None else {})
    metrics["annotated"] = ann is not None
    # Which observation was scored: its file is written again by every run, also when nothing in it changed.
    metrics["observation_sha"] = textstages.observation_sha(pred)
    if ann is None:
        metrics.update({key: None for key in _NEEDS_ANNOTATION}, initiator_scored=0, missed=[], spurious=[])
    # "human" when a person confirmed who is who: such a run is not comparable with an unattended one.
    metrics["cast_source"] = (pred.get("cast") or {}).get("source")
    run_dir = pred_path.parent
    health, source = run_dir / "health.json", run_dir / "source.json"
    if health.is_file() and source.is_file():
        metrics.update(scoring.health_metrics(
            json.loads(health.read_text(encoding="utf-8")),
            json.loads(source.read_text(encoding="utf-8"))["duration"],
        ))
    if reviews_path:
        reviews = humanreview.load(reviews_path, name)
        metrics.update(humanreview.sync(reviews, metrics["pairs"], _relative(run_dir, reviews_path.parent)))
        humanreview.save(reviews_path, reviews)
        beats = [b.model_dump() for b in ann.beats] if ann is not None else []
        reviewpage.build_page(reviews, reviews_path, metrics["pairs"], out, beats, video,
                              metrics["label_map"], metrics["labels_rewritten"],
                              pred.get("characters") or [], metrics["cast_source"])
    store.write_json(out / "metrics.json", metrics)
    store.write_text(out / "eval_report.md", scoring.render_report(name, metrics, _relative(run_dir, out)))
    return metrics


def eval_score(golden_path: str | None, pred_path: str, out_dir: str, reviews_path: str | None, video: str | None = None) -> int:
    ann = golden.load_annotation(Path(golden_path)) if golden_path else None
    if ann is None:
        print("no annotation: only the descriptions are put up for review; cuts and beats are not scored")
    out = Path(out_dir)
    run_dir = Path(pred_path).parent
    with history.entry(history.root_of(run_dir), "score", run=run_dir.resolve().name) as log:
        metrics = _score_one(ann, Path(pred_path), out, Path(reviews_path) if reviews_path else None,
                             Path(video) if video else None)
        log.result.update(annotated=ann is not None, reviewed=metrics.get("description_reviewed"),
                          pending=metrics.get("description_pending"))
    for metric in scoring.DIRECTION:
        value = metrics.get(metric)
        print(f"{metric}: {'n/a' if value is None else format(value, '.3f')}")
    if metrics["cast_source"]:
        print(f"cast: {'confirmed by a person' if metrics['cast_source'] == 'human' else 'from the model, not reviewed'}")
    if metrics["label_map"]:
        names = ", ".join(f"the run's {p} is the annotation's {g or 'nobody'}" for p, g in metrics["label_map"].items())
        print(f"labels: {names}" + (" (descriptions for review are shown with the annotation's labels)"
                                   if metrics["labels_rewritten"] else " (descriptions keep the run's labels)"))
    if reviews_path:
        print(f"descriptions: {metrics['description_reviewed']} reviewed, "
              f"{metrics['description_pending']} pending in {reviews_path}")
        print(f"review page: {out / 'review.html'} (open it in a browser to judge the descriptions)")
    print(f"written: {out / 'eval_report.md'}")
    return 0


def eval_batch(golden_dir: str, config_path: str, out_dir: str) -> int:
    """Run and score every golden video that is available on this machine."""
    root, out = Path(golden_dir), Path(out_dir)
    cfg = load_config(config_path)
    manifest = golden.load_manifest(root / "manifest.yaml")
    rows, scored = [], []
    for entry in manifest.videos:
        row = {"video": entry.id, "status": "scored", "detail": ""}
        rows.append(row)
        ann_path = root / f"{entry.id}.yaml"
        video = Path(entry.path).expanduser() if entry.path else None
        if not ann_path.is_file():
            row.update(status="skipped", detail="no annotation file")
            continue
        if video is None or not video.is_file():
            row.update(status="skipped", detail="video not available locally")
            continue
        try:
            ann = golden.load_annotation(ann_path)
            if entry.sha256 and store.sha256_file(video) != entry.sha256:
                raise ValueError("sha256 does not match manifest")
            run_dir, health = pipeline.run(video, cfg, out / "runs" / entry.id)
            metrics = _score_one(ann, run_dir / "observation.json", out / entry.id,
                                 root / "reviews" / f"{entry.id}.yaml", video)
        except cast.ReviewPending as pending:
            row.update(status="skipped", detail=str(pending))
            continue
        except (media.MediaError, golden.GoldenError, audio.AudioUnavailable, OSError, ValueError) as exc:
            row.update(status="error", detail=str(exc))
            continue
        row["detail"] = "" if health["complete"] else f"incomplete run: {health['segments_by_status']}"
        row["metrics"] = {m: metrics.get(m) for m in scoring.DIRECTION}
        row["report"] = f"{entry.id}/eval_report.md"
        scored.append(row["metrics"])
    summary = {
        "model": cfg.llm.model, "prompt_mode": cfg.prompt_mode,
        "videos": rows, "aggregate": scoring.aggregate(scored),
    }
    store.write_json(out / "summary.json", summary)
    store.write_text(out / "summary.md", scoring.render_summary(summary))
    for row in rows:
        print(f"[{row['status']}] {row['video']} {row['detail']}".rstrip())
    print(f"written: {out / 'summary.md'}")
    return 0 if scored and all(r["status"] != "error" for r in rows) else 2


def eval_compare(before: str, after: str) -> int:
    a = json.loads(Path(before).read_text(encoding="utf-8"))
    b = json.loads(Path(after).read_text(encoding="utf-8"))
    print(scoring.render_compare(scoring.compare(a, b)), end="")
    return 0


def _gates(run_dir: Path) -> dict:
    result = gates.write(run_dir)
    for gate in result["gates"]:
        print(f"[{gate['status']}] {gate['id']} {gate['name']}: {gate['reason']}")
    print(f"DoD: {'met' if result['dod'] else 'not met'} ({run_dir / 'gates.md'})")
    return result


VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def _text_log(run_dir: Path, what: str):
    """The history entry of a text stage; `what`: which of them, or \"all\"."""
    return history.entry(history.root_of(run_dir), "text", run=Path(run_dir).resolve().name, what=what)


def _run_one(video: Path, cfg, out, args) -> int:
    root = Path(out) if out else Path(video).resolve().parent / f"{Path(video).stem}_output"
    with history.entry(root, "scan") as log:   # the cast scan first; the run says when it goes on to observe
        code = _observe_one(video, cfg, out, args, log)
    return code if code is not None else _after_observing(log.run_dir, log.health, cfg, args)


def _observe_one(video: Path, cfg, out, args, log) -> int | None:
    try:
        if getattr(args, "scene_threshold", None):
            # This video's own threshold: what suits one film cuts another to pieces.
            cfg = cfg.model_copy(update={"sampling": cfg.sampling.model_copy(update={"scene_threshold": args.scene_threshold})})
            type(cfg).model_validate(cfg.model_dump())
        cuts = None
        if getattr(args, "cuts_from", None):
            cuts = golden.load_annotation(Path(args.cuts_from)).shots
            print(f"cuts: {len(cuts)} confirmed in {args.cuts_from}")
        marked = None
        if getattr(args, "beats_from", None):
            marked = [(b.start, b.end) for b in golden.load_annotation(Path(args.beats_from)).beats]
            print(f"beats: {len(marked)} marked in {args.beats_from}")
        run_dir, health = pipeline.run(video, cfg, out, cuts=cuts, beats=marked, stage=log.step)
    except cast.ReviewPending as pending:
        log.result.update(outcome="review", run=pending.target.parent.name)
        print(f"[paused] the cast scan is done and needs your review.\n"
              f"  1. open in a browser: {pending.page}\n"
              f"  2. check each shot and save as: {pending.target}\n"
              f"  3. run the same command again")
        return 3
    log.result.update(outcome="ok" if health["complete"] else "incomplete", run=run_dir.name, beats=health["beats"],
                      segments=health["segments_by_status"])
    log.run_dir, log.health = run_dir, health
    return None


def _after_observing(run_dir: Path, health: dict, cfg, args) -> int:
    # 0: everything asked for succeeded; 2: finished with gaps (see report and gates), rerun to retry.
    ok = health["complete"]
    if ok and (args.cards or args.full):
        with _text_log(run_dir, "all" if args.full else "cards") as log:
            ok = cards.generate(run_dir, cfg)["complete"]
            if args.full:
                ok = textstages.narrative(run_dir, cfg)["status"] == "OK" and ok
                ok = textstages.review(run_dir, cfg)["status"] == "OK" and ok
            log.result["outcome"] = "ok" if ok else "incomplete"
    result = _gates(run_dir)
    if args.clean:
        print(f"freed {pipeline.clean(run_dir) / 1e6:.1f} MB of intermediate files")
    return 0 if (result["dod"] if args.full else ok) else 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vpp")
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doctor", help="check tools, config and backend")
    d.add_argument("--config", default="config.yaml")
    d.add_argument("--skip-model-test", action="store_true", help="do not send a test image to the model")
    r = sub.add_parser("run", help="analyse a video, or every video in a folder (resumes unfinished runs)")
    r.add_argument("video", help="a video file, or a folder of video files")
    r.add_argument("--config", default="config.yaml")
    r.add_argument("--out", default=None, help="default: <video name>_output next to the video")
    r.add_argument("--cards", action="store_true", help="also generate cards when every segment succeeded")
    r.add_argument("--scene-threshold", type=float, default=None, help="cut detection threshold for this run, "
                   "instead of sampling.scene_threshold of the config")
    r.add_argument("--beats-from", default=None, help="an annotation file: describe the beats marked in it instead of "
                   "letting the model cut the beats; they may run through cuts (one video only)")
    r.add_argument("--cuts-from", default=None, help="an annotation file: use the cuts confirmed in it instead of "
                   "the detected ones (one video only)")
    r.add_argument("--full", action="store_true", help="cards, narrative and review too; exit 0 only if the DoD is met")
    for name, text in (
        ("cards", "generate one video prompt card per beat of a finished run"),
        ("narrative", "write the performance narrative of a finished run"),
        ("review", "model review for spatial/temporal contradictions (feeds G4 and G5)"),
        ("text", "cards, narrative and review of a finished run, then the gates; exit 0 only if the DoD is met"),
        ("generate", "hand each card of a run to ComfyUI and keep the pictures or videos it makes"),
    ):
        c = sub.add_parser(name, help=text)
        c.add_argument("run_dir")
        c.add_argument("--config", default="config.yaml")
    r.add_argument("--clean", action="store_true", help="delete regenerable intermediate files afterwards")
    sub.choices["text"].add_argument("--reviews", default=None, help="the description review file; descriptions it "
                                     "corrected are rewritten from its comments before the cards and narrative are written")
    sub.add_parser("gates", help="recompute the G1-G7 summary of a run").add_argument("run_dir")
    sub.add_parser("clean", help="delete regenerable intermediate files of a run").add_argument("run_dir")
    p = sub.add_parser("probe", help="print source video metadata")
    p.add_argument("video")
    s = sub.add_parser("sheet", help="HTML contact sheet with frame IDs and timestamps")
    s.add_argument("video")
    s.add_argument("--fps", type=float, default=2.0)
    s.add_argument("--out", default=None, help="default: <video name>_sheet next to the video")
    a = sub.add_parser("annotate", help="HTML page for writing a golden annotation while watching the video")
    a.add_argument("video")
    a.add_argument("--golden", default=None, help="annotation file to continue from and save to; "
                   "default: golden/<video name>.yaml")
    a.add_argument("--out", default=None, help="default: <video name>_annotate next to the video")
    a.add_argument("--threshold", type=float, default=0.3, help="scene change score for the suggested cuts")
    u = sub.add_parser("ui", help="local web interface: run the steps and do the annotation and reviews in one place")
    u.add_argument("--config", default="config.yaml")
    u.add_argument("--port", type=int, default=8770)
    u.add_argument("--no-browser", action="store_true", help="do not open the browser")
    g = sub.add_parser("golden", help="golden set tools").add_subparsers(dest="sub", required=True)
    g.add_parser("check", help="validate manifest and annotations").add_argument("dir", nargs="?", default="golden")
    e = sub.add_parser("eval", help="score output against the golden set").add_subparsers(dest="sub", required=True)
    es = e.add_parser("score")
    es.add_argument("--golden", default=None, help="the annotation; without it only the descriptions are put up for review")
    es.add_argument("--pred", required=True)
    es.add_argument("--out", required=True)
    es.add_argument("--video", help="the video file; lets the review page play each annotated beat")
    es.add_argument("--reviews", default=None, help="human review file to read verdicts from and queue new items in")
    eb = e.add_parser("batch", help="run and score every golden video available on this machine")
    eb.add_argument("dir", nargs="?", default="golden")
    eb.add_argument("--config", default="config.yaml")
    eb.add_argument("--out", required=True)
    ec = e.add_parser("compare")
    ec.add_argument("before")
    ec.add_argument("after")
    return parser


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    args = _parser().parse_args(argv)
    try:
        if args.cmd == "doctor":
            return doctor(args.config, not args.skip_model_test)
        if args.cmd == "run":
            cfg = load_config(args.config)
            target = Path(args.video)
            if not target.is_dir():
                return _run_one(target, cfg, args.out, args)
            videos = sorted(p for p in target.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES)
            if not videos:
                raise ValueError(f"no video files in {target}")
            if args.cuts_from or args.beats_from:
                raise ValueError("--cuts-from and --beats-from are for one video; give the video file, not a folder")
            # Each video is analysed and delivered independently; one failure does not stop the rest.
            codes = {}
            for video in videos:
                try:
                    codes[video.name] = _run_one(video, cfg, Path(args.out) / video.stem if args.out else None, args)
                except (media.MediaError, audio.AudioUnavailable, OSError, ValueError) as exc:
                    print(f"error: {video.name}: {exc}", file=sys.stderr)
                    codes[video.name] = 1
            for name, code in codes.items():
                print(f"[{ {0: 'done', 2: 'incomplete', 3: 'awaiting cast review'}.get(code, 'error') }] {name}")
            return 0 if not any(codes.values()) else 2
        if args.cmd == "clean":
            freed = pipeline.clean(Path(args.run_dir))
            print(f"freed {freed / 1e6:.1f} MB in {args.run_dir}")
            return 0
        if args.cmd == "generate":
            run_dir = Path(args.run_dir)
            with history.entry(history.root_of(run_dir), "generate", run=run_dir.resolve().name) as log:
                try:
                    made = comfy.generate(run_dir, load_config(args.config).comfyui)
                except comfy.ComfyError as exc:
                    log.result.update(outcome="error", detail=str(exc)[:300])
                    print(f"error: {exc}", file=sys.stderr)
                    return 1
                log.result.update(outcome="incomplete" if made["failed"] else "ok", made=made["made"], cards=made["cards"])
            print(f"ComfyUI: {made['made']} of {made['cards']} cards made ({Path(args.run_dir) / comfy.FOLDER})")
            return 0 if not made["failed"] else 2
        if args.cmd == "text":
            # The stages that only read the observation, one after the other; each keeps what it finished.
            run_dir, cfg = Path(args.run_dir), load_config(args.config)
            with _text_log(run_dir, "all") as log:
                if args.reviews:
                    fixed = corrections.update(run_dir, Path(args.reviews), cfg)
                    log.result["corrected"] = sum(r["status"] == llm.OK for r in fixed["beats"])
                cards.generate(run_dir, cfg)
                textstages.narrative(run_dir, cfg)
                textstages.review(run_dir, cfg)
                dod = _gates(run_dir)["dod"]
                log.result.update(outcome="ok" if dod else "incomplete", dod=dod)
            return 0 if dod else 2
        if args.cmd in ("cards", "narrative", "review", "gates"):
            run_dir = Path(args.run_dir)
            if args.cmd == "gates":
                return 0 if _gates(run_dir)["dod"] else 2
            cfg = load_config(args.config)
            with _text_log(run_dir, args.cmd) as log:
                if args.cmd == "cards":
                    ok = cards.generate(run_dir, cfg)["complete"]
                elif args.cmd == "narrative":
                    ok = textstages.narrative(run_dir, cfg)["status"] == "OK"
                else:
                    ok = textstages.review(run_dir, cfg)["status"] == "OK"
                log.result["outcome"] = "ok" if ok else "incomplete"
            _gates(run_dir)
            return 0 if ok else 2
        if args.cmd == "probe":
            print(json.dumps(dataclasses.asdict(media.probe(args.video)), indent=2))
            return 0
        if args.cmd == "sheet":
            if args.fps <= 0:
                raise ValueError("--fps must be positive")
            video = Path(args.video)
            out = Path(args.out) if args.out else video.with_name(video.stem + "_sheet")
            print(f"written: {build_sheet(video, out, args.fps)}")
            return 0
        if args.cmd == "ui":
            from .ui import serve
            return serve(Path.cwd(), Path(args.config), args.port, not args.no_browser)
        if args.cmd == "annotate":
            video = Path(args.video)
            golden_path = Path(args.golden) if args.golden else Path("golden") / f"{video.stem}.yaml"
            out = Path(args.out) if args.out else video.with_name(video.stem + "_annotate")
            page, notes = build_page(video, out, golden_path.stem, golden_path, args.threshold)
            store.remember_video(video)
            for note in notes:
                print(f"note: {note}")
            print(f"written: {page}")
            print(f"open it in a browser, then save the result as {golden_path.resolve()}")
            return 0
        if args.cmd == "golden":
            return golden_check(args.dir)
        if args.sub == "batch":
            return eval_batch(args.dir, args.config, args.out)
        if args.sub == "score":
            return eval_score(args.golden, args.pred, args.out, args.reviews, args.video)
        return eval_compare(args.before, args.after)
    except (media.MediaError, golden.GoldenError, audio.AudioUnavailable, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
