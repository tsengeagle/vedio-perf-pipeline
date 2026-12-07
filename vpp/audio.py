"""Speech transcription via faster-whisper (optional dependency, imported lazily)."""
from __future__ import annotations

from pathlib import Path

from .config import AudioConfig


class AudioUnavailable(RuntimeError):
    pass


def load_pcm(wav: Path):
    """Samples of a 16 kHz mono 16-bit WAV as float32 in [-1, 1].

    Handing faster-whisper the samples keeps its own decoder (PyAV) out of the picture;
    releases of the two have disagreed about the decoder's arguments.
    """
    import wave

    import numpy as np

    with wave.open(str(wav), "rb") as handle:
        if (handle.getframerate(), handle.getnchannels(), handle.getsampwidth()) != (16000, 1, 2):
            raise AudioUnavailable(f"{wav} is not 16 kHz mono 16-bit PCM")
        data = handle.readframes(handle.getnframes())
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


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
        load_pcm(wav),
        language=cfg.language or None,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=False,
        no_speech_threshold=0.6,
    )
    return [(seg.start, seg.end, seg.text) for seg in segments]
