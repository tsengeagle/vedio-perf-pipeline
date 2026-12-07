import json
import shutil
import subprocess

import pytest

from fake_llm import FakeLLM, reply
from test_pipeline import go, load, make_cfg
from vpp import gates, media, textstages

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture(scope="module")
def three_shots(tmp_path_factory):
    """Three visually different 2-second shots: hard cuts at 2s and 4s."""
    path = tmp_path_factory.mktemp("v") / "cuts.mp4"
    sources = []
    for name in ("testsrc", "smptebars", "testsrc2"):
        sources += ["-f", "lavfi", "-i", f"{name}=d=2:s=320x240:r=10"]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *sources, "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0",
         "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )
    return path


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def test_detect_cuts_finds_hard_cuts_and_nothing_in_a_single_shot(three_shots, tmp_path):
    assert media.detect_cuts(three_shots, 0.3) == pytest.approx([2.0, 4.0], abs=0.11)
    single = tmp_path / "one.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=3:s=320x240:r=10",
         "-pix_fmt", "yuv420p", str(single)],
        check=True,
    )
    assert media.detect_cuts(single, 0.3) == []
    assert media.detect_cuts(three_shots, 0.3, min_gap=3.0) == pytest.approx([2.0], abs=0.11)


def test_detected_cuts_drive_shots_prompts_and_gate_g5(three_shots, server, tmp_path):
    cfg = make_cfg(server)
    run_dir, _ = go(three_shots, cfg, tmp_path)
    obs = load(run_dir, "observation.json")
    assert obs["shots"] == pytest.approx([2.0, 4.0], abs=0.11)
    assert obs["shots_source"] == "ffmpeg scene score > 0.3" and obs["model_shots"] == []
    assert load(run_dir, "shots.json")["threshold"] == 0.3
    # The model is told where the cuts are, in terms of the frames it can see.
    first, second = (r["user_text"] for r in server.requests)
    assert "（F0003 起為新鏡頭）" in first and "（F0006 起為新鏡頭）" in second
    # Beat 1 is 0-2s (shot 1). Beat 2 is 3-5s: it starts in shot 2 and runs across the cut at 4s.
    assert [b["shot"] for b in obs["beats"]] == [1, 2]
    text = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "剪接點（來源：ffmpeg scene score > 0.3）" in text and "### Shot 02 / Beat 002" in text
    textstages.review(run_dir, cfg, log=lambda _: None, backoff=0)
    g5 = gates.evaluate(run_dir)["gates"][4]
    assert g5["status"] == "FAIL" and "Beat 2 跨越剪接點" in g5["reason"]


def test_detection_can_be_switched_off(three_shots, server, tmp_path):
    run_dir, _ = go(three_shots, make_cfg(server, sampling={"scene_detection": False}), tmp_path)
    obs = load(run_dir, "observation.json")
    assert obs["shots"] == [] and obs["shots_source"] == "model"
    assert not (run_dir / "shots.json").exists()
    assert "已偵測到的剪接點" not in server.requests[0]["user_text"]


def test_two_pass_always_reads_closely_around_cuts(three_shots, server, tmp_path):
    server.script = [lambda req: reply(json.dumps({"intervals": []}))]  # the model flags nothing
    cfg = make_cfg(server, sampling={"strategy": "two_pass", "fine_fps": 2.0})
    run_dir, _ = go(three_shots, cfg, tmp_path)
    plan = [(p["start"], p["end"], p["tier"]) for p in load(run_dir, "plan.json")]
    assert [tier for _, _, tier in plan] == ["coarse", "fine", "coarse"]
    assert plan[1][0] == pytest.approx(1.0, abs=0.11) and plan[1][1] == pytest.approx(5.0, abs=0.11)


def test_threshold_is_part_of_the_run_identity(three_shots, server, tmp_path):
    a, _ = go(three_shots, make_cfg(server), tmp_path)
    b, _ = go(three_shots, make_cfg(server, sampling={"scene_threshold": 0.5}), tmp_path)
    assert a != b
