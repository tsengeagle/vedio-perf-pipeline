import json
import os
import shutil

import pytest
import yaml

from test_corrections import review_file, server  # noqa: F401  (server is a fixture)
from test_pipeline import clip, go, make_cfg  # noqa: F401  (clip is a fixture)
from test_scenes import three_shots  # noqa: F401  (fixture)
from test_ui import ANNOTATION, ws  # noqa: F401  (ws is a fixture)
from vpp import history
from vpp.cli import main

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def test_each_run_of_a_step_is_kept_with_how_it_ended(tmp_path):
    with history.entry(tmp_path, "text", run="run-a", what="cards") as log:
        log.result.update(outcome="incomplete")
    with history.entry(tmp_path, "scan") as log:
        log.step("observe")    # the one command went on to the next step
        log.result.update(beats=3)
    with pytest.raises(ValueError):
        with history.entry(tmp_path, "text"):
            raise ValueError("no such model")
    history.note(tmp_path, "cast", run="run-a")
    found = history.read(tmp_path)
    assert set(found) == {"text", "observe", "cast"}
    newest, oldest = found["text"]
    assert (newest["outcome"], newest["detail"]) == ("error", "no such model")
    assert (oldest["outcome"], oldest["run"], oldest["what"]) == ("incomplete", "run-a", "cards")
    assert found["observe"][0]["outcome"] == "ok" and found["observe"][0]["beats"] == 3
    assert found["cast"][0]["ended"] is not None and "pid" not in found["cast"][0]


def test_a_run_without_an_end_is_running_while_its_process_is_there_and_interrupted_after(tmp_path):
    history.Entry(tmp_path, "observe")                       # this process: still at it
    lines = (tmp_path / history.FILE).read_text(encoding="utf-8").splitlines()
    gone = {**json.loads(lines[0]), "id": "gone", "pid": 2 ** 22 + 12345, "at": 1.0}
    (tmp_path / history.FILE).write_text("\n".join([json.dumps(gone), "not json", '{"event": "end"}', *lines]) + "\n", encoding="utf-8")
    running, interrupted = history.read(tmp_path)["observe"]
    assert running["outcome"] == "running" and interrupted["outcome"] == "interrupted"


def test_history_that_cannot_be_kept_does_not_stop_the_work_and_nothing_is_kept_while_paused(tmp_path):
    (tmp_path / "file").write_text("", encoding="utf-8")
    with history.entry(tmp_path / "file" / "below", "text") as log:   # cannot be a folder
        log.result["outcome"] = "ok"
    with history.entry(None, "text"):                                  # not a run directory
        pass
    with history.paused():
        history.note(tmp_path, "score")
    assert history.read(tmp_path) == {} and history.read(tmp_path / "nowhere") == {}
    assert history.root_of(tmp_path) is None


def test_the_commands_keep_what_they_did(clip, server, tmp_path):  # noqa: F811
    cfg = make_cfg(server)
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg.model_dump(mode="json")), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["run", str(clip), "--config", str(cfg_path), "--out", str(out)]) == 0
    (run_dir,) = out.glob("run-*")
    assert main(["cards", str(run_dir), "--config", str(cfg_path)]) == 0
    reviews = review_file(tmp_path / "reviews.yaml", run_dir, [("wrong", "A 坐著不動"), None])
    assert main(["text", str(run_dir), "--config", str(cfg_path), "--reviews", str(reviews)]) == 0
    assert main(["eval", "score", "--pred", str(run_dir / "observation.json"), "--out", str(tmp_path / "eval"),
                 "--reviews", str(reviews)]) == 0
    assert main(["gates", str(run_dir)]) == 0   # a look at what there is: not a run of a step
    found = history.read(out)
    assert set(found) == {"observe", "text", "score"}
    (observed,) = found["observe"]
    assert observed["outcome"] == "ok" and observed["run"] == run_dir.name and observed["beats"] == 2
    assert observed["segments"] == {"OK": 2} and observed["seconds"] >= 0
    assert [(h["what"], h["outcome"]) for h in found["text"]] == [("all", "ok"), ("cards", "ok")]
    assert found["text"][0]["dod"] is True and found["text"][0]["corrected"] == 1
    assert found["score"][0]["annotated"] is False and found["score"][0]["pending"] == 2
    # A command that fails is kept as that.
    assert main(["run", str(tmp_path / "nothing.mp4"), "--config", str(cfg_path), "--out", str(out)]) == 1
    assert history.read(out)["scan"][0]["outcome"] == "error"


@needs_ffmpeg
def test_a_run_that_stops_for_the_cast_review_is_a_run_of_the_scan(three_shots, server, tmp_path):  # noqa: F811
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(make_cfg(server, cast={"scan": True, "review": True}).model_dump()), encoding="utf-8")
    assert main(["run", str(three_shots), "--config", str(config), "--out", str(tmp_path / "out")]) == 3
    found = history.read(tmp_path / "out")
    assert set(found) == {"scan"} and found["scan"][0]["outcome"] == "review" and found["scan"][0]["run"].startswith("run-")


def test_the_interface_lists_the_history_of_each_step(ws, tmp_path):  # noqa: F811
    ws.detect("cuts", 0.9)
    ws.detect("cuts", 0.3)
    ws.save("annotate", "cuts", yaml.safe_dump(ANNOTATION, allow_unicode=True))
    found = ws.status(ws.entry("cuts"))["history"]
    assert [(h["threshold"], h["cuts"]) for h in found["detect"]] == [(0.3, 2), (0.9, 0)]   # newest first
    assert len(found["annotate"]) == 1 and found["annotate"][0]["outcome"] == "ok"
    # Saving the description review scores it too; that is part of the save, not a scoring of its own.
    run = tmp_path / "videos" / "cuts_output" / "run-abc"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{}", encoding="utf-8")
    beats = [{"start": 0.0, "end": 2.0, "initiator": None, "desc": "A 站著", "keyframes": []}]
    (run / "observation.json").write_text(json.dumps({"video": "cuts", "characters": [], "shots": [], "beats": beats}), encoding="utf-8")
    ws.page("review", "cuts")
    ws.save("review", "cuts", ws.reviews(ws.entry("cuts")).read_text(encoding="utf-8"))
    found = ws.status(ws.entry("cuts"))["history"]
    assert found["review"][0]["run"] == "run-abc" and "score" not in found
