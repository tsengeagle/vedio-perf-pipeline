"""The comic feasibility experiment: panels, cast across panels, pose, beats across panels, and the human score."""
import json
import re
from pathlib import Path

import pytest
import yaml

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from fake_llm import FakeLLM, reply  # noqa: E402
from test_pipeline import make_cfg  # noqa: E402
from vpp import cli, comic  # noqa: E402


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


# A page 600 wide, 800 high: two panels on top, one wide panel below, 20 px white gutters.
TOP_LEFT, TOP_RIGHT, BOTTOM = (20, 20, 290, 380), (310, 20, 580, 380), (20, 400, 580, 780)


def page(boxes=(TOP_LEFT, TOP_RIGHT, BOTTOM), size=(600, 800), paper=255):
    image = np.full((size[1], size[0], 3), paper, np.uint8)
    for x1, y1, x2, y2 in boxes:
        cv2.rectangle(image, (x1, y1), (x2, y2), (170, 170, 170), -1)
        cv2.rectangle(image, (x1, y1), (x2, y2), (0, 0, 0), 3)
        cv2.circle(image, ((x1 + x2) // 2, (y1 + y2) // 2), 30, (40, 40, 40), -1)
    return image


def save(image, path):
    ok, data = cv2.imencode(".png", image)
    assert ok
    path.write_bytes(data.tobytes())
    return path


def norm(box, size=(600, 800)):
    return [box[0] / size[0], box[1] / size[1], box[2] / size[0], box[3] / size[1]]


def close_to(found, expected, tol=0.02):
    return len(found) == len(expected) and all(abs(a - b) <= tol for f, e in zip(found, expected) for a, b in zip(f, e))


# --- H1: panels -----------------------------------------------------------------------------------------------

def test_panels_are_found_on_white_gutters_and_ordered_by_reading_direction():
    image = page()
    assert close_to(comic.cv_panels(image, "rtl"), [norm(TOP_RIGHT), norm(TOP_LEFT), norm(BOTTOM)])
    assert close_to(comic.cv_panels(image, "ltr"), [norm(TOP_LEFT), norm(TOP_RIGHT), norm(BOTTOM)])


def test_a_page_without_gutters_or_without_anything_is_one_panel():
    assert comic.cv_panels(np.full((400, 300, 3), 90, np.uint8), "rtl") == [[0.0, 0.0, 1.0, 1.0]]
    assert comic.cv_panels(np.full((400, 300, 3), 255, np.uint8), "rtl") == [[0.0, 0.0, 1.0, 1.0]]


def test_specks_smaller_than_a_panel_are_not_panels():
    image = page(boxes=(TOP_LEFT,))
    cv2.circle(image, (450, 600), 4, (0, 0, 0), -1)
    assert close_to(comic.cv_panels(image, "ltr"), [norm(TOP_LEFT)])


def test_rows_are_read_top_to_bottom_even_when_heights_differ():
    tall_right = [0.55, 0.0, 1.0, 0.6]
    short_left = [0.0, 0.05, 0.45, 0.3]
    below = [0.0, 0.65, 1.0, 1.0]
    assert comic.reading_order([below, short_left, tall_right], "rtl") == [tall_right, short_left, below]
    assert comic.reading_order([below, short_left, tall_right], "ltr") == [short_left, tall_right, below]


def test_model_boxes_are_scaled_clipped_and_the_impossible_ones_dropped():
    raw = [[100, 0, 500, 400], [600, 600, 400, 900], [-20, 500, 1200, 1000], [10, 10, 12, 12]]
    assert comic.clean_boxes(raw) == [[0.1, 0.0, 0.5, 0.4], [0.0, 0.5, 1.0, 1.0]]


def test_panel_ids_carry_page_and_order_and_refuse_to_overflow():
    assert comic.panel_id(1, 3) == "C0103"
    with pytest.raises(comic.ComicError):
        comic.panel_id(100, 1)
    with pytest.raises(comic.ComicError):
        comic.panel_id(1, 100)


# --- H4: the answer shape -------------------------------------------------------------------------------------

def test_beats_may_only_name_the_panels_sent_and_run_forwards():
    model = comic.observe_model(["C0101", "C0102"])
    good = {"beats": [{"start_panel": "C0101", "end_panel": "C0102", "initiator": "a",
                       "observed": [{"panel": "C0101", "desc": "x"}], "between": "", "desc": "y"}], "summary": "s"}
    assert model.model_validate(good).beats[0].initiator == "A"
    for bad in ({"start_panel": "C0099"}, {"end_panel": "C0103"}, {"start_panel": "C0102", "end_panel": "C0101"},
                {"observed": [{"panel": "C0100", "desc": "x"}]}):
        with pytest.raises(ValueError):
            model.model_validate({**good, "beats": [{**good["beats"][0], **bad}]})


# --- the whole experiment against a scripted model ------------------------------------------------------------

def behaviour(req):
    system, text = req["system"], req["user_text"]
    if "漫畫分格員" in system:
        return reply(json.dumps({"count": 3, "panels": [{"box": [517, 25, 967, 475]}, {"box": [33, 25, 483, 475]},
                                                        {"box": [33, 500, 967, 975]}]}))
    if "角色辨識員" in system:
        first = "還沒有已知的角色" in text
        return reply(json.dumps({"count": 1, "people": [
            {"appearance": "紅色短髮，白色上衣", "position": "前景，畫面左側", "frame": "x", "who": "新角色" if first else "A"}]}))
    if "漫畫表演分析師" in system:
        labels = [p["text"] for p in req["body"]["messages"][1]["content"] if p["type"] == "text"][1:]
        ids = [m.group(1) for t in labels for m in [re.fullmatch(r"\[(C\d{4})\]", t)] if m]
        return reply(json.dumps({"beats": [{
            "start_panel": ids[0], "end_panel": ids[-1], "initiator": "A",
            "observed": [{"panel": i, "desc": f"<script>{i}</script> 站著"} for i in ids],
            "between": "A 轉身", "desc": "A 轉身面向畫面右側"}], "summary": "A 站在畫面中央"}))
    raise AssertionError(f"unexpected request: {system[:40]}")


def one_person(frame):
    # One person in the left half of the 640x640 letterboxed panel, all joints sure.
    joints = [[100 + 5 * i, 100 + 10 * i, 0.9] for i in range(17)]
    return [([80.0, 80.0, 260.0, 300.0], joints)]


@pytest.fixture
def pages(tmp_path):
    first = save(page(), tmp_path / "第1頁.png")
    second = save(page(), tmp_path / "page2.png")
    return [first, second]


def run(pages, server, out, **kw):
    server.behaviour = behaviour
    kw.setdefault("detector", one_person)
    return comic.run(pages, make_cfg(server), out, direction=kw.pop("direction", "rtl"), log=lambda _: None,
                     backoff=0, **kw)


def test_the_experiment_runs_every_hypothesis_and_writes_what_a_person_judges(pages, server, tmp_path):
    out = tmp_path / "exp"
    result = run(pages, server, out)

    assert [p["file"] for p in result["pages"]] == ["第1頁.png", "page2.png"]
    assert all(len(p["sha256"]) == 64 for p in result["pages"])
    first = result["pages"][0]
    assert close_to(first["panels"]["cv"], [norm(TOP_RIGHT), norm(TOP_LEFT), norm(BOTTOM)])
    assert close_to(first["panels"]["vlm"], [norm(TOP_RIGHT), norm(TOP_LEFT), norm(BOTTOM)], tol=0.03)
    assert result["panels_from"] == "cv"

    ids = [p["id"] for p in result["panels"]]
    assert ids == ["C0101", "C0102", "C0103", "C0201", "C0202", "C0203"]
    assert all((out / p["image"]).is_file() for p in result["panels"])
    # The cast is built panel by panel: the first panel names A, every later one is told about A and keeps it.
    assert [c["id"] for c in result["cast"]["characters"]] == ["A"]
    assert all([x["id"] for x in p["present"]] == ["A"] for p in result["panels"])
    # Pose: one person per panel, joints in the panel's own 0-1 coordinates.
    assert all(len(p["pose"]["people"]) == 1 for p in result["panels"])
    assert result["pose"]["status"] == "ok"
    # Beats: one per page, the second page shown its first panel's predecessor only as context.
    assert [(b["id"], b["start_panel"], b["end_panel"]) for b in result["beats"]] == [
        ("p01-b01", "C0101", "C0103"), ("p02-b01", "C0201", "C0203")]
    observe = [r for r in server.requests if "漫畫表演分析師" in r["system"]]
    labels = [[p["text"] for p in r["body"]["messages"][1]["content"] if p["type"] == "text"][1:] for r in observe]
    assert labels[0] == ["[C0101]", "[C0102]", "[C0103]"]
    assert labels[1] == ["[C0103 | 銜接用]", "[C0201]", "[C0202]", "[C0203]"]
    assert "右到左" in observe[0]["user_text"] and "A：紅色短髮" in observe[0]["user_text"]
    mode = (Path(comic.__file__).parent / "prompts" / "modes" / "MODE_CLOUD_SFW.md").read_text(encoding="utf-8").strip()
    assert observe[0]["system"].startswith(mode)  # the mode text comes first, as for the video observation
    cast_asked = [r for r in server.requests if "角色辨識員" in r["system"]]
    assert mode not in cast_asked[0]["system"]  # and the cast scan goes without it, as in the video pipeline

    saved = json.loads((out / "experiment.json").read_text(encoding="utf-8"))
    assert saved["direction"] == "rtl" and saved["model"] == "fake" and len(saved["prompt_sha"]) == 64
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "&lt;script&gt;C0101&lt;/script&gt;" in html and "<script>" not in html  # model text is escaped
    judgments = yaml.safe_load((out / "judgments.yaml").read_text(encoding="utf-8"))
    assert [(j["page"], j["method"]) for j in judgments["panels"]] == [(1, "cv"), (1, "vlm"), (2, "cv"), (2, "vlm")]
    assert [j["panel"] for j in judgments["cast"]] == ids and [j["panel"] for j in judgments["pose"]] == ids
    assert [j["beat"] for j in judgments["beats"]] == ["p01-b01", "p02-b01"]
    assert all(j["verdict"] == "" for section in judgments.values() for j in section)


def test_a_second_run_asks_nothing_again_and_keeps_what_the_person_already_judged(pages, server, tmp_path):
    out = tmp_path / "exp"
    run(pages, server, out)
    asked = len(server.requests)
    path = out / "judgments.yaml"
    judged = yaml.safe_load(path.read_text(encoding="utf-8"))
    judged["cast"][0]["verdict"] = "ok"
    judged["cast"][0]["note"] = "對"
    path.write_text(yaml.safe_dump(judged, allow_unicode=True), encoding="utf-8")

    run(pages, server, out)
    assert len(server.requests) == asked
    again = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert again["cast"][0]["verdict"] == "ok" and again["cast"][0]["note"] == "對"


def test_an_output_folder_from_other_pages_or_settings_is_refused(pages, server, tmp_path):
    out = tmp_path / "exp"
    run(pages, server, out)
    with pytest.raises(comic.ComicError, match="--out"):
        run(pages, server, out, direction="ltr")
    with pytest.raises(comic.ComicError, match="--out"):
        run(pages[:1], server, out)
    with pytest.raises(comic.ComicError, match="--out"):
        run(pages, server, out, panels="vlm")


def test_whole_uses_each_image_as_one_panel_and_pose_can_be_skipped(pages, server, tmp_path):
    result = run(pages, server, tmp_path / "exp", panels="whole", skip_pose=True)
    assert [p["id"] for p in result["panels"]] == ["C0101", "C0201"]
    assert result["pose"] == {"status": "skipped", "detail": "--skip-pose"}
    assert all(p["pose"] is None for p in result["panels"])


def test_a_missing_pose_model_is_recorded_not_fatal(pages, server, tmp_path):
    cfg_pose = {"model": str(tmp_path / "missing.onnx")}
    server.behaviour = behaviour
    result = comic.run(pages, make_cfg(server, pose=cfg_pose), tmp_path / "exp", direction="rtl",
                       log=lambda _: None, backoff=0)
    # Without onnxruntime the reason is the package, with it the file; either way the run goes on.
    assert result["pose"]["status"] == "skipped" and result["pose"]["detail"]
    assert len(result["beats"]) == 2


def test_an_answer_naming_panels_not_sent_is_retried_then_recorded_as_invalid(pages, server, tmp_path):
    def wrong(req):
        if "漫畫表演分析師" in req["system"]:
            return reply(json.dumps({"beats": [{"start_panel": "C0909", "end_panel": "C0909", "initiator": None,
                                                "observed": [], "between": "", "desc": "x"}], "summary": ""}))
        return behaviour(req)

    server.behaviour = wrong
    result = comic.run(pages[:1], make_cfg(server), tmp_path / "exp", direction="rtl", log=lambda _: None,
                       backoff=0, detector=one_person)
    assert result["beats"] == []
    assert result["calls"]["observe"]["by_status"] == {"INVALID": 1}
    assert sum("漫畫表演分析師" in r["system"] for r in server.requests) == 3  # max_retries 2


def test_a_page_with_more_panels_than_one_call_takes_is_sent_in_batches(tmp_path, server):
    boxes = [(20 + 150 * i, 20, 150 * (i + 1), 380) for i in range(4)] + [(20 + 150 * i, 400, 150 * (i + 1), 780) for i in range(4)]
    image = save(page(boxes=boxes), tmp_path / "busy.png")
    server.behaviour = behaviour
    result = comic.run([image], make_cfg(server), tmp_path / "exp", direction="ltr", log=lambda _: None,
                       backoff=0, detector=one_person, panels="cv")
    assert len(result["panels"]) == 8
    observe = [r for r in server.requests if "漫畫表演分析師" in r["system"]]
    sent = [r["images"] for r in observe]
    assert sent == [3, 4, 3]  # max_frames_per_call 4: three panels, then one before as context plus three, ...
    assert [b["id"] for b in result["beats"]] == ["p01-b01", "p01-b02", "p01-b03"]


# --- scoring --------------------------------------------------------------------------------------------------

def fill(out, **verdicts):
    path = out / "judgments.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for section, items in data.items():
        for item in items:
            for key, value in verdicts.get(section, {}).items():
                item[key] = value
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def test_scoring_needs_every_judgment_and_compares_each_hypothesis_with_its_threshold(pages, server, tmp_path):
    out = tmp_path / "exp"
    run(pages, server, out)
    status, text = comic.score(out)
    assert status == "INCOMPLETE" and "未判定" in text

    fill(out, panels={"verdict": "ok"}, cast={"verdict": "ok"}, pose={"verdict": "partial"},
         beats={"verdict": "ok", "separated": "yes"})
    status, text = comic.score(out)
    assert status == "PASS"
    assert (out / "score.md").read_text(encoding="utf-8") == text
    for name in ("H1", "H2", "H3", "H4a", "H4b"):
        assert re.search(rf"\| {name} \|.*\| PASS \|", text), name

    fill(out, beats={"separated": "no"})
    status, text = comic.score(out)
    assert status == "FAIL" and re.search(r"\| H4b \|.*\| FAIL \|", text)


def test_one_good_panel_method_is_enough_and_pose_failing_does_not_fail_the_experiment(pages, server, tmp_path):
    out = tmp_path / "exp"
    run(pages, server, out)
    fill(out, cast={"verdict": "ok"}, pose={"verdict": "wrong"}, beats={"verdict": "ok", "separated": "yes"})
    data = yaml.safe_load((out / "judgments.yaml").read_text(encoding="utf-8"))
    for item in data["panels"]:
        item["verdict"] = "ok" if item["method"] == "vlm" else "wrong_order"
    (out / "judgments.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    status, text = comic.score(out)
    assert status == "PASS"
    assert re.search(r"\| H3 \|.*\| FAIL \|", text) and "不擋" in text


def test_an_unknown_verdict_is_reported_not_counted(pages, server, tmp_path):
    out = tmp_path / "exp"
    run(pages, server, out)
    fill(out, panels={"verdict": "ok"}, cast={"verdict": "maybe"}, pose={"verdict": "ok"},
         beats={"verdict": "ok", "separated": "yes"})
    status, text = comic.score(out)
    assert status == "INCOMPLETE" and "maybe" in text


def test_the_command_line_exit_codes(pages, server, tmp_path):
    cfg_path = tmp_path / "config.yaml"
    server.behaviour = behaviour
    cfg_path.write_text(yaml.safe_dump(make_cfg(server, pose={"model": str(tmp_path / "none.onnx")}).model_dump()),
                        encoding="utf-8")
    out = tmp_path / "exp"
    argv = ["experiment", "comic", *map(str, pages), "--config", str(cfg_path), "--direction", "rtl", "--out", str(out)]
    assert cli.main(argv) == 0
    assert cli.main(["experiment", "comic-score", str(out)]) == 3
    fill(out, panels={"verdict": "ok"}, cast={"verdict": "ok"}, pose={"verdict": "no_people"},
         beats={"verdict": "wrong", "separated": "yes"})
    assert cli.main(["experiment", "comic-score", str(out)]) == 1
    with pytest.raises(SystemExit):
        cli.main(["experiment", "comic", str(pages[0]), "--config", str(cfg_path), "--out", str(out)])  # no direction


def test_a_rerun_that_would_drop_judged_items_is_refused(pages, server, tmp_path):
    out = tmp_path / "exp"
    run(pages, server, out)
    fill(out, pose={"verdict": "ok"})
    with pytest.raises(comic.ComicError, match="pose"):
        run(pages, server, out, skip_pose=True)
    assert yaml.safe_load((out / "judgments.yaml").read_text(encoding="utf-8"))["pose"][0]["verdict"] == "ok"
