import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from vpp import comfy, reader
from vpp.config import ComfyConfig

WORKFLOW = {
    "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}", "clip": ["4", 0]}},
    "2": {"class_type": "EmptyLatent", "inputs": {"width": "{{width}}", "height": "{{height}}", "length": "{{frames}}"}},
    "3": {"class_type": "KSampler", "inputs": {"seed": "{{seed}}", "steps": 20}},
    "5": {"class_type": "SaveVideo", "inputs": {"filename_prefix": "vpp/{{name}}"}},
}


class FakeComfy:
    """Answers the four calls a ComfyUI server is asked: is it there, queue, history, view (and upload)."""

    def __init__(self, fail=None):
        self.queued, self.uploads, self.polls, self.fail = [], [], 0, fail or (lambda graph: None)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, data, status=200):
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                url = urlparse(self.path)
                if url.path == "/system_stats":
                    return self._json({})
                if url.path.startswith("/history/"):
                    n = int(url.path.rsplit("/", 1)[1])
                    outer.polls += 1
                    if outer.polls % 2:   # not finished the first time it is asked
                        return self._json({})
                    why = outer.fail(outer.queued[n])
                    if why:
                        return self._json({str(n): {"status": {"status_str": "error", "messages": [
                            ["execution_error", {"exception_message": why}]]}, "outputs": {}}})
                    return self._json({str(n): {"status": {"status_str": "success"}, "outputs": {"5": {
                        "gifs": [{"filename": f"out_{n}.mp4", "subfolder": "vpp", "type": "output"}],
                        "images": [{"filename": "preview.png", "subfolder": "", "type": "temp"}]}}}})
                if url.path == "/view":
                    body = ("video " + parse_qs(url.query)["filename"][0]).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                self._json({}, 404)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/upload/image":
                    outer.uploads.append(body)
                    return self._json({"name": "up.png", "subfolder": "", "type": "input"})
                graph = json.loads(body)["prompt"]
                if "bad" in json.dumps(graph):
                    return self._json({"error": "invalid", "node_errors": {"3": "bad"}}, 400)
                outer.queued.append(graph)
                self._json({"prompt_id": str(len(outer.queued) - 1), "node_errors": {}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def server():
    fake = FakeComfy()
    yield fake
    fake.server.shutdown()


@pytest.fixture
def run(tmp_path):
    cards = tmp_path / "run" / "cards"
    cards.mkdir(parents=True)
    (tmp_path / "run" / "keyframes").mkdir()
    (tmp_path / "run" / "keyframes" / "k1.png").write_bytes(b"png")
    for n, (status, seconds) in enumerate([("OK", 4.0), ("FAILED", 3.0), ("OK", 2.5)], 1):
        (cards / f"card_{n:03d}.json").write_text(json.dumps({
            "id": f"card_{n:03d}", "status": status, "title": f"卡 {n}", "duration_seconds": seconds, "aspect_ratio": "640:267",
            "evidence": [{"file": "keyframes/k1.png"}]}), encoding="utf-8")
        (cards / f"card_{n:03d}.prompt.txt").write_text(f"Action:\nA walks, take {n}.\n", encoding="utf-8")
    return tmp_path / "run"


def cfg(server, tmp_path, workflow=WORKFLOW, **over):
    path = tmp_path / "wf.json"
    path.write_text(json.dumps(workflow), encoding="utf-8")
    return ComfyConfig(api_base=server.url, workflow=str(path), **over)


def test_each_finished_card_is_queued_with_its_values_and_its_output_kept(server, run, tmp_path):
    said = []
    assert comfy.generate(run, cfg(server, tmp_path, seed=10), said.append, wait=0) == {"cards": 2, "made": 2, "failed": 0}
    first, third = server.queued
    assert first["1"]["inputs"] == {"text": "Action:\nA walks, take 1.", "clip": ["4", 0]}
    # A field that is only a placeholder keeps the value's type; the height follows the card's aspect ratio.
    assert first["2"]["inputs"] == {"width": 832, "height": 352, "length": 65} and first["3"]["inputs"]["seed"] == 11
    assert third["2"]["inputs"]["length"] == 41 and third["5"]["inputs"]["filename_prefix"] == "vpp/card_003"
    # The temporary preview is not an output.
    assert [p.name for p in sorted((run / "generated").rglob("*.*"))] == ["out_0.mp4", "out_1.mp4"]
    assert (run / "generated" / "card_003" / "out_1.mp4").read_bytes() == b"video out_1.mp4"
    page = reader.page(run, "v", "generated", "/run/v/")
    assert '<video controls loop preload="metadata" src="/run/v/generated/card_001/out_0.mp4">' in page
    # Nothing changed: nothing is made again. Another seed: everything is.
    comfy.generate(run, cfg(server, tmp_path, seed=10), said.append, wait=0)
    assert len(server.queued) == 2
    comfy.generate(run, cfg(server, tmp_path, seed=11), said.append, wait=0)
    assert len(server.queued) == 4


def test_a_start_frame_is_uploaded_when_the_workflow_asks_for_one(server, run, tmp_path):
    workflow = {**WORKFLOW, "6": {"class_type": "LoadImage", "inputs": {"image": "{{image}}"}}}
    comfy.generate(run, cfg(server, tmp_path, workflow), lambda _: None, wait=0)
    assert len(server.uploads) == 2 and b"png" in server.uploads[0] and server.queued[0]["6"]["inputs"]["image"] == "up.png"


def test_one_card_failing_is_recorded_and_the_rest_go_on(run, tmp_path):
    fake = FakeComfy(fail=lambda graph: "CUDA out of memory" if "take 1" in graph["1"]["inputs"]["text"] else None)
    try:
        assert comfy.generate(run, cfg(fake, tmp_path), lambda _: None, wait=0) == {"cards": 2, "made": 1, "failed": 1}
    finally:
        fake.server.shutdown()
    records = json.loads((run / comfy.FILE).read_text(encoding="utf-8"))["cards"]
    assert "CUDA out of memory" in records[0]["detail"] and records[1]["status"] == "OK"
    assert "沒有產出：ComfyUI 執行失敗：CUDA out of memory" in (run / comfy.PAGE).read_text(encoding="utf-8")


def test_what_cannot_work_is_said_before_anything_is_queued(server, run, tmp_path):
    with pytest.raises(comfy.ComfyError, match="comfyui.workflow"):
        comfy.generate(run, ComfyConfig(api_base=server.url))
    editor = tmp_path / "editor.json"
    editor.write_text(json.dumps({"nodes": [], "links": []}), encoding="utf-8")
    with pytest.raises(comfy.ComfyError, match=r"Export \(API\)"):
        comfy.generate(run, ComfyConfig(api_base=server.url, workflow=str(editor)))
    with pytest.raises(comfy.ComfyError, match="{{prompt}}"):
        comfy.generate(run, cfg(server, tmp_path, {"1": {"class_type": "X", "inputs": {"text": "a cat"}}}))
    with pytest.raises(comfy.ComfyError, match="連不上 ComfyUI"):
        comfy.generate(run, ComfyConfig(api_base="http://127.0.0.1:9", workflow=cfg(server, tmp_path).workflow))
    assert server.queued == [] and comfy.size("bad", 832) == (832, 464)
