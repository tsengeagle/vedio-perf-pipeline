"""Speech transcription via faster-whisper (optional dependency, imported lazily)."""
from __future__ import annotations

from pathlib import Path

from .config import AudioConfig


class AudioUnavailable(RuntimeError):
    pass


def transcribe(wav: Path, cfg: AudioConfig) -> list[tuple[float, float, str]]:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise AudioUnavailable(
            "audio.enabled is true but faster-whisper is not installed "
            "(pip install 'vpp[audio]', or set audio.enabled: false)"
        ) from exc
    model = WhisperModel(cfg.model_size, device=cfg.device, compute_type=cfg.compute_type)
    segments, _ = model.transcribe(
        str(wav),
        language=cfg.language or None,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=False,
        no_speech_threshold=0.6,
    )
    return [(seg.start, seg.end, seg.text) for seg in segments]
