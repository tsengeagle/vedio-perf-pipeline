import pytest

from vpp.golden import GoldenError, check_against_duration, load_annotation, load_manifest

GOOD = """
video: clip01
characters: 2
shots: [12.4]
beats:
  - start: 3.0
    end: 5.5
    initiator: A
    tags: [gaze, contact]
    note: A 轉頭看向 B
  - start: 8
    end: 9
"""


def _write(tmp_path, text, name="clip01.yaml"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_load_valid_annotation(tmp_path):
    ann = load_annotation(_write(tmp_path, GOOD))
    assert ann.video == "clip01" and ann.shots == [12.4]
    assert ann.beats[0].tags == ["gaze", "contact"] and ann.beats[1].initiator is None


@pytest.mark.parametrize(
    "bad",
    [
        GOOD.replace("end: 5.5", "end: 2.0"),          # end before start
        GOOD.replace("gaze", "mood"),                   # unknown tag
        GOOD.replace("shots: [12.4]", "shots: [9, 3]"), # unsorted cuts
        GOOD.replace("initiator: A", "initiator: C"),   # label beyond character count
        GOOD.replace("note:", "nota:"),                 # typo in key
        GOOD.replace("shots: [12.4]", "shots: [12.4]\nnot_cuts: [12.4]"),  # a cut and not a cut
        GOOD.replace("shots: [12.4]", "shots: [12.4]\nnot_cuts: [9, 3]"),  # unsorted rejections
        "- just a list\n",
    ],
)
def test_invalid_annotation_rejected(tmp_path, bad):
    with pytest.raises(GoldenError):
        load_annotation(_write(tmp_path, bad))


def test_only_the_cuts_can_be_confirmed_before_the_beats(tmp_path):
    ann = load_annotation(_write(tmp_path, "video: x\nshots: [2.5]\nnot_cuts: [7.1]\n"))
    assert ann.shots == [2.5] and ann.not_cuts == [7.1] and ann.beats == []


def test_check_against_duration(tmp_path):
    ann = load_annotation(_write(tmp_path, GOOD))
    assert check_against_duration(ann, 20.0) == []
    problems = check_against_duration(ann, 9.0)
    assert len(problems) == 1 and "12.4" in problems[0]


def test_manifest_requires_exactly_one_location(tmp_path):
    ok = "videos:\n  - id: clip01\n    path: ~/v/clip01.mp4\n    source: self-shot\n"
    assert load_manifest(_write(tmp_path, ok, "manifest.yaml")).videos[0].id == "clip01"
    both = ok + "    url: https://example.com/a.mp4\n"
    with pytest.raises(GoldenError):
        load_manifest(_write(tmp_path, both, "manifest.yaml"))
    dup = ok + "  - id: clip01\n    path: b.mp4\n    source: x\n"
    with pytest.raises(GoldenError):
        load_manifest(_write(tmp_path, dup, "manifest.yaml"))
