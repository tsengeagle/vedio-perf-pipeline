"""What the camera does in each shot, measured from how the background moves between frames.

No model is asked: points are followed from one frame to the next (OpenCV), and the one movement most of
them share (a shift and a change of size) is taken to be the camera's. People who move are the minority
and are voted out. What comes out is told to the observation as fact and written on the cards.

Two things the picture alone cannot tell apart are named together: a pan and a sideways move of the camera,
and a push-in and a zoom.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Callable, Optional

from . import store

FILE = "camera.json"
WIDTH = 320
MOVED = 0.05      # of the frame: less than this across a stretch is not called a movement
ZOOMED = 0.06     # the picture grew or shrank by less than this: not called a zoom
SHAKY = 0.012     # mean travel a step, with no net movement: hand-held
TRUSTED = 0.6     # share of steps that must have been measured for the stretch to be described

HEADER = ("### 鏡頭運動（逐格比對背景量到的。鏡頭有沒有移動、往哪裡移動以這裡為準；"
          "人在畫面中的位置變了而鏡頭在移動時，不要因此寫成人在移動）")


class CameraUnavailable(Exception):
    """OpenCV or numpy is not installed; the run goes on without the measurement."""


def _load():
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise CameraUnavailable('OpenCV is not installed; run: pip install -e ".[camera]"') from exc
    return cv2, np


def step(before, now, cv2, np) -> Optional[dict]:
    """How the background moved from one grey frame to the next: {"dx", "dy"} as fractions of the frame
    (positive: to the right, down) and {"scale"} (above 1: it grew). None when too little could be followed."""
    h, w = before.shape
    points = cv2.goodFeaturesToTrack(before, maxCorners=400, qualityLevel=0.01, minDistance=6)
    if points is None or len(points) < 24:
        return None
    moved, found, _ = cv2.calcOpticalFlowPyrLK(before, now, points, None, winSize=(21, 21), maxLevel=3)
    keep = found.reshape(-1) == 1
    if keep.sum() < 24:
        return None
    matrix, inliers = cv2.estimateAffinePartial2D(points[keep], moved[keep], method=cv2.RANSAC, ransacReprojThreshold=1.5)
    if matrix is None or inliers is None or inliers.sum() < 20 or inliers.sum() < 0.4 * keep.sum():
        return None
    scale = float(np.hypot(matrix[0, 0], matrix[1, 0]))
    centre = np.array([w / 2, h / 2])
    shift = matrix[:, :2] @ centre + matrix[:, 2] - centre   # where the middle of the picture went
    return {"dx": round(float(shift[0]) / w, 5), "dy": round(float(shift[1]) / h, 5), "scale": round(scale, 5)}


def _frames(video: Path, fps: float, size: tuple[int, int], np):
    w = WIDTH
    h = max(2, round(WIDTH * size[1] / size[0] / 2) * 2)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"fps={fps},scale={w}:{h}", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w)


def measure(video: Path, run_dir: Path, cfg, spans: list[tuple[float, float]], size: tuple[int, int],
            log: Callable[[str], None], frames=None) -> dict:
    """The camera through every shot; kept in camera.json and reused while the shots and the rate stay the same.
    `spans` are the shots' (start, end); `frames` replaces decoding the video (tests)."""
    cv2, np = _load()
    key = hashlib.sha256(json.dumps([cfg.fps, WIDTH, spans], sort_keys=True).encode("utf-8")).hexdigest()[:16]
    cache = Path(run_dir) / FILE
    if cache.is_file():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if cached.get("key") == key:
            return cached
    log(f"[camera] {len(spans)} shots at {cfg.fps:g} frames a second")
    grid = frames if frames is not None else _frames(video, cfg.fps, size, np)
    shots = []
    for n, (start, end) in enumerate(spans, 1):
        inside = [i for i in range(len(grid)) if start - 1e-6 <= i / cfg.fps < end - 1e-6]
        steps = []
        for a, b in zip(inside, inside[1:]):   # never across a cut
            found = step(grid[a], grid[b], cv2, np)
            steps.append({"time": round(b / cfg.fps, 3), **(found or {"dx": None, "dy": None, "scale": None})})
        shots.append({"shot": n, "start": start, "end": end, "steps": steps})
    result = {"key": key, "fps": cfg.fps, "shots": shots}
    for shot in result["shots"]:
        shot["summary"] = describe(result, shot["start"], shot["end"])
    store.write_json(cache, result)
    return result


def totals(camera: dict, start: float, end: float) -> Optional[dict]:
    """The camera's movement between two moments: pan (positive: to the right), tilt (positive: down), zoom
    (above 1: closer), `travel` (mean distance a step, whatever the direction). None when it was not measured."""
    steps = [s for shot in camera["shots"] for s in shot["steps"] if start - 1e-6 < s["time"] <= end + 1e-6]
    seen = [s for s in steps if s["dx"] is not None]
    if not steps or len(seen) < TRUSTED * len(steps) or len(seen) < 2:
        return None
    zoom = 1.0
    for s in seen:
        zoom *= s["scale"]
    # The background goes the other way from the camera.
    return {"pan": -sum(s["dx"] for s in seen), "tilt": -sum(s["dy"] for s in seen), "zoom": zoom,
            "travel": sum((s["dx"] ** 2 + s["dy"] ** 2) ** 0.5 for s in seen) / len(seen), "steps": len(steps)}


def describe(camera: dict, start: float, end: float) -> str:
    """One sentence for a stretch; empty when the stretch is too short to have been measured."""
    steps = [s for shot in camera["shots"] for s in shot["steps"] if start - 1e-6 < s["time"] <= end + 1e-6]
    if len(steps) < 2:
        return ""
    t = totals(camera, start, end)
    if t is None:
        return "量不準（背景看不清楚，或畫面大半被移動的人或物佔滿）"
    said = []
    if abs(t["pan"]) >= MOVED:
        said.append(f"鏡頭向{'右' if t['pan'] > 0 else '左'}橫移或橫搖，約 {abs(t['pan']):.2f} 個畫面寬")
    if abs(t["tilt"]) >= MOVED:
        said.append(f"鏡頭向{'下' if t['tilt'] > 0 else '上'}移動或俯仰，約 {abs(t['tilt']):.2f} 個畫面高")
    if abs(t["zoom"] - 1) >= ZOOMED:
        said.append(f"鏡頭{'推近或變焦拉近' if t['zoom'] > 1 else '拉遠或變焦拉遠'}，畫面{'放大' if t['zoom'] > 1 else '縮小'}為 {t['zoom']:.2f} 倍")
    if said:
        return "；".join(said)
    return "鏡頭手持晃動，沒有明確的移動方向" if t["travel"] >= SHAKY else "鏡頭固定"


def lines(camera: Optional[dict], start: float, end: float) -> list[str]:
    """What a stretch is told, shot by shot when it runs through a cut."""
    if not camera:
        return []
    parts = [(s["shot"], max(start, s["start"]), min(end, s["end"])) for s in camera["shots"]]
    parts = [(shot, a, b) for shot, a, b in parts if b - a > 0.2]
    out = []
    for shot, a, b in parts:
        text = describe(camera, a, b)
        if text:
            out.append(f"- {f'鏡頭 {shot}：' if len(parts) > 1 else ''}{text}")
    return out
