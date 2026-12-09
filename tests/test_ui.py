import json
import shutil
import sys
import threading
import urllib.error
import urllib.request

import pytest
import yaml

from test_scenes import three_shots  # noqa: F401  (fixture)
from vpp import ui

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")

CONFIG = 'llm:\n  api_base: "http://localhost:1/v1"\n  model: "m"\nprompt_mode: "MODE_LOCAL_RAW"\n'
ANNOTATION = {"video": "cuts", "characters": 2, "shots": [2.0, 4.0],
              "beats": [{"start": 0.5, "end": 1.5, "initiator": "A", "tags": [], "note": "A 舉手"}]}


@pytest.fixture
def ws(three_shots, tmp_path):  # noqa: F811
    video = tmp_path / "videos" / "cuts.mp4"
    video.parent.mkdir()
    shutil.copy(three_shots, video)
    (tmp_path / "config.yaml").write_text(CONFIG, encoding="utf-8")
    space = ui.Workspace(tmp_path, tmp_path / "config.yaml")
    space.add(str(video))
    return space


@pytest.fixture
def site(ws):
    server = ui.make_server(ws, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def call(url, body=None, headers=None):
    request = urllib.request.Request(url, data=body.encode("utf-8") if body is not None else None, headers=headers or {})
    try:
        with urllib.request.urlopen(request) as res:
            return res.status, res.read(), res.headers
    except urllib.error.HTTPError as err:
        return err.code, err.read(), err.headers


def test_a_video_is_listed_with_what_has_been_done(ws):
    state = ws.state()
    assert state["config"]["model"] == "m"
    (video,) = state["videos"]
    assert video["id"] == "cuts" and video["annotation"] is None and video["run"] is None and video["score"] is None
    with pytest.raises(ui.UiError):
        ws.add(video["path"])  # the same name twice


def test_cuts_are_looked_for_at_a_lower_threshold_when_none_is_found(ws, monkeypatch):
    asked = []

    def quiet_video(video, threshold):
        asked.append(threshold)
        return [1.0] if threshold <= 0.2 else []

    monkeypatch.setattr(ui.media, "detect_cuts", quiet_video)
    entry = ws.detect("cuts", None)
    assert asked == [0.3, 0.2] and entry["threshold"] == 0.2 and entry["cuts"] == [1.0]
    assert ws.detect("cuts", 0.5)["cuts"] == []  # a threshold the person asked for is used as it is


def test_the_list_survives_a_restart(ws, tmp_path):
    ws.detect("cuts", None)
    again = ui.Workspace(tmp_path, tmp_path / "config.yaml")
    assert again.entry("cuts")["cuts"] == [2.0, 4.0]


def test_the_annotation_page_saves_through_the_interface(ws, site, tmp_path):
    status, body, _ = call(site + "/page/annotate?id=cuts")
    page = body.decode("utf-8")
    assert status == 200 and "window.VPP_UI" in page and "/save/annotate?id=cuts" in page
    text = yaml.safe_dump(ANNOTATION, allow_unicode=True)
    assert call(site + "/save/annotate?id=cuts", text)[0] == 403  # not sent by one of the interface's pages
    status, body, _ = call(site + "/save/annotate?id=cuts", text, {"X-VPP": "1"})
    saved = tmp_path / "golden" / "cuts.yaml"
    assert status == 200 and json.loads(body)["saved"] == str(saved)
    assert ws.status(ws.entry("cuts"))["annotation"] == {"beats": 1, "shots": 3, "cuts": [2.0, 4.0], "pending": 0}
    # A detected candidate nobody said yes or no to is pending; one said no to is kept as not a cut.
    assert len(ws.entry("cuts")["cuts"]) == 2
    saved.write_text("video: cuts\nshots: [2.0]\n", encoding="utf-8")
    assert ws.status(ws.entry("cuts"))["annotation"]["pending"] == 1
    saved.write_text("video: cuts\nshots: [2.0]\nnot_cuts: [4.0]\n", encoding="utf-8")
    assert ws.status(ws.entry("cuts"))["annotation"]["pending"] == 0
    saved.write_text(text, encoding="utf-8")
    # Something that cannot be read back is refused and the file is left as it was.
    status, body, _ = call(site + "/save/annotate?id=cuts", "video: cuts\nshots: [4, 2]\n", {"X-VPP": "1"})
    assert status == 400 and "error" in json.loads(body)
    assert yaml.safe_load(saved.read_text(encoding="utf-8"))["beats"][0]["note"] == "A 舉手"


def test_requests_from_another_site_are_refused(site):
    assert call(site + "/api/state", headers={"Origin": "http://example.com"})[0] == 403
    assert call(site + "/api/state", headers={"Host": "example.com"})[0] == 403
    assert call(site + "/api/remove", '{"id": "cuts"}', {"Origin": "http://example.com", "X-VPP": "1"})[0] == 403


def test_only_the_videos_and_their_outputs_can_be_read(ws, site, tmp_path):
    from urllib.parse import quote
    video = ws.entry("cuts")["path"]
    status, body, headers = call(site + "/file?path=" + quote(video, safe=""), headers={"Range": "bytes=0-9"})
    assert status == 206 and len(body) == 10 and headers["Content-Range"].startswith("bytes 0-9/")
    from pathlib import Path
    assert call(site + "/file?path=" + quote(Path(video).as_uri(), safe=""))[0] == 200  # the address the pages were built with
    assert call(site + "/file?path=" + quote(str(tmp_path / "config.yaml"), safe=""))[0] == 404


def test_the_cast_review_is_saved_into_the_run_and_the_run_is_marked_for_the_next_step(ws, site, tmp_path):
    run = tmp_path / "videos" / "cuts_output" / "run-abc"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{}", encoding="utf-8")
    assert call(site + "/page/cast?id=cuts")[0] == 400  # nothing scanned yet
    # A page written by an earlier version: only its data is taken, the page itself is today's.
    (run / "cast_review.html").write_text('<!doctype html><script>\nconst DATA = {"name": "old page"};\nold();</script>', encoding="utf-8")
    assert ws.status(ws.entry("cuts"))["run"]["stage"] == "review"
    page = call(site + "/page/cast?id=cuts")[1].decode("utf-8")
    assert "/run/cuts/" in page and '"name": "old page"' in page and "saveToUi" in page and "old();" not in page
    review = json.dumps({"characters": [], "shots": []})
    assert call(site + "/save/cast?id=cuts", review, {"X-VPP": "1"})[0] == 200
    assert (run / "cast_review.json").is_file()
    assert ws.status(ws.entry("cuts"))["run"]["stage"] == "reviewed"
    (run / "cast" / "s0001").mkdir(parents=True)
    (run / "cast" / "s0001" / "f.jpg").write_bytes(b"jpg")
    assert call(site + "/run/cuts/cast/s0001/f.jpg")[1] == b"jpg"


def test_one_job_at_a_time_and_its_output_is_kept(ws):
    ws.job.start("doctor", "", ["probe", ws.entry("cuts")["path"]], ws.root)
    ws.job.process.wait()
    for _ in range(50):
        if ws.job.code is not None:
            break
        threading.Event().wait(0.1)
    state = ws.job.state()
    assert state["code"] == 0 and not state["running"] and any('"duration"' in line for line in state["lines"])


def test_videos_worked_on_before_are_found(ws, tmp_path):
    from vpp import store
    elsewhere = tmp_path / "library" / "films"
    elsewhere.mkdir(parents=True)
    source = ws.entry("cuts")["path"]
    for name in ("ran", "annotated", "untouched", "noted"):
        shutil.copy(source, elsewhere / f"{name}.mp4")
    run = elsewhere / "ran_output" / "run-abc"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "golden").mkdir(exist_ok=True)
    (tmp_path / "golden" / "annotated.yaml").write_text(yaml.safe_dump({**ANNOTATION, "video": "annotated"}), encoding="utf-8")
    assert ws.discover([]) == 0  # nowhere to look
    store.remember_video(elsewhere / "noted.mp4")  # what `vpp run` and `vpp annotate` do
    assert ws.discover([]) == 3  # one noted video leads to the others beside it
    ids = [v["id"] for v in ws.state()["videos"]]
    assert sorted(ids) == ["annotated", "cuts", "noted", "ran"] and ids[0] in ("annotated", "ran")  # most recent first
    assert ws.discover([tmp_path / "library"]) == 0
    # Taken off the list by the person: stays off until added again.
    ws.remove("ran")
    assert ws.discover([tmp_path / "library"]) == 0
    ws.add(str(elsewhere / "ran.mp4"))
    ws.remove("noted")
    (elsewhere / "noted.mp4").unlink()
    assert ws.discover([tmp_path / "library"]) == 0 and len(ws.state()["videos"]) == 3


def test_a_video_whose_file_is_gone_is_still_listed(ws):
    from pathlib import Path
    Path(ws.entry("cuts")["path"]).unlink()
    (video,) = ws.state()["videos"]
    assert video["missing"] is True


def test_a_dropped_connection_is_not_reported_as_an_error(site, capfd):
    import socket
    import struct
    host, port = site.rsplit("/", 1)[1].split(":")
    for _ in range(3):
        sock = socket.create_connection((host, int(port)))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0))
        sock.close()  # reset, as a browser does with a connection it opened and did not use
    assert call(site + "/api/state")[0] == 200
    threading.Event().wait(0.3)
    assert "Traceback" not in capfd.readouterr().err


def test_scanning_the_cast_again_sets_the_earlier_review_aside(ws, tmp_path, monkeypatch):
    run = tmp_path / "videos" / "cuts_output" / "run-abc"
    (run / "cast").mkdir(parents=True)
    for name in ("manifest.json", "cast.json", "cast/s0001.json", "cast/b0001.json", "observation.json", "cast_review.json"):
        (run / name).write_text("{}", encoding="utf-8")
    (run / "cast_review.html").write_text("page", encoding="utf-8")
    started = []
    monkeypatch.setattr(ws.job, "start", lambda kind, video, args, cwd: started.append(args[0]))
    ws.rescan("cuts")
    assert started == ["run"]
    left = sorted(p.name for p in run.rglob("*") if p.is_file())
    assert left == ["cast_review.previous.json", "manifest.json", "observation.json"]
    # The scan ends with a new page and no review: the earlier observation does not make the run look finished.
    assert ws.status(ws.entry("cuts"))["run"]["stage"] == "done"  # nothing scanned yet: still the earlier result
    (run / "cast_review.html").write_text("page", encoding="utf-8")
    import os
    os.utime(run / "observation.json", (1, 1))
    assert ws.status(ws.entry("cuts"))["run"]["stage"] == "review"


def test_cards_and_narrative_are_made_from_the_observation_there_is(ws, site, tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(ws.job, "start", lambda kind, video, args, cwd: started.append((kind, args[0], args[1])))
    with pytest.raises(ui.UiError):
        ws.text("cuts")  # nothing observed yet
    assert call(site + "/page/report?id=cuts")[0] == 400
    run = tmp_path / "videos" / "cuts_output" / "run-abc"
    run.mkdir(parents=True)
    for name in ("manifest.json", "observation.json"):
        (run / name).write_text("{}", encoding="utf-8")
    (run / "report.md").write_text("# 報告\n\n![k](keyframes/k.png)", encoding="utf-8")
    ws.text("cuts")
    assert started == [("text", "text", str(run))]
    assert ws.status(ws.entry("cuts"))["run"]["text"] == {
        "cards": 0, "narrative": False, "fresh": False, "dod": None, "corrected": None, "uncorrected": None, "reviewed_since": False}
    status, body, _ = call(site + "/page/report?id=cuts")
    assert status == 200 and "/run/cuts/keyframes/k.png" in body.decode("utf-8")
    from vpp.textstages import observation_sha
    (run / "narrative.md").write_text("# 短文", encoding="utf-8")
    (run / "narrative.json").write_text(json.dumps({"status": "OK", "observation_sha": observation_sha({})}), encoding="utf-8")
    assert ws.status(ws.entry("cuts"))["run"]["text"]["fresh"] is True
    # Every run writes the observation again. With the same content the narrative is still this observation's;
    # with other content it is not, however new its file is.
    import os
    later = (run / "narrative.md").stat().st_mtime + 100
    os.utime(run / "observation.json", (later, later))
    assert ws.status(ws.entry("cuts"))["run"]["text"]["fresh"] is True
    (run / "observation.json").write_text(json.dumps({"beats": [{"start": 0, "end": 1, "desc": "A 坐下", "keyframes": []}]}), encoding="utf-8")
    os.utime(run / "narrative.md", (later + 100, later + 100))
    assert ws.status(ws.entry("cuts"))["run"]["text"]["fresh"] is False
    assert "<h1>短文</h1>" in call(site + "/page/report?id=cuts&doc=narrative")[1].decode("utf-8")


def test_descriptions_are_reviewed_without_an_annotation(ws, tmp_path):
    run = tmp_path / "videos" / "cuts_output" / "run-abc"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{}", encoding="utf-8")
    beats = [{"start": 0.0, "end": 2.0, "initiator": None, "desc": "A 站著", "keyframes": []},
             {"start": 2.0, "end": 4.0, "initiator": None, "desc": "A 坐下", "keyframes": []}]
    (run / "observation.json").write_text(json.dumps({"video": "cuts", "characters": [], "shots": [2.0], "beats": beats}), encoding="utf-8")
    assert "--golden" not in ws.score_args(ws.entry("cuts"))
    page = ws.page("review", "cuts")
    assert "A 坐下" in page and "A 站著" in page
    status = ws.status(ws.entry("cuts"))
    assert status["score"]["annotated"] is False and status["score"]["description_pending"] == 2
    assert status["score"]["beat_precision"] is None
    # The score is of this observation as long as the observation says the same, whenever its file was written.
    import os
    scored = ws.eval_dir(ws.entry("cuts")) / "metrics.json"
    later = scored.stat().st_mtime + 100
    os.utime(run / "observation.json", (later, later))
    assert ws.status(ws.entry("cuts"))["score"] is not None
    beats[1]["desc"] = "A 躺下"
    (run / "observation.json").write_text(json.dumps({"video": "cuts", "characters": [], "shots": [2.0], "beats": beats}), encoding="utf-8")
    os.utime(scored, (later + 100, later + 100))
    assert ws.status(ws.entry("cuts"))["score"] is None
    (run / "observation.json").write_text(json.dumps({"video": "cuts", "characters": [], "shots": [2.0], "beats": [dict(b, desc=d) for b, d in zip(beats, ("A 站著", "A 坐下"))]}), encoding="utf-8")
    # The run is started with the confirmed cuts only when there is an annotation.
    started = []
    ws.job.start = lambda kind, video, args, cwd: started.append(args)
    ws.run("cuts", False)
    (tmp_path / "golden").mkdir(exist_ok=True)
    (tmp_path / "golden" / "cuts.yaml").write_text(yaml.safe_dump(ANNOTATION, allow_unicode=True), encoding="utf-8")
    ws.run("cuts", False)
    assert "--cuts-from" not in started[0] and started[1][-4:] == [
        "--cuts-from", str(tmp_path / "golden" / "cuts.yaml"), "--beats-from", str(tmp_path / "golden" / "cuts.yaml")]
    # Only the cuts confirmed, before the cast review: the model still cuts the beats.
    (tmp_path / "golden" / "cuts.yaml").write_text("video: cuts\nshots: [2.0, 4.0]\n", encoding="utf-8")
    ws.run("cuts", False)
    assert started[2][-2:] == ["--cuts-from", str(tmp_path / "golden" / "cuts.yaml")] and "--beats-from" not in started[2]
    assert "--golden" not in ws.score_args(ws.entry("cuts"))


def test_settings_are_changed_in_the_config_file_and_its_comments_stay(ws, tmp_path):
    from vpp import configedit
    path = tmp_path / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "sampling:\n  fine_fps: 2.0    # 每秒幾格\n  coarse_fps: 0.5\n", encoding="utf-8")
    fields = {f["name"]: f for f in ws.state()["config"]["fields"]}
    assert fields["sampling.fine_fps"]["value"] == 2.0 and fields["pose.enabled"]["value"] is False
    assert ws.configure({"sampling.fine_fps": 4, "pose.enabled": True, "beats.unit": "phase", "llm.max_frames_per_call": 8.0}) == [
        "sampling.fine_fps", "pose.enabled", "beats.unit", "llm.max_frames_per_call"]
    text = path.read_text(encoding="utf-8")
    assert "  fine_fps: 4    # 每秒幾格" in text and "  coarse_fps: 0.5" in text and "pose:\n  enabled: true" in text
    state = ws.state()["config"]
    assert state["fine_fps"] == 4.0 and state["pose"] is True and state["unit"] == "phase"
    # Nothing changed, nothing written; what is not offered, cannot be used or breaks the config is refused whole.
    assert ws.configure({"sampling.fine_fps": 4}) == []
    for bad in ({"llm.api_key": "x"}, {"sampling.fine_fps": "fast"}, {"sampling.fine_fps": 0.1}, {"beats.unit": "scene"},
                {"llm.max_frames_per_call": 2.5}, {"pose.enabled": "yes"}):
        with pytest.raises(ui.UiError):
            ws.configure(bad)
    assert path.read_text(encoding="utf-8") == text
    ws.job.running = lambda: True
    with pytest.raises(ui.UiError, match="有工作在執行"):
        ws.configure({"sampling.fine_fps": 2})
    assert configedit.set_value("a:\n  b: 'x' # c\nd:\n  b: 1\n", "d", "b", 2) == "a:\n  b: 'x' # c\nd:\n  b: 2\n"


def test_cards_are_handed_to_comfyui_and_what_was_made_is_shown(ws, tmp_path):
    with pytest.raises(ui.UiError, match="還沒有生成卡"):
        ws.generate("cuts")
    run = tmp_path / "videos" / "cuts_output" / "run-abc"
    (run / "cards").mkdir(parents=True)
    (run / "manifest.json").write_text("{}", encoding="utf-8")
    (run / "cards" / "card_001.json").write_text("{}", encoding="utf-8")
    started = []
    ws.job.start = lambda kind, video, args, cwd: started.append((kind, args[:2]))
    ws.generate("cuts")
    assert started == [("generate", ["generate", str(run)])]
    assert "generated" not in ws.status(ws.entry("cuts"))["run"] and ws.state()["config"]["comfyui"] is None
    (run / "generated.json").write_text(json.dumps({"cards": [
        {"card": "card_001", "title": "t", "status": "OK", "detail": "", "files": ["a.mp4"]},
        {"card": "card_002", "title": "t", "status": "FAILED", "detail": "記憶體不足", "files": []}]}), encoding="utf-8")
    made = ws.status(ws.entry("cuts"))["run"]["generated"]
    assert (made["made"], made["cards"], made["failed"], made["stale"]) == (1, 2, "記憶體不足", False)
    ws.configure({"comfyui.workflow": '"C:/wf/video.json"'})
    assert ws.state()["config"]["comfyui"] == "C:/wf/video.json"


def test_the_annotation_page_offers_who_moved_first_only_once_a_cast_is_confirmed(ws, tmp_path):
    assert ws.confirmed_cast(ws.entry("cuts")) == []
    assert '"cast": []' in ws.page("annotate", "cuts")
    run = tmp_path / "videos" / "cuts_output" / "run-abc"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{}", encoding="utf-8")
    (run / "cast_review.json").write_text(json.dumps({"shots": [], "characters": [
        {"id": "B", "desc": "黑髮"}, {"id": "A", "desc": "白髮"}, {"id": "C", "desc": "路人", "minor": True}]}), encoding="utf-8")
    assert ws.confirmed_cast(ws.entry("cuts")) == [{"id": "A", "desc": "白髮"}, {"id": "B", "desc": "黑髮"}]
    assert '"cast": [{"id": "A", "desc": "白髮"}, {"id": "B", "desc": "黑髮"}]' in ws.page("annotate", "cuts")


def test_a_run_uses_the_threshold_the_cuts_of_this_video_were_found_with(ws, tmp_path):
    started = []
    ws.job.start = lambda kind, video, args, cwd: started.append(args)
    ws.detect("cuts", 0.07)
    ws.run("cuts", False)
    assert started[0][started[0].index("--scene-threshold") + 1] == "0.07"
    run = tmp_path / "videos" / "cuts_output" / "run-abc"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{}", encoding="utf-8")
    (run / "shots.json").write_text(json.dumps({"threshold": 0.2, "cuts": [2.0]}), encoding="utf-8")
    assert ws.status(ws.entry("cuts"))["run"]["threshold"] == 0.2
