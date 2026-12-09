import json
import shutil

import pytest

from fake_llm import FakeLLM, good_card, reply
from test_pipeline import clip, go, load, make_cfg  # noqa: F401  (clip is a fixture)
from vpp import cards, gates, textstages
from vpp.cli import main
from vpp.config import fingerprint

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
QUIET = {"log": lambda _: None, "backoff": 0}


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def status(run_dir):
    result = gates.evaluate(run_dir)
    return {g["id"]: g["status"] for g in result["gates"]}, result


def full(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    cards.generate(run_dir, cfg, **QUIET)
    textstages.narrative(run_dir, cfg, **QUIET)
    textstages.review(run_dir, cfg, **QUIET)
    return run_dir, cfg


def kinds(server):
    return [r["kind"] for r in server.requests]


def test_observation_only_run_cannot_claim_later_gates(clip, server, tmp_path):  # noqa: F811
    run_dir, _ = go(clip, make_cfg(server), tmp_path)
    by, result = status(run_dir)
    assert by == {"G1": "PASS", "G2": "PASS", "G3": "PASS", "G4": "BLOCKED", "G5": "BLOCKED",
                  "G6": "BLOCKED", "G7": "BLOCKED"}
    assert result["dod"] is False
    assert result["deliverables"] == {"report.md": True, "keyframes/": True, "narrative.md": False, "cards/": False}


def test_all_stages_done_meets_the_dod(clip, server, tmp_path):  # noqa: F811
    run_dir, _ = full(clip, server, tmp_path)
    by, result = status(run_dir)
    assert set(by.values()) == {"PASS"} and result["dod"] is True
    assert result["generation_verification"] == "待驗證"
    gates.write(run_dir)
    text = (run_dir / "gates.md").read_text(encoding="utf-8")
    assert "DoD：達成" in text and "| G7 | Verification Readiness | PASS |" in text and "待驗證" in text
    assert "非人工確認" in text  # the basis of G4/G5 is stated


def test_narrative_is_text_only_cached_and_mode_aware(clip, server, tmp_path):  # noqa: F811
    run_dir, cfg = full(clip, server, tmp_path)
    req = next(r for r in server.requests if r["kind"] == "narrative")
    assert req["images"] == 0 and "MODE_CLOUD_SFW" in req["system"]
    assert "Beat 2｜3.00s–5.00s｜主動者 A｜攝影 medium shot" in req["user_text"]
    assert "response_format" not in req["body"]  # plain prose, not JSON
    text = (run_dir / "narrative.md").read_text(encoding="utf-8")
    assert text.startswith("# 完整表演短文：片段.mp4") and "B 隨後抬眼回望" in text
    calls = len(server.requests)
    assert textstages.narrative(run_dir, cfg, **QUIET)["llm_calls"] == 0 and len(server.requests) == calls


def test_long_videos_are_narrated_in_parts_that_continue_each_other(clip, server, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(textstages, "BEATS_PER_CALL", 1)
    run_dir, _ = full(clip, server, tmp_path)
    reqs = [r for r in server.requests if r["kind"] == "narrative"]
    assert len(reqs) == 2 and "前文結尾" not in reqs[0]["user_text"] and "前文結尾" in reqs[1]["user_text"]
    assert load(run_dir, "review.json")["chunks"] == 2


def test_refused_narrative_leaves_no_file_and_blocks_the_dod(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    cards.generate(run_dir, cfg, **QUIET)
    textstages.review(run_dir, cfg, **QUIET)
    server.script = [lambda req: reply("", finish="content_filter")]
    assert textstages.narrative(run_dir, cfg, **QUIET)["status"] == "BLOCKED"
    assert not (run_dir / "narrative.md").exists()
    by, result = status(run_dir)
    assert set(by.values()) == {"PASS"} and result["dod"] is False


def test_review_findings_fail_the_matching_gate(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    server.script = [lambda req: reply(json.dumps({
        "spatial_issues": [{"beats": [1, 2], "issue": "A 左右位置矛盾"}, {"beats": [9], "issue": "不存在的節拍"},
                           {"beats": [], "issue": "沒有指出節拍"}],
        "temporal_issues": [],
    }))]
    record = textstages.review(run_dir, cfg, **QUIET)
    assert len(record["spatial_issues"]) == 1 and record["dropped"] == 2
    by, result = status(run_dir)
    assert (by["G4"], by["G5"]) == ("FAIL", "PASS")
    assert "A 左右位置矛盾" in result["gates"][3]["reason"]


def test_review_can_use_its_own_model_without_redoing_the_cards(clip, server, tmp_path):  # noqa: F811
    run_dir, cfg = full(clip, server, tmp_path)
    assert load(run_dir, "review.json")["model"] == "fake"
    writer = {"llm": {"api_base": server.url, "model": "writer"}}
    judge = {"llm": {"api_base": server.url, "model": "judge"}}
    assert fingerprint(make_cfg(server, review=judge)) == fingerprint(cfg)

    # Without review.llm the review follows cards.llm, as before.
    other = make_cfg(server, cards=writer)
    assert textstages.review(run_dir, other, **QUIET)["model"] == "writer"

    other = make_cfg(server, review=judge)
    server.requests.clear()
    assert textstages.review(run_dir, other, **QUIET)["model"] == "judge"
    cards.generate(run_dir, other, **QUIET)
    textstages.narrative(run_dir, other, **QUIET)
    assert [(r["kind"], r["body"]["model"]) for r in server.requests] == [("review", "judge")]
    assert "judge" in status(run_dir)[1]["gates"][3]["reason"]


def test_review_can_check_the_text_against_the_evidence_frames(clip, server, tmp_path):  # noqa: F811
    run_dir, cfg = full(clip, server, tmp_path)
    before = load(run_dir, "review.json")
    assert before["frames"] is False and all(r["images"] == 0 for r in server.requests if r["kind"] == "review")

    seeing = make_cfg(server, review={"frames": True})
    assert fingerprint(seeing) == fingerprint(cfg)
    server.requests.clear()
    server.script = [
        lambda req: reply(json.dumps({"spatial_issues": [], "temporal_issues": []})),
        lambda req: reply(json.dumps({
            "spatial_issues": [{"beats": [1], "issue": "記錄寫 A 在左側，影格中 A 在右側"}],
            "temporal_issues": [{"beats": [99], "issue": "不在本次的節拍"}],
        })),
    ]
    record = textstages.review(run_dir, seeing, **QUIET)
    text_call, frame_call = server.requests[0], server.requests[1]
    assert text_call["images"] == 0 and "只檢查記錄本身" in text_call["system"]
    assert 0 < frame_call["images"] <= 4 and "對照影格" in frame_call["system"]
    labels = [p["text"] for p in frame_call["body"]["messages"][1]["content"][1:] if p["type"] == "text"]
    assert labels[0].startswith("[Beat 1 | F") and frame_call["images"] == len(labels)
    assert record["frames"] and record["frames_shown"] == sum(r["images"] for r in server.requests)
    assert record["spatial_issues"] == [{"beats": [1], "issue": "記錄寫 A 在左側，影格中 A 在右側", "basis": "frames"}]
    assert record["dropped"] == 1

    by, result = status(run_dir)
    assert by["G4"] == "FAIL" and "與畫面不符" in result["gates"][3]["reason"]
    assert f"對照 {record['frames_shown']} 張證據影格" in result["gates"][4]["reason"]

    # Evidence frames that are gone cannot be shown; the gate says how many beats went unchecked.
    for png in (run_dir / "keyframes").glob("*.png"):
        png.unlink()
    (run_dir / "review.json").unlink()
    server.script = []
    record = textstages.review(run_dir, seeing, **QUIET)
    assert record["frames_shown"] == 0 and record["beats_without_frames"] == len(load(run_dir, "observation.json")["beats"])


def test_failed_review_blocks_rather_than_passes(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    server.script = [lambda req: reply("", finish="content_filter")]
    assert textstages.review(run_dir, cfg, **QUIET)["status"] == "BLOCKED"
    by, _ = status(run_dir)
    assert (by["G4"], by["G5"]) == ("BLOCKED", "BLOCKED")


def test_missing_or_corrupt_keyframe_fails_g3(clip, server, tmp_path):  # noqa: F811
    run_dir, _ = full(clip, server, tmp_path)
    pngs = sorted((run_dir / "keyframes").iterdir())
    pngs[0].write_bytes(b"not a png")
    by, result = status(run_dir)
    assert by["G3"] == "FAIL" and "Beat 1" in result["gates"][2]["reason"] and not result["dod"]
    pngs[0].unlink()
    assert status(run_dir)[0]["G3"] == "FAIL"


def test_blocked_segment_blocks_g2_and_other_failures_fail_it(clip, server, tmp_path):  # noqa: F811
    server.script = [lambda req: reply("", finish="content_filter")]
    run_dir, _ = go(clip, make_cfg(server), tmp_path)
    assert status(run_dir)[0]["G2"] == "BLOCKED"
    server.behaviour = lambda req: reply("x", finish="length")  # truncated even after splitting
    run_dir, _ = go(clip, make_cfg(server, llm={"model": "m2"}), tmp_path)
    assert status(run_dir)[0]["G2"] == "FAIL"


def test_rule_checks_catch_beats_across_cuts_and_unknown_initiators(clip, server, tmp_path):  # noqa: F811
    def odd(req):
        ids = req["frame_ids"]
        return reply(json.dumps({
            "characters": [{"id": "A", "desc": "x"}], "shot_cuts": [ids[1]],
            "beats": [{"start_frame": ids[0], "end_frame": ids[3], "initiator": "Z", "desc": "d",
                       "keyframes": [{"frame": ids[2], "role": "before"}, {"frame": ids[0], "role": "after"}]}],
        }))
    server.script = [odd]
    cfg = make_cfg(server, sampling={"scene_detection": False})  # use the model's cut report
    run_dir, _ = go(clip, cfg, tmp_path)
    textstages.review(run_dir, cfg, **QUIET)  # the model sees nothing wrong; the rules still fail
    by, result = status(run_dir)
    assert (by["G4"], by["G5"]) == ("FAIL", "FAIL")
    reasons = {g["id"]: g["reason"] for g in result["gates"]}
    assert "不在角色清單" in reasons["G4"] and "跨越剪接點" in reasons["G5"] and "順序顛倒" in reasons["G5"]


def test_card_problems_surface_in_g6_and_g7(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    unknown = good_card("F9999")  # names frames, but none the beat has: accepted, then all dropped
    server.script = [lambda req: reply(json.dumps(unknown)), lambda req: reply("", finish="content_filter")]
    cards.generate(run_dir, cfg, **QUIET)
    by, result = status(run_dir)
    assert by["G6"] == "BLOCKED" and by["G7"] == "FAIL"
    assert "沒有任何驗收條件對應到原片證據幀" in result["gates"][6]["reason"]

    # A card saved by an earlier version may lack time ranges; the gate still reports it.
    path = run_dir / "cards" / "card_001.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    for item in record["acceptance"]:
        item["time_range"] = ""
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    by, result = status(run_dir)
    assert by["G7"] == "FAIL" and "缺核對時間範圍" in result["gates"][6]["reason"]
    assert result["deliverables"]["cards/"] is False


def test_later_stages_go_stale_when_observations_change(clip, server, tmp_path):  # noqa: F811
    run_dir, cfg = full(clip, server, tmp_path)
    obs = load(run_dir, "observation.json")
    obs["beats"][0]["desc"] = "edited"
    obs["beats"][0]["start"] = 0.5
    (run_dir / "observation.json").write_text(json.dumps(obs, ensure_ascii=False), encoding="utf-8")
    by, result = status(run_dir)
    assert by["G4"] == "BLOCKED" and "已過期" in result["gates"][3]["reason"]
    assert by["G6"] == "FAIL" and "不一致" in result["gates"][5]["reason"]
    assert result["deliverables"]["narrative.md"] is False


def test_cli_full_run_exits_zero_only_when_dod_is_met(clip, server, tmp_path, capsys):  # noqa: F811
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(json.dumps(make_cfg(server).model_dump()), encoding="utf-8")
    out = str(tmp_path / "o")
    assert main(["run", str(clip), "--config", str(cfg_path), "--out", out, "--full"]) == 0
    assert kinds(server) == ["observe", "observe", "cards", "cards", "narrative", "review"]
    printed = capsys.readouterr().out
    assert "[PASS] G4 Spatial Consistency" in printed and "DoD: met" in printed
    run_dir = next((tmp_path / "o").glob("run-*"))
    assert main(["gates", str(run_dir)]) == 0
    (run_dir / "narrative.md").unlink()
    assert main(["gates", str(run_dir)]) == 2
    calls = len(server.requests)
    assert main(["narrative", str(run_dir), "--config", str(cfg_path)]) == 0
    assert len(server.requests) == calls  # restored from the checkpoint, no new model call
    assert main(["gates", str(run_dir)]) == 0
    assert main(["gates", str(tmp_path / "missing")]) == 1


def test_cli_plain_run_writes_gates_but_does_not_require_the_dod(clip, server, tmp_path):  # noqa: F811
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(json.dumps(make_cfg(server).model_dump()), encoding="utf-8")
    assert main(["run", str(clip), "--config", str(cfg_path), "--out", str(tmp_path / "o")]) == 0
    run_dir = next((tmp_path / "o").glob("run-*"))
    assert "DoD：未達成" in (run_dir / "gates.md").read_text(encoding="utf-8")
    assert main(["review", str(run_dir), "--config", str(cfg_path)]) == 0
    assert load(run_dir, "gates.json")["gates"][3]["status"] == "PASS"
