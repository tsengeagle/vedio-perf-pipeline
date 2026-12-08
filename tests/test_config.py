import pytest
from pydantic import ValidationError

from vpp.config import PipelineConfig, fingerprint

BASE = {
    "llm": {"api_base": "http://localhost:11434/v1", "model": "m"},
    "prompt_mode": "MODE_LOCAL_RAW",
}


def make(**over):
    data = {**BASE, **over}
    return PipelineConfig.model_validate(data)


def test_defaults_are_valid():
    cfg = make()
    assert cfg.sampling.strategy == "two_pass"
    assert cfg.llm.max_frames_per_call > 0


def test_unknown_mode_rejected():
    with pytest.raises(ValidationError):
        make(prompt_mode="MODE_OTHER")


def test_unknown_key_rejected():
    with pytest.raises(ValidationError):
        make(samplng={})


def test_overlap_must_be_smaller_than_chunk():
    with pytest.raises(ValidationError):
        make(sampling={"chunk_seconds": 5, "overlap_seconds": 5})


@pytest.mark.parametrize("field", ["coarse_fps", "fine_fps", "chunk_seconds"])
def test_non_positive_sampling_rejected(field):
    with pytest.raises(ValidationError):
        make(sampling={field: 0})


def test_fine_fps_not_below_coarse():
    with pytest.raises(ValidationError):
        make(sampling={"coarse_fps": 2.0, "fine_fps": 1.0})


def test_fingerprint_ignores_secret_and_endpoint_timeout():
    a = make(llm={**BASE["llm"], "api_key": "k1", "timeout": 10})
    b = make(llm={**BASE["llm"], "api_key": "k2", "timeout": 99})
    assert fingerprint(a) == fingerprint(b)


def test_fingerprint_changes_with_mode_model_and_sampling():
    base = fingerprint(make())
    assert fingerprint(make(prompt_mode="MODE_CLOUD_SFW")) != base
    assert fingerprint(make(llm={**BASE["llm"], "model": "other"})) != base
    assert fingerprint(make(sampling={"fine_fps": 4.0})) != base


def test_fingerprint_includes_extra_inputs():
    cfg = make()
    assert fingerprint(cfg, prompt_sha="a") != fingerprint(cfg, prompt_sha="b")


def test_the_former_name_of_the_segment_unit_is_still_accepted():
    assert make(beats={"unit": "window"}).beats.unit == "segment"
    assert fingerprint(make(beats={"unit": "window"})) == fingerprint(make())
