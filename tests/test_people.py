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
