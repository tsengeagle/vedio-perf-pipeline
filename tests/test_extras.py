import json
import shutil
import subprocess

import pytest

from fake_llm import FakeLLM
from test_pipeline import go, load, make_cfg
from vpp import gates, media, pipeline
from vpp.cli import main
from vpp.timeline import sound_activity

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def beep_clip(tmp_path_factory):
    """6 seconds of video; audio is 1s tone, 3s silence, 2s tone."""
    path = tmp_path_factory.mktemp("v") / "beep.mp4"
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc=duration=6:size=320x240:rate=10",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-filter_complex", "[2:a]atrim=duration=3[s];[1:a][s][3:a]concat=n=3:v=0:a=1[a]",
        "-map", "0:v", "-map", "[a]", "-pix_fmt", "yuv420p", "-shortest", str(path),
    )
    return path


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def test_sound_activity_covers_the_whole_duration():
    entries = sound_activity([(1.0, 4.0), (5.5, float("inf"))], duration=6.0)
    assert [(e["start"], e["end"], e["type"]) for e in entries] == [
        (0.0, 1.0, "sound"), (1.0, 4.0, "silence"), (4.0, 5.5, "sound"), (5.5, 6.0, "silence")]
    assert entries[1]["text"] == "<靜音 3.00s>"
    assert [(e["type"]) for e in sound_activity([], 3.0)] == ["sound"]
    assert [(e["start"], e["type"]) for e in sound_activity([(0.0, 3.0)], 3.0)] == [(0.0, "silence")]


@needs_ffmpeg
def test_detect_silences_on_real_audio(beep_clip):
    silences = media.detect_silences(beep_clip, -35.0, 0.5)
    assert len(silences) == 1
    assert silences[0][0] == pytest.approx(1.0, abs=0.15) and silences[0][1] == pytest.approx(4.0, abs=0.15)
    assert media.detect_silences(beep_clip, -35.0, 5.0) == []  # no silence that long


@needs_ffmpeg
def test_sound_activity_reaches_the_model_without_transcription(beep_clip, server, tmp_path):
    cfg = make_cfg(server, audio={"enabled": False, "sound_activity": True})
    run_dir, _ = go(beep_clip, cfg, tmp_path)
    first, second = (r["user_text"] for r in server.requests)
    assert "### 聲音活動（只表示有無聲音，不代表內容）" in first and "<有聲音" in first and "<靜音" in first
    assert "### 音訊時間軸" not in first  # nothing was transcribed, so no speech section is shown
    assert "<有聲音" in second
    assert "不得據此推測聲音的種類或內容" in server.requests[0]["system"]
    status = load(run_dir, "source.json")["audio_status"]
    assert "聲音活動" in status and "未轉錄語音" in status
    kinds = [e["type"] for e in load(run_dir, "sound_activity.json")]
    assert kinds == ["sound", "silence", "sound"]
    assert not (run_dir / "audio.wav").exists()  # needs no extracted audio


@needs_ffmpeg
def test_speech_and_sound_activity_are_shown_side_by_side(beep_clip, server, tmp_path):
    cfg = make_cfg(server, audio={"enabled": True, "sound_activity": True})
    run_dir, _ = go(beep_clip, cfg, tmp_path, transcriber=lambda wav, c: [(0.2, 0.8, "hello")])
    text = server.requests[0]["user_text"]
    assert "### 音訊時間軸" in text and "hello" in text and "### 聲音活動" in text
    assert "語音逐字稿與停頓、聲音活動" in load(run_dir, "source.json")["audio_status"]


@needs_ffmpeg
def test_clean_removes_only_regenerable_files_and_the_run_still_resumes(beep_clip, server, tmp_path):
    cfg = make_cfg(server, audio={"enabled": True, "sound_activity": False})
    run_dir, _ = go(beep_clip, cfg, tmp_path, transcriber=lambda wav, c: [])
    assert (run_dir / "frames").is_dir() and (run_dir / "audio.wav").is_file()
    before = gates.evaluate(run_dir)
    assert pipeline.clean(run_dir) > 1000
    assert not (run_dir / "frames").exists() and not (run_dir / "audio.wav").exists()
    assert (run_dir / "keyframes").is_dir() and gates.evaluate(run_dir) == before
    calls = len(server.requests)
    again, health = go(beep_clip, cfg, tmp_path, transcriber=lambda wav, c: pytest.fail("must use the cache"))
    assert again == run_dir and health["complete"] and len(server.requests) == calls
    assert pipeline.clean(run_dir) == 0
    with pytest.raises(ValueError):
        pipeline.clean(tmp_path)


@needs_ffmpeg
def test_cli_folder_run_handles_each_video_independently(beep_clip, server, tmp_path, capsys):
    folder = tmp_path / "videos"
    folder.mkdir()
    shutil.copy(beep_clip, folder / "b.mp4")
    shutil.copy(beep_clip, folder / "a.MP4")
    (folder / "broken.mp4").write_bytes(b"not a video")
    (folder / "notes.txt").write_text("ignored", encoding="utf-8")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(json.dumps(make_cfg(server).model_dump()), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["run", str(folder), "--config", str(cfg_path), "--out", str(out), "--clean"]) == 2
    captured = capsys.readouterr()
    assert "[done] a.MP4" in captured.out and "[done] b.mp4" in captured.out and "[error] broken.mp4" in captured.out
    assert "error: broken.mp4" in captured.err and "notes.txt" not in captured.out
    assert sorted(p.name for p in out.iterdir()) == ["a", "b"]
    run_dir = next((out / "a").glob("run-*"))
    assert (run_dir / "report.md").is_file() and not (run_dir / "frames").exists()

    (folder / "broken.mp4").unlink()
    calls = len(server.requests)
    assert main(["run", str(folder), "--config", str(cfg_path), "--out", str(out)]) == 0
    assert len(server.requests) == calls  # both resumed
    assert main(["clean", str(run_dir)]) == 0
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["run", str(empty), "--config", str(cfg_path)]) == 1
