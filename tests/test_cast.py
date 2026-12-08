import json
import shutil

import pytest
from pydantic import ValidationError

from fake_llm import FakeLLM, reply
from test_pipeline import go, load, make_cfg
from test_scenes import three_shots  # noqa: F401  (fixture)
from vpp import cast, castpage, cli
from vpp.config import PipelineConfig, fingerprint

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
FRAMES = {"C0011": 1.0, "C0012": 2.0}


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def person(appearance, who=cast.NEW, position="前景", frame="C0011"):
    return {"appearance": appearance, "position": position, "frame": frame, "who": who}


def test_the_answer_may_only_name_a_known_label_or_a_new_person_and_asks_for_the_count_first():
    model = cast.answer_model(["A", "B"])
    schema = model.model_json_schema()
    assert list(schema["properties"]) == ["count", "people"]
    assert schema["$defs"]["CastPerson"]["properties"]["who"]["enum"] == ["A", "B", cast.NEW]
    model.model_validate({"count": 1, "people": [person("x", "B")]})
    with pytest.raises(ValidationError):
        model.model_validate({"count": 1, "people": [person("x", "C")]})
    assert cast.answer_model([]).model_json_schema()["$defs"]["CastPerson"]["properties"]["who"].get("enum", [cast.NEW]) == [cast.NEW]


def test_sampled_moments_stay_inside_the_shot():
    assert cast.sample_times(10.0, 14.0, 4) == [10.5, 11.5, 12.5, 13.5]
    assert cast.sample_times(0.0, 1.0, 1) == [0.5]


def test_new_people_get_the_next_label_and_known_ones_keep_theirs():
    roster = []
    present, unlabelled = cast.absorb(roster, 1, [person("年輕，黑色短髮，藍色外套", frame="[c0012]")], FRAMES)
    assert present == [{"id": "A", "position": "前景", "appearance": "年輕，黑色短髮，藍色外套"}] and unlabelled == 0
    assert roster == [{"id": "A", "desc": "年輕，黑色短髮，藍色外套", "first_shot": 1, "frame": "C0012", "time": 2.0}]

    present, _ = cast.absorb(roster, 2, [
        person("年紀較大，白髮，有鬍子，格紋外套", frame="F9999"),  # a frame that was not shown falls back to the first
        person("年輕，黑色短髮", "A", "背景"),
    ], FRAMES)
    assert [(p["id"], p["position"], p["appearance"]) for p in present] == [
        ("B", "前景", "年紀較大，白髮，有鬍子，格紋外套"), ("A", "背景", "年輕，黑色短髮")]
    assert [(c["id"], c["first_shot"], c["frame"]) for c in roster] == [("A", 1, "C0012"), ("B", 2, "C0011")]
    assert roster[0]["desc"] == "年輕，黑色短髮，藍色外套"  # the first description stands


def test_repeats_and_lookalikes_do_not_become_extra_characters():
    roster = []
    cast.absorb(roster, 1, [person("年輕，黑色短髮，藍色外套")], FRAMES)
    # The same person listed three times, then called new although described exactly like A.
    present, _ = cast.absorb(roster, 2, [person("白髮，有鬍子，格紋外套")] * 3 + [person("年輕，黑色短髮，藍色外套")], FRAMES)
    assert [p["id"] for p in present] == ["B", "A"] and [c["id"] for c in roster] == ["A", "B"]
    # A known label named twice counts once.
    present, _ = cast.absorb(roster, 3, [person("x", "A"), person("y", "A")], FRAMES)
    assert [(p["id"], p["position"]) for p in present] == [("A", "前景")]


def test_more_people_than_labels_are_counted_not_labelled():
    roster = [{"id": label, "desc": f"角色{i}號的外觀很特別{i * 7}"} for i, label in enumerate(cast.LABELS)]
    present, unlabelled = cast.absorb(roster, 9, [person("從沒見過的第九個人，紅色頭髮")], FRAMES)
    assert present == [] and unlabelled == 1 and len(roster) == len(cast.LABELS)


def test_someone_seen_once_in_the_background_is_not_a_lead():
    roster = [{"id": "A", "desc": "a"}, {"id": "B", "desc": "b"}, {"id": "C", "desc": "c"}, {"id": "D", "desc": "d"}]
    shots = [
        {"present": [{"id": "A", "position": "前景左"}, {"id": "B", "position": "背景右"}]},
        {"present": [{"id": "B", "position": "前景"}, {"id": "C", "position": "背景，畫面右側"}]},
        {"present": None},  # a shot whose scan failed
        {"present": [{"id": "D", "position": "前景"}]},
    ]
    cast.mark_minor(roster, shots)
    assert [c["minor"] for c in roster] == [False, False, True, False]
    assert cast.leads(roster) == [{"id": "A", "desc": "a"}, {"id": "B", "desc": "b"}, {"id": "D", "desc": "d"}]
    alone = [{"id": "A", "desc": "a"}]
    cast.mark_minor(alone, [{"present": [{"id": "A", "position": "背景"}]}])
    assert alone[0]["minor"] is False  # the only person in the video is the lead wherever he stands


@needs_ffmpeg
def test_scan_runs_once_per_shot_and_tells_each_segment_who_is_there(three_shots, server, tmp_path):  # noqa: F811
    def shot(people):
        return lambda req: reply(json.dumps({"count": len(people), "people": [
            {"appearance": a, "position": p, "frame": req["frame_ids"][0], "who": w} for a, p, w in people]}))

    server.script = [
        shot([("年輕，黑色短髮，藍色外套", "前景，畫面右側", cast.NEW)]),
        shot([("年紀較大，白髮，有鬍子", "前景，畫面左側", cast.NEW), ("年輕，黑色短髮", "背景，畫面右側", "A")]),
        shot([("年紀較大，白髮", "前景", "B"), ("看不清臉，戴頭盔", "背景，畫面右側", cast.NEW)]),
    ]
    cfg = make_cfg(server, cast={"scan": True, "review": False, "frames_per_shot": 2})
    run_dir, health = go(three_shots, cfg, tmp_path)
    kinds = [r["kind"] for r in server.requests]
    assert kinds[:3] == ["cast"] * 3 and set(kinds[3:]) == {"observe"}
    first, second, third = server.requests[:3]
    assert first["images"] == 2 and all(fid.startswith("C") for fid in first["frame_ids"])
    assert "還沒有已知的角色" in first["user_text"] and "A：年輕，黑色短髮，藍色外套" in second["user_text"]
    assert second["body"]["response_format"]["json_schema"]["schema"]["$defs"]["CastPerson"]["properties"]["who"]["enum"] == ["A", cast.NEW]
    assert "B：年紀較大，白髮，有鬍子" in third["user_text"]

    scanned = load(run_dir, "cast.json")
    assert [(c["id"], c["first_shot"], c["minor"]) for c in scanned["characters"]] == [("A", 1, False), ("B", 2, False), ("C", 3, True)]
    assert [[p["id"] for p in s["present"]] for s in scanned["shots"]] == [["A"], ["B", "A"], ["B", "C"]]
    assert health["cast_shots_by_status"] == {"OK": 3}

    observes = [r for r in server.requests if r["kind"] == "observe"]
    in_shot = lambda n: next(r["user_text"] for r in observes if f"{2.0 * (n - 1):.2f}s 至" in r["user_text"])  # noqa: E731
    assert "已由前一個步驟確認" in in_shot(1) and "使用新的代號" not in in_shot(1)
    assert "- A（前景，畫面右側）" in in_shot(1) and "- B（" not in in_shot(1)
    assert "- B（前景，畫面左側）" in in_shot(2) and "- A（背景，畫面右側）" in in_shot(2)
    # The helmeted background figure is not a lead: no segment is told about him.
    assert "- B（前景）" in in_shot(3) and "C" not in in_shot(3).split("### 這個鏡頭中的人")[1].split("###")[0]
    obs = load(run_dir, "observation.json")
    # The fake observer reports "red shirt"/"blue shirt"; a scanned cast is not overwritten by it.
    assert obs["characters"] == [{"id": "A", "desc": "年輕，黑色短髮，藍色外套"}, {"id": "B", "desc": "年紀較大，白髮，有鬍子"}]
    assert obs["cast"]["characters"][2]["id"] == "C"

    # A second run reuses every shot.
    calls = len(server.requests)
    again, _ = go(three_shots, cfg, tmp_path)
    assert again == run_dir and len(server.requests) == calls


@needs_ffmpeg
def test_a_run_with_the_scan_does_not_share_a_directory_with_one_without(three_shots, server, tmp_path):  # noqa: F811
    plain, scanning = make_cfg(server), make_cfg(server, cast={"scan": True, "review": False})
    assert fingerprint(plain) == fingerprint(scanning)  # the config hash alone does not change ...
    a, _ = go(three_shots, plain, tmp_path)
    assert all(r["kind"] == "observe" for r in server.requests) and not (a / "cast.json").exists()
    b, _ = go(three_shots, scanning, tmp_path)
    assert a != b  # ... the run directory does, because the segments are told different things


@needs_ffmpeg
def test_a_shot_whose_scan_fails_leaves_the_segments_without_a_presence_list(three_shots, server, tmp_path):  # noqa: F811
    good = lambda req: reply(json.dumps({"count": 1, "people": [  # noqa: E731
        {"appearance": "年輕，黑色短髮", "position": "前景", "frame": req["frame_ids"][0], "who": cast.NEW}]}))
    bad = lambda req: reply("not json")  # noqa: E731
    known = lambda req: reply(json.dumps({"count": 1, "people": [  # noqa: E731
        {"appearance": "年輕", "position": "前景", "frame": req["frame_ids"][0], "who": "A"}]}))
    server.script = [good, bad, bad, bad, known]  # shot 2 fails on every attempt (max_retries is 2)
    run_dir, health = go(three_shots, make_cfg(server, cast={"scan": True, "review": False, "frames_per_shot": 1}), tmp_path)
    scanned = load(run_dir, "cast.json")
    assert [s["status"] for s in scanned["shots"]] == ["OK", "INVALID", "OK"]
    assert scanned["shots"][1]["present"] is None and health["cast_shots_by_status"] == {"OK": 2, "INVALID": 1}
    middle = next(r["user_text"] for r in server.requests if r["kind"] == "observe" and "2.00s 至" in r["user_text"])
    assert "已知角色" in middle and "這個鏡頭中的人" not in middle


def shot_reply(people):
    return lambda req: reply(json.dumps({"count": len(people), "people": [
        {"appearance": a, "position": p, "frame": req["frame_ids"][0], "who": w} for a, p, w in people]}))


# The scan as the model gets clip02 wrong: in shot 2 it calls the old man A and misses the young one.
WRONG_SCAN = [
    shot_reply([("年輕，黑色短髮", "前景，畫面右側", cast.NEW)]),
    shot_reply([("年紀較大，白髮，有鬍子", "前景，畫面左側", "A")]),
    shot_reply([("年紀較大，白髮", "前景", cast.NEW)]),
]


def save_review(run_dir, review):
    (run_dir / cast.REVIEW_FILE).write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")


def page_data(run_dir):
    text = (run_dir / castpage.PAGE).read_text(encoding="utf-8")
    return json.loads(text.split("const DATA = ", 1)[1].split(";\n", 1)[0])


@needs_ffmpeg
def test_with_review_on_the_run_stops_after_the_scan_and_goes_on_with_what_the_person_saved(three_shots, server, tmp_path):  # noqa: F811
    server.script = list(WRONG_SCAN)
    cfg = make_cfg(server, cast={"scan": True, "review": True, "boxes": False, "frames_per_shot": 2})
    with pytest.raises(cast.ReviewPending) as pending:
        go(three_shots, cfg, tmp_path)
    run_dir = pending.value.target.parent
    assert pending.value.page == run_dir / castpage.PAGE and pending.value.target.name == cast.REVIEW_FILE
    assert [r["kind"] for r in server.requests] == ["cast"] * 3  # nothing was observed yet

    data = page_data(run_dir)
    assert data["target"] == str(run_dir / cast.REVIEW_FILE) and data["saved"] is False
    assert [c["id"] for c in data["characters"]] == ["A", "B"]
    second = data["present"][1]
    assert second["ok"] is False and second["present"] == [
        {"id": "A", "position": "前景，畫面左側", "appearance": "年紀較大，白髮，有鬍子"}]  # the mismatch is on show
    frames = data["shots"][1]["frames"]
    assert len(frames) == 2 and all((run_dir / f["src"]).is_file() for f in frames)

    # Still nothing saved: the scan is not repeated and the run stops again.
    with pytest.raises(cast.ReviewPending):
        go(three_shots, cfg, tmp_path)
    assert len(server.requests) == 3

    # The person swaps the labels (the old man is A), fixes shot 2 and saves.
    save_review(run_dir, {
        "characters": [{"id": "B", "desc": "年輕，黑色短髮", "minor": False, "frame": "C0011"},
                       {"id": "A", "desc": "年紀較大，白髮，有鬍子", "minor": False, "frame": "C0021"}],
        "shots": [{"shot": 1, "present": [{"id": "B", "position": "前景，畫面右側"}]},
                  {"shot": 2, "present": [{"id": "A", "position": "前景，畫面左側"}, {"id": "B", "position": "背景，畫面右側"}]},
                  {"shot": 3, "present": [{"id": "A", "position": "前景"}]}],
    })
    again, health = go(three_shots, cfg, tmp_path)
    assert again == run_dir and health["cast_source"] == "human"
    observes = [r["user_text"] for r in server.requests if r["kind"] == "observe"]
    middle = next(t for t in observes if "2.00s 至" in t)
    assert "- A：年紀較大，白髮，有鬍子" in middle and "- B（背景，畫面右側）" in middle
    obs = load(run_dir, "observation.json")
    assert obs["cast"]["source"] == "human"
    assert obs["characters"] == [{"id": "A", "desc": "年紀較大，白髮，有鬍子"}, {"id": "B", "desc": "年輕，黑色短髮"}]
    assert [(c["id"], c["first_shot"], c["frame"]) for c in obs["cast"]["characters"]] == [("A", 2, "C0021"), ("B", 1, "C0011")]
    assert load(run_dir, "cast.json")["source"] == "model"  # what the model said is kept as it was
    assert page_data(run_dir)["saved"] is True and all(s["ok"] for s in page_data(run_dir)["present"])

    # Unchanged review: everything is reused. Changed review: the segments are asked again.
    calls = len(server.requests)
    go(three_shots, cfg, tmp_path)
    assert len(server.requests) == calls
    review = json.loads((run_dir / cast.REVIEW_FILE).read_text(encoding="utf-8"))
    review["characters"][0]["minor"] = True
    save_review(run_dir, review)
    go(three_shots, cfg, tmp_path)
    fresh = [r["user_text"] for r in server.requests[calls:]]
    assert fresh and all(r["kind"] == "observe" for r in server.requests[calls:])
    assert all("- B" not in t for t in fresh)  # a minor character is not handed to the observer


@needs_ffmpeg
def test_an_unattended_run_and_a_reviewed_one_do_not_share_a_directory(three_shots, server, tmp_path):  # noqa: F811
    unattended, _ = go(three_shots, make_cfg(server, cast={"scan": True, "review": False}), tmp_path)
    assert load(unattended, "health.json")["cast_source"] == "model" and not (unattended / castpage.PAGE).exists()
    with pytest.raises(cast.ReviewPending) as pending:
        go(three_shots, make_cfg(server, cast={"scan": True, "review": True}), tmp_path)
    assert pending.value.target.parent != unattended


@needs_ffmpeg
def test_a_review_that_does_not_fit_the_run_is_refused(three_shots, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server, cast={"scan": True, "review": True, "frames_per_shot": 1})
    with pytest.raises(cast.ReviewPending) as pending:
        go(three_shots, cfg, tmp_path)
    run_dir = pending.value.target.parent
    people = [{"id": "A", "desc": "a", "minor": False}]
    shots = lambda *present: [{"shot": n, "present": list(p)} for n, p in enumerate(present, 1)]  # noqa: E731
    for review, problem in [
        ({"characters": people, "shots": shots([], [])}, "not the shots of this run"),
        ({"characters": people, "shots": shots([], [{"id": "B", "position": ""}], [])}, "shot 2 names"),
        ({"characters": people * 2, "shots": shots([], [], [])}, "distinct"),
        ({"characters": [{"id": "A", "desc": " "}], "shots": shots([], [], [])}, "description"),
        ({"characters": people}, "not a usable cast review"),
    ]:
        save_review(run_dir, review)
        with pytest.raises(ValueError, match=problem):
            go(three_shots, cfg, tmp_path)
    (run_dir / cast.REVIEW_FILE).write_text("{ not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not a usable cast review"):
        go(three_shots, cfg, tmp_path)


@needs_ffmpeg
def test_the_command_line_says_what_to_do_when_a_review_is_pending(three_shots, server, tmp_path, capsys):  # noqa: F811
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(make_cfg(server, cast={"scan": True, "review": True}).model_dump()), encoding="utf-8")
    code = cli.main(["run", str(three_shots), "--config", str(config), "--out", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert code == 3 and "[paused]" in out and castpage.PAGE in out and cast.REVIEW_FILE in out


def test_the_scan_and_its_review_are_on_unless_turned_off():
    cfg = PipelineConfig.model_validate({"llm": {"api_base": "http://x/v1", "model": "m"}, "prompt_mode": "MODE_CLOUD_SFW"})
    assert cfg.cast.scan and cfg.cast.review and cfg.cast.boxes


def test_boxes_become_fractions_of_the_frame_one_per_character():
    people = [{"who": "A", "box": [500, 900, 100, 200]},   # corners given the other way round
              {"who": "A", "box": [0, 0, 10, 10]},          # the same character again
              {"who": "B", "box": [300, 300, 300, 800]},    # no width
              {"who": "C", "box": [-20, 0, 1200, 1000]},    # outside the frame
              {"who": cast.OTHER, "box": [0, 0, 100, 100]}, {"who": cast.OTHER, "box": [900, 0, 1000, 100]}]
    assert cast.clean_boxes(people) == [
        {"id": "A", "box": [0.1, 0.2, 0.5, 0.9]}, {"id": "C", "box": [0.0, 0.0, 1.0, 1.0]},
        {"id": None, "box": [0.0, 0.0, 0.1, 0.1]}, {"id": None, "box": [0.9, 0.0, 1.0, 0.1]}]  # strangers are all kept
    with pytest.raises(ValidationError):
        cast.box_model(["A"]).model_validate({"people": [{"who": "A", "box": [1, 2, 3]}]})


@needs_ffmpeg
def test_the_review_page_shows_where_the_model_placed_each_character(three_shots, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server, cast={"scan": True, "frames_per_shot": 2})  # review and boxes are the default
    with pytest.raises(cast.ReviewPending) as pending:
        go(three_shots, cfg, tmp_path)
    run_dir = pending.value.target.parent
    kinds = [r["kind"] for r in server.requests]
    assert kinds == ["cast"] * 3 + ["locate"] * 6  # one question per sampled frame, after the scan
    asked = server.requests[3]
    assert asked["images"] == 1 and "- A：red shirt" in asked["user_text"] and "- B：blue shirt" in asked["user_text"]
    data = page_data(run_dir)
    assert data["boxed"] is True and [c["origin"] for c in data["characters"]] == [["A"], ["B"]]
    assert all(f["boxes"] == [{"id": "A", "box": [0.1, 0.2, 0.5, 0.9]}] for s in data["shots"] for f in s["frames"])

    # Waiting again asks nothing again; a saved review keeps which of the scan's labels each character was.
    with pytest.raises(cast.ReviewPending):
        go(three_shots, cfg, tmp_path)
    assert len(server.requests) == 9
    save_review(run_dir, {
        "characters": [{"id": "A", "desc": "blue shirt", "minor": False, "origin": ["B"]},
                       {"id": "B", "desc": "red shirt", "minor": False, "origin": ["A"]}],
        "shots": [{"shot": n, "present": [{"id": "B", "position": "前景"}]} for n in (1, 2, 3)],
        # The person's verdict on each box: the scan's A is B now, so "B" agrees with the model;
        # one box is really the other person, one is around nobody.
        "boxes": [{"frame": fid, "box": [0.1, 0.2, 0.5, 0.9], "model": "A", "id": who, "wrong": wrong}
                  for fid, who, wrong in [("C0011", "B", False), ("C0012", "A", False), ("C0021", None, True),
                                          ("C0022", "B", False), ("C0031", "B", False), ("C0032", "B", False)]],
    })
    run_dir, _ = go(three_shots, cfg, tmp_path)
    assert load(run_dir, "observation.json")["cast"]["box_review"] == {"total": 6, "wrong": 1, "renamed": 1, "added": 0}
    assert page_data(run_dir)["marks"] == {"C0012#0": "A", "C0021#0": "x"}  # reopening shows the verdicts again
    assert [c["origin"] for c in page_data(run_dir)["characters"]] == [["B"], ["A"]]
    assert sum(r["kind"] == "locate" for r in server.requests) == 6


YOUNG, OLD = "年輕男性，黑色短髮，穿著深色帶有菱格紋的夾克", "中年男性，灰白色長髮，留有鬍鬚，穿著深色格紋外套"


def test_a_label_given_to_two_people_stays_with_the_one_described_like_that_character():
    # What the model does on clip02: both people of the shot are described correctly and both are called A.
    roster = [{"id": "A", "desc": YOUNG}]
    present, _ = cast.absorb(roster, 2, [person(OLD, "A", "前景"), person(YOUNG, "A", "背景")], FRAMES)
    assert [(p["id"], p["position"]) for p in present] == [("B", "前景"), ("A", "背景")]
    assert [(c["id"], c["desc"]) for c in roster] == [("A", YOUNG), ("B", OLD)]


def test_a_label_moves_to_a_person_called_new_who_is_described_far_more_like_that_character():
    roster = [{"id": "A", "desc": YOUNG}]
    assert cast.settle(roster, [person(OLD, "A"), person(YOUNG)]) == [cast.NEW, "A"]
    # Not when the difference is small: the same man seen from another side keeps his label.
    assert cast.settle(roster, [person("年輕男性，黑色短髮，深色夾克", "A"), person("年輕男性，黑色短髮，戴頭盔")]) == ["A", cast.NEW]
    # Nor does a label move between two known characters.
    roster.append({"id": "B", "desc": OLD})
    assert cast.settle(roster, [person(YOUNG, "B"), person(OLD, "A")]) == ["B", "A"]
    assert cast.settle(roster, []) == []


def test_the_scan_is_asked_without_the_mode_text():
    from vpp import pipeline
    prompts = pipeline.load_prompts("MODE_LOCAL_RAW")
    assert "MODE_LOCAL_RAW" in prompts["observe"] and "MODE_LOCAL_RAW" not in prompts["cast"]
    assert "MODE_LOCAL_RAW" not in prompts["locate"][0]


def test_boxes_drawn_by_the_reviewer_are_kept_and_say_where_each_person_is():
    scanned = {"characters": [{"id": "A", "desc": "old"}, {"id": "B", "desc": "young"}],
               "shots": [{"shot": 1, "start": 0, "end": 5, "frames": {"C0011": 1.0, "C0012": 3.0}, "present": []},
                         {"shot": 2, "start": 5, "end": 9, "frames": {"C0021": 6.0}, "present": []}]}
    review = cast._Review.model_validate({
        "characters": [{"id": "A", "desc": "old", "origin": ["A"]}, {"id": "B", "desc": "young", "origin": []}],
        "shots": [{"shot": 1, "present": [{"id": "A", "position": "前景"}, {"id": "B", "position": "畫面右側"}]},
                  {"shot": 2, "present": [{"id": "A", "position": "前景"}]}],
        "boxes": [{"frame": "C0012", "box": [0.1, 0.2, 0.5, 0.9], "model": "A", "id": "A", "wrong": False},
                  {"frame": "C0011", "box": [0.8, 0.4, 0.86, 0.52], "model": None, "id": "B", "wrong": False, "added": True},
                  {"frame": "C0021", "box": [0.1, 0.2, 0.5, 0.9], "model": "A", "id": None, "wrong": True},
                  {"frame": "C0021", "box": [0.7, 0.1, 0.8, 0.3], "model": None, "id": "B", "wrong": False, "added": True}],
    }).model_dump()
    reviewed = cast.apply_review(scanned, review)
    assert reviewed["box_review"] == {"total": 2, "wrong": 1, "renamed": 0, "added": 2}
    # A crossed-out box says nothing, and neither does a box of someone who is not listed in that shot.
    assert cast.confirmed_places(reviewed) == {1: {
        "A": ["3.00s 畫面左側、中間高度，約佔畫面寬 40%、高 70%"],
        "B": ["1.00s 畫面右側、中間高度，約佔畫面寬 6%、高 12%"]}}
