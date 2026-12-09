import json

import pytest

from vpp import pose
from vpp.config import PipelineConfig, PoseConfig, fingerprint

from test_pipeline import clip, make_cfg, server  # noqa: F401  (fixtures)


def person(x, track=1, wrist=None, nose_y=0.2, width=0.2):
    """Someone standing with the middle of their outline at x; `wrist` is (x, y) of the one hand that shows."""
    joints = [[0.0, 0.0, 0.0] for _ in pose.JOINTS]
    joints[pose.J["nose"]] = [x, nose_y, 0.9]
    joints[pose.J["l_shoulder"]] = [x - 0.05, nose_y + 0.1, 0.9]
    joints[pose.J["r_shoulder"]] = [x + 0.05, nose_y + 0.1, 0.9]
    if wrist:
        joints[pose.J["r_wrist"]] = [wrist[0], wrist[1], 0.9]
    return {"track": track, "box": [round(x - width / 2, 4), 0.1, round(x + width / 2, 4), 0.9], "joints": joints}


def frame(time, people, cast=None, pan=0.0):
    return {"time": time, "cast": cast, "pan": pan, "people": people}


def test_people_take_the_name_of_the_confirmed_box_and_keep_it_through_the_shot():
    shot = {"shot": 1, "start": 0, "end": 2, "frames": [
        frame(0.0, [person(0.3, 1), person(0.7, 2)]),
        frame(0.25, [person(0.3, 1), person(0.7, 2)], cast="f1"),
        frame(0.5, [person(0.3, 1), person(0.7, 2)]),
    ]}
    named = [{"frame": "f1", "box": [0.2, 0.1, 0.4, 0.9], "id": "B"}, {"frame": "f1", "box": [0.6, 0.1, 0.8, 0.9], "id": "A"},
             {"frame": "f1", "box": [0.0, 0.0, 0.1, 0.1], "id": None}]
    measured = pose.identify({"shots": [shot]}, named)
    assert [p["time"] for p in measured[1]["B"]] == [0.0, 0.25, 0.5]
    assert measured[1]["A"][0]["box"][0] == pytest.approx(0.6)
    said = pose.lines(measured, 1, 0, 2)
    assert said[-1] == "- A 一直在 B 的右邊"
    # Outside the stretch nothing is said; one frame of someone is not enough to say anything.
    assert pose.lines(measured, 1, 5, 6) == [] and pose.lines(measured, 1, 0, 0.2) == []


def test_someone_followed_onto_another_person_is_named_by_the_nearest_confirmed_frame():
    # One track all along, but confirmed as A early and as C late: the two crossed and the track jumped.
    frames = [frame(t / 4, [person(0.5, 1)], cast={1: "f1", 6: "f2"}.get(t)) for t in range(8)]
    named = [{"frame": "f1", "box": [0.4, 0.1, 0.6, 0.9], "id": "A"}, {"frame": "f2", "box": [0.4, 0.1, 0.6, 0.9], "id": "C"}]
    measured = pose.identify({"shots": [{"shot": 3, "start": 0, "end": 2, "frames": frames}]}, named)
    assert [p["time"] for p in measured[3]["A"]] == [0.0, 0.25, 0.5, 0.75]
    assert [p["time"] for p in measured[3]["C"]] == [1.0, 1.25, 1.5, 1.75]


def test_what_is_said_of_the_hands_and_of_movement():
    def said(people_by_time, pans=None):
        frames = [frame(i / 4, [p], cast="f1" if i == 0 else None, pan=(pans or {}).get(i, 0.0)) for i, p in enumerate(people_by_time)]
        named = [{"frame": "f1", "box": people_by_time[0]["box"], "id": "A"}]
        return pose.lines(pose.identify({"shots": [{"shot": 1, "start": 0, "end": 9, "frames": frames}]}, named), 1, 0, 9)[0]

    still = said([person(0.5), person(0.5), person(0.5)])
    assert "看得到臉的 3 格裡，手都不在臉旁" in still and "手不在畫面內或被擋住" in still and "人沒有橫向移動" in still
    at_face = said([person(0.5), person(0.5, wrist=(0.52, 0.22)), person(0.5, wrist=(0.52, 0.22))])
    assert "手在臉旁（0.25s 到 0.50s 之間，2 格）" in at_face and "手舉到肩膀以上" in at_face
    # A hand in front of the chest: neither at the face nor clearly away from it, so nothing is claimed about the face.
    chest = said([person(0.5, wrist=(0.5, 0.36)), person(0.5, wrist=(0.5, 0.36))])
    assert "臉旁" not in chest and "手都沒有高過肩膀" in chest
    assert "人往畫面右移動了約 0.30 個畫面寬" in said([person(0.3), person(0.45), person(0.6)])
    # The whole picture slid as far as the person did: the camera moved, they did not.
    assert "人沒有橫向移動（已扣掉鏡頭的橫移）" in said([person(0.3), person(0.45), person(0.6)], {1: 0.15, 2: 0.3})
    assert "人有一部分在畫面外，位置量不準" in said([person(0.1), person(0.4), person(0.6)])


def test_the_page_shows_measured_outlines_under_the_names_the_model_gave():
    joints = {"shots": [{"shot": 1, "start": 0, "end": 1, "frames": [
        frame(0.0, [person(0.3, 1)]), frame(0.1, [person(0.3, 1), person(0.7, 2)], cast="f1")]}]}
    boxes = {"f1": [{"id": "A", "box": [0.22, 0.1, 0.42, 0.9]}, {"id": "B", "box": [0.0, 0.0, 0.05, 0.3]}], "f9": [{"id": "A", "box": [0, 0, 1, 1]}]}
    shown = pose.page_boxes(joints, boxes)
    assert [(b["id"], "joints" in b) for b in shown["f1"]] == [("A", True), (None, True), ("B", False)]
    assert shown["f9"] == boxes["f9"]
    assert [b["id"] for b in pose.page_boxes(joints, None)["f1"]] == [None, None]
    # A saved review: the model's box it calls wrong names nobody, and the box the person drew around the same
    # person hands its name to the measured outline instead of standing beside it.
    review = {"boxes": [{"frame": "f1", "box": [0.22, 0.1, 0.42, 0.9], "model": "A", "id": None, "wrong": True, "added": False},
                        {"frame": "f1", "box": [0.21, 0.1, 0.4, 0.9], "model": None, "id": "C", "wrong": False, "added": True},
                        {"frame": "f1", "box": [0.9, 0.5, 1.0, 0.9], "model": None, "id": "D", "wrong": False, "added": True}]}
    shown = pose.page_boxes(joints, boxes, review)
    assert [b["id"] for b in shown["f1"]] == [None, None, "A", "B"]
    carried = pose.carry_review(review, shown)["boxes"]
    assert carried[1] == {"frame": "f1", "box": shown["f1"][0]["box"], "model": None, "id": "C", "wrong": False, "added": False}
    assert carried[0] == review["boxes"][0] and carried[2] == review["boxes"][2]


def test_switching_pose_on_keeps_the_run_and_a_missing_model_is_said_not_fatal(clip, server, tmp_path):
    plain = make_cfg(server)
    with_pose = PipelineConfig.model_validate({**plain.model_dump(), "pose": {"enabled": True, "model": str(tmp_path / "none.onnx")}})
    assert fingerprint(plain) == fingerprint(with_pose) and PoseConfig().enabled is False
    cfg = make_cfg(server, cast={"scan": True, "review": False}, pose={"enabled": True, "model": str(tmp_path / "none.onnx")})
    said = []
    from vpp import pipeline
    run_dir, _ = pipeline.run(clip, cfg, tmp_path, log=said.append, backoff=0)
    assert any(line.startswith("[pose] skipped:") for line in said) and (run_dir / "observation.json").is_file()


def test_everyone_is_measured_and_followed_through_each_shot(clip, tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    from vpp import media
    info = media.probe(clip)
    shots = [{"shot": 1, "start": 0.0, "end": 2.0, "frames": {"c1": 1.1}}, {"shot": 2, "start": 2.0, "end": info.duration, "frames": {}}]
    media.extract_frames(clip, tmp_path / "cast" / "s0001", {"c1": 1.1}, 160)
    calls = []

    def detector(image):
        assert image.shape == (pose.SIZE, pose.SIZE, 3)
        calls.append(1)
        joints = [[100.0, 50.0, 0.9]] * 17
        # The same person twice (dropped), and someone too small to be anyone.
        return [([64.0, 20.0, 192.0, 200.0], joints), ([66.0, 22.0, 190.0, 198.0], joints), ([0.0, 0.0, 2.0, 2.0], joints)]

    cfg = PoseConfig(enabled=True, fps=2, model=str(tmp_path / "m.onnx"))
    result = pose.detect(clip, tmp_path, cfg, shots, (info.width, info.height), lambda _: None, detector)
    first = result["shots"][0]["frames"]
    assert [f["time"] for f in first] == [0.0, 0.5, 1.0, 1.1, 1.5] and [f["cast"] for f in first][3] == "c1"
    assert all(len(f["people"]) == 1 and f["people"][0]["track"] == 1 for f in first)
    assert first[0]["people"][0]["box"][0] == pytest.approx(64 / 640) and first[0]["pan"] == 0.0
    # Kept: asked again with nothing changed, nothing is measured again.
    before = len(calls)
    assert pose.detect(clip, tmp_path, cfg, shots, (info.width, info.height), lambda _: None, detector) == json.loads(
        (tmp_path / pose.FILE).read_text(encoding="utf-8"))
    assert len(calls) == before
    picture = np.random.default_rng(0).random((64, 128))
    dx, sure = pose._shift(picture, np.roll(picture, 5, axis=1), np)
    assert dx == 5 and sure > 0.5


def test_the_reviewer_is_shown_what_was_measured_for_each_beat_and_on_its_evidence_frames():
    joints = [[0.5, 0.2, 0.9]] * 17
    measured = {1: {"A": [{"time": t / 4, "box": [0.4, 0.1, 0.6, 0.9], "joints": joints, "pan": 0.0} for t in range(8)]}, 2: {}}
    shots = [{"shot": 1, "start": 0.0, "end": 2.0}, {"shot": 2, "start": 2.0, "end": 4.0}]
    beats = [{"start": 0.0, "end": 2.0, "keyframes": [{"time": 1.0, "file": "keyframes/a.png"}]},
             {"start": 2.0, "end": 4.0, "keyframes": [{"time": 3.0, "file": "keyframes/b.png"}]}]
    shown = pose.for_review(measured, shots, beats)
    assert shown["beats"][0] and all(line.startswith("A") for line in shown["beats"][0]) and shown["beats"][1] == []
    assert [p["id"] for p in shown["keyframes"]["keyframes/a.png"]] == ["A"] and shown["keyframes"]["keyframes/b.png"] == []
