import json
import shutil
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
    assert ws.status(ws.entry("cuts"))["annotation"] == {"beats": 1, "shots": 3}
    # Something that cannot be read back is refused and the file is left as it was.
    status, body, _ = call(site + "/save/annotate?id=cuts", "video: cuts\nbeats: []\n", {"X-VPP": "1"})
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
