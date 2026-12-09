from vpp import reader

REPORT = """# 報告：clip.mp4

| 項目 | 值 |
|---|---|
| 片長 | 36.00s |
| G4 | FAIL |

## 表演節拍

- 主動者：A　標籤：gaze
- 第二項

A 轉頭，**看向** B，見 `F0001`。
<script>alert(1)</script>

![F0001](keyframes/F0001_0000.00s.png)
![x](../../outside.png)

```text
Character Definition:
A: <b>bold?</b>
```
"""


def test_the_markdown_the_pipeline_writes_becomes_a_page():
    out = reader.render(REPORT, "/run/clip/", "")
    assert "<h1>報告：clip.mp4</h1>" in out and "<h2>表演節拍</h2>" in out
    assert "<th>項目</th>" in out and "<td>36.00s</td>" in out and '<td class="fail">FAIL</td>' in out
    assert "<li>第二項</li>" in out and "<b>看向</b>" in out and "<code>F0001</code>" in out
    assert 'src="/run/clip/keyframes/F0001_0000.00s.png"' in out
    assert "outside.png" not in out          # a picture outside the run is not asked for
    assert "<script>" not in out and "&lt;b&gt;bold?&lt;/b&gt;" in out   # what the model wrote is text, never markup
    # A card is one folder down; its pictures are found from there.
    assert 'src="/run/clip/keyframes/a.png"' in reader.render("![a](../keyframes/a.png)", "/run/clip/", "cards")


def test_the_reading_page_lists_what_the_run_has_and_what_it_lacks(tmp_path):
    run = tmp_path / "run-abc"
    (run / "cards").mkdir(parents=True)
    (run / "report.md").write_text(REPORT, encoding="utf-8")
    page = reader.page(run, "clip", None, "/run/clip/")
    assert "完整表演短文（還沒產生）" in page and "報告：clip.mp4" in page and "還沒產生；回總覽" in page
    (run / "cards" / "card_001.md").write_text("# 生成卡 card_001：A 轉頭\n\n內容", encoding="utf-8")
    page = reader.page(run, "clip", "card_001", "/run/clip/")
    assert "A 轉頭" in page and "doc=card_001" in page and "<p>內容</p>" in page
    assert "這份文件還沒產生" in reader.page(run, "clip", "narrative", "/run/clip/")
