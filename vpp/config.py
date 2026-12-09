"""Validated pipeline configuration and the fingerprint used to key checkpoints."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PromptMode = Literal["MODE_CLOUD_SFW", "MODE_LOCAL_RAW"]

# Fields that do not change what the model is asked or what it sees.
# The card stage is keyed separately, so changing it never invalidates observations.
_FINGERPRINT_EXCLUDE = {"llm": {"api_key", "timeout", "max_retries"}, "cards": True, "review": True, "beats": True,
                        "cast": True, "observe": True, "pose": True, "comfyui": True, "camera": True}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LLMConfig(_Strict):
    api_base: str
    api_key: str = "local-no-key-needed"
    model: str
    temperature: float = Field(0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(4096, gt=0)
    timeout: float = Field(300, gt=0)
    # Hard cap on images per request; the only backend-specific sizing knob.
    max_frames_per_call: int = Field(16, gt=0)
    # Retries for transport errors, and separately for unparseable answers.
    max_retries: int = Field(2, ge=0)
    # Set to "none" if the backend rejects structured output requests.
    response_format: Literal["json_schema", "json_object", "none"] = "json_schema"


class SamplingConfig(_Strict):
    strategy: Literal["fixed", "two_pass"] = "two_pass"
    coarse_fps: float = Field(0.5, gt=0)
    fine_fps: float = Field(2.0, gt=0)
    chunk_seconds: float = Field(25.0, gt=0)
    overlap_seconds: float = Field(2.0, ge=0)
    vlm_image_max_width: int = Field(768, gt=0)
    # Cuts come from ffmpeg's scene score instead of the model. Raise the threshold if it over-detects.
    scene_detection: bool = True
    scene_threshold: float = Field(0.3, gt=0, lt=1)

    @model_validator(mode="after")
    def _check(self) -> "SamplingConfig":
        if self.overlap_seconds >= self.chunk_seconds:
            raise ValueError("overlap_seconds must be smaller than chunk_seconds")
        if self.fine_fps < self.coarse_fps:
            raise ValueError("fine_fps must not be lower than coarse_fps")
        return self


class AudioConfig(_Strict):
    enabled: bool = True
    model_size: str = "large-v3-turbo"
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    compute_type: str = "int8"
    language: Optional[str] = None
    min_pause_seconds: float = Field(1.0, gt=0)
    # Energy-based sound/silence timeline. Independent of transcription; needs only ffmpeg.
    sound_activity: bool = True
    silence_db: float = Field(-35.0, lt=0)
    min_silence_seconds: float = Field(0.5, gt=0)


class CardsConfig(_Strict):
    # Text-only stage; set this to use a different (e.g. stronger text) model than the VLM.
    llm: Optional[LLMConfig] = None


class ReviewConfig(_Strict):
    # The consistency review behind G4 and G5; set this to have a different model check the observation.
    llm: Optional[LLMConfig] = None
    # Also show the reviewer each beat's evidence frames and ask whether the text matches them.
    # Needs a model that reads images.
    frames: bool = False


class BeatsConfig(_Strict):
    # "segment": one beat per observation segment, as the model reported them.
    # "phase": consecutive segment beats of a shot whose descriptions stay alike are merged into one beat.
    unit: Literal["segment", "phase"] = "segment"

    @field_validator("unit", mode="before")
    @classmethod
    def _former_name(cls, value):
        return "segment" if value == "window" else value  # what a segment was called before the rename
    # Two neighbouring descriptions belong to the same phase when they share at least this much text (0 to 1).
    similarity: float = Field(0.5, ge=0, le=1)
    # A merged phase may not run longer than this; a longer stretch of the same action is split.
    max_seconds: float = Field(15.0, gt=0)


class CastConfig(_Strict):
    # Before observing, go through the video shot by shot and settle who is who. Later stages are then
    # told who is in each shot. One model call per shot.
    scan: bool = True
    # After the scan, one more call per character: what they wear and look like, field by field (gender, top, bottom,
    # feet, extras, hair, build). Shown on the review page to be corrected, and told to the observation.
    look: bool = False
    # Frames shown per shot; never more than llm.max_frames_per_call.
    frames_per_shot: int = Field(4, gt=0)
    # Stop after the scan and wait for a person to check it on the review page (cast_review.html in the
    # run directory). Running the same command again after saving goes on with the confirmed cast.
    # On by default: a wrong name turns a whole shot around, and a person sees it at a glance.
    # Turn it off for unattended runs; they then go on with whatever the model said.
    review: bool = True
    # For the review page, also ask where each character is in every sampled frame and draw the boxes.
    # One more call per frame; nothing after the review uses them.
    boxes: bool = True


class CameraConfig(_Strict):
    # With the cuts, measure what the camera does in each shot (pan, tilt, push-in or zoom, hand-held) from how
    # the background moves. No model is asked. The observation is told, and the cards carry it.
    # Needs `pip install -e ".[camera]"` (OpenCV); without it the run says so and goes on without.
    enabled: bool = True
    fps: float = Field(4.0, gt=0)


class ObserveConfig(_Strict):
    # With the people of a shot known from the cast scan, ask what each of them does, one entry per
    # person, and work out who moved first from the frames they name. Without a settled cast for a
    # shot the segment is observed the old way, everything in one description.
    per_person: bool = False
    # With per_person: ask four more things of each person (expression, where hands and feet are, muscle and
    # skin, how the clothing differs from what is on record). Kept apart from the description, as details of the beat.
    # Roughly doubles what the model writes for each person.
    details: bool = False


class PoseConfig(_Strict):
    # Beside the cast scan, measure everyone's joints several times a second with a pose model (RTMO, on the
    # CPU). The cast review page draws them on the frames; the observation is told what was measured.
    # Needs `pip install -e ".[pose]"` and the model file; without them the run says so and goes on without.
    enabled: bool = False
    model: str = "~/.vpp/models/rtmo-s/end2end.onnx"
    fps: float = Field(4.0, gt=0)
    # How sure the model must be of a person, and of a joint, for it to be used.
    person: float = Field(0.45, gt=0, lt=1)
    joint: float = Field(0.5, gt=0, lt=1)


class ComfyConfig(_Strict):
    # After the cards: hand each one to a ComfyUI server, which makes a picture or a video from it.
    api_base: str = "http://127.0.0.1:8188"
    # A workflow exported from ComfyUI in API format, with {{prompt}} where the positive prompt goes.
    # Which model it uses and whether it makes a still or a video is all in that file. See the README.
    workflow: Optional[str] = None
    # Width of what is made; the height follows the card's aspect ratio. Both are rounded to multiples of 16.
    width: int = Field(832, ge=64)
    # Frames a second of the video model, for {{frames}}.
    fps: float = Field(16.0, gt=0)
    # Card n is made with seed + n: the same card comes out the same until this is changed.
    seed: int = Field(0, ge=0)
    # How long one card may take before it is given up, in seconds.
    timeout: float = Field(3600, gt=0)


class PipelineConfig(_Strict):
    llm: LLMConfig
    prompt_mode: PromptMode
    sampling: SamplingConfig = SamplingConfig()
    audio: AudioConfig = AudioConfig()
    cards: CardsConfig = CardsConfig()
    review: ReviewConfig = ReviewConfig()
    beats: BeatsConfig = BeatsConfig()
    cast: CastConfig = CastConfig()
    observe: ObserveConfig = ObserveConfig()
    pose: PoseConfig = PoseConfig()
    camera: CameraConfig = CameraConfig()
    comfyui: ComfyConfig = ComfyConfig()


def load_config(path: str | Path) -> PipelineConfig:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return PipelineConfig.model_validate(data)


def fingerprint(cfg: PipelineConfig, **extra: str) -> str:
    """Hash of everything that affects model input/output.

    `extra` carries inputs that live outside the config, e.g. the source
    video hash and the prompt file hash.
    """
    payload = {"config": cfg.model_dump(exclude=_FINGERPRINT_EXCLUDE), "extra": extra}
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
