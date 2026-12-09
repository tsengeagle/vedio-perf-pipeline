import json
import re
import shutil

import pytest
import yaml

from test_scenes import three_shots  # noqa: F401  (fixture)
from vpp import golden
from vpp.annotate import build_page, read_draft
from vpp.cli import main

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def page_data(page):
    return json.loads(re.search(r"const DATA = (.*);\n", page.read_text(encoding="utf-8")).group(1))


def test_draft_keeps_what_is_usable_in_an_unfinished_file(tmp_path):
    assert read_draft(None) == read_draft(tmp_path / "missing.yaml") == {"characters": 2, "shots": [], "not_cuts": [], "beats": []}
    path = tmp_path / "clip.yaml"
    path.write_text("video: clip\ncharacters: 3\nshots: [5.5, 2, 2, -1, x]\nnot_cuts: [7, x]\nbeats:   # TODO\n", encoding="utf-8")
    assert read_draft(path) == {"characters": 3, "shots": [2.0, 5.5], "not_cuts": [7.0], "beats": []}
    path.write_text(yaml.safe_dump({"video": "clip", "characters": 99, "beats": [
        {"start": 4, "end": 6, "initiator": "B", "tags": ["contact", "nonsense", "gaze"], "note": "B 伸手"},
        {"start": 1}, {"end": 3}, "junk"]}, allow_unicode=True), encoding="utf-8")
    draft = read_draft(path)
    assert draft["characters"] == 2
    assert draft["beats"] == [
        {"start": 1.0, "end": None, "initiator": None, "tags": [], "note": ""},
        {"start": 4.0, "end": 6.0, "initiator": "B", "tags": ["gaze", "contact"], "note": "B 伸手"},
    ]
    path.write_text("beats: [unclosed", encoding="utf-8")
    assert read_draft(path)["beats"] == []


@needs_ffmpeg
def test_page_carries_the_video_the_suggested_cuts_and_the_existing_annotation(three_shots, tmp_path):  # noqa: F811
    existing = tmp_path / "golden" / "clipA.yaml"
    existing.parent.mkdir()
    existing.write_text(yaml.safe_dump({"video": "clipA", "shots": [2.0], "beats": [
        {"start": 0.5, "end": 1.5, "note": "</script><b>x"}]}), encoding="utf-8")
    page, notes = build_page(three_shots, tmp_path / "out", "clipA", existing)
    text = page.read_text(encoding="utf-8")
    data = page_data(page)
    assert notes == [] and "__" not in text
    assert data["id"] == "clipA" and data["video"] == three_shots.resolve().as_uri()
    assert data["duration"] == pytest.approx(6.0, abs=0.2) and data["fps"] == 10
    assert data["detected"] == pytest.approx([2.0, 4.0], abs=0.15)
    assert data["shots"] == [2.0] and data["beats"][0]["note"] == "</script><b>x"
    assert data["target"] == str(existing.resolve())  # the page tells the user where to save
    assert text.count("</script>") == 1  # the note cannot close the script block

    # A different starting point must not be mixed up with a draft the browser remembered earlier.
    existing.write_text(yaml.safe_dump({"video": "clipA", "beats": [{"start": 3, "end": 4}]}), encoding="utf-8")
    again, _ = build_page(three_shots, tmp_path / "out", "clipA", existing)
    assert page_data(again)["stamp"] != data["stamp"]


@needs_ffmpeg
def test_annotate_command_defaults_to_the_golden_file_named_after_the_video(three_shots, tmp_path, capsys, monkeypatch):  # noqa: F811
    monkeypatch.chdir(tmp_path)
    assert main(["annotate", str(three_shots), "--out", str(tmp_path / "page")]) == 0
    out = capsys.readouterr().out
    assert str(tmp_path / "page" / "index.html") in out
    assert str((tmp_path / "golden" / f"{three_shots.stem}.yaml").resolve()) in out
    assert page_data(tmp_path / "page" / "index.html")["id"] == three_shots.stem


def test_the_file_the_page_saves_is_a_valid_annotation(tmp_path):
    # Copied from the page's output; keeps the two formats from drifting apart.
    saved = tmp_path / "clip02.yaml"
    saved.write_text(
        '# 以 vpp annotate 標註。時間是片段內的秒數。\nvideo: "clip02"\ncharacters: 2\n'
        'shots: [2.875, 17.917, 22.917, 26.292, 28.792]\nbeats:\n  - start: 3\n    end: 5.5\n'
        '    initiator: A\n    tags: [gaze, posture]\n    note: "A 說 \\"hi\\"：轉頭"\n'
        "  - start: 18\n    end: 19\n", encoding="utf-8")
    annotation = golden.load_annotation(saved)
    assert annotation.video == "clip02" and annotation.shots[0] == 2.875
    assert annotation.beats[0].note == 'A 說 "hi"：轉頭' and annotation.beats[1].initiator is None


def test_the_page_does_not_object_to_a_beat_that_runs_through_a_cut():
    from pathlib import Path
    page = (Path(__file__).parent.parent / "vpp" / "annotate.html").read_text(encoding="utf-8")
    assert "跨越了剪接點" not in page and "拆成兩個" not in page
