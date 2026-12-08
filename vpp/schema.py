"""Shapes the model must return. Lenient on extras, strict on what the pipeline relies on."""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, field_validator

TAGS = {"gaze", "expression", "posture", "contact"}


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Character(_Lenient):
    id: str
    desc: str = ""


class ObservedBeat(_Lenient):
    start_frame: str
    end_frame: Optional[str] = None
    initiator: Optional[str] = None
    tags: list[str] = []
    desc: str = ""
    camera: str = ""
    keyframes: list[Any] = []  # validated separately so one bad entry does not sink the beat
    # Who moves in this beat, when the segment was observed person by person (empty: everyone holds still).
    movers: Optional[list[str]] = None
    # The same observation kept person by person ({who, moves, desc}), for the merge to read each one's course.
    people: Optional[list[dict]] = None

    @field_validator("tags", mode="before")
    @classmethod
    def _known_tags(cls, value: Any) -> list[str]:
        return [t for t in value if t in TAGS] if isinstance(value, list) else []

    @field_validator("initiator", mode="before")
    @classmethod
    def _label(cls, value: Any) -> Optional[str]:
        return value.strip().upper() if isinstance(value, str) and value.strip() else None


class Observation(_Lenient):
    characters: list[Character] = []
    setting: str = ""
    shot_cuts: list[str] = []
    beats: list[ObservedBeat] = []
    summary: str = ""


class CoarseInterval(_Lenient):
    start_frame: str
    end_frame: str
    reason: str = ""


class CoarseScan(_Lenient):
    intervals: list[CoarseInterval]
