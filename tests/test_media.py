import os
import shutil
import struct
import subprocess

import pytest

from vpp import media

HAVE = shutil.which("ffmpeg") and shutil.which("ffprobe")
if not HAVE and os.environ.get("VPP_REQUIRE_FFMPEG"):
    raise RuntimeError("ffmpeg/ffprobe required but not found on PATH")
pytestmark = pytest.mark.skipif(not HAVE, reason="ffmpeg not installed")


def _make(path, audio: bool):
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=10"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=3"]
    cmd += ["-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True)
    return path


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    # Non-ASCII name with a space: must work on every platform.
    return _make(tmp_path_factory.mktemp("v") / "測試 影片.mp4", audio=True)


@pytest.fixture(scope="module")
def silent_clip(tmp_path_factory):
    return _make(tmp_path_factory.mktemp("v") / "silent.mp4", audio=False)


def _png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", head[16:24])


def test_probe(clip, silent_clip):
    info = media.probe(clip)
    assert info.width == 320 and info.height == 240
    assert info.fps == pytest.approx(10.0)
    assert info.duration == pytest.approx(3.0, abs=0.2)
    assert info.has_audio is True
    assert media.probe(silent_clip).has_audio is False


def test_probe_missing_file(tmp_path):
    with pytest.raises(media.MediaError):
        media.probe(tmp_path / "nope.mp4")


def test_extract_frames_one_file_per_timestamp_and_clears_stale(clip, tmp_path):
    out = tmp_path / "frames"
    out.mkdir()
    (out / "F9999.jpg").write_bytes(b"stale")
    frames = media.extract_frames(clip, out, {"F0001": 0.0, "F0002": 0.5, "F0003": 1.0}, max_width=160)
    assert list(frames) == ["F0001", "F0002", "F0003"]
    assert sorted(p.name for p in out.iterdir()) == ["F0001.jpg", "F0002.jpg", "F0003.jpg"]
    assert all(p.stat().st_size > 0 for p in frames.values())


def test_extract_frames_drops_timestamps_past_the_end(clip, tmp_path):
    frames = media.extract_frames(clip, tmp_path / "f", {"F0001": 1.0, "F0002": 99.0, "F0003": -1.0}, max_width=160)
    assert list(frames) == ["F0001"]


def test_extract_frames_just_before_the_end_never_raises(clip, tmp_path):
    # Whether a frame exists at 2.97s depends on the ffmpeg version; it must not crash.
    frames = media.extract_frames(clip, tmp_path / "f", {"F0001": 2.97}, max_width=160)
    assert list(frames) in ([], ["F0001"])


def test_extract_frames_real_failure_still_raises(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(media.MediaError):
        media.extract_frames(bad, tmp_path / "f", {"F0001": 0.0}, max_width=160)


def test_extract_png_is_full_resolution(clip, tmp_path):
    out = media.extract_png(clip, 1.0, tmp_path / "kf" / "KF-01.png")
    assert _png_size(out) == (320, 240)


def test_extract_png_past_end_raises(clip, tmp_path):
    with pytest.raises(media.MediaError):
        media.extract_png(clip, 99.0, tmp_path / "x.png")
    assert not (tmp_path / "x.png").exists()


def test_extract_wav(clip, silent_clip, tmp_path):
    wav = media.extract_wav(clip, tmp_path / "a.wav")
    assert wav.stat().st_size > 1000
    with pytest.raises(media.MediaError):
        media.extract_wav(silent_clip, tmp_path / "b.wav")


def test_find_tool_reports_missing():
    with pytest.raises(media.ToolNotFound) as exc:
        media.find_tool("definitely-not-a-real-tool")
    assert "PATH" in str(exc.value)
