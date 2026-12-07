"""A scripted OpenAI-compatible server for integration tests."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LABEL = re.compile(r"\[(F\d{4}) \| ([\d.]+)s\]")


def reply(content, finish="stop", **message):
    return 200, {
        "choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": content, **message}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
    }


def default_behaviour(req):
    ids = req["frame_ids"]
    if req["kind"] == "pass1":
        return reply(json.dumps({"intervals": [{"start_frame": ids[1], "end_frame": ids[1], "reason": "turn"}]}))
    obs = {
        "characters": [{"id": "A", "desc": "red shirt"}, {"id": "B", "desc": "blue shirt"}],
        "shot_cuts": [],
        "beats": [{
            "start_frame": ids[0], "end_frame": ids[min(2, len(ids) - 1)], "initiator": "a",
            "tags": ["gaze", "bogus"], "desc": f"beat in {ids[0]}",
            "keyframes": [{"frame": ids[0], "role": "before", "desc": "start"}],
        }],
        "summary": f"state after {ids[-1]}",
    }
    return reply("```json\n" + json.dumps(obs) + "\n```")


class FakeLLM:
    def __init__(self):
        self.requests = []
        self.script = []  # callables consumed in order; afterwards `behaviour` is used
        self.behaviour = default_behaviour
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                system = body["messages"][0]["content"]
                parts = body["messages"][1]["content"]
                texts = [p["text"] for p in parts if p["type"] == "text"]
                req = {
                    "kind": "pass1" if "intervals" in system else "observe",
                    "system": system,
                    "user_text": texts[0],
                    "frame_ids": [m.group(1) for t in texts[1:] for m in [LABEL.search(t)] if m],
                    "images": sum(p["type"] == "image_url" for p in parts),
                    "body": body,
                }
                owner.requests.append(req)
                handler = owner.script.pop(0) if owner.script else owner.behaviour
                status, payload = handler(req)
                data = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
