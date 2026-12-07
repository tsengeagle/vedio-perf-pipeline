import json
import shutil

import pytest

from fake_llm import FakeLLM, reply
from test_pipeline import make_cfg
from vpp.cli import main

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def run_doctor(server, tmp_path, capsys, *args, **over):
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(make_cfg(server, **over).model_dump()), encoding="utf-8")
    code = main(["doctor", "--config", str(path), *args])
    return code, capsys.readouterr().out


def test_doctor_sends_a_real_image_and_passes(server, tmp_path, capsys):
    code, out = run_doctor(server, tmp_path, capsys)
    assert code == 0 and "[PASS] model test: sees images" in out
    probe = server.requests[0]
    assert probe["kind"] == "probe" and probe["images"] == 1
    assert probe["body"]["response_format"]["type"] == "json_schema"


def test_doctor_tells_you_to_switch_off_structured_output(server, tmp_path, capsys):
    def picky(req):
        if "response_format" in req["body"]:
            return 400, {"error": "response_format is not supported"}
        return reply('Sure! {"left": "red", "right": "blue"}')
    server.behaviour = picky
    code, out = run_doctor(server, tmp_path, capsys)
    assert code == 1 and 'set llm.response_format: "none"' in out
    assert len(server.requests) == 2  # a 400 is not retried; one fallback attempt


def test_doctor_detects_a_model_that_cannot_see(server, tmp_path, capsys):
    server.behaviour = lambda req: reply('{"left": "unknown", "right": "unknown"}')
    code, out = run_doctor(server, tmp_path, capsys)
    assert code == 1 and "may not support image input" in out


def test_doctor_reports_prose_answers_and_refusals(server, tmp_path, capsys):
    server.behaviour = lambda req: reply("I see two colours.")
    code, out = run_doctor(server, tmp_path, capsys)
    assert code == 1 and "did not answer with JSON: I see two colours." in out
    server.behaviour = lambda req: reply("", finish="content_filter")
    code, out = run_doctor(server, tmp_path, capsys)
    assert code == 1 and "BLOCKED" in out


def test_doctor_skips_the_model_test_when_asked_or_when_the_model_is_missing(server, tmp_path, capsys):
    code, out = run_doctor(server, tmp_path, capsys, "--skip-model-test")
    assert code == 0 and "model test" not in out and server.requests == []
    server.models = ["something-else"]
    code, out = run_doctor(server, tmp_path, capsys)
    assert code == 1 and "is not listed" in out and "model test" not in out and server.requests == []


def test_doctor_checks_the_text_model_too(server, tmp_path, capsys):
    code, out = run_doctor(server, tmp_path, capsys, cards={"llm": {"api_base": server.url, "model": "writer"}})
    assert code == 1 and "[FAIL] cards backend: reachable, but model 'writer' is not listed" in out
    code, out = run_doctor(server, tmp_path, capsys, review={"llm": {"api_base": server.url, "model": "judge"}})
    assert code == 1 and "[FAIL] review backend: reachable, but model 'judge' is not listed" in out
