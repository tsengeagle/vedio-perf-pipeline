import pytest

from vpp.scoring import compare, match_times, score

GOLD = {
    "shots": [10.0, 20.0],
    "beats": [
        {"start": 3.0, "end": 5.0, "initiator": "A", "note": "g1"},
        {"start": 8.0, "end": 9.0, "initiator": "B", "note": "g2"},
        {"start": 15.0, "end": 16.0, "initiator": "A", "note": "g3"},
        {"start": 30.0, "end": 31.0, "note": "g4"},
    ],
}


def test_match_times_is_one_to_one_and_prefers_nearest():
    # Two predictions near one gold point: only the nearer one matches.
    assert match_times([9.8, 10.1, 25.0], [10.0, 20.0], tol=0.5) == [(1, 0)]
    assert match_times([], [1.0], tol=1.0) == []
    assert match_times([1.5], [1.0], tol=0.5) == [(0, 0)]  # boundary inclusive


def test_score_shots_and_beats():
    pred = {
        "shots": [10.2, 14.0],
        "beats": [
            {"start": 3.4, "end": 5.0, "initiator": "P1", "desc": "p1"},
            {"start": 8.2, "end": 9.5, "initiator": "P2", "desc": "p2"},
            {"start": 15.9, "end": 17.0, "initiator": "P2", "desc": "p3"},
            {"start": 22.0, "end": 23.0, "initiator": "P1", "desc": "extra"},
        ],
    }
    m = score(pred, GOLD)
    assert m["shot_precision"] == 0.5 and m["shot_recall"] == 0.5
    assert m["beat_precision"] == 0.75 and m["beat_recall"] == 0.75
    assert m["beat_start_mae"] == pytest.approx((0.4 + 0.2 + 0.9) / 3)
    # Model labels are arbitrary: best mapping is P1->A, P2->B, giving 2 of 3.
    assert m["initiator_accuracy"] == pytest.approx(2 / 3)
    assert m["initiator_scored"] == 3
    assert m["pairs"][0]["pred_keyframes"] == []
    # Every description is put up for review; one without an annotated beat is filed under its own start.
    assert [(p["gold_note"], p["pred_desc"], p["matched"]) for p in m["pairs"]] == [
        ("g1", "p1", True), ("g2", "p2", True), ("g3", "p3", True), ("", "extra", False)]
    assert m["pairs"][3]["gold_start"] == 22.0 and m["pairs"][3]["pred_end"] == 23.0
    # Nothing annotated: the descriptions are all there is to judge.
    alone = score(pred, {})
    assert [p["matched"] for p in alone["pairs"]] == [False] * 4 and alone["beat_recall"] is None
    assert m["missed"] == ["g4"] and m["spurious"] == ["extra"]


def test_score_handles_empty_sides_without_dividing_by_zero():
    m = score({"shots": [], "beats": []}, GOLD)
    assert m["beat_recall"] == 0.0 and m["beat_precision"] is None
    assert m["beat_start_mae"] is None and m["initiator_accuracy"] is None
    m = score({"shots": [1.0], "beats": []}, {"shots": [], "beats": []})
    assert m["shot_recall"] is None and m["shot_precision"] == 0.0


def test_compare_marks_direction():
    rows = compare(
        {"beat_recall": 0.5, "beat_start_mae": 0.8, "shot_recall": None, "pairs": []},
        {"beat_recall": 0.75, "beat_start_mae": 0.9, "shot_recall": 1.0, "pairs": []},
    )
    by = {r["metric"]: r for r in rows}
    assert by["beat_recall"]["verdict"] == "better"
    assert by["beat_start_mae"]["verdict"] == "worse"  # lower is better
    assert by["shot_recall"]["verdict"] == "n/a"
    assert "pairs" not in by


def test_a_run_that_names_the_characters_the_other_way_round_is_reported_and_rewritten():
    gold = {"shots": [], "beats": [{"start": 0, "initiator": "B", "note": "B 瞄準"}, {"start": 10, "initiator": "A", "note": "A 起身"},
                                   {"start": 20, "initiator": "B", "note": "B 喝水"}]}
    pred = {"shots": [], "beats": [{"start": 0, "initiator": "A", "desc": "A 持 M4A 瞄準"}, {"start": 10, "initiator": "B", "desc": "B起身，A趴著"},
                                   {"start": 20, "initiator": "A", "desc": "A 喝水"}]}
    m = score(pred, gold)
    assert m["initiator_accuracy"] == 1.0
    assert m["label_map"] == {"A": "B", "B": "A"} and m["labels_rewritten"]
    assert [p["pred_desc"] for p in m["pairs"]] == ["B 持 M4A 瞄準", "A起身，B趴著", "B 喝水"]
    # The same labels on both sides: nothing to report, nothing rewritten; and a tie keeps the labels as they are.
    same = score({"shots": [], "beats": gold["beats"][:2] and [{"start": 0, "initiator": "B", "desc": "B 瞄準"}]}, gold)
    assert same["label_map"] == {} and not same["labels_rewritten"]
    tie = score({"shots": [], "beats": [{"start": 0, "initiator": "A", "desc": "A"}, {"start": 10, "initiator": "A", "desc": "A"}]}, gold)
    assert tie["label_map"] == {} and tie["pairs"][0]["pred_desc"] == "A"
