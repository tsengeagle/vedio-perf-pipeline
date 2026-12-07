from vpp.keyframes import frame_id, index_frames, resolve_keyframes


def test_frame_ids_are_global_and_stable():
    idx = index_frames([10.0, 10.5, 11.0], first_number=21)
    assert idx == {"F0021": 10.0, "F0022": 10.5, "F0023": 11.0}
    assert frame_id(7) == "F0007"


def test_resolve_accepts_only_frames_the_model_saw():
    idx = index_frames([10.0, 10.5, 11.0], first_number=1)
    raw = [
        {"frame": "F0002", "role": "before", "desc": "A turns"},
        {"frame": "f0003", "desc": "normalised case"},
        {"frame": "F0099", "desc": "hallucinated"},
        {"time": 10.5, "desc": "no frame id"},
        {"frame": "F0002", "desc": "duplicate"},
        "junk",
    ]
    ok, rejected = resolve_keyframes(raw, idx)
    assert [(k.frame, k.time, k.role) for k in ok] == [("F0002", 10.5, "before"), ("F0003", 11.0, None)]
    assert [r["reason"] for r in rejected] == ["unknown_frame", "missing_frame", "duplicate", "not_an_object"]


def test_resolve_non_list():
    ok, rejected = resolve_keyframes(None, {})
    assert ok == [] and rejected[0]["reason"] == "not_a_list"


def test_invalid_role_is_dropped_not_fatal():
    ok, _ = resolve_keyframes([{"frame": "F0001", "role": "climax"}], {"F0001": 1.0})
    assert ok[0].role is None
