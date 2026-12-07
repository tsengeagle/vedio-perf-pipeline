import json
import shutil

import pytest
from pydantic import ValidationError

from fake_llm import FakeLLM, good_card, reply
from test_pipeline import clip, go, load, make_cfg  # noqa: F401  (clip is a fixture)
from vpp import cards
from vpp.cli import main
from vpp.config import fingerprint

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def make(run_dir, cfg):
    return cards.generate(run_dir, cfg, log=lambda _: None, backoff=0)


def card_requests(server):
    return [r for r in server.requests if r["kind"] == "cards"]


def test_card_schema_rejects_dependent_or_non_english_prompts():
    cards.Card.model_validate(good_card())
    for key, text in [
        ("initial_state", "Same as the previous shot."),
        ("final_state", "A 看向 B"),
        ("visual_style", "  "),
    ]:
        bad = good_card()
        bad["prompt"][key] = text
        with pytest.raises(ValidationError):
            cards.Card.model_validate(bad)
    with pytest.raises(ValidationError):
        cards.Card.model_validate(good_card(acceptance=good_card()["acceptance"][:2]))
    with pytest.raises(ValidationError):
        cards.Card.model_validate(good_card(suggested_strategy="V2V"))


@pytest.mark.parametrize("mode", ["MODE_CLOUD_SFW", "MODE_LOCAL_RAW"])
def test_card_prompt_says_what_to_write_when_a_beat_has_no_contact(mode):
    # The schema rejects empty sections, so the model must be told that a beat without
    # contact still needs a Contact Mechanics section; a real 7B model left it empty otherwise.
    system = cards.load_card_prompt(mode)
    assert "不得留空字串" in system
    assert "沒有肢體接觸時，contact_mechanics" in system and "No physical contact" in system
    bad = good_card()
    bad["prompt"]["contact_mechanics"] = ""
    with pytest.raises(ValidationError, match="contact_mechanics is empty"):
        cards.Card.model_validate(bad)


def test_cards_config_does_not_change_the_observation_fingerprint(server):
    a = make_cfg(server)
    b = make_cfg(server, cards={"llm": {"api_base": server.url, "model": "writer"}})
    assert fingerprint(a) == fingerprint(b)


def test_cards_are_standalone_and_traceable(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server, cards={"llm": {"api_base": server.url, "model": "writer"}})
    run_dir, _ = go(clip, cfg, tmp_path)
    health = make(run_dir, cfg)
    assert health == {"cards_total": 2, "cards_by_status": {"OK": 2}, "complete": True,
                      "answer_retries": 0, "dropped_evidence_references": 2, "llm_calls": 2}

    reqs = card_requests(server)
    assert all(r["images"] == 0 and r["body"]["model"] == "writer" for r in reqs)
    assert "MODE_CLOUD_SFW" in reqs[0]["system"] and "SFW 改拍" in reqs[0]["system"]
    assert "前一個節拍" not in reqs[0]["user_text"] and "beat in F0001" in reqs[1]["user_text"]
    assert "畫幅：4:3" in reqs[0]["user_text"] and "studio, soft light" in reqs[0]["user_text"]
    assert "攝影：medium shot" in reqs[0]["user_text"]

    prompt = (run_dir / "cards" / "card_002.prompt.txt").read_text(encoding="utf-8")
    assert prompt.startswith("Character Definition:\n") and "Final State:\n" in prompt
    assert prompt.count(":\n") == 11

    record = load(run_dir, "cards/card_002.json")
    assert (record["source_start"], record["source_end"], record["aspect_ratio"]) == (3.0, 5.0, "4:3")
    # Evidence the beat does not have is removed, real evidence is kept.
    assert [a["evidence"] for a in record["acceptance"]] == ["F0005", "", ""]
    md = (run_dir / "cards" / "card_002.md").read_text(encoding="utf-8")
    assert "待驗證" in md and "](../keyframes/F0005_0003.00s.png)" in md and "```text" in md
    index = (run_dir / "cards" / "index.md").read_text(encoding="utf-8")
    assert "建議最先測試" in index and "card_001.md" in index


def test_cards_resume_and_regenerate_only_when_inputs_change(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    make(run_dir, cfg)
    assert make(run_dir, cfg)["llm_calls"] == 0
    other = make_cfg(server, cards={"llm": {"api_base": server.url, "model": "writer"}})
    assert go(clip, other, tmp_path)[0] == run_dir  # observations are reused
    assert make(run_dir, other)["llm_calls"] == 2


def test_invalid_card_is_retried_then_reported(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    chinese = good_card()
    chinese["prompt"]["initial_state"] = "A 站在左邊"
    bad = lambda req: reply(json.dumps(chinese))  # noqa: E731
    server.script = [bad]
    health = make(run_dir, cfg)
    assert health["complete"] and health["answer_retries"] == 1

    server.script = [bad, bad, bad]
    other = make_cfg(server, cards={"llm": {"api_base": server.url, "model": "w2"}})
    health = make(run_dir, other)
    assert health["cards_by_status"] == {"INVALID": 1, "OK": 1} and not health["complete"]
    assert "not in English" in load(run_dir, "cards/card_001.json")["detail"]
    assert not (run_dir / "cards" / "card_001.prompt.txt").exists()  # no stale prompt left behind
    assert "未產出的卡" in (run_dir / "cards" / "index.md").read_text(encoding="utf-8")


def test_refused_card_is_blocked(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    server.script = [lambda req: reply("", finish="content_filter")]
    health = make(run_dir, cfg)
    assert health["cards_by_status"] == {"BLOCKED": 1, "OK": 1} and health["llm_calls"] == 2


def test_cards_require_a_finished_run_in_the_same_mode(clip, server, tmp_path):  # noqa: F811
    with pytest.raises(ValueError, match="not a finished run"):
        make(tmp_path / "nope", make_cfg(server))
    run_dir, _ = go(clip, make_cfg(server), tmp_path)
    with pytest.raises(ValueError, match="MODE_CLOUD_SFW"):
        make(run_dir, make_cfg(server, prompt_mode="MODE_LOCAL_RAW"))


def test_cli_run_with_cards_and_cards_command(clip, server, tmp_path):  # noqa: F811
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(json.dumps(make_cfg(server).model_dump()), encoding="utf-8")
    assert main(["run", str(clip), "--config", str(cfg_path), "--out", str(tmp_path / "o"), "--cards"]) == 0
    run_dir = next((tmp_path / "o").iterdir())
    assert (run_dir / "cards" / "card_001.prompt.txt").is_file()
    calls = len(server.requests)
    assert main(["cards", str(run_dir), "--config", str(cfg_path)]) == 0
    assert len(server.requests) == calls
    assert main(["cards", str(tmp_path / "missing"), "--config", str(cfg_path)]) == 1
