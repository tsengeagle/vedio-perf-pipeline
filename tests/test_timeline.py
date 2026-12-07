from vpp.timeline import build_timeline, slice_timeline

SEGS = [(2.0, 4.0, " hello "), (4.3, 5.0, "a"), (8.0, 9.0, "b")]


def test_leading_inner_and_trailing_pauses():
    tl = build_timeline(SEGS, min_pause=1.0, duration=12.0)
    assert [(e["start"], e["end"], e["type"]) for e in tl] == [
        (0.0, 2.0, "pause"),
        (2.0, 4.0, "speech"),
        (4.3, 5.0, "speech"),
        (5.0, 8.0, "pause"),
        (8.0, 9.0, "speech"),
        (9.0, 12.0, "pause"),
    ]
    assert tl[1]["text"] == "hello"


def test_no_speech_is_one_pause():
    tl = build_timeline([], min_pause=1.0, duration=5.0)
    assert [(e["start"], e["end"], e["type"]) for e in tl] == [(0.0, 5.0, "pause")]


def test_empty_text_segments_skipped():
    tl = build_timeline([(1.0, 2.0, "  ")], min_pause=10.0, duration=3.0)
    assert tl == []


def test_slice_uses_strict_overlap():
    tl = build_timeline(SEGS, min_pause=1.0, duration=12.0)
    out = slice_timeline(tl, 4.0, 5.0)
    assert [e["start"] for e in out] == [4.3]  # segment ending exactly at 4.0 excluded
    assert slice_timeline(tl, 100.0, 110.0) == []
