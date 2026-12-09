

def test_the_page_carries_what_was_measured_and_what_was_said_of_the_same_stretch_before(tmp_path):
    import json as _json
    from vpp import humanreview, reviewpage
    old = humanreview.Entry(key="old", gold_start=1.0, pred_start=1.0, pred_desc="A raises a hand", verdict="wrong", comment="no hand")
    reviews = humanreview.ReviewFile(video="v", entries=[old])
    pairs = [{"gold_start": 1.0, "gold_note": "", "pred_start": 1.0, "pred_desc": "A stands", "pred_keyframes": [],
              "matched": True, "pred_measured": ["A 的手不在臉旁"], "pred_people": []}]
    humanreview.sync(reviews, pairs)
    page = reviewpage.build_page(reviews, tmp_path / "v.yaml", pairs, tmp_path).read_text(encoding="utf-8")
    data = _json.loads(page.split("const DATA = ", 1)[1].split(";\n", 1)[0])
    new = next(e for e in data["entries"] if e["current"])
    assert data["posed"] and new["measured"] == ["A 的手不在臉旁"]
    assert new["previous"]["verdict"] == "wrong" and new["previous"]["comment"] == "no hand"
