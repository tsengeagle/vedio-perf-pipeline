"""Golden set: hand-written annotations the pipeline output is scored against."""
from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

Tag = Literal["gaze", "expression", "posture", "contact"]
_LABELS = "ABCDEFGH"


class GoldenError(ValueError):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Beat(_Strict):
    start: float = Field(ge=0)
    end: float
    initiator: Optional[str] = None
    tags: list[Tag] = []
    note: str = ""

    @model_validator(mode="after")
    def _check(self) -> "Beat":
        if self.end <= self.start:
            raise ValueError(f"beat end ({self.end}) must be after start ({self.start})")
        return self


class Annotation(_Strict):
    video: str = Field(min_length=1)
    characters: int = Field(2, ge=1, le=len(_LABELS))
    shots: list[float] = []
    # Detected candidates a person said are not cuts: kept so that they are not asked about again.
    not_cuts: list[float] = []
    # Empty while only the cuts are confirmed: beats are marked after the cast review, and such a file scores nothing.
    beats: list[Beat] = []

    @model_validator(mode="after")
    def _check(self) -> "Annotation":
        for name, times in (("shots", self.shots), ("not_cuts", self.not_cuts)):
            if any(s <= 0 for s in times) or times != sorted(set(times)):
                raise ValueError(f"{name} must be positive, ascending and unique")
        if set(self.shots) & set(self.not_cuts):
            raise ValueError("a time cannot be both in shots and in not_cuts")
        allowed = set(_LABELS[: self.characters])
        for beat in self.beats:
            if beat.initiator is not None and beat.initiator not in allowed:
                raise ValueError(f"initiator '{beat.initiator}' not in {sorted(allowed)}")
        return self


class VideoEntry(_Strict):
    id: str = Field(min_length=1)
    path: Optional[str] = None
    url: Optional[str] = None
    sha256: Optional[str] = Field(None, pattern=r"^[0-9a-f]{64}$")
    source: str = Field(min_length=1)  # where it came from / licence

    @model_validator(mode="after")
    def _check(self) -> "VideoEntry":
        if (self.path is None) == (self.url is None):
            raise ValueError(f"video '{self.id}' needs exactly one of path / url")
        return self


class Manifest(_Strict):
    videos: list[VideoEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> "Manifest":
        ids = [v.id for v in self.videos]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate video id in manifest")
        return self


def _load(path: Path, model):
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        return model.model_validate(data)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise GoldenError(f"{path}: {exc}") from exc


def load_annotation(path: Path) -> Annotation:
    return _load(path, Annotation)


def load_manifest(path: Path) -> Manifest:
    return _load(path, Manifest)


def check_against_duration(ann: Annotation, duration: float) -> list[str]:
    problems = [f"shot at {s}s is beyond the video ({duration:.2f}s)" for s in ann.shots if s >= duration]
    problems += [
        f"beat {b.start}-{b.end}s ends beyond the video ({duration:.2f}s)"
        for b in ann.beats
        if b.end > duration
    ]
    return problems
