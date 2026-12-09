"""Reading page: the report, narrative, cards and gate results of a run, shown as pages instead of files.

The run writes these as Markdown. Only what those files use is understood here: headings, tables,
lists, fenced blocks, pictures, bold and inline code.
"""
from __future__ import annotations

import html
import posixpath
import re
from pathlib import Path
from typing import Optional
from urllib.parse import quote

_STYLE = """
*{box-sizing:border-box}
body{font-family:system-ui,"Microsoft JhengHei",sans-serif;margin:0;background:#15171a;color:#e8e8e8;font-size:16px;line-height:1.7}
a{color:#8fc0ff}
nav{position:fixed;top:0;left:0;bottom:0;width:250px;overflow:auto;border-right:1px solid #3a3f47;background:#1c1f24;padding:14px 12px 30px}
nav .video{font-weight:600;font-size:17px;margin:10px 4px 2px;word-break:break-all}
nav .run{color:#a0a6b0;font-size:12px;margin:0 4px 10px;word-break:break-all}
nav h2{font-size:13px;font-weight:400;color:#a0a6b0;margin:16px 4px 4px;border:none;padding:0}
nav a{display:block;padding:4px 8px;border-radius:6px;color:#e8e8e8;text-decoration:none;font-size:14px;line-height:1.4}
nav a:hover{background:#2a2e34} nav a.here{background:#2f6fde;color:#fff}
nav a.off{color:#6a707a;pointer-events:none}
nav a small{color:#a0a6b0;margin-right:6px} nav a.here small{color:#dfe8ff}
main{margin-left:250px;padding:20px 40px 80px;max-width:1010px}
h1{font-size:24px;margin:0 0 16px;line-height:1.3}
h2{font-size:19px;margin:34px 0 10px;border-bottom:1px solid #3a3f47;padding-bottom:4px}
h3{font-size:16px;margin:28px 0 6px;color:#ffd479}
table{border-collapse:collapse;margin:10px 0;font-size:14px;line-height:1.5}
th,td{border:1px solid #3a3f47;padding:5px 10px;text-align:left;vertical-align:top}
th{background:#1c1f24;font-weight:600;white-space:nowrap}
ul{margin:6px 0;padding-left:22px}
p{margin:10px 0}
img{max-width:100%;border-radius:6px;display:block;margin:4px 0 14px}
code{font:13px ui-monospace,monospace;color:#c8d4e8;background:#0e1012;border-radius:4px;padding:1px 4px}
.block{position:relative;margin:10px 0}
pre{background:#0e1012;border:1px solid #3a3f47;border-radius:6px;padding:12px 14px;font:13px/1.6 ui-monospace,monospace;white-space:pre-wrap;word-break:break-word;margin:0}
pre code{background:none;padding:0}
.block button{position:absolute;top:8px;right:8px;font:inherit;font-size:13px;color:inherit;background:#2a2e34;border:1px solid #4a505a;border-radius:6px;padding:2px 10px;cursor:pointer}
.block button:hover{background:#3a4049}
.pass{color:#40d080;font-weight:600} .fail{color:#ff7070;font-weight:600} .blocked{color:#ffb020;font-weight:600}
.empty{color:#a0a6b0}
@media (max-width:800px){nav{position:static;width:auto;border-right:none;border-bottom:1px solid #3a3f47}main{margin-left:0;padding:16px}}
"""

_SCRIPT = """
for (const block of document.querySelectorAll(".block")) {
  const button = document.createElement("button");
  button.textContent = "複製";
  button.onclick = () => navigator.clipboard.writeText(block.querySelector("pre").textContent).then(
    () => { button.textContent = "已複製"; setTimeout(() => { button.textContent = "複製"; }, 1500); },
    () => { button.textContent = "無法複製"; });
  block.append(button);
}
const here = document.querySelector("nav a.here");
if (here) here.scrollIntoView({ block: "center" });
"""

_STATUS = {"PASS": "pass", "FAIL": "fail", "BLOCKED": "blocked"}


def _inline(text: str, files: str, folder: str) -> str:
    """One line's worth of marks. `files` is the address the run's files are served under."""
    def picture(match: re.Match) -> str:
        path = posixpath.normpath(posixpath.join(folder, match.group(2)))
        if path.startswith(("..", "/")):
            return html.escape(match.group(1))
        if posixpath.splitext(path)[1].lower() in (".mp4", ".webm", ".mov", ".mkv"):
            return f'<video controls loop preload="metadata" src="{files}{quote(path)}"></video>'
        return f'<img loading="lazy" alt="{match.group(1)}" src="{files}{quote(path)}">'

    parts = re.split(r"(`[^`]+`)", html.escape(text, quote=False))
    for i, part in enumerate(parts):
        if part.startswith("`") and len(part) > 1:
            parts[i] = f"<code>{part[1:-1]}</code>"
            continue
        part = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", picture, part)
        part = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2" rel="noreferrer">\1</a>', part)
        parts[i] = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", part)
    return "".join(parts)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def render(text: str, files: str = "", folder: str = "") -> str:
    """The Markdown the pipeline writes, as HTML. `folder`: where the file is inside the run, for its pictures."""
    out: list[str] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif line.startswith("```"):
            end = next((j for j in range(i + 1, len(lines)) if lines[j].startswith("```")), len(lines))
            body = html.escape("\n".join(lines[i + 1:end]), quote=False)
            out.append(f'<div class="block"><pre><code>{body}</code></pre></div>')
            i = end + 1
        elif match := re.match(r"(#{1,4}) +(.*)", line):
            level = len(match.group(1))
            out.append(f"<h{level}>{_inline(match.group(2), files, folder)}</h{level}>")
            i += 1
        elif line.lstrip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            head = len(rows) > 1 and all(re.fullmatch(r":?-+:?", c) for c in rows[1])
            body = rows[2:] if head else rows
            out.append("<table>")
            if head:
                out.append("<tr>" + "".join(f"<th>{_inline(c, files, folder)}</th>" for c in rows[0]) + "</tr>")
            for row in body:
                cells = [f'<td class="{_STATUS[c]}">{c}</td>' if c in _STATUS else f"<td>{_inline(c, files, folder)}</td>" for c in row]
                out.append("<tr>" + "".join(cells) + "</tr>")
            out.append("</table>")
        elif re.match(r"\s*[-*] ", line):
            out.append("<ul>")
            while i < len(lines) and re.match(r"\s*[-*] ", lines[i]):
                item = re.sub(r"^\s*[-*] ", "", lines[i])
                out.append(f"<li>{_inline(item, files, folder)}</li>")
                i += 1
            out.append("</ul>")
        else:
            block = []
            while i < len(lines) and lines[i].strip() and not re.match(r"(#{1,4} |```|\s*[-*] |\s*\|)", lines[i]):
                block.append(_inline(lines[i].strip(), files, folder))
                i += 1
            out.append("<p>" + "<br>".join(block) + "</p>")
    return "\n".join(out)


def documents(run: Path) -> list[dict]:
    """What can be read in this run, in the order of the menu. A missing file is listed and marked."""
    docs = [
        {"doc": "report", "group": "", "title": "觀察報告", "path": run / "report.md"},
        {"doc": "narrative", "group": "", "title": "完整表演短文", "path": run / "narrative.md"},
        {"doc": "gates", "group": "", "title": "檢查結果（G1–G7）", "path": run / "gates.md"},
    ]
    if (run / "corrections.md").is_file():
        docs.insert(2, {"doc": "corrections", "group": "", "title": "人工更正的描述", "path": run / "corrections.md"})
    if (run / "generated.md").is_file():
        docs.append({"doc": "generated", "group": "", "title": "生成結果（ComfyUI）", "path": run / "generated.md"})
    for card in sorted((run / "cards").glob("card_*.md")):
        first = card.read_text(encoding="utf-8").split("\n", 1)[0]
        title = first.split("：", 1)[1].strip() if "：" in first else ""
        docs.append({"doc": card.stem, "group": "生成卡", "title": title or card.stem, "path": card,
                     "number": card.stem.split("_")[-1]})
    return docs


def page(run: Path, video: str, doc: Optional[str], files: str, back: str = "/") -> str:
    """The reading page for one document of the run; without `doc`, the report."""
    docs = documents(run)
    current = next((d for d in docs if d["doc"] == (doc or "report")), None)
    if current is None:
        raise ValueError(f"沒有這份文件：{doc}")
    base = f"/page/report?id={quote(video, safe='')}&doc="
    menu = [f'<a href="{html.escape(back)}">← 回總覽</a>', f'<div class="video">{html.escape(video)}</div>',
            f'<div class="run">{html.escape(run.name)}</div>']
    group = ""
    for d in docs:
        if d["group"] != group:
            group = d["group"]
            menu.append(f"<h2>{html.escape(group)}</h2>")
        there = d["path"].is_file()
        cls = "here" if d is current else "" if there else "off"
        number = f'<small>{html.escape(d["number"])}</small>' if d.get("number") else ""
        label = html.escape(d["title"]) + ("" if there else "（還沒產生）")
        menu.append(f'<a class="{cls}" href="{base}{quote(d["doc"])}">{number}{label}</a>')
    if not any(d["group"] for d in docs):
        menu.append('<h2>生成卡</h2><a class="off">還沒產生；回總覽按「產生生成卡與短文」</a>')
    if current["path"].is_file():
        folder = current["path"].parent.relative_to(run).as_posix()
        body = render(current["path"].read_text(encoding="utf-8"), files, "" if folder == "." else folder)
    else:
        body = (f"<h1>{html.escape(current['title'])}</h1>"
                '<p class="empty">這份文件還沒產生。回總覽按「產生生成卡與短文」，跑完之後再回來看。</p>')
    return (f'<!doctype html>\n<html lang="zh-Hant">\n<meta charset="utf-8">\n'
            f"<title>{html.escape(current['title'])} {html.escape(video)}</title>\n<style>{_STYLE}</style>\n"
            f"<nav>{''.join(menu)}</nav>\n<main>{body}</main>\n<script>{_SCRIPT}</script>\n")
