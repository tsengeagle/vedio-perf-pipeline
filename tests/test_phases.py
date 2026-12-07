import json
import shutil
import wave

import pytest
from fake_llm import FakeLLM, reply
from test_pipeline import clip, go, load, make_cfg  # noqa: F401  (clip is a fixture)
from vpp import cards, gates, phases, textstages
from vpp.config import fingerprint

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
QUIET = {"log": lambda _: None, "backoff": 0}


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def beat(start, end, shot=1, initiator=None, tags=(), frames=()):
    return {
        "start": start, "end": end, "initiator": initiator, "tags": list(tags), "desc": f"{start}", "camera": "中景",
        "window": int(start) + 1, "window_end": end, "shot": shot,
        "keyframes": [{"frame": f, "time": t, "role": "before", "desc": f} for f, t in frames],
    }


def test_similarity_counts_shared_text_and_ignores_spacing():
    assert phases.similarity("A 轉頭看向 B", "A轉頭 看向B") == 1.0
    assert phases.similarity("A 轉頭看向 B，右手抬起", "A 轉頭看向 B，左手抬起") > 0.6
    assert phases.similarity("A 轉頭看向 B", "鏡頭切到窗外的街景") < 0.1
    assert phases.similarity("", "") == 1.0 and phases.similarity("A", "") == 0.0


def test_neighbours_stay_together_while_they_read_alike_and_never_across_a_cut():
    def said(start, text, shot=1):
        return {**beat(start, start + 3.5, shot=shot), "desc": text}

    numbered = list(enumerate([
        said(0, "A 坐著看向 B，雙手放在桌上"), said(2, "A 坐著看向 B，雙手仍放在桌上"),
        said(4, "B 站起來走向門口，A 抬頭看他"), said(6, "B 站起來走向門口，A 抬頭"),
        said(8, "B 站起來走向門口，A 抬頭", shot=2),
    ], 1))
    grouped = phases.group(numbered, threshold=0.5, max_seconds=15)
    assert [[n for n, _ in g] for g in grouped] == [[1, 2], [3, 4], [5]]
    assert [[n for n, _ in g] for g in phases.group(numbered, threshold=1.0, max_seconds=15)] == [[1], [2], [3], [4], [5]]


def test_a_long_stretch_of_the_same_action_is_cut_to_the_limit():
    same = list(enumerate([{**beat(i * 2, i * 2 + 3.5), "desc": "A 持續撫摸 B 的頭髮"} for i in range(20)], 1))
    grouped = phases.group(same, threshold=0.5, max_seconds=15)
    spans = [g[-1][1]["end"] - g[0][1]["start"] for g in grouped]
    assert sum(len(g) for g in grouped) == 20 and max(spans) <= 15 and len(grouped) == 4
    lone = [(1, {**beat(0, 40), "desc": "x"})]
    assert phases.group(lone, threshold=0.5, max_seconds=15) == [lone]


def test_merged_beat_takes_times_and_evidence_from_its_members():
    members = [
        (4, beat(10, 13.5, initiator="B", tags=["gaze"], frames=[("F20", 10), ("F22", 11)])),
        (5, beat(12, 15.5, initiator="B", tags=["contact"], frames=[("F24", 12), ("F28", 14)])),
        (6, beat(14, 17.5, frames=[("F28", 14), ("F33", 16.5)])),
    ]
    phase = phases.PhaseText.model_validate({"desc": " B 伸手 ", "mood": "Unknown", "initiator": "z", "tags": ["bogus"]})
    merged = phases.build_beat(members, phase, {"A", "B"})
    following = phases.build_beat([(7, beat(16, 19.5, frames=[("F32", 16), ("F38", 19)]))], None, {"A", "B"})
    first, second = phases.finish([merged, following])
    assert (first["start"], first["end"], first["sources"]) == (10, 16, [4, 5, 6])  # trimmed to meet the next one
    assert first["desc"] == "B 伸手" and first["mood"] == ""
    assert first["initiator"] == "B" and first["tags"] == ["contact", "gaze"]  # from the members, not the bad answer
    assert [(k["frame"], k["role"]) for k in first["keyframes"]] == [
        ("F20", "before"), ("F24", "transition"), ("F28", "after")]  # F33 lies after the trimmed end
    assert second["desc"] == "16" and [k["role"] for k in second["keyframes"]] == ["before", "after"]
    assert "members" not in first


def test_every_transcribed_line_goes_to_exactly_one_beat():
    beats = [beat(0, 4), beat(4, 9), beat(20, 25)]
    phases.attach_dialogue(beats, None)
    assert "dialogue" not in beats[0]
    timeline = [
        {"start": 1.0, "end": 5.0, "type": "speech", "text": " 你好 "},   # starts in the first, runs into the second
        {"start": 5.0, "end": 6.0, "type": "pause", "text": "<停頓>"},
        {"start": 12.0, "end": 13.0, "type": "speech", "text": "中間"},   # in a gap: nearer to the second
        {"start": 18.0, "end": 19.0, "type": "speech", "text": "後面"},   # in a gap: nearer to the third
    ]
    phases.attach_dialogue(beats, timeline)
    assert [[d["text"] for d in b["dialogue"]] for b in beats] == [["你好"], ["中間"], ["後面"]]


@needs_ffmpeg
def test_phase_unit_merges_window_beats_without_observing_again(clip, server, tmp_path):  # noqa: F811
    by_window = make_cfg(server)
    run_dir, health = go(clip, by_window, tmp_path)
    assert health["beats"] == 2 and health["beat_unit"] == "window" and health["phase_rewrites_by_status"] == {}
    assert "window_beats" not in load(run_dir, "observation.json")

    by_phase = make_cfg(server, beats={"unit": "phase"})
    assert fingerprint(by_phase) == fingerprint(by_window)
    server.requests.clear()
    again, health = go(clip, by_phase, tmp_path)
    assert again == run_dir and [r["kind"] for r in server.requests] == ["merge"]
    request = server.requests[0]
    assert request["images"] == 0 and "同一個動作階段" in request["system"]
    assert "記錄 1｜0.00s–2.00s｜主動者 A" in request["user_text"] and "記錄 2｜3.00s–5.00s" in request["user_text"]

    obs = load(run_dir, "observation.json")
    assert health["beats"] == 1 and health["window_beats"] == 2 and health["phase_rewrites_by_status"] == {"OK": 1}
    assert obs["beat_unit"] == "phase" and len(obs["window_beats"]) == 2
    merged = obs["beats"][0]
    assert (merged["start"], merged["end"], merged["sources"]) == (0.0, 5.0, [1, 2])
    assert (merged["desc"], merged["mood"], merged["initiator"]) == ("合併後的描述", "平靜", "A")
    assert [k["role"] for k in merged["keyframes"]] == ["before", "after"]
    assert all((run_dir / k["file"]).is_file() for k in merged["keyframes"])
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "2 筆逐段記錄合併為 1 個 beat" in report and "合併自逐段記錄：1–2" in report
    assert "氣氛（模型判斷，非觀察）：平靜" in report

    # The grouping is a checkpoint: nothing is asked twice.
    server.requests.clear()
    go(clip, by_phase, tmp_path)
    assert server.requests == []

    # Later stages work on the merged beats and the gates accept them.
    cards.generate(run_dir, by_phase, **QUIET)
    textstages.narrative(run_dir, by_phase, **QUIET)
    textstages.review(run_dir, by_phase, **QUIET)
    card_request = next(r for r in server.requests if r["kind"] == "cards")
    assert "氣氛（模型判斷）：平靜" in card_request["user_text"]
    result = gates.evaluate(run_dir)
    assert {g["id"]: g["status"] for g in result["gates"]} == dict.fromkeys(
        ["G1", "G2", "G3", "G4", "G5", "G6", "G7"], "PASS") and result["dod"]


@needs_ffmpeg
def test_failed_rewrite_keeps_the_group_in_its_first_members_words_and_is_tried_again(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server, beats={"unit": "phase"})
    observe = server.behaviour
    empty = lambda req: reply(json.dumps({"desc": "  ", "mood": "x"}))  # noqa: E731
    server.script = [observe, observe, empty, empty, empty]
    run_dir, health = go(clip, cfg, tmp_path)
    merges = [r for r in server.requests if r["kind"] == "merge"]
    assert len(merges) == 3 and "desc 不可空白" in merges[1]["body"]["messages"][-1]["content"]
    assert health["phase_rewrites_by_status"] == {"INVALID": 1} and health["beats"] == 1
    only = load(run_dir, "observation.json")["beats"][0]
    assert only["sources"] == [1, 2] and only["desc"] == "beat in F0001" and only["mood"] == ""
    assert (only["start"], only["end"], only["initiator"]) == (0.0, 5.0, "A")

    server.requests.clear()
    _, health = go(clip, cfg, tmp_path)
    assert [r["kind"] for r in server.requests] == ["merge"] and health["phase_rewrites_by_status"] == {"OK": 1}
    assert load(run_dir, "observation.json")["beats"][0]["desc"] == "合併後的描述"


@needs_ffmpeg
def test_similarity_threshold_decides_how_much_is_merged(clip, server, tmp_path):  # noqa: F811
    run_dir, health = go(clip, make_cfg(server, beats={"unit": "phase", "similarity": 1.0}), tmp_path)
    assert health["beats"] == 2 and health["window_beats"] == 2
    assert [b["sources"] for b in load(run_dir, "observation.json")["beats"]] == [[1], [2]]


@needs_ffmpeg
def test_dialogue_reaches_the_beat_the_report_and_the_merge_request(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server, audio={"enabled": True}, beats={"unit": "phase"})
    run_dir, _ = go(clip, cfg, tmp_path, transcriber=lambda wav, c: [(0.5, 1.5, "こんにちは")])
    merge = next(r for r in server.requests if r["kind"] == "merge")
    assert "對話 [0.50s–1.50s] こんにちは" in merge["user_text"]
    obs = load(run_dir, "observation.json")
    assert obs["beats"][0]["dialogue"] == [{"start": 0.5, "end": 1.5, "text": "こんにちは"}]
    assert "- [0.50s–1.50s] こんにちは" in (run_dir / "report.md").read_text(encoding="utf-8")


def test_transcription_reads_the_wav_samples_itself(tmp_path):
    np = pytest.importorskip("numpy")
    from vpp.audio import AudioUnavailable, load_pcm

    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1), out.setsampwidth(2), out.setframerate(16000)
        out.writeframes(np.array([0, 16384, -32768], dtype="<i2").tobytes())
    assert load_pcm(path).tolist() == [0.0, 0.5, -1.0]
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2), out.setsampwidth(2), out.setframerate(44100)
        out.writeframes(b"\x00" * 8)
    with pytest.raises(AudioUnavailable, match="16 kHz mono"):
        load_pcm(path)
