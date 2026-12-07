import json

from vpp import store


def test_atomic_write_leaves_no_temp_files(tmp_path):
    target = tmp_path / "sub" / "報告.json"
    store.write_json(target, {"文": 1})
    store.write_json(target, {"文": 2})  # overwrite must work on Windows too
    assert json.loads(target.read_text(encoding="utf-8")) == {"文": 2}
    assert [p.name for p in target.parent.iterdir()] == ["報告.json"]


def test_sha256_file(tmp_path):
    p = tmp_path / "a.bin"
    p.write_bytes(b"abc")
    assert store.sha256_file(p).startswith("ba7816bf8f01cfea")


def test_run_dir_is_keyed_by_fingerprint(tmp_path):
    a = store.open_run(tmp_path, "a" * 64, {"video": "x.mp4"})
    b = store.open_run(tmp_path, "b" * 64, {"video": "x.mp4"})
    again = store.open_run(tmp_path, "a" * 64, {"video": "x.mp4"})
    assert a != b and a == again
    manifest = json.loads((a / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["fingerprint"] == "a" * 64 and manifest["video"] == "x.mp4"
