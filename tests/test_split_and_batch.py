import json
import shutil

import pytest

from fake_llm import FakeLLM, reply
from test_pipeline import clip, go, load, make_cfg  # noqa: F401  (clip is a fixture)
from vpp import scoring
from vpp.cli import main

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
TRUNCATED = lambda req: reply('{"beats": [', finish="length")  # noqa: E731


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def test_truncated_segment_is_retried_as_two_halves(clip, server, tmp_path):  # noqa: F811
    server.script = [TRUNCATED]
    run_dir, health = go(clip, make_cfg(server), tmp_path)
    # Segment 1 (F0001-F0004) is cut in two halves sharing F0003; segment 2 is untouched.
    assert [r["frame_ids"] for r in server.requests] == [
        ["F0001", "F0002", "F0003", "F0004"], ["F0001", "F0002", "F0003"], ["F0003", "F0004"],
        ["F0005", "F0006", "F0007"]]
    second_half = server.requests[2]["user_text"]
    assert "分析區間：2.00s 至 4.00s" in second_half and "state after F0003" in second_half
    record = load(run_dir, "segments/s0001.json")
    assert (record["status"], record["splits"], record["attempts"]) == ("OK", 2, 3)
    assert health["complete"] and health["segments_split"] == 1 and health["answer_retries"] == 0
    starts = [b["start"] for b in load(run_dir, "observation.json")["beats"]]
    # One beat from each half. Segment 2's beat starts on the overlap frame (3.0s), within a second
    # of the beat at 2.0s by the same character, so it is treated as a repeat.
    assert starts == [0.0, 2.0]


def test_beat_reported_by_both_halves_is_kept_once(clip, server, tmp_path):  # noqa: F811
    def from_shared_frame(req):
        return reply(json.dumps({"beats": [{"start_frame": "F0003", "desc": "dup"}], "summary": "s"}))
    server.script = [TRUNCATED, from_shared_frame, from_shared_frame]
    run_dir, _ = go(clip, make_cfg(server), tmp_path)
    descs = [b["desc"] for b in load(run_dir, "observation.json")["beats"]]
    assert descs.count("dup") == 1


def test_splitting_stops_at_the_depth_limit_and_reports_truncated(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server, llm={"max_frames_per_call": 8})  # one segment with 6 frames
    server.behaviour = TRUNCATED
    run_dir, health = go(clip, cfg, tmp_path)
    record = load(run_dir, "segments/s0001.json")
    assert record["status"] == "TRUNCATED" and record["detail"].startswith("after splitting")
    # 6 frames -> 4 + 3 -> the 4-frame half splits once more; nothing is split past depth 2.
    assert [len(r["frame_ids"]) for r in server.requests] == [6, 4, 3]
    assert not health["complete"]


def test_small_segments_and_other_failures_are_not_split(clip, server, tmp_path):  # noqa: F811
    server.script = [lambda req: reply("", finish="content_filter"), TRUNCATED]
    _, health = go(clip, make_cfg(server), tmp_path)
    assert len(server.requests) == 2  # a refusal is never split; segment 2 has only 3 frames
    assert health["segments_by_status"] == {"BLOCKED": 1, "TRUNCATED": 1}


def test_health_metrics_and_aggregate():
    health = {"segments_total": 4, "segments_by_status": {"OK": 3, "BLOCKED": 1}, "coverage_ok": 0.75,
              "answer_retries": 2, "rejected_references": 1, "model_seconds": 90.0}
    m = scoring.health_metrics(health, duration=120.0)
    assert m == {"segment_ok_rate": 0.75, "coverage_ok": 0.75, "answer_retries": 2,
                 "rejected_references": 1, "model_seconds_per_video_minute": 45.0}
    assert scoring.health_metrics({**health, "model_seconds": 0}, 120.0)["model_seconds_per_video_minute"] is None
    agg = scoring.aggregate([
        {"beat_recall": 1.0, "answer_retries": 2, "shot_recall": None},
        {"beat_recall": 0.5, "answer_retries": 3, "shot_recall": None},
    ])
    assert agg["beat_recall"] == 0.75 and agg["answer_retries"] == 5 and agg["shot_recall"] is None
    rows = scoring.compare({"aggregate": {"answer_retries": 5}}, {"aggregate": {"answer_retries": 1}})
    assert {r["metric"]: r["verdict"] for r in rows}["answer_retries"] == "better"


def _golden(tmp_path, clip_path):
    g = tmp_path / "golden"
    g.mkdir()
    (g / "manifest.yaml").write_text(
        "videos:\n"
        f"  - {{id: clip01, path: '{clip_path.as_posix()}', source: synthetic}}\n"
        "  - {id: away, path: /nowhere/away.mp4, source: elsewhere}\n"
        "  - {id: unlabelled, path: /nowhere/u.mp4, source: elsewhere}\n", encoding="utf-8")
    (g / "clip01.yaml").write_text(
        "video: clip01\nbeats:\n  - {start: 0.2, end: 2, initiator: A, note: 第一拍}\n"
        "  - {start: 3.2, end: 5, initiator: A}\n  - {start: 5.5, end: 6}\n", encoding="utf-8")
    (g / "away.yaml").write_text("video: away\nbeats:\n  - {start: 0, end: 1}\n", encoding="utf-8")
    return g


def test_batch_runs_scores_and_summarises(clip, server, tmp_path, capsys):  # noqa: F811
    g = _golden(tmp_path, clip)
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(json.dumps(make_cfg(server).model_dump()), encoding="utf-8")
    out = tmp_path / "eval1"
    assert main(["eval", "batch", str(g), "--config", str(cfg_path), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "[scored] clip01" in printed and "[skipped] away video not available locally" in printed
    assert "[skipped] unlabelled no annotation file" in printed

    summary = load(out, "summary.json")
    assert [(v["video"], v["status"]) for v in summary["videos"]] == [
        ("clip01", "scored"), ("away", "skipped"), ("unlabelled", "skipped")]
    agg = summary["aggregate"]
    assert agg["beat_recall"] == pytest.approx(2 / 3) and agg["beat_precision"] == 1.0
    assert agg["segment_ok_rate"] == 1.0 and agg["model_seconds_per_video_minute"] > 0
    assert agg["description_correct_rate"] is None  # nothing reviewed yet
    assert (g / "reviews" / "clip01.yaml").is_file()
    assert (out / "clip01" / "eval_report.md").is_file() and (out / "runs" / "clip01").is_dir()
    text = (out / "summary.md").read_text(encoding="utf-8")
    assert "[clip01](clip01/eval_report.md)" in text and "| **aggregate** |" in text

    # Same config again: the run is resumed (no model calls); timings still come from the checkpoints.
    calls = len(server.requests)
    out2 = tmp_path / "eval2"
    shutil.copytree(out / "runs", out2 / "runs")
    assert main(["eval", "batch", str(g), "--config", str(cfg_path), "--out", str(out2)]) == 0
    assert len(server.requests) == calls
    assert load(out2, "summary.json")["aggregate"]["model_seconds_per_video_minute"] > 0
    capsys.readouterr()
    assert main(["eval", "compare", str(out / "summary.json"), str(out2 / "summary.json")]) == 0
    assert "| beat_recall | 0.667 | 0.667 | same |" in capsys.readouterr().out


def test_batch_reports_errors_and_nothing_to_score(clip, server, tmp_path, capsys):  # noqa: F811
    g = _golden(tmp_path, clip)
    manifest = (g / "manifest.yaml").read_text(encoding="utf-8")
    (g / "manifest.yaml").write_text(manifest.replace("source: synthetic", f"source: s, sha256: '{'0' * 64}'"), encoding="utf-8")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(json.dumps(make_cfg(server).model_dump()), encoding="utf-8")
    assert main(["eval", "batch", str(g), "--config", str(cfg_path), "--out", str(tmp_path / "e")]) == 2
    assert "[error] clip01 sha256 does not match manifest" in capsys.readouterr().out
    assert server.requests == []
