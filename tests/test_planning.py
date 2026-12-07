import pytest

from vpp.planning import (
    Interval,
    coverage_gaps,
    fixed_chunks,
    frame_timestamps,
    normalize_intervals,
    plan_two_tier,
    split_by_frame_budget,
)


def test_fixed_chunks_cover_whole_duration_with_overlap():
    chunks = fixed_chunks(60.0, 25.0, 2.0)
    assert [(c.start, c.end) for c in chunks] == [(0.0, 25.0), (23.0, 48.0), (46.0, 60.0)]
    assert coverage_gaps(chunks, 60.0) == []


def test_fixed_chunks_short_video_single_chunk():
    assert [(c.start, c.end) for c in fixed_chunks(3.0, 25.0, 2.0)] == [(0.0, 3.0)]


def test_fixed_chunks_reject_bad_args():
    with pytest.raises(ValueError):
        fixed_chunks(10.0, 5.0, 5.0)
    with pytest.raises(ValueError):
        fixed_chunks(0.0, 5.0, 1.0)


def test_normalize_drops_garbage_and_clamps():
    raw = [
        {"start": "abc", "end": 3},
        {"start": 5, "end": 2},
        {"end": 9},
        "not a dict",
        {"start": -3, "end": 4, "reason": "r1"},
        {"start": 95, "end": 130, "reason": "r2"},
        {"start": 200, "end": 210},
    ]
    kept, rejected = normalize_intervals(raw, duration=100.0, max_len=60.0)
    assert [(i.start, i.end, i.reason) for i in kept] == [(0.0, 4.0, "r1"), (95.0, 100.0, "r2")]
    assert len(rejected) == 5


def test_normalize_sorts_and_merges_overlaps():
    raw = [{"start": 10, "end": 20, "reason": "b"}, {"start": 0, "end": 12, "reason": "a"}]
    kept, _ = normalize_intervals(raw, duration=100.0, max_len=60.0)
    assert [(i.start, i.end) for i in kept] == [(0.0, 20.0)]
    assert kept[0].reason == "a; b"


def test_normalize_splits_overlong_intervals():
    kept, _ = normalize_intervals([{"start": 0, "end": 50}], duration=100.0, max_len=20.0)
    assert [(i.start, i.end) for i in kept] == [(0.0, 20.0), (20.0, 40.0), (40.0, 50.0)]


def test_normalize_non_list_input():
    kept, rejected = normalize_intervals(None, duration=10.0, max_len=5.0)
    assert kept == [] and len(rejected) == 1


def test_coverage_gaps():
    ivs = [Interval(5.0, 10.0), Interval(20.0, 25.0)]
    assert coverage_gaps(ivs, 30.0) == [(0.0, 5.0), (10.0, 20.0), (25.0, 30.0)]


def test_plan_two_tier_accounts_for_every_second():
    fine = [Interval(5.0, 10.0, "turn"), Interval(20.0, 25.0, "touch")]
    plan = plan_two_tier(fine, duration=30.0, max_len=20.0)
    assert [(p.start, p.end, p.tier) for p in plan] == [
        (0.0, 5.0, "coarse"),
        (5.0, 10.0, "fine"),
        (10.0, 20.0, "coarse"),
        (20.0, 25.0, "fine"),
        (25.0, 30.0, "coarse"),
    ]
    assert coverage_gaps(plan, 30.0) == []


def test_plan_two_tier_absorbs_tiny_gaps_into_fine():
    fine = [Interval(0.0, 10.0), Interval(10.4, 20.0)]
    plan = plan_two_tier(fine, duration=20.0, max_len=30.0, min_gap=1.0)
    assert [(p.start, p.end, p.tier) for p in plan] == [(0.0, 20.0, "fine")]


def test_frame_timestamps():
    assert frame_timestamps(10.0, 12.0, 2.0) == [10.0, 10.5, 11.0, 11.5]
    assert frame_timestamps(0.0, 0.1, 2.0) == [0.0]


def test_split_by_frame_budget_respects_budget_and_covers():
    iv = Interval(0.0, 20.0, "x", "fine")
    wins = split_by_frame_budget(iv, fps=2.0, max_frames=16, overlap_frames=2)
    assert all(len(frame_timestamps(w.start, w.end, 2.0)) <= 16 for w in wins)
    assert wins[0].start == 0.0 and wins[-1].end == 20.0
    assert coverage_gaps(wins, 20.0) == []
    assert wins[1].start == wins[0].end - 1.0  # 2 frames @ 2fps overlap
    assert all(w.tier == "fine" and w.reason == "x" for w in wins)


def test_split_by_frame_budget_no_split_needed():
    iv = Interval(3.0, 8.0)
    assert split_by_frame_budget(iv, fps=2.0, max_frames=16, overlap_frames=2) == [iv]


def test_split_by_frame_budget_rejects_bad_overlap():
    with pytest.raises(ValueError):
        split_by_frame_budget(Interval(0.0, 9.0), fps=2.0, max_frames=4, overlap_frames=4)
