"""A scripted OpenAI-compatible server for integration tests."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LABEL = re.compile(r"\[([FC]\d{4}) \| ([\d.]+)s\]")


def reply(content, finish="stop", **message):
    return 200, {
        "choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": content, **message}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
    }


def good_card(evidence="F0001", **over):
    card = {
        "title": "A 轉頭看向 B",
        "must_preserve": ["A 先轉頭，B 隨後抬眼"],
        "allowed_changes": ["服裝"],
        "design_choices": ["時間分配"],
        "suggested_strategy": "I2V",
        "duration_seconds": 5,
        "shot_size": "medium two-shot",
        "prompt": {k: f"English text for {k}." for k in [
            "character_definition", "spatial_arrangement", "initial_state", "action_reaction_sequence",
            "contact_mechanics", "temporal_sequence", "facial_performance_and_gaze", "camera_direction",
            "visual_style", "continuity_constraints", "final_state"]},
        "audio_post": [],
        "acceptance": [
            {"check": "A 先轉頭", "expected": "是", "time_range": "0-2s", "evidence": evidence},
            {"check": "B 抬眼", "expected": "是", "time_range": "2-4s", "evidence": ""},
            {"check": "接觸不中斷", "expected": "是", "time_range": "0-5s", "evidence": "F9999"},
        ],
        "failure_modes": ["左右互換"],
        "next_variable": "鏡頭距離",
    }
    card.update(over)
    return card


def default_behaviour(req):
    if req["kind"] == "probe":
        return reply('{"left": "Red", "right": "blue"}')
    if req["kind"] == "correct":
        said = req["user_text"].split("覆核者的更正：")[1].strip()
        return reply(json.dumps({"desc": f"改寫：{said}"}))
    if req["kind"] == "narrative":
        return reply("A 站在畫面左側，先轉頭看向 B；B 隨後抬眼回望。")
    if req["kind"] == "merge":
        return reply(json.dumps({"desc": "合併後的描述", "mood": "平靜", "initiator": "A", "tags": ["gaze"]}))
    if req["kind"] == "review":
        return reply(json.dumps({"spatial_issues": [], "temporal_issues": []}))
    if req["kind"] == "cards":
        evidence = re.search(r"- (F\d{4})", req["user_text"]).group(1)
        return reply(json.dumps(good_card(evidence)))
    if req["kind"] == "look":
        return reply(json.dumps({"gender": "女性" if "red shirt" in req["user_text"] else "看不出來", "top": "red shirt", "bottom": "沒有穿", "feet": "看不到", "extras": "", "hair": "short", "build": "slim"}))
    ids = req["frame_ids"]
    if req["kind"] == "cast":
        first = "還沒有已知的角色" in req["user_text"]
        return reply(json.dumps({"count": 2, "people": [
            {"appearance": "red shirt", "position": "前景，畫面左側", "frame": ids[0], "who": "新角色" if first else "A"},
            {"appearance": "blue shirt", "position": "背景，畫面右側", "frame": ids[-1], "who": "新角色" if first else "B"},
        ]}))
    if req["kind"] == "people":
        who = re.findall(r"^- ([A-H])（", req["user_text"].split("### 這個鏡頭中的人")[1], flags=re.M)
        return reply(json.dumps({
            "people": [{"who": w, "start_pose": "坐著", "end_pose": "站著" if i == 0 else "坐著", "moves": i == 0, "desc": f"{w} acts", "start_frame": ids[0], "end_frame": ids[-1],
                        "end_state": f"{w} at rest",
                        **({"face": f"{w} frowns", "limbs": f"{w} hands on knees", "skin": "看不出來", "outfit": "同登記"}
                           if "- face：" in req["user_text"] else {})} for i, w in enumerate(who)],
            "contact": "", "camera": "medium shot", "setting": "a room"}))
    if req["kind"] == "locate":
        return reply(json.dumps({"people": [{"who": "A", "box": [100, 200, 500, 900]}]}))
    if req["kind"] == "pass1":
        return reply(json.dumps({"intervals": [{"start_frame": ids[1], "end_frame": ids[1], "reason": "turn"}]}))
    obs = {
        "characters": [{"id": "A", "desc": "red shirt"}, {"id": "B", "desc": "blue shirt"}],
        "setting": "studio, soft light",
        "shot_cuts": [],
        "beats": [{
            "start_frame": ids[0], "end_frame": ids[min(2, len(ids) - 1)], "initiator": "a",
            "tags": ["gaze", "bogus"], "desc": f"beat in {ids[0]}", "camera": "medium shot",
            "keyframes": [{"frame": ids[0], "role": "before", "desc": "start"}],
        }],
        "summary": f"state after {ids[-1]}",
    }
    return reply("```json\n" + json.dumps(obs) + "\n```")


class FakeLLM:
    def __init__(self):
        self.requests = []
        self.models = ["fake"]
        self.script = []  # callables consumed in order; afterwards `behaviour` is used
        self.behaviour = default_behaviour
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                data = json.dumps({"data": [{"id": m} for m in owner.models]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                system = body["messages"][0]["content"]
                parts = body["messages"][1]["content"]
                texts = [p["text"] for p in parts if p["type"] == "text"]
                req = {
                    "kind": next((kind for kind, mark in [
                        ("probe", "vision test"), ("look", "外觀記錄員"), ("correct", "修訂員"), ("cast", "角色辨識員"), ("locate", "影格標示員"), ("people", "已經確認在場的人"), ("merge", "\"mood\""), ("cards", "character_definition"), ("review", "spatial_issues"),
                        ("pass1", "intervals"), ("narrative", "表演短文")] if mark in system), "observe"),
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
