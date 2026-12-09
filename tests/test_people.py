import json
import shutil

import pytest
from pydantic import ValidationError

from fake_llm import FakeLLM, reply
from test_cast import save_review
from test_pipeline import go, load, make_cfg
from test_scenes import three_shots  # noqa: F401  (fixture)
from vpp import cast, people
from vpp.config import fingerprint

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
FRAMES = {"F0001": 0.0, "F0002": 0.5, "F0003": 1.0, "F0004": 1.5}
CAST = [{"id": "A", "desc": "old, white hair"}, {"id": "B", "desc": "young, black hair"}]
BOTH = [{"id": "A", "position": "前景左"}, {"id": "B", "position": "背景右"}]


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def entry(who, moves, start="F0001", end="F0004", desc=None):
    return {"who": who, "moves": moves, "desc": desc or f"{who} does something", "start_frame": start, "end_frame": end,
            "end_state": f"{who} ends"}


def answer(*entries, contact=""):
    return {"people": list(entries), "contact": contact, "camera": "medium", "setting": "a tower at dusk"}


def beat(value, present=BOTH):
    obs = people.to_observation(value, FRAMES, present, CAST)
    assert len(obs.beats) == 1
    return obs, obs.beats[0]


def test_the_answer_may_only_name_the_people_present_and_frames_that_were_shown():
    model = people.answer_model(["A"], list(FRAMES))
    posed = lambda e: {**e, "start_pose": "站著", "end_pose": "站著"}  # noqa: E731
    model.model_validate(answer(posed(entry("A", True))))
    for bad in (entry("B", True), entry("A", True, start="F0009")):
        with pytest.raises(ValidationError):
            model.model_validate(answer(posed(bad)))


def test_whoever_starts_first_is_the_initiator_and_the_beat_spans_all_movement():
    obs, b = beat(answer(entry("A", True, "F0003", "F0004", "A turns"), entry("B", True, "F0002", "F0003", "B raises the gun")))
    assert b.initiator == "B" and (b.start_frame, b.end_frame) == ("F0002", "F0004")
    assert b.desc == "B：B raises the gun；A：A turns"  # in the order they moved
    assert [(k["frame"], k["role"]) for k in b.keyframes] == [("F0002", "before"), ("F0003", "transition"), ("F0004", "after")]
    assert obs.summary == "A：A ends；B：B ends" and obs.setting == "a tower at dusk" and b.camera == "medium"
    assert [c.id for c in obs.characters] == ["A", "B"]


def test_starting_on_the_same_frame_leaves_the_initiator_open():
    _, b = beat(answer(entry("A", True, "F0002"), entry("B", True, "F0002")))
    assert b.initiator is None


def test_a_segment_where_nobody_moves_is_still_a_beat_over_the_whole_segment():
    _, b = beat(answer(entry("A", False, desc="A keeps lying"), entry("B", False, desc="B keeps aiming")))
    assert b.initiator is None and (b.start_frame, b.end_frame) == ("F0001", "F0004")
    assert b.desc == "A：A keeps lying；B：B keeps aiming"


def test_the_one_who_moves_comes_first_and_contact_is_added():
    _, b = beat(answer(entry("A", False, desc="A sits"), entry("B", True, "F0004", "F0002", "B reaches out"), contact="B 的右手碰到 A 的左肩"))
    assert b.initiator == "B" and (b.start_frame, b.end_frame) == ("F0002", "F0004")  # frames given backwards are put in order
    assert b.desc == "B：B reaches out；A：A sits；接觸：B 的右手碰到 A 的左肩" and b.tags == ["contact"]


def test_a_person_left_out_or_listed_twice_is_handled_by_the_program():
    obs, b = beat(answer(entry("B", True, desc="first"), entry("B", True, desc="second")))
    assert b.desc == f"B：first；A：{people.UNREPORTED}" and b.initiator == "B" and obs.summary == "B：B ends"


@needs_ffmpeg
def test_with_a_confirmed_cast_each_segment_is_asked_about_each_person(three_shots, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server, cast={"scan": True, "boxes": False, "frames_per_shot": 1}, observe={"per_person": True})
    with pytest.raises(cast.ReviewPending) as pending:
        go(three_shots, cfg, tmp_path)
    run_dir = pending.value.target.parent
    save_review(run_dir, {
        "characters": [{"id": "A", "desc": "old, white hair"}, {"id": "B", "desc": "young, black hair"}],
        "shots": [{"shot": 1, "present": [{"id": "B", "position": "前景"}]},
                  {"shot": 2, "present": [{"id": "A", "position": "前景左"}, {"id": "B", "position": "背景右"}]},
                  {"shot": 3, "present": []}],  # nobody confirmed here: this shot is observed the old way
    })
    run_dir, health = go(three_shots, cfg, tmp_path)
    assert health["complete"]
    asked = [r for r in server.requests if r["kind"] in ("people", "observe")]
    first = next(r for r in asked if "0.00s 至" in r["user_text"])
    second = next(r for r in asked if "2.00s 至" in r["user_text"])
    third = next(r for r in asked if "4.00s 至" in r["user_text"])
    assert (first["kind"], second["kind"], third["kind"]) == ("people", "people", "observe")
    assert "- B（前景）：young, black hair" in first["user_text"] and "- A（" not in first["user_text"]
    assert "- A（前景左）：old, white hair" in second["user_text"] and "- B（背景右）：young, black hair" in second["user_text"]
    assert "MODE_CLOUD_SFW" in second["system"]
    schema = second["body"]["response_format"]["json_schema"]["schema"]["$defs"]["PersonAction"]["properties"]
    assert schema["who"]["enum"] == ["A", "B"] and schema["start_frame"]["enum"] == second["frame_ids"]
    later = [r for r in asked if r["kind"] == "people" and "前一區間結束時的狀態" in r["user_text"]]
    assert later and "B at rest" in later[0]["user_text"]  # each person's last pose is handed to the next segment

    obs = load(run_dir, "observation.json")
    in_second = [b for b in obs["beats"] if b["shot"] == 2]
    assert in_second and all(b["initiator"] == "A" and b["desc"] == "A：〔坐著→站著〕A acts；B：〔坐著〕B acts" for b in in_second)
    record = load(run_dir, "segments/s0001.json")
    assert record["people"]["people"][0]["who"] == "B" and record["observation"]["beats"][0]["desc"] == "B：〔坐著→站著〕B acts"


def test_per_person_observation_is_off_unless_asked_for_and_then_gets_its_own_run(server):
    plain, per_person = make_cfg(server), make_cfg(server, observe={"per_person": True})
    assert plain.observe.per_person is False and fingerprint(plain) == fingerprint(per_person)


def test_frame_ids_in_what_the_model_wrote_are_replaced_by_their_times():
    frames = {"F0076": 23.917, "F0077": 24.417}
    assert people.plain("在[F0076]與[F0077]間轉頭", frames) == "在23.9s與24.4s間轉頭"
    assert people.plain("從 [F0076 | 23.92s] 開始，到 F0099 為止", frames) == "從 23.9s 開始，到  為止"
    assert people.plain("手持 M4 步槍", frames) == "手持 M4 步槍"


def test_the_roster_says_where_a_person_was_confirmed_to_be():
    text = people.roster_text("rules", [{"id": "A", "position": "前景"}, {"id": "B", "position": ""}],
                              [{"id": "A", "desc": "old"}, {"id": "B", "desc": "young"}], {"B": ["1.00s 畫面右側", "3.00s 畫面中央"]})
    assert "- B（位置不明）：young" in text and "人工確認過他在這個鏡頭中的位置（之後可能移動）：1.00s 畫面右側；3.00s 畫面中央" in text
    assert text.count("人工確認") == 1


def test_a_person_said_to_move_from_a_state_to_the_same_state_is_holding_still():
    same = "從蹲伏在地面，身體前傾，頭部朝向畫面右方，雙手放在膝蓋上，變成蹲伏在地面，身體前傾，頭部朝向畫面右方，雙手放在膝蓋上。"
    assert people.unchanged(same) == "維持蹲伏在地面，身體前傾，頭部朝向畫面右方，雙手放在膝蓋上。"
    assert people.unchanged("從趴在地面上、身體前傾、右手持槍指向畫面右方的狀態，變成趴在地上、身體前傾、右手持槍指向畫面右方。") == "維持趴在地上、身體前傾、右手持槍指向畫面右方。"
    # One word apart can be the whole movement.
    assert people.unchanged("從站立軀幹微傾頭部轉向左側右手放於身側，變成站立軀幹微傾頭部轉向右側右手放於身側。") is None
    assert people.unchanged("從站立姿勢轉為蹲伏，頭部持續朝畫面右側。") is None
    assert people.unchanged("維持趴伏姿勢，持續瞄準。") is None
    frames = {"F0001": 0.0, "F0002": 0.5}
    value = {"people": [{"who": "A", "moves": True, "desc": same, "start_frame": "F0001", "end_frame": "F0002", "end_state": "蹲伏"}],
             "contact": "", "camera": "", "setting": ""}
    beat = people.to_observation(value, frames, [{"id": "A", "position": ""}], [{"id": "A", "desc": "old"}]).beats[0]
    assert beat.movers == [] and beat.initiator is None and beat.desc.startswith("A：維持蹲伏")


def test_posture_is_a_choice_and_is_shown_in_front_of_the_wording():
    frames = {"F0001": 0.0, "F0002": 0.5}
    model = people.answer_model(["A"], list(frames))
    entry = {"who": "A", "start_pose": "仰躺", "end_pose": "坐著", "moves": True, "desc": "起身", "start_frame": "F0001",
             "end_frame": "F0002", "end_state": "坐在床邊"}
    answer = {"people": [entry], "contact": "", "camera": "", "setting": ""}
    assert model.model_validate(answer).people[0].start_pose == "仰躺"
    with pytest.raises(ValidationError):
        model.model_validate({**answer, "people": [{**entry, "start_pose": "倒立"}]})
    present, cast_ = [{"id": "A", "position": ""}], [{"id": "A", "desc": "old"}]
    assert people.to_observation(answer, frames, present, cast_).beats[0].desc == "A：〔仰躺→坐著〕起身"
    same = {**answer, "people": [{**entry, "end_pose": "仰躺"}]}
    assert people.to_observation(same, frames, present, cast_).beats[0].desc == "A：〔仰躺〕起身"
    unseen = {**answer, "people": [{**entry, "start_pose": "看不出來", "end_pose": "看不出來"}]}
    assert people.to_observation(unseen, frames, present, cast_).beats[0].desc == "A：起身"


def test_details_of_a_stretch_are_gathered_per_person_in_time_order_without_repeats():
    def record(start, end, **said):
        return {"start": start, "end": end, "people": {"people": [{"who": "A", **said}]}}
    found = people.details([
        record(2.0, 4.0, face="笑", limbs="雙手抱胸", skin="看不出來", outfit="脫掉外套"),
        record(0.0, 2.0, face="皺眉", limbs="雙手抱胸。", skin="", outfit="同登記"),
        record(4.0, 6.0, face="哭"),
        {"start": 0.0, "end": 2.0, "people": None},
    ], 0.0, 4.0)
    assert found == [{"who": "A", "face": ["皺眉", "笑"], "limbs": ["雙手抱胸"], "skin": [], "outfit": ["脫掉外套"]}]
    assert people.details_text(found) == ["A 的表情：皺眉 → 笑", "A 的手腳：雙手抱胸", "A 的服裝：脫掉外套"]


def test_gender_is_kept_only_as_one_of_its_choices():
    assert people.clean_look({"gender": "看不出來", "top": " robe ", "feet": " ", "age": "30"}) == {"top": "robe"}
    assert people.clean_look({"gender": "男"}) == {} and people.clean_look(None) == {}
    look = people.clean_look({"gender": "女性", "top": "robe"})
    assert people.look_text(look) == "性別：女性；上身：robe"
    scanned = {"shots": [{"shot": 1, "frames": {"C0011": 1.0}}], "characters": []}
    review = {"characters": [{"id": "A", "desc": "old", "minor": False, "frame": None, "look": {"gender": "男性", "hair": "灰白"}},
                             {"id": "B", "desc": "young", "minor": False, "frame": None, "look": {"gender": "不確定"}}],
              "shots": [{"shot": 1, "present": [{"id": "A", "position": "左"}]}]}
    reviewed = cast.apply_review(scanned, review)["characters"]
    assert reviewed[0]["look"] == {"gender": "男性", "hair": "灰白"} and "look" not in reviewed[1]


@needs_ffmpeg
def test_clothing_is_asked_per_character_shown_for_review_and_told_to_the_observation(three_shots, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server, cast={"scan": True, "boxes": False, "frames_per_shot": 1, "look": True},
                   observe={"per_person": True, "details": True})
    with pytest.raises(cast.ReviewPending) as pending:
        go(three_shots, cfg, tmp_path)
    run_dir = pending.value.target.parent
    looks = [r for r in server.requests if r["kind"] == "look"]
    assert len(looks) == 2 and looks[0]["images"] == 1 and "要記錄的人：red shirt" in looks[0]["user_text"]
    page = (run_dir / "cast_review.html").read_text(encoding="utf-8")
    assert '"bottom": "沒有穿"' in page and '"上身"' in page
    # Gender is one of the fields, picked from a list; "cannot be told" (B here) is not kept.
    assert '"gender": "女性"' in page and '"choices": {"gender": ["男性", "女性"]}' in page and "看不出來" not in page.split('"characters"')[1].split('"present"')[0]
    schema = looks[0]["body"]["response_format"]["json_schema"]["schema"]["properties"]["gender"]
    assert schema["enum"] == ["男性", "女性", "看不出來"] and "- gender：" in looks[0]["user_text"]
    save_review(run_dir, {
        "looked": True,
        "characters": [{"id": "A", "desc": "old", "origin": ["A"], "look": {"top": "robe", "bottom": " "}},
                       {"id": "B", "desc": "young", "origin": ["B"]}],   # B: saved without it, goes on with the model's
        "shots": [{"shot": n, "present": [{"id": "A", "position": "左"}, {"id": "B", "position": "右"}]} for n in (1, 2, 3)],
    })
    run_dir, health = go(three_shots, cfg, tmp_path)
    # Asked again about the cast as the person left it (other descriptions), and then no more.
    assert health["complete"] and len([r for r in server.requests if r["kind"] == "look"]) == 4
    go(three_shots, cfg, tmp_path)
    assert len([r for r in server.requests if r["kind"] == "look"]) == 4
    asked = [r for r in server.requests if r["kind"] == "people"]
    assert "  登記的服裝與外觀：上身：robe" in asked[0]["user_text"] and "下身" not in asked[0]["user_text"].split("- B（")[0].split("登記的服裝與外觀")[1]
    assert "上身：red shirt；下身：沒有穿" in asked[0]["user_text"].split("- B（")[1]
    assert asked[0]["user_text"].index("- face：") < asked[0]["user_text"].index("再回答整個畫面")
    person = asked[0]["body"]["response_format"]["json_schema"]["schema"]["$defs"]["PersonAction"]
    assert {"face", "limbs", "skin", "outfit"} <= set(person["required"])
    obs = load(run_dir, "observation.json")
    assert obs["characters"][0]["look"] == {"top": "robe"} and obs["characters"][1]["look"]["bottom"] == "沒有穿"
    assert obs["beats"][0]["details"][0] == {"who": "A", "face": ["A frowns"], "limbs": ["A hands on knees"], "skin": [], "outfit": []}
    assert "frowns" not in obs["beats"][0]["desc"]   # kept beside the description, not in it
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "## 角色的服裝與外觀" in report and "- A 的表情：A frowns" in report


@needs_ffmpeg
def test_turning_the_details_on_asks_the_segments_again_and_keeps_the_cast_and_its_review(three_shots, server, tmp_path):  # noqa: F811
    base = {"cast": {"scan": True, "boxes": False, "frames_per_shot": 1}, "observe": {"per_person": True}}
    with pytest.raises(cast.ReviewPending) as pending:
        go(three_shots, make_cfg(server, **base), tmp_path)
    save_review(pending.value.target.parent, {
        "characters": [{"id": "A", "desc": "old"}],
        "shots": [{"shot": n, "present": [{"id": "A", "position": "左"}]} for n in (1, 2, 3)]})
    first, _ = go(three_shots, make_cfg(server, **base), tmp_path)
    before = len([r for r in server.requests if r["kind"] == "people"])
    scans = len([r for r in server.requests if r["kind"] == "cast"])
    again, _ = go(three_shots, make_cfg(server, cast=base["cast"], observe={"per_person": True, "details": True}), tmp_path)
    assert again == first and len([r for r in server.requests if r["kind"] == "cast"]) == scans
    assert len([r for r in server.requests if r["kind"] == "people"]) == 2 * before


@needs_ffmpeg
def test_clothing_is_asked_about_the_person_cut_out_of_the_frame_where_a_box_was_confirmed(three_shots, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server, cast={"scan": True, "boxes": False, "frames_per_shot": 1, "look": True})
    with pytest.raises(cast.ReviewPending) as pending:
        go(three_shots, cfg, tmp_path)
    run_dir = pending.value.target.parent
    frame = next(iter(load(run_dir, "cast.json")["shots"][0]["frames"]))
    save_review(run_dir, {
        "looked": True,
        "characters": [{"id": "A", "desc": "old"}],
        "shots": [{"shot": n, "present": [{"id": "A", "position": "左"}]} for n in (1, 2, 3)],
        "boxes": [{"frame": frame, "box": [0.1, 0.1, 0.5, 0.9], "id": "A", "added": True}]})
    go(three_shots, cfg, tmp_path)
    asked = [r for r in server.requests if r["kind"] == "look"][-1]
    assert "從畫面中把他裁出來" in asked["user_text"] and (run_dir / "cast" / "looks" / "A.jpg").is_file()


@needs_ffmpeg
def test_clothing_described_after_the_review_was_saved_waits_for_the_person_before_observing(three_shots, server, tmp_path):  # noqa: F811
    scan = {"scan": True, "boxes": False, "frames_per_shot": 1}
    with pytest.raises(cast.ReviewPending) as pending:
        go(three_shots, make_cfg(server, cast=scan), tmp_path)
    run_dir = pending.value.target.parent
    review = {"characters": [{"id": "A", "desc": "old"}], "shots": [{"shot": n, "present": [{"id": "A", "position": "左"}]} for n in (1, 2, 3)]}
    save_review(run_dir, review)
    go(three_shots, make_cfg(server, cast=scan), tmp_path)
    observed = len([r for r in server.requests if r["kind"] == "observe"])
    with pytest.raises(cast.ReviewPending):   # the switch is turned on: the model's words are shown first
        go(three_shots, make_cfg(server, cast={**scan, "look": True}), tmp_path)
    assert (run_dir / cast.PENDING_FILE).is_file() and '"top": "red shirt"' in (run_dir / "cast_review.html").read_text(encoding="utf-8")
    assert len([r for r in server.requests if r["kind"] == "observe"]) == observed
    save_review(run_dir, {**review, "looked": True})   # saved from the page that showed them, even with nothing changed
    _, health = go(three_shots, make_cfg(server, cast={**scan, "look": True}), tmp_path)
    assert health["complete"] and not (run_dir / cast.PENDING_FILE).exists()
