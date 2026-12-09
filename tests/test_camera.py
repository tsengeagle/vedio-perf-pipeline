"""What the camera does in a shot is measured from the background; no model is asked."""
import shutil
from types import SimpleNamespace

import pytest

from fake_llm import FakeLLM
from test_pipeline import go, load, make_cfg
from test_scenes import three_shots  # noqa: F401  (fixture)
from vpp import camera

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def views(moves):
    """Frames of a camera looking at a textured wall: each move is (centre x, centre y, magnification)."""
    rng = np.random.default_rng(1)
    wall = cv2.GaussianBlur((rng.random((600, 900)) * 255).astype(np.uint8), (0, 0), 3)
    wall = cv2.normalize(wall, None, 0, 255, cv2.NORM_MINMAX)
    return np.stack([cv2.warpAffine(wall, np.array([[z, 0, 160 - z * x], [0, z, 90 - z * y]], np.float32), (320, 180))
                     for x, y, z in moves])


def measured(moves, tmp_path, spans=None):
    grid = views(moves)
    return camera.measure(None, tmp_path, SimpleNamespace(fps=4.0), spans or [(0.0, len(grid) / 4)], (320, 180), lambda m: None, frames=grid)


def test_a_camera_that_does_not_move_is_called_fixed(tmp_path):
    cam = measured([(450, 300, 1)] * 9, tmp_path)
    assert cam["shots"][0]["summary"] == "鏡頭固定"


def test_a_pan_is_measured_in_frame_widths_and_named_by_where_the_camera_goes(tmp_path):
    cam = measured([(400 + 20 * i, 300, 1) for i in range(9)], tmp_path)   # 160 of 320 pixels to the right
    t = camera.totals(cam, 0, 9 / 4)
    assert abs(t["pan"] - 0.5) < 0.03 and abs(t["zoom"] - 1) < 0.02
    assert cam["shots"][0]["summary"].startswith("鏡頭向右橫移或橫搖，約 0.5")


def test_a_push_in_and_a_pull_out_are_told_apart(tmp_path):
    closer = measured([(450, 300, 1.5 ** (i / 8)) for i in range(9)], tmp_path / "a")
    wider = measured([(450, 300, 1.4 ** (-i / 8)) for i in range(9)], tmp_path / "b")
    assert abs(camera.totals(closer, 0, 9 / 4)["zoom"] - 1.5) < 0.05
    assert "推近或變焦拉近" in closer["shots"][0]["summary"] and "拉遠或變焦拉遠" in wider["shots"][0]["summary"]


def test_nothing_is_measured_across_a_cut_and_a_stretch_through_one_is_told_shot_by_shot(tmp_path):
    moves = [(300, 300, 1)] * 6 + [(600 + 20 * i, 200, 1) for i in range(6)]   # a cut to another place, then a pan
    cam = measured(moves, tmp_path, [(0.0, 1.5), (1.5, 3.0)])
    assert [s["summary"].split("，")[0] for s in cam["shots"]] == ["鏡頭固定", "鏡頭向右橫移或橫搖"]
    assert all(step["time"] != 1.5 for shot in cam["shots"] for step in shot["steps"])
    told = camera.lines(cam, 0.5, 2.8)
    assert told[0].startswith("- 鏡頭 1：鏡頭固定") and told[1].startswith("- 鏡頭 2：鏡頭向右")


def test_a_stretch_where_too_little_could_be_followed_is_said_to_be_unmeasured():
    cam = {"shots": [{"shot": 1, "start": 0, "end": 2, "steps": [
        {"time": t / 4, "dx": None, "dy": None, "scale": None} for t in range(1, 8)]}]}
    assert camera.describe(cam, 0, 2).startswith("量不準") and camera.describe(cam, 0, 0.3) == ""


@needs_ffmpeg
def test_the_observation_is_told_what_the_camera_does_and_the_beats_carry_it(three_shots, server, tmp_path):  # noqa: F811
    run_dir, health = go(three_shots, make_cfg(server), tmp_path)
    obs = load(run_dir, "observation.json")
    assert [s["shot"] for s in obs["camera"]] == [1, 2, 3] and all(s["summary"] for s in obs["camera"])
    assert all(b["camera_measured"] for b in obs["beats"])
    asked = [r for r in server.requests if r["kind"] == "observe"]
    assert asked and all("### 鏡頭運動" in r["user_text"] for r in asked)
    assert "## 鏡頭運動（量測）" in (run_dir / "report.md").read_text(encoding="utf-8")
    calls = len(server.requests)
    go(three_shots, make_cfg(server), tmp_path)   # measured once: nothing is asked again
    assert len([r for r in server.requests if r["kind"] == "observe"]) == len(asked) and len(server.requests) >= calls


@needs_ffmpeg
def test_with_the_measurement_off_nothing_is_said_about_the_camera(three_shots, server, tmp_path):  # noqa: F811
    run_dir, _ = go(three_shots, make_cfg(server, camera={"enabled": False}), tmp_path)
    assert "camera" not in load(run_dir, "observation.json") and not (run_dir / "camera.json").exists()
