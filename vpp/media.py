"""ffmpeg / ffprobe wrappers. No shell, list arguments only, so it behaves the same on Windows, macOS and Linux."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Optional

_INSTALL_HINT = {
    "win32": "winget install Gyan.FFmpeg",
    "darwin": "brew install ffmpeg",
}


class MediaError(RuntimeError):
    pass


class ToolNotFound(MediaError):
    pass


@dataclass(frozen=True)
class VideoInfo:
    duration: float
    width: int
    height: int
    fps: Optional[float]
    video_codec: str
    has_audio: bool


def find_tool(name: str, override: Optional[str] = None) -> str:
    found = shutil.which(override or name)
    if not found:
        hint = _INSTALL_HINT.get(sys.platform, "install ffmpeg with your package manager")
        raise ToolNotFound(f"'{override or name}' not found on PATH ({hint})")
    return found


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, check=True, capture_output=True, stdin=subprocess.DEVNULL)
    except subprocess.CalledProcessError as exc:
        tail = exc.stderr.decode("utf-8", "replace").strip()[-500:]
        raise MediaError(f"{Path(cmd[0]).name} failed: {tail}") from exc


def probe(video: Path) -> VideoInfo:
    video = Path(video)
    if not video.is_file():
        raise MediaError(f"video not found: {video}")
    out = _run([
        find_tool("ffprobe"), "-v", "error", "-of", "json",
        "-show_format", "-show_streams", str(video),
    ]).stdout
    data = json.loads(out.decode("utf-8"))
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v is None:
        raise MediaError(f"no video stream in {video}")
    try:
        duration = float(data["format"]["duration"])
    except (KeyError, ValueError) as exc:
        raise MediaError(f"cannot determine duration of {video}") from exc
    fps = None
    rate = v.get("avg_frame_rate") or ""
    try:
        fps = float(Fraction(rate)) or None
    except (ValueError, ZeroDivisionError):
        pass
    return VideoInfo(
        duration=duration,
        width=int(v["width"]),
        height=int(v["height"]),
        fps=fps,
        video_codec=v.get("codec_name", "unknown"),
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
    )


# A seek this close to the end may land after the last decodable frame.
_TAIL_SECONDS = 1.0


def _grab(video: Path, ts: float, out: Path, extra: list[str], duration: float) -> bool:
    """Write the frame at `ts`. False means the video has no frame there.

    Seeking past the last frame is reported differently across ffmpeg
    versions (exit 0 with no file, or a non-zero exit), so a failure in the
    tail of the file is treated as "no frame"; anywhere else it is an error.
    """
    out.unlink(missing_ok=True)
    if ts < 0 or ts >= duration:
        return False
    try:
        _run([
            find_tool("ffmpeg"), "-v", "error", "-y", "-ss", f"{ts:.3f}", "-i", str(video),
            "-frames:v", "1", *extra, str(out),
        ])
    except MediaError:
        out.unlink(missing_ok=True)
        if ts >= duration - _TAIL_SECONDS:
            return False
        raise
    return out.is_file() and out.stat().st_size > 0


def extract_frames(video: Path, out_dir: Path, frames: dict[str, float], max_width: int) -> dict[str, Path]:
    """One downscaled JPEG per frame ID, taken at exactly that ID's timestamp.

    The directory is emptied first, so it only ever holds this request's frames.
    Timestamps that yield no image (past the end) are omitted from the result.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.jpg"):
        stale.unlink()
    scale = ["-vf", f"scale='min({max_width},iw)':-2", "-q:v", "3"]
    duration = probe(video).duration
    result: dict[str, Path] = {}
    for fid, ts in frames.items():
        path = out_dir / f"{fid}.jpg"
        if _grab(Path(video), ts, path, scale, duration):
            result[fid] = path
    return result


def extract_png(video: Path, ts: float, out: Path) -> Path:
    """Full-resolution evidence frame. Raises if nothing was written."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if not _grab(Path(video), ts, out, [], probe(video).duration):
        raise MediaError(f"no frame at {ts:.3f}s in {video}")
    return out


def downscale(image: Path, out: Path, max_width: int) -> Path:
    """Downscaled JPEG copy of a still image."""
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([
        find_tool("ffmpeg"), "-v", "error", "-y", "-i", str(image),
        "-frames:v", "1", "-vf", f"scale='min({max_width},iw)':-2", "-q:v", "3", str(out),
    ])
    return out


def extract_wav(video: Path, out: Path) -> Path:
    if not probe(video).has_audio:
        raise MediaError(f"no audio stream in {video}")
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([
        find_tool("ffmpeg"), "-v", "error", "-y", "-i", str(video),
        "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", str(out),
    ])
    return out


def detect_cuts(video: Path, threshold: float, min_gap: float = 0.5) -> list[float]:
    """Timestamps of the first frame after each hard cut, from ffmpeg's scene-change score.

    Deterministic for a given file, threshold and ffmpeg build. Dissolves and fades
    change gradually and are generally not detected.
    """
    out = _run([
        find_tool("ffmpeg"), "-v", "error", "-i", str(video), "-an",
        "-vf", f"scale=320:-2,select='gt(scene,{threshold})',metadata=print:file=-",
        "-f", "null", "-",
    ]).stdout
    cuts: list[float] = []
    for match in re.finditer(rb"pts_time:([0-9.]+)", out):
        ts = round(float(match.group(1)), 3)
        if ts > 0 and (not cuts or ts - cuts[-1] >= min_gap):
            cuts.append(ts)
    return cuts


def make_test_image(out: Path) -> Path:
    """A small image with a known answer: left half red, right half blue."""
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([
        find_tool("ffmpeg"), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=red:s=128x128", "-f", "lavfi", "-i", "color=blue:s=128x128",
        "-filter_complex", "hstack", "-frames:v", "1", str(out),
    ])
    return out


def detect_silences(path: Path, noise_db: float, min_seconds: float) -> list[tuple[float, float]]:
    """(start, end) of every stretch quieter than `noise_db` for at least `min_seconds`."""
    err = _run([
        find_tool("ffmpeg"), "-hide_banner", "-nostats", "-v", "info", "-i", str(path), "-vn",
        "-af", f"silencedetect=noise={noise_db}dB:d={min_seconds}", "-f", "null", "-",
    ]).stderr.decode("utf-8", "replace")
    silences: list[tuple[float, float]] = []
    start = None
    for kind, value in re.findall(r"silence_(start|end): (-?[0-9.]+)", err):
        if kind == "start":
            start = max(0.0, float(value))
        elif start is not None:
            silences.append((round(start, 2), round(float(value), 2)))
            start = None
    if start is not None:  # silence that runs to the end of the file
        silences.append((round(start, 2), float("inf")))
    return silences
