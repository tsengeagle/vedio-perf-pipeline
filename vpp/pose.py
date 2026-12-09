"""Pose estimation beside the cast scan: where each person's joints are, several times a second.

A vision-language model describes what a gesture usually looks like; a pose model measures where the hands are.
The joints are measured for every person in every sampled frame, followed through a shot, named from the boxes
the cast review confirmed, and handed to the observation as facts it may not contradict.

What is said about a person is kept to what does not depend on the camera: the hands against their own face and
shoulders, and the order of two people from left to right. Movement across the frame is said only with the
camera's own sideways movement taken out, which is measured on the background. Zoom is not measured.

Needs numpy and onnxruntime (`pip install -e ".[pose]"`) and an RTMO model file; see the README.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Callable, Optional

from . import store

SIZE = 640
FILE = "pose.json"
JOINTS = ["nose", "l_eye", "r_eye", "l_ear", "r_ear", "l_shoulder", "r_shoulder", "l_elbow", "r_elbow",
          "l_wrist", "r_wrist", "l_hip", "r_hip", "l_knee", "r_knee", "l_ankle", "r_ankle"]
J = {name: i for i, name in enumerate(JOINTS)}
MOVED = 0.15      # of the frame's width: less than this across a stretch is not called movement
SAME = 0.2        # how much two outlines must overlap to be the same person one frame later
NAMED = 0.3       # how much an outline must overlap a confirmed box to take its name


class PoseUnavailable(Exception):
    """Pose estimation was asked for and cannot run here; the message says what is missing."""


def load_detector(model: str, person: float) -> Callable:
    """A function from one 640x640 BGR frame to [(box, joints)], in pixels of that frame."""
    path = Path(model).expanduser()
    try:
        import numpy as np
        import onnxruntime as ort
    except ImportError as exc:
        raise PoseUnavailable(f'{exc.name} is not installed; run: pip install -e ".[pose]"') from exc
    if not path.is_file():
        raise PoseUnavailable(f"the pose model is not at {path}; see the README for where to get it")
    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name

    def detect(frame) -> list[tuple[list[float], list[list[float]]]]:
        dets, joints = session.run(None, {name: frame.transpose(2, 0, 1)[None].astype(np.float32)})
        return [([float(v) for v in det[:4]], [[float(x), float(y), float(s)] for x, y, s in kp])
                for det, kp in zip(dets[0], joints[0]) if det[4] >= person]

    return detect


def _decode(source: Path, np, first: str = ""):
    """Frames fitted into 640x640 from the top-left corner, the rest grey, BGR: what RTMO was trained on."""
    vf = f"{first}scale={SIZE}:{SIZE}:force_original_aspect_ratio=decrease,pad={SIZE}:{SIZE}:0:0:color=0x727272"
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(source), "-vf", vf, "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, SIZE, SIZE, 3)


def iou(a: list[float], b: list[float]) -> float:
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    inter = max(0.0, w) * max(0.0, h)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _shift(a, b, np) -> tuple[float, float]:
    """How many pixels b's content sits to the right of a's, and how sure that is (0 to 1). Phase correlation."""
    window = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1]))
    fa, fb = np.fft.fft2((a - a.mean()) * window), np.fft.fft2((b - b.mean()) * window)
    cross = fb * np.conj(fa)
    corr = np.fft.ifft2(cross / np.maximum(np.abs(cross), 1e-9)).real
    y, x = np.unravel_index(np.argmax(corr), corr.shape)
    return float(x - a.shape[1] if x > a.shape[1] // 2 else x), float(corr[y, x])


def _background(frame, size: tuple[int, int], people: list[dict], np):
    """The picture at half size, grey, with the people painted over: what is left moves only with the camera."""
    w, h = size
    image = frame[:h:2, :w:2].mean(axis=2).astype(np.float32)
    fill = float(image.mean())
    for p in people:
        x1, y1, x2, y2 = p["box"]
        image[int(y1 * h / 2):int(y2 * h / 2) + 1, int(x1 * w / 2):int(x2 * w / 2) + 1] = fill
    return image


def detect(video: Path, run_dir: Path, cfg, shots: list[dict], size: tuple[int, int], log: Callable[[str], None],
           detector: Optional[Callable] = None) -> dict:
    """Everyone's joints through the video, shot by shot; kept in pose.json and reused while nothing it depends on changes.

    `shots` are the cast scan's (number, start, end, sampled frames); the scan's frames are measured too, so
    that the people in them, whom the review names, are the same people followed through the shot.
    `size` is the video's width and height.
    """
    try:
        import numpy as np
    except ImportError as exc:
        raise PoseUnavailable('numpy is not installed; run: pip install -e ".[pose]"') from exc
    model = Path(cfg.model).expanduser()
    key = hashlib.sha256(json.dumps([
        str(model), model.stat().st_size if model.is_file() else None, cfg.fps, cfg.person, cfg.joint,
        [[s["shot"], s["start"], s["end"], s.get("frames") or {}] for s in shots]], sort_keys=True).encode("utf-8")).hexdigest()[:16]
    cache = Path(run_dir) / FILE
    if cache.is_file():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if cached.get("key") == key:
            return cached
    detector = detector or load_detector(cfg.model, cfg.person)
    scale = SIZE / max(size)
    w, h = max(2, round(size[0] * scale)), max(2, round(size[1] * scale))
    log(f"[pose] {len(shots)} shots at {cfg.fps:g} frames a second")
    grid = _decode(video, np, f"fps={cfg.fps},")

    def people_in(frame) -> list[dict]:
        found = []
        for box, joints in sorted(detector(frame), key=lambda d: -(d[0][2] - d[0][0]) * (d[0][3] - d[0][1])):
            box = [round(min(1.0, max(0.0, v / d)), 4) for v, d in zip(box, (w, h, w, h))]
            if box[2] - box[0] < 0.01 or box[3] - box[1] < 0.01 or any(iou(box, p["box"]) > 0.6 for p in found):
                continue  # the same person found twice
            found.append({"box": box, "joints": [[round(x / w, 4), round(y / h, 4), round(s, 2)] for x, y, s in joints]})
        return found

    out = []
    for shot in shots:
        entries = [(n / cfg.fps, None, grid[n]) for n in range(len(grid)) if shot["start"] - 1e-6 <= n / cfg.fps < shot["end"] - 1e-6]
        for fid, ts in (shot.get("frames") or {}).items():
            image = Path(run_dir) / "cast" / f"s{shot['shot']:04d}" / f"{fid}.jpg"
            if image.is_file():
                entries.append((ts, fid, _decode(image, np)[0]))
        tracks: list[dict] = []   # {"n": number, "box": where they were last}
        frames, pan, before = [], 0.0, None
        for ts, fid, frame in sorted(entries, key=lambda e: e[0]):
            people = people_in(frame)
            free = list(tracks)
            for person in people:
                best = max(free, key=lambda t: iou(t["box"], person["box"]), default=None)
                if best is None or iou(best["box"], person["box"]) < SAME:
                    best = {"n": len(tracks) + 1}
                    tracks.append(best)
                else:
                    free.remove(best)
                best["box"] = person["box"]
                person["track"] = best["n"]
            if fid is None:   # the camera is followed on the evenly spaced frames only
                now = _background(frame, (w, h), people, np)
                if before is not None:
                    dx, sure = _shift(before, now, np)
                    pan += dx / now.shape[1] if sure > 0.05 else 0.0
                before = now
            frames.append({"time": round(ts, 3), "cast": fid, "pan": round(pan, 4), "people": people})
        out.append({"shot": shot["shot"], "start": shot["start"], "end": shot["end"], "frames": frames})
    result = {"key": key, "fps": cfg.fps, "joint": cfg.joint, "shots": out}
    store.write_json(cache, result)
    return result


def page_boxes(pose: dict, boxes: Optional[dict], review: Optional[dict] = None) -> dict[str, list[dict]]:
    """The boxes the cast review page shows on the scan's frames: the measured outlines with their joints, each
    under the name the model gave the box it overlaps most; then the model's boxes around nobody that was measured.
    A box of the model's that the saved review calls wrong names nobody."""
    wrong = {(b["frame"], tuple(b["box"])) for b in (review or {}).get("boxes") or [] if b["wrong"]}
    out: dict[str, list[dict]] = {}
    for shot in pose["shots"]:
        for frame in shot["frames"]:
            if frame["cast"] is None:
                continue
            said = list((boxes or {}).get(frame["cast"], []))
            shown = []
            for person in frame["people"]:
                trusted = [b for b in said if (frame["cast"], tuple(b["box"])) not in wrong]
                best = max(trusted, key=lambda b: iou(b["box"], person["box"]), default=None)
                name = None
                if best is not None and iou(best["box"], person["box"]) >= NAMED:
                    said.remove(best)
                    name = best["id"]
                if name is not None and any(b["id"] == name for b in shown):
                    name = None   # one box per character in a frame
                shown.append({"id": name, "box": person["box"], "joints": person["joints"]})
            out[frame["cast"]] = shown + [b for b in said if not any(s["id"] == b["id"] for s in shown if b["id"])]
    for fid, rest in (boxes or {}).items():
        out.setdefault(fid, rest)
    return out


def carry_review(review: dict, shown: dict[str, list[dict]]) -> dict:
    """The saved review as the page should open it once outlines are measured: a name the person gave a box
    (the model's, or one they drew) moves onto the measured outline of the same person, so that nobody is
    boxed twice under two names."""
    boxes, claimed = [], set()
    for box in review.get("boxes") or []:
        outlines = [(i, s) for i, s in enumerate(shown.get(box["frame"], []))
                    if "joints" in s and (box["frame"], i) not in claimed]
        best = max(outlines, key=lambda o: iou(o[1]["box"], box["box"]), default=None)
        if box["wrong"] or not box["id"] or best is None or iou(best[1]["box"], box["box"]) < NAMED:
            boxes.append(box)
            continue
        claimed.add((box["frame"], best[0]))
        boxes.append({"frame": box["frame"], "box": best[1]["box"], "model": best[1]["id"], "id": box["id"], "wrong": False, "added": False})
    return {**review, "boxes": boxes}


def identify(pose: dict, named: list[dict]) -> dict:
    """Who each measured person is: {shot: {character: [{time, pan, box, joints}]}}, in order of time.

    `named`: boxes on the scan's frames that carry a character ({frame, box, id}). A person followed through a
    shot takes the name of the box they overlap; followed onto someone else (two people crossed), each of
    their frames takes the name confirmed nearest in time.
    """
    by_frame: dict[str, list[dict]] = {}
    for box in named:
        if box.get("id"):
            by_frame.setdefault(box["frame"], []).append(box)
    out: dict = {}
    for shot in pose["shots"]:
        votes: dict[int, list[tuple[float, str]]] = {}
        for frame in shot["frames"]:
            free = list(by_frame.get(frame["cast"], []))
            for person in frame["people"]:
                best = max(free, key=lambda b: iou(b["box"], person["box"]), default=None)
                if best is not None and iou(best["box"], person["box"]) >= NAMED:
                    free.remove(best)
                    votes.setdefault(person["track"], []).append((frame["time"], best["id"]))
        who: dict[str, list[dict]] = {}
        for frame in shot["frames"]:
            taken = set()
            for person in frame["people"]:
                said = votes.get(person["track"])
                if not said:
                    continue
                name = min(said, key=lambda v: abs(v[0] - frame["time"]))[1]
                if name in taken:
                    continue
                taken.add(name)
                who.setdefault(name, []).append({"time": frame["time"], "pan": frame["pan"], "box": person["box"], "joints": person["joints"]})
        out[shot["shot"]] = who
    return out


def _facts(seen: list[dict], joint: float) -> list[str]:
    """What the joints of one person say over a stretch; only what holds whatever the camera does, or says so."""
    def at(p, name):
        x, y, s = p["joints"][J[name]]
        return (x, y) if s >= joint else None

    def gap(a, b, p):   # in the person's own measure: frame heights of their outline
        return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5

    face = [p for p in seen if at(p, "nose")]
    near, raised, hands, close = [], [], 0, 0
    for p in seen:
        wrists = [at(p, f"{s}_wrist") for s in "lr"]
        hands += any(wrists)
        shoulders = [at(p, "l_shoulder"), at(p, "r_shoulder")]
        span = gap(shoulders[0], shoulders[1], p) if all(shoulders) else 0.0
        reach = max(span, 0.18 * (p["box"][3] - p["box"][1]))
        nose = at(p, "nose")
        if nose and any(wr and gap(wr, nose, p) < 0.9 * reach for wr in wrists):
            near.append(p["time"])
        # In front of the chest or the chin: not at the face, and not clearly away from it either.
        close += bool(nose and any(wr and gap(wr, nose, p) < 1.8 * reach for wr in wrists))
        if any(wr and sh and wr[1] < sh[1] for wr, sh in zip(wrists, shoulders)):
            raised.append(p["time"])
    span = lambda times: f"{times[0]:.2f}s" if len(times) == 1 else f"{times[0]:.2f}s 到 {times[-1]:.2f}s 之間"  # noqa: E731
    out = []
    if near:
        out.append(f"手在臉旁（{span(near)}，{len(near)} 格）")
    elif len(face) >= 2 and not close:
        # A hand at the face would be in the picture whenever the face is.
        out.append(f"看得到臉的 {len(face)} 格裡，手都不在臉旁")
    if raised:
        out.append(f"手舉到肩膀以上（{span(raised)}，{len(raised)} 格）")
    elif hands >= 2:
        out.append("看得到手的畫面裡，手都沒有高過肩膀")
    if hands == 0 and not near:
        out.append("手不在畫面內或被擋住，手的動作量不到")

    def centre(p):
        xs = [xy[0] for xy in (at(p, "nose"), at(p, "l_shoulder"), at(p, "r_shoulder")) if xy]
        return sum(xs) / len(xs) if xs else (p["box"][0] + p["box"][2]) / 2

    first, last = seen[0], seen[-1]
    if any(p["box"][0] < 0.02 or p["box"][2] > 0.98 for p in (first, last)):
        # Half out of the picture, the outline says how much of them shows, not where they are.
        return out + ["人有一部分在畫面外，位置量不準"]
    moved = (centre(last) - centre(first)) - (last["pan"] - first["pan"])
    panned = abs(last["pan"] - first["pan"]) >= 0.05
    note = "（已扣掉鏡頭的橫移）" if panned else ""
    if abs(moved) >= MOVED:
        out.append(f"人往畫面{'右' if moved > 0 else '左'}移動了約 {abs(moved):.2f} 個畫面寬{note}")
    else:
        out.append(f"人沒有橫向移動{note}")
    grew = (last["box"][3] - last["box"][1]) / max(1e-6, first["box"][3] - first["box"][1])
    if grew >= 1.3 or grew <= 0.77:
        out.append(f"在畫面中變{'大' if grew > 1 else '小'}為 {grew:.1f} 倍（{'走近' if grew > 1 else '遠離'}鏡頭，或鏡頭在推拉）")
    return out


def lines(measured: dict, shot: int, start: float, end: float, joint: float = 0.5) -> list[str]:
    """What was measured of each named person between two moments of a shot, as lines for the request."""
    here = {who: [p for p in seen if start - 1e-6 <= p["time"] < end] for who, seen in (measured.get(shot) or {}).items()}
    here = {who: seen for who, seen in sorted(here.items()) if len(seen) >= 2}
    out = [f"- {who}：" + "；".join(_facts(seen, joint)) for who, seen in here.items()]
    names = list(here)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            x = lambda p: (p["box"][0] + p["box"][2]) / 2  # noqa: E731
            both = sorted(set(p["time"] for p in here[a]) & set(p["time"] for p in here[b]))
            if len(both) < 2:
                continue
            side = lambda t: next(x(p) for p in here[a] if p["time"] == t) < next(x(p) for p in here[b] if p["time"] == t)  # noqa: E731
            before, after = side(both[0]), side(both[-1])
            out.append(f"- {a} 一直在 {b} 的{'左' if before else '右'}邊" if before == after
                       else f"- {a} 從 {b} 的{'左' if before else '右'}邊換到{'左' if after else '右'}邊（兩人在畫面上交錯）")
    return out


def for_review(measured: dict, shots: list[dict], beats: list[dict], joint: float = 0.5) -> dict:
    """What the person reviewing the descriptions is shown: per beat the lines the observation was told, and per
    evidence frame the people measured nearest to it ({"beats": [[line]], "keyframes": {file: [{id, box, joints}]}})."""
    told, frames = [], {}
    for beat in beats:
        parts = [(s["shot"], max(beat["start"], s["start"]), min(beat["end"], s["end"])) for s in shots]
        parts = [(shot, a, b) for shot, a, b in parts if b - a > 0.2]
        said = []
        for shot, a, b in parts:
            said += [(f"鏡頭 {shot}：" + line[2:] if len(parts) > 1 else line[2:]) for line in lines(measured, shot, a, b, joint)]
        told.append(said)
        for kf in beat.get("keyframes") or []:
            shot = next((s["shot"] for s in shots if s["start"] - 1e-6 <= kf["time"] < s["end"]), None)
            people = []
            for who, seen in sorted((measured.get(shot) or {}).items()):
                near = min(seen, key=lambda p: abs(p["time"] - kf["time"]))
                if abs(near["time"] - kf["time"]) <= 0.13:
                    people.append({"id": who, "box": near["box"], "joints": near["joints"]})
            if kf.get("file"):
                frames[kf["file"]] = people
    return {"beats": told, "keyframes": frames, "joint": joint}


HEADER = ("### 姿態量測（另一個模型逐格量到的關節位置。手的位置、人有沒有移動以這裡為準，不要寫出與它矛盾的動作；"
          "這裡沒有列的事不代表沒有發生）")
