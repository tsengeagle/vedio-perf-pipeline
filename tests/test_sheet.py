import shutil
import subprocess

import pytest

from vpp.sheet import build_sheet

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def test_sheet_lists_every_frame_with_id_and_time(tmp_path):
    clip = tmp_path / "a & b.mp4"  # "<" and ">" are not legal in Windows file names
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=10",
         "-pix_fmt", "yuv420p", str(clip)],
        check=True,
    )
    index = build_sheet(clip, tmp_path / "sheet", fps=2.0, max_width=80)
    html = index.read_text(encoding="utf-8")
    frames = sorted(p.name for p in (tmp_path / "sheet" / "frames").iterdir())
    assert frames == ["F0001.jpg", "F0002.jpg", "F0003.jpg", "F0004.jpg"]
    for fid, ts in [("F0001", "0.00s"), ("F0004", "1.50s")]:
        assert fid in html and ts in html
    assert 'src="frames/F0001.jpg"' in html
    assert "a &amp; b.mp4" in html  # file name is escaped
