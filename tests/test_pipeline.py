import json
import shutil
import subprocess

import pytest

from fake_llm import FakeLLM, default_behaviour, reply
from vpp import pipeline
from vpp.cli import main
from vpp.config import PipelineConfig

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("v") / "片段.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=6:size=320x240:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=6", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )
    return path


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def make_cfg(server, **over):
    data = {
        "llm": {"api_base": server.url, "model": "fake", "max_frames_per_call": 4, "max_retries": 2},
        "prompt_mode": "MODE_CLOUD_SFW",
        "sampling": {"strategy": "fixed", "coarse_fps": 0.5, "fine_fps": 1.0,
                     "chunk_seconds": 6, "overlap_seconds": 1, "vlm_image_max_width": 160},
        "audio": {"enabled": False, "sound_activity": False},
        # Most tests are about the stages after the cast; the cast scan and its review have their own.
        "cast": {"scan": False},
    }
    for key, value in over.items():
        data[key] = {**data.get(key, {}), **value} if isinstance(value, dict) else value
    return PipelineConfig.model_validate(data)


def go(clip, cfg, out, **kw):
    return pipeline.run(clip, cfg, out, log=lambda _: None, backoff=0, **kw)


def load(run_dir, name):
    return json.loads((run_dir / name).read_text(encoding="utf-8"))


def test_full_run_produces_evidence_backed_output(clip, server, tmp_path):
    run_dir, health = go(clip, make_cfg(server), tmp_path)
    # 6 frames at 1 FPS, budget 4, 1 frame overlap -> segments 0-4s and 3-6s.
    assert [r["frame_ids"] for r in server.requests] == [
        ["F0001", "F0002", "F0003", "F0004"], ["F0005", "F0006", "F0007"]]
    assert all(r["images"] == len(r["frame_ids"]) for r in server.requests)
    assert "MODE_CLOUD_SFW" in server.requests[0]["system"]
    assert server.requests[0]["body"]["response_format"]["type"] == "json_schema"
    # Later segments are told who is who and how the previous segment ended.
    assert "A：red shirt" in server.requests[1]["user_text"]
    assert "state after F0004" in server.requests[1]["user_text"]
    assert "未讀取" in server.requests[0]["user_text"]

    obs = load(run_dir, "observation.json")
    assert [(b["start"], b["end"], b["initiator"], b["tags"]) for b in obs["beats"]] == [
        (0.0, 2.0, "A", ["gaze"]), (3.0, 5.0, "A", ["gaze"])]
    for beat in obs["beats"]:
        png = run_dir / beat["keyframes"][0]["file"]
        assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    assert health["complete"] and health["coverage_ok"] == pytest.approx(1.0)
    assert health["segments_by_status"] == {"OK": 2} and health["llm_calls"] == 2
    assert health["keyframes_written"] == 2 and health["tokens"]["prompt"] == 200
    text = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "Beat 002" in text and "keyframes/F0005_0003.00s.png" in text


def test_a_character_first_seen_in_a_later_segment_joins_the_roster(clip, server, tmp_path):
    def segment(characters):
        def answer(req):
            ids = req["frame_ids"]
            return reply(json.dumps({
                "characters": characters, "shot_cuts": [], "summary": "s",
                "beats": [{"start_frame": ids[0], "end_frame": ids[-1], "desc": "d", "keyframes": []}],
            }))
        return answer

    # 6 frames, 2 per call, 1 frame overlap -> several segments; the second person appears in the second.
    server.script = [
        segment([{"id": "A", "desc": "red shirt"}]),
        segment([{"id": "a", "desc": "reworded"}, {"id": "b", "desc": "blue coat"}]),
    ]
    server.behaviour = segment([{"id": "A", "desc": "red shirt"}])
    run_dir, _ = go(clip, make_cfg(server, llm={"max_frames_per_call": 2}), tmp_path)
    first, second, third = (r["user_text"] for r in server.requests[:3])
    assert "已知角色" not in first
    assert "A：red shirt" in second and "使用新的代號 B" in second
    # The first description of a label is the one every later segment sees.
    assert "A：red shirt" in third and "B：blue coat" in third and "使用新的代號 C" in third
    assert "reworded" not in third
    assert load(run_dir, "observation.json")["characters"] == [
        {"id": "A", "desc": "red shirt"}, {"id": "B", "desc": "blue coat"}]


def test_rerun_resumes_without_calling_the_model(clip, server, tmp_path):
    first, _ = go(clip, make_cfg(server), tmp_path)
    calls = len(server.requests)
    second, health = go(clip, make_cfg(server), tmp_path)
    assert second == first and len(server.requests) == calls and health["complete"]


def test_changed_mode_or_model_starts_a_separate_run(clip, server, tmp_path):
    a, _ = go(clip, make_cfg(server), tmp_path)
    b, _ = go(clip, make_cfg(server, prompt_mode="MODE_LOCAL_RAW"), tmp_path)
    c, _ = go(clip, make_cfg(server, llm={"model": "other"}), tmp_path)
    assert len({a, b, c}) == 3
    assert "MODE_LOCAL_RAW" in server.requests[2]["system"]


def test_unparseable_answer_is_retried(clip, server, tmp_path):
    server.script = [lambda req: reply("sorry, here is prose instead")]
    run_dir, health = go(clip, make_cfg(server), tmp_path)
    assert health["complete"] and health["answer_retries"] == 1 and health["llm_calls"] == 3
    assert load(run_dir, "segments/s0001.json")["attempts"] == 2


def test_retry_tells_the_model_what_was_wrong_with_its_last_answer(clip, server, tmp_path):
    not_a_list = json.dumps({"characters": [], "shot_cuts": [], "beats": "none"})
    server.script = [lambda req: reply("sorry, here is prose instead"), lambda req: reply(not_a_list)]
    go(clip, make_cfg(server), tmp_path)
    first, second, third = (r["body"]["messages"] for r in server.requests[:3])
    assert [m["role"] for m in first] == ["system", "user"]
    # Second attempt: the same request, then the failed answer and the reason it failed.
    assert second[:2] == first and [m["role"] for m in second[2:]] == ["assistant", "user"]
    assert second[2]["content"] == "sorry, here is prose instead"
    assert "未通過檢查" in second[3]["content"] and "重新輸出完整的 JSON" in second[3]["content"]
    # Third attempt: only the latest failure is carried, named by field, without pydantic's noise.
    assert len(third) == 4 and third[2]["content"] == not_a_list
    assert "- beats: " in third[3]["content"] and "pydantic.dev" not in third[3]["content"]
    assert "prose" not in json.dumps(third[2:], ensure_ascii=False)


def test_answer_that_never_parses_is_invalid_and_keeps_raw_text(clip, server, tmp_path):
    server.script = [lambda req: reply("no json")] * 3
    run_dir, health = go(clip, make_cfg(server), tmp_path)
    record = load(run_dir, "segments/s0001.json")
    assert record["status"] == "INVALID" and record["raw"] == "no json"
    assert not health["complete"] and health["coverage_ok"] == pytest.approx(0.5)


def test_refusal_is_blocked_not_retried_and_rerun_retries_only_that_segment(clip, server, tmp_path):
    server.script = [lambda req: reply("", finish="content_filter")]
    run_dir, health = go(clip, make_cfg(server), tmp_path)
    assert health["segments_by_status"] == {"BLOCKED": 1, "OK": 1} and len(server.requests) == 2
    assert "BLOCKED" in (run_dir / "report.md").read_text(encoding="utf-8")
    _, health = go(clip, make_cfg(server), tmp_path)
    assert health["complete"] and len(server.requests) == 3
    assert server.requests[2]["frame_ids"][0] == "F0001"


def test_refusal_field_and_truncation_statuses(clip, server, tmp_path):
    server.script = [lambda req: reply(None, refusal="cannot comply"), lambda req: reply('{"beats": [', finish="length")]
    _, health = go(clip, make_cfg(server), tmp_path)
    assert health["segments_by_status"] == {"BLOCKED": 1, "TRUNCATED": 1} and health["beats"] == 0


def test_server_errors_are_retried_then_reported(clip, server, tmp_path):
    boom = lambda req: (500, {"error": "boom"})  # noqa: E731
    server.script = [boom, boom]
    _, health = go(clip, make_cfg(server), tmp_path)
    assert health["complete"] and len(server.requests) == 4
    server.requests.clear()
    server.behaviour = lambda req: (400, {"error": "response_format not supported"})
    run_dir, health = go(clip, make_cfg(server, llm={"model": "m2"}), tmp_path)
    assert len(server.requests) == 2  # 4xx is not retried
    assert "response_format not supported" in load(run_dir, "segments/s0001.json")["detail"]
    assert health["segments_by_status"] == {"FAILED": 2}


def test_frames_the_model_was_not_shown_are_rejected(clip, server, tmp_path):
    def hallucinate(req):
        ids = req["frame_ids"]
        return reply(json.dumps({
            "shot_cuts": ["F9999", ids[2]],
            "beats": [
                {"start_frame": "F9999", "desc": "invented"},
                {"start_frame": ids[1], "end_frame": "F9998", "desc": "real",
                 "keyframes": [{"frame": "F7777"}, {"time": 1.0}]},
            ],
        }))
    server.script = [hallucinate]
    run_dir, health = go(clip, make_cfg(server), tmp_path)
    obs = load(run_dir, "observation.json")
    first = obs["beats"][0]
    assert (first["start"], first["end"], first["desc"]) == (1.0, 2.0, "real")
    assert first["keyframes"][0]["frame"] == "F0002" and first["keyframes"][0]["file"]  # fallback evidence
    # The model's own cut report is kept for reference; detected cuts are authoritative.
    assert obs["model_shots"] == [2.0] and obs["shots"] == []
    assert health["rejected_references"] == 4


def test_two_pass_reads_marked_ranges_closely_and_the_rest_coarsely(clip, server, tmp_path):
    cfg = make_cfg(server, sampling={"strategy": "two_pass", "fine_fps": 2.0, "chunk_seconds": 4})
    run_dir, health = go(clip, cfg, tmp_path)
    assert server.requests[0]["kind"] == "pass1" and server.requests[0]["frame_ids"] == ["F0001", "F0002", "F0003"]
    plan = load(run_dir, "plan.json")
    # Pass 1 marked the frame at 2s; it covers 2-4s at 0.5 FPS.
    assert [(p["start"], p["end"], p["tier"]) for p in plan] == [
        (0.0, 2.0, "coarse"), (2.0, 4.0, "fine"), (4.0, 6.0, "coarse")]
    assert health["coverage_ok"] == pytest.approx(1.0)
    assert health["fine_seconds"] == 2.0 and health["coarse_seconds"] == 4.0
    fine = [r for r in server.requests if r["kind"] == "observe" and len(r["frame_ids"]) == 4]
    assert len(fine) == 1  # 2 seconds at 2 FPS


def test_failed_pass1_falls_back_to_reading_everything_closely(clip, server, tmp_path):
    server.script = [lambda req: reply("", finish="content_filter")]
    cfg = make_cfg(server, sampling={"strategy": "two_pass", "chunk_seconds": 6})
    run_dir, _ = go(clip, cfg, tmp_path)
    assert [(p["start"], p["end"], p["tier"]) for p in load(run_dir, "plan.json")] == [(0.0, 6.0, "fine")]


def test_audio_timeline_reaches_the_model_and_is_cached(clip, server, tmp_path):
    calls = []

    def transcriber(wav, cfg):
        calls.append(wav)
        assert wav.stat().st_size > 1000
        return [(1.0, 2.0, "こんにちは")]

    cfg = make_cfg(server, audio={"enabled": True, "min_pause_seconds": 1.0})
    run_dir, _ = go(clip, cfg, tmp_path, transcriber=transcriber)
    first = server.requests[0]["user_text"]
    assert "こんにちは" in first and "停頓 1.00s" in first
    assert "停頓 4.00s" in server.requests[1]["user_text"]
    assert "已讀取" in (run_dir / "report.md").read_text(encoding="utf-8")
    go(clip, cfg, tmp_path, transcriber=transcriber)
    assert len(calls) == 1


def test_cli_run_and_score_end_to_end(clip, server, tmp_path, capsys):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(json.dumps(make_cfg(server).model_dump()), encoding="utf-8")  # JSON is valid YAML
    assert main(["run", str(clip), "--config", str(cfg_path), "--out", str(tmp_path / "o")]) == 0
    run_dir = next((tmp_path / "o").glob("run-*"))
    gold = tmp_path / "gold.yaml"
    gold.write_text("video: x\nbeats:\n  - {start: 0.3, end: 2, initiator: A}\n  - {start: 3.5, end: 5, initiator: A}\n", encoding="utf-8")
    assert main(["eval", "score", "--golden", str(gold), "--pred", str(run_dir / "observation.json"), "--out", str(tmp_path / "e")]) == 0
    metrics = load(tmp_path / "e", "metrics.json")
    assert metrics["beat_recall"] == 1.0 and metrics["initiator_accuracy"] == 1.0

    server.behaviour = lambda req: reply("", finish="content_filter")
    cfg_path.write_text(json.dumps(make_cfg(server, llm={"model": "strict"}).model_dump()), encoding="utf-8")
    assert main(["run", str(clip), "--config", str(cfg_path), "--out", str(tmp_path / "o")]) == 2
    server.behaviour = default_behaviour


def test_merge_beats_only_treats_beats_inside_the_overlap_as_repeats():
    from vpp.assemble import merge_beats

    def beat(start, segment, segment_end, initiator="A"):
        return {"start": start, "segment": segment, "segment_end": segment_end, "initiator": initiator}

    # Segment 1 covers up to 10.0s. A segment-2 beat at 10.0s is in the overlap; one at 10.5s is not.
    kept = merge_beats([beat(9.5, 1, 10.0), beat(10.0, 2, 20.0), beat(10.5, 2, 20.0)])
    assert [b["start"] for b in kept] == [9.5, 10.5]
    # Different initiators are different beats even in the overlap.
    kept = merge_beats([beat(9.5, 1, 10.0), beat(10.0, 2, 20.0, initiator="B")])
    assert len(kept) == 2


def test_one_frame_beat_does_not_run_past_the_end_of_its_segment():
    from vpp.assemble import resolve_observation
    from vpp.schema import Observation

    obs = Observation.model_validate({
        "characters": [], "shot_cuts": [],
        "beats": [{"start_frame": "F0001", "end_frame": "F0001", "initiator": None, "desc": "d", "keyframes": []}],
    })
    # A 0.3-second shot sampled at 2 FPS has one frame; the next shot starts at 2.875s.
    beat = resolve_observation(obs, {"F0001": 2.575}, 2.0, 1, limit=2.875)["beats"][0]
    assert (beat["start"], beat["end"]) == (2.575, 2.875)
    beat = resolve_observation(obs, {"F0001": 2.0}, 2.0, 1, limit=4.0)["beats"][0]
    assert beat["end"] == 2.5  # one sampling step when there is room


def test_a_run_made_before_segments_got_their_name_is_resumed_without_asking_again(clip, server, tmp_path):
    cfg = make_cfg(server)
    go(clip, cfg, tmp_path / "o")
    run_dir = next((tmp_path / "o").glob("run-*"))
    asked = len(server.requests)
    (run_dir / "segments").rename(run_dir / "windows")
    for path in (run_dir / "windows").glob("s*.json"):
        path.rename(path.with_name("w" + path.name[1:]))
    for path in list((run_dir / "frames").glob("s*")):
        path.rename(path.with_name("w" + path.name[1:]))
    go(clip, cfg, tmp_path / "o")
    assert len(server.requests) == asked and [p.name for p in (tmp_path / "o").glob("run-*")] == [run_dir.name]
    assert (run_dir / "segments" / "s0001.json").is_file() and not (run_dir / "windows").exists()
    assert not list((run_dir / "frames").glob("w*"))


def test_cuts_a_person_confirmed_replace_the_detected_ones(clip, server, tmp_path):
    cfg = make_cfg(server)
    plain, _ = go(clip, cfg, tmp_path)
    found = load(plain, "observation.json")["shots"]
    # Confirming what the detection found is the same run, and says so.
    same, _ = go(clip, cfg, tmp_path, cuts=list(found))
    assert same == plain and "經人工確認" in load(same, "observation.json")["shots_source"]
    # Other cuts make other shots: another run, observed with those shots.
    other, _ = go(clip, cfg, tmp_path, cuts=[2.5])
    observation = load(other, "observation.json")
    assert other != plain and observation["shots"] == [2.5] and "標註" in observation["shots_source"]
    assert load(other, "shots.json") == {"source": "annotation", "cuts": [2.5]}
    assert go(clip, cfg, tmp_path, cuts=[2.5])[0] == other
