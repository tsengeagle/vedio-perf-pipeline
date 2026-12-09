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


def test_detected_cuts_bound_the_segments_so_no_beat_spans_two_shots(three_shots, server, tmp_path):
    cfg = make_cfg(server)  # one 6-second chunk with a 4-frame budget would otherwise span both cuts
    run_dir, _ = go(three_shots, cfg, tmp_path)
    obs = load(run_dir, "observation.json")
    cuts = obs["shots"]
    assert cuts == pytest.approx([2.0, 4.0], abs=0.11)
    assert obs["shots_source"] == "ffmpeg scene score > 0.3" and obs["model_shots"] == []
    assert load(run_dir, "shots.json")["threshold"] == 0.3
    # One request per shot: every segment starts and ends on a shot boundary.
    segments = [load(run_dir, f"segments/s{n:04d}.json") for n in (1, 2, 3)]
    assert [(w["start"], w["end"]) for w in segments] == [(0.0, cuts[0]), (cuts[0], cuts[1]), (cuts[1], 6.0)]
    assert len(server.requests) == 3
    for w in segments:
        assert all(w["start"] <= t < w["end"] for t in w["frames"].values())
    # Nothing is left to tell the model about: no cut lies inside a segment.
    assert all("已偵測到的剪接點" not in r["user_text"] for r in server.requests)
    assert [b["shot"] for b in obs["beats"]] == [1, 2, 3]
    assert not any(b["start"] < cut < b["end"] for b in obs["beats"] for cut in cuts)
    text = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "剪接點（來源：ffmpeg scene score > 0.3）" in text and "### Shot 02 / Beat 002" in text
    textstages.review(run_dir, cfg, log=lambda _: None, backoff=0)
    assert gates.evaluate(run_dir)["gates"][4]["status"] == "PASS"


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
    # Fine from 1s to 5s as before, now split at the two cuts.
    assert [tier for _, _, tier in plan] == ["coarse", "fine", "fine", "fine", "coarse"]
    assert plan[1][0] == pytest.approx(1.0, abs=0.11) and plan[3][1] == pytest.approx(5.0, abs=0.11)
    cuts = load(run_dir, "shots.json")["cuts"]
    assert [plan[1][1], plan[2][1]] == cuts and [plan[2][0], plan[3][0]] == cuts


def test_threshold_is_part_of_the_run_identity(three_shots, server, tmp_path):
    a, _ = go(three_shots, make_cfg(server), tmp_path)
    b, _ = go(three_shots, make_cfg(server, sampling={"scene_threshold": 0.5}), tmp_path)
    assert a != b


def test_beats_a_person_marked_are_the_beats_also_through_a_cut(three_shots, server, tmp_path):
    from vpp import gates
    cfg = make_cfg(server)
    plain, _ = go(three_shots, cfg, tmp_path)
    assert [b["shot"] for b in load(plain, "observation.json")["beats"]] == [1, 2, 3]
    # One beat from inside the first shot to inside the second (the cut is at 2.0), one for the rest of the second.
    run_dir, _ = go(three_shots, cfg, tmp_path, beats=[(1.0, 3.0), (3.0, 4.0)])
    assert run_dir == plain   # the same run: who is who was settled per shot and stays
    obs = load(run_dir, "observation.json")
    assert obs["beat_unit"] == "annotation"
    spans = [(b["start"], b["end"], b.get("unit")) for b in obs["beats"]]
    assert spans[1:3] == [(1.0, 3.0, "annotation"), (3.0, 4.0, "annotation")]
    # Outside the marked beats the model's own stand: before 1.0 and the third shot.
    assert spans[0][:2] == (0.0, 1.0) and spans[0][2] is None and spans[-1][2] is None
    crossing = obs["beats"][1]
    assert len(crossing["sources"]) == 2 and all(1.0 - 0.01 <= k["time"] <= 3.0 + 0.01 for k in crossing["keyframes"])
    # No request runs over an edge of a marked beat.
    plan = [(r["start"], r["end"]) for r in (load(run_dir, f"segments/{p.name}") for p in sorted((run_dir / "segments").glob("s*.json")))]
    assert all(not (a < edge < b) for a, b in plan for edge in (1.0, 3.0))
    g5 = next(g for g in gates.evaluate(run_dir)["gates"] if g["id"] == "G5")
    assert "跨越剪接點" not in g5["reason"]
    # An edge right beside a cut makes no sliver of a request.
    again, _ = go(three_shots, cfg, tmp_path / "b", beats=[(0.0, 2.2)])
    assert all(r["end"] - r["start"] >= 0.5 for r in (load(again, f"segments/{p.name}") for p in sorted((again / "segments").glob("s*.json"))))


def test_the_threshold_of_one_run_can_be_given_on_the_command_line(three_shots, server, tmp_path, capsys):
    import yaml
    from vpp.cli import main
    cfg = make_cfg(server)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(cfg.model_dump(mode="json")), encoding="utf-8")
    assert main(["run", str(three_shots), "--config", str(path), "--out", str(tmp_path / "o"), "--scene-threshold", "0.07"]) in (0, 2)
    run_dir = next((tmp_path / "o").glob("run-*"))
    assert load(run_dir, "shots.json")["threshold"] == 0.07 and "0.07" in load(run_dir, "observation.json")["shots_source"]
    assert main(["run", str(three_shots), "--config", str(path), "--out", str(tmp_path / "o"), "--scene-threshold", "7"]) == 1
