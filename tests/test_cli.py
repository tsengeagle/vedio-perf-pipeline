import json
import shutil
import subprocess

import pytest

from vpp.cli import main

MANIFEST = "videos:\n  - id: clip01\n    path: {path}\n    source: synthetic\n"
ANN = "video: clip01\nshots: [{cut}]\nbeats:\n  - {{start: 0.5, end: 1.0, initiator: A, note: 轉頭}}\n"


def _golden(tmp_path, path="missing.mp4", cut=1.5):
    g = tmp_path / "golden"
    g.mkdir()
    (g / "manifest.yaml").write_text(MANIFEST.format(path=path), encoding="utf-8")
    (g / "clip01.yaml").write_text(ANN.format(cut=cut), encoding="utf-8")
    return g


def test_golden_check_without_local_video_warns_but_passes(tmp_path, capsys):
    assert main(["golden", "check", str(_golden(tmp_path))]) == 0
    assert "[WARN]" in capsys.readouterr().out


def test_golden_check_fails_on_bad_annotation_and_unlisted_video(tmp_path, capsys):
    g = _golden(tmp_path)
    (g / "bad.yaml").write_text("video: x\nshots: [3, 1]\nbeats: []\n", encoding="utf-8")
    (g / "other.yaml").write_text("video: other\nbeats:\n  - {start: 0, end: 1}\n", encoding="utf-8")
    assert main(["golden", "check", str(g)]) == 1
    out = capsys.readouterr().out
    assert out.count("[FAIL]") == 2 and "not in manifest" in out


def test_golden_check_missing_manifest(tmp_path):
    assert main(["golden", "check", str(tmp_path)]) == 1


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_golden_check_validates_times_against_real_video(tmp_path, capsys):
    clip = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=10",
         "-pix_fmt", "yuv420p", str(clip)],
        check=True,
    )
    assert main(["golden", "check", str(_golden(tmp_path, path=clip.as_posix()))]) == 0
    assert "[PASS]" in capsys.readouterr().out
    shutil.rmtree(tmp_path / "golden")
    assert main(["golden", "check", str(_golden(tmp_path, path=clip.as_posix(), cut=9.0))]) == 1
    assert "beyond the video" in capsys.readouterr().out


def test_eval_score_then_compare(tmp_path, capsys):
    g = _golden(tmp_path)
    pred = tmp_path / "pred.json"
    pred.write_text(json.dumps({"shots": [1.6], "beats": [{"start": 0.7, "end": 1.0, "initiator": "X", "desc": "d"}]}), encoding="utf-8")
    out = tmp_path / "run"
    assert main(["eval", "score", "--golden", str(g / "clip01.yaml"), "--pred", str(pred), "--out", str(out)]) == 0
    metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["beat_recall"] == 1.0 and metrics["shot_recall"] == 1.0
    assert "轉頭" in (out / "eval_report.md").read_text(encoding="utf-8")
    capsys.readouterr()
    assert main(["eval", "compare", str(out / "metrics.json"), str(out / "metrics.json")]) == 0
    assert "same" in capsys.readouterr().out


def test_errors_are_reported_not_raised(tmp_path, capsys):
    assert main(["eval", "compare", str(tmp_path / "a.json"), str(tmp_path / "b.json")]) == 1
    assert "error:" in capsys.readouterr().err
