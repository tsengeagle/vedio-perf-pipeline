import shutil

import pytest

from fake_llm import FakeLLM
from test_pipeline import clip, go, load, make_cfg  # noqa: F401  (clip is a fixture)
from vpp import cards, corrections, humanreview, textstages
from vpp.cli import main

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture
def server():
    fake = FakeLLM()
    yield fake
    fake.close()


def review_file(path, run_dir, verdicts):
    """A review of the run's descriptions: (verdict, comment) per beat, in order; None leaves a beat unjudged."""
    observation = load(run_dir, "observation.json")
    entries = []
    for beat, answer in zip(observation["beats"], verdicts):
        if answer is None:
            continue
        verdict, comment = answer
        entries.append(humanreview.Entry(key=f"k{len(entries)}", gold_start=beat["start"], pred_start=beat["start"],
                                         pred_desc=beat["desc"], verdict=verdict, comment=comment))
    humanreview.save(path, humanreview.ReviewFile(video=observation["video"], entries=entries))
    return path


def quiet(_):
    pass


def test_a_corrected_description_is_what_the_cards_and_narrative_are_written_from(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    original = [b["desc"] for b in load(run_dir, "observation.json")["beats"]]
    reviews = review_file(tmp_path / "reviews.yaml", run_dir, [("wrong", "A 從右側走入"), ("correct", "")])

    result = corrections.update(run_dir, reviews, cfg, quiet, 0)
    assert [r["status"] for r in result["beats"]] == ["OK", "CONFIRMED"]
    asked = [r for r in server.requests if r["kind"] == "correct"]
    assert len(asked) == 1 and original[0] in asked[0]["user_text"] and "判定：wrong" in asked[0]["user_text"]
    # The observation stays what the model wrote: it is what was scored and reviewed.
    assert [b["desc"] for b in load(run_dir, "observation.json")["beats"]] == original

    cards.generate(run_dir, cfg, quiet, 0)
    first, second = [r for r in server.requests if r["kind"] == "cards"]
    assert "描述：改寫：A 從右側走入" in first["user_text"] and original[0] not in first["user_text"]
    assert "已由看過影片的人更正" in first["user_text"] and "已由看過影片的人更正" not in second["user_text"]
    assert corrections.KEYFRAME_NOTE in first["user_text"]     # what the model said of the frames is not passed on
    assert "前一個節拍" in second["user_text"] and "改寫：A 從右側走入" in second["user_text"]
    assert "描述已依人工覆核的更正改寫" in (run_dir / "cards" / "card_001.md").read_text(encoding="utf-8")
    assert "判定為正確" in (run_dir / "cards" / "card_002.md").read_text(encoding="utf-8")

    textstages.narrative(run_dir, cfg, quiet, 0)
    told = [r for r in server.requests if r["kind"] == "narrative"][0]["user_text"]
    assert "改寫：A 從右側走入" in told and original[0] not in told
    page = (run_dir / "corrections.md").read_text(encoding="utf-8")
    assert original[0] in page and "A 從右側走入" in page and "已改寫" in page
    assert corrections.summary(run_dir) == {"digest": result["digest"], "corrected": 1, "confirmed": 1, "uncorrected": 0}


def test_only_a_changed_review_is_asked_about_again(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    reviews = review_file(tmp_path / "reviews.yaml", run_dir, [("partial", "A 沒有抬手"), ("wrong", "")])
    first = corrections.update(run_dir, reviews, cfg, quiet, 0)
    # Judged wrong with nothing said about what is right: left as it is, and said so.
    assert [r["status"] for r in first["beats"]] == ["OK", "UNCORRECTED"]
    cards.generate(run_dir, cfg, quiet, 0)
    assert "沒有可用的更正" in (run_dir / "cards" / "card_002.md").read_text(encoding="utf-8")
    calls = len(server.requests)
    assert corrections.update(run_dir, reviews, cfg, quiet, 0)["digest"] == first["digest"] and len(server.requests) == calls
    review_file(reviews, run_dir, [("partial", "A 沒有抬手，C 沒有移動"), ("wrong", "")])
    again = corrections.update(run_dir, reviews, cfg, quiet, 0)
    assert again["digest"] != first["digest"] and len(server.requests) == calls + 1
    assert again["beats"][0]["corrected"] == "改寫：A 沒有抬手，C 沒有移動"


def test_a_review_shown_under_the_annotations_labels_is_put_back_into_the_runs(tmp_path):
    observation = {"video": "v", "beats": [{"start": 1.0, "end": 2.0, "desc": "A 看向 B", "keyframes": []}]}
    entry = humanreview.Entry(key="k", gold_start=1.0, pred_start=1.0, pred_desc="B 看向 A", verdict="wrong",
                              comment="B 沒有看 A，是 A 先動")
    (found,) = corrections.matches(observation, humanreview.ReviewFile(video="v", entries=[entry]))
    assert found["comment"] == "A 沒有看 B，是 B 先動" and found["original"] == "A 看向 B"
    # A description of another run (other text, or another time) is not this observation's.
    other = entry.model_copy(update={"pred_desc": "B 走向 A"})
    assert corrections.matches(observation, humanreview.ReviewFile(video="v", entries=[other])) == []


def test_a_correction_of_an_earlier_observation_is_not_applied(tmp_path):
    record = {"beat": 1, "original": "舊的描述", "status": "OK", "corrected": "更正", "verdict": "wrong", "comment": "x"}
    (tmp_path / corrections.FILE).write_text(__import__("json").dumps({"digest": "d", "beats": [record]}), encoding="utf-8")
    observation = {"beats": [{"start": 0, "end": 1, "desc": "新的描述", "keyframes": []}]}
    assert corrections.overlay(tmp_path, observation)["beats"][0]["desc"] == "新的描述"


def test_the_text_command_uses_the_review_it_is_given(clip, server, tmp_path):  # noqa: F811
    cfg_path = tmp_path / "config.yaml"
    cfg = make_cfg(server)
    run_dir, _ = go(clip, cfg, tmp_path)
    import yaml
    cfg_path.write_text(yaml.safe_dump(cfg.model_dump(mode="json")), encoding="utf-8")
    reviews = review_file(tmp_path / "reviews.yaml", run_dir, [("wrong", "A 坐著不動"), None])
    # What was written from the corrected descriptions is held against them, not against the model's own:
    # the cards, the narrative and the review are of this observation, and the DoD is met.
    assert main(["text", str(run_dir), "--config", str(cfg_path), "--reviews", str(reviews)]) == 0
    assert "改寫：A 坐著不動" in [r for r in server.requests if r["kind"] == "cards"][0]["user_text"]
    assert (run_dir / "narrative.md").is_file() and (run_dir / "gates.md").is_file()
    gates = load(run_dir, "gates.json")
    assert gates["dod"] is True and {g["status"] for g in gates["gates"]} == {"PASS"}
    # Another correction after that: what was written is of the earlier one until it is written again.
    review_file(reviews, run_dir, [("wrong", "A 站起來"), None])
    corrections.update(run_dir, reviews, cfg)
    assert main(["gates", str(run_dir)]) == 2
    assert main(["text", str(run_dir), "--config", str(cfg_path), "--reviews", str(reviews)]) == 0
