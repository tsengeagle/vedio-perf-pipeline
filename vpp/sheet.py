"""Contact sheet: every sampled frame with its frame ID and timestamp, as a local HTML page."""
from __future__ import annotations

import html
from pathlib import Path

from . import media, store
from .keyframes import index_frames
from .planning import frame_timestamps

_PAGE = """<!doctype html>
<meta charset="utf-8">
<title>{title}</title>
<style>
body{{font-family:system-ui,sans-serif;margin:16px;background:#111;color:#eee}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:8px}}
figure{{margin:0}} img{{width:100%;display:block}}
figcaption{{font:14px ui-monospace,monospace;padding:4px 0}}
</style>
<h1>{title}</h1>
<p>{summary}</p>
<div class="grid">
{cells}
</div>
"""


def build_sheet(video: Path, out_dir: Path, fps: float, max_width: int = 480) -> Path:
    video = Path(video)
    info = media.probe(video)
    index = index_frames(frame_timestamps(0.0, info.duration, fps), first_number=1)
    paths = media.extract_frames(video, Path(out_dir) / "frames", index, max_width)
    cells = "\n".join(
        f'<figure><img loading="lazy" src="frames/{fid}.jpg" alt="{fid}">'
        f"<figcaption>{fid} · {index[fid]:.2f}s</figcaption></figure>"
        for fid in paths
    )
    summary = f"{info.duration:.2f}s · {info.width}x{info.height} · sampled at {fps:g} FPS · {len(paths)} frames"
    page = _PAGE.format(title=html.escape(video.name), summary=html.escape(summary), cells=cells)
    target = Path(out_dir) / "index.html"
    store.write_text(target, page)
    return target
