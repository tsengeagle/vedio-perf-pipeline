import json

import pytest
import yaml

from vpp import humanreview
from vpp.cli import main
from vpp.golden import GoldenError


def pairs(desc="A 轉頭"):
    return [
        {"gold_start": 3.0, "gold_note": "轉頭", "pred_start": 3.4, "pred_desc": desc, "pred_keyframes": ["keyframes/F1.png"]},
        {"gold_start": 8.0, "gold_note": "搭肩", "pred_start": 8.1, "pred_desc": "B 伸手", "pred_keyframes": []},
    ]


def test_new_pairs_are_queued_and_scored_only_once_judged():
    reviews = humanreview.ReviewFile(video="clip01")
    current = pairs()
    metrics = humanreview.sync(reviews, current, "../run")
    assert metrics["description_reviewed"] == 0 and metrics["description_pending"] == 2
    assert metrics["description_correct_rate"] is None
    assert reviews.entries[0].keyframes == ["../run/keyframes/F1.png"]
    assert current[0]["verdict"] is None and len(current[0]["key"]) == 12

    reviews.entries[0].verdict = "correct"
    reviews.entries[1].verdict = "wrong"
    reviews.entries[1].errors = ["direction", "contact"]
    current = pairs()
    metrics = humanreview.sync(reviews, current)
    assert metrics["description_reviewed"] == 2 and metrics["description_correct_rate"] == 0.5
    assert metrics["description_verdicts"] == {"correct": 1, "partial": 0, "wrong": 1}
    assert metrics["description_errors"] == {"contact": 1, "direction": 1}
    assert [p["verdict"] for p in current] == ["correct", "wrong"]


def test_verdict_applies_only_to_the_exact_text_and_history_is_kept():
    reviews = humanreview.ReviewFile(video="clip01")
    humanreview.sync(reviews, pairs())
    reviews.entries[0].verdict = "correct"  # the other stays unanswered
    metrics = humanreview.sync(reviews, pairs(desc="A 向右轉頭"))
    # New wording must be judged again; the old verdict is kept as history.
    assert metrics["description_reviewed"] == 0 and metrics["description_pending"] == 2
    assert [(e.pred_desc, e.verdict) for e in reviews.entries] == [
        ("A 轉頭", "correct"), ("B 伸手", None), ("A 向右轉頭", None)]
    # An unanswered entry whose pair is gone is dropped.
    humanreview.sync(reviews, pairs(desc="A 向右轉頭")[:1])
    assert [e.pred_desc for e in reviews.entries] == ["A 轉頭", "A 向右轉頭"]


def test_review_file_round_trip_and_validation(tmp_path):
    path = tmp_path / "reviews" / "clip01.yaml"
    reviews = humanreview.ReviewFile(video="clip01")
    humanreview.sync(reviews, pairs())
    humanreview.save(path, reviews)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# 人工覆核檔") and "A 轉頭" in text and "verdict: null" in text
    assert humanreview.load(path, "clip01") == reviews
    assert humanreview.load(tmp_path / "none.yaml", "x").entries == []
    with pytest.raises(GoldenError, match="not 'other'"):
        humanreview.load(path, "other")
    path.write_text(text.replace("verdict: null", "verdict: maybe", 1), encoding="utf-8")
    with pytest.raises(GoldenError):
        humanreview.load(path, "clip01")


def test_cli_review_loop(tmp_path, capsys):
    golden = tmp_path / "golden"
    (golden / "reviews").mkdir(parents=True)
    (golden / "manifest.yaml").write_text("videos:\n  - {id: clip01, path: x.mp4, source: s}\n", encoding="utf-8")
    (golden / "clip01.yaml").write_text(
        "video: clip01\nbeats:\n  - {start: 3.0, end: 5.0, note: 轉頭}\n  - {start: 8.0, end: 9.0, note: 搭肩}\n", encoding="utf-8")
    run = tmp_path / "out" / "run-1"
    run.mkdir(parents=True)
    pred = run / "observation.json"
    pred.write_text(json.dumps({"shots": [], "beats": [
        {"start": 3.4, "end": 5.0, "desc": "A 轉頭", "keyframes": [{"file": "keyframes/F1.png"}]},
        {"start": 8.1, "end": 9.0, "desc": "B 伸手", "keyframes": []},
    ]}, ensure_ascii=False), encoding="utf-8")
    reviews = golden / "reviews" / "clip01.yaml"
    score = ["eval", "score", "--golden", str(golden / "clip01.yaml"), "--pred", str(pred), "--reviews", str(reviews)]

    assert main(score + ["--out", str(tmp_path / "e1")]) == 0
    assert "0 reviewed, 2 pending" in capsys.readouterr().out
    report = (tmp_path / "e1" / "eval_report.md").read_text(encoding="utf-8")
    assert "待覆核" in report and "![](../out/run-1/keyframes/F1.png)" in report
    data = yaml.safe_load(reviews.read_text(encoding="utf-8"))
    assert data["entries"][0]["keyframes"] == ["../../out/run-1/keyframes/F1.png"]

    # A person fills in the verdicts by editing the file.
    data["entries"][0]["verdict"] = "correct"
    data["entries"][1].update(verdict="partial", errors=["gaze"], comment="方向對，視線錯")
    reviews.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    assert main(score + ["--out", str(tmp_path / "e2")]) == 0
    metrics = json.loads((tmp_path / "e2" / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["description_correct_rate"] == 0.5 and metrics["description_pending"] == 0
    assert "方向對，視線錯" in reviews.read_text(encoding="utf-8")  # hand-written content survives the rewrite
    assert "部分正確" in (tmp_path / "e2" / "eval_report.md").read_text(encoding="utf-8")

    capsys.readouterr()
    assert main(["eval", "compare", str(tmp_path / "e1" / "metrics.json"), str(tmp_path / "e2" / "metrics.json")]) == 0
    assert "| description_correct_rate | n/a | 0.500 | n/a |" in capsys.readouterr().out

    assert main(["golden", "check", str(golden)]) == 0
    assert "reviews/clip01.yaml: 2 reviewed, 0 pending" in capsys.readouterr().out
    (golden / "reviews" / "bad.yaml").write_text("video: bad\nentries:\n  - {key: k}\n", encoding="utf-8")
    assert main(["golden", "check", str(golden)]) == 1


def test_review_page_carries_every_entry_and_marks_the_current_ones(tmp_path):
    import re

    from vpp import reviewpage

    path = tmp_path / "golden" / "reviews" / "clip01.yaml"
    frame = tmp_path / "run" / "keyframes" / "F1.png"
    frame.parent.mkdir(parents=True)
    frame.write_bytes(b"png")
    reviews = humanreview.ReviewFile(video="clip01")
    humanreview.sync(reviews, pairs("</script>舊的描述"), "../../run")
    reviews.entries[0].verdict = "wrong"
    current = pairs()
    humanreview.sync(reviews, current, "../../run")
    humanreview.save(path, reviews)

    page = reviewpage.build_page(reviews, path, current, tmp_path / "out", [{"start": 3.0, "end": 5.5}])
    text = page.read_text(encoding="utf-8")
    data = json.loads(re.search(r"const DATA = (.*);\n", text).group(1))
    assert page.name == "review.html" and "__" not in text and text.count("</script>") == 1
    assert data["target"] == str(path.resolve()) and data["file_name"] == "clip01.yaml" and data["source"] is None
    by_desc = {e["pred_desc"]: e for e in data["entries"]}
    assert len(by_desc) == 3  # the judged old text is history and stays in the file the page writes
    assert by_desc["</script>舊的描述"]["current"] is False and by_desc["</script>舊的描述"]["verdict"] == "wrong"
    assert by_desc["A 轉頭"]["current"] is True and by_desc["A 轉頭"]["gold_end"] == 5.5
    assert by_desc["A 轉頭"]["images"] == [frame.resolve().as_uri()]
    assert by_desc["B 伸手"]["images"] == [] and by_desc["B 伸手"]["gold_end"] is None
    assert set(data["error_types"]) == {"direction", "body_part", "contact", "expression", "gaze", "order", "invented", "missing"}


def test_the_file_the_review_page_saves_is_a_valid_review_file(tmp_path):
    # Copied from the page's output; keeps the two formats from drifting apart.
    saved = tmp_path / "clip02.yaml"
    saved.write_text(
        humanreview._HEADER + 'video: "clip02"\nentries:\n- key: "42dbbe700129"\n  gold_start: 0\n'
        '  gold_note: "B持槍瞄準遠方"\n  pred_start: 0\n  pred_desc: "A 說 \\"hi\\"：轉頭"\n'
        '  keyframes: ["../run/keyframes/F0001_0000.00s.png"]\n  verdict: partial\n'
        '  errors: [direction, gaze]\n  comment: "代號反了"\n- key: "7dafed230ad8"\n  gold_start: 2.875\n'
        '  gold_note: ""\n  pred_start: 2.875\n  pred_desc: "x"\n  keyframes: []\n  verdict: null\n'
        '  errors: []\n  comment: ""\n', encoding="utf-8")
    reviews = humanreview.load(saved, "clip02")
    first, second = reviews.entries
    assert first.verdict == "partial" and first.errors == ["direction", "gaze"] and first.pred_desc == 'A 說 "hi"：轉頭'
    assert second.verdict is None and second.keyframes == []


def test_the_review_page_lists_the_cast_under_the_labels_the_descriptions_use(tmp_path):
    import re

    from vpp import reviewpage
    reviews = humanreview.ReviewFile(video="clip01", entries=[])
    cast = [{"id": "A", "desc": "白髮"}, {"id": "B", "desc": "黑髮"}]
    page = reviewpage.build_page(reviews, tmp_path / "clip01.yaml", [], tmp_path / "out", characters=cast, cast_source="human")
    data = json.loads(re.search(r"const DATA = (.*);\n", page.read_text(encoding="utf-8")).group(1))
    assert data["cast_source"] == "human" and [(c["id"], c["desc"]) for c in data["characters"]] == [("A", "白髮"), ("B", "黑髮")]
    # Descriptions rewritten to the annotation's labels: the list follows them and keeps the run's label.
    page = reviewpage.build_page(reviews, tmp_path / "clip01.yaml", [], tmp_path / "out", label_map={"A": "B", "B": "A"},
                                 labels_rewritten=True, characters=cast, cast_source="human")
    data = json.loads(re.search(r"const DATA = (.*);\n", page.read_text(encoding="utf-8")).group(1))
    assert [(c["id"], c["run_id"]) for c in data["characters"]] == [("B", "A"), ("A", "B")]
