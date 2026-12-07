# vedio-perf-pipeline

影像表演分析與 AI 分鏡自動化管線。設計文件見 `規劃.md`、`討論.md`、`dual-mode-prompt.md`。

## 已定案決策

| 項目 | 決策 |
|---|---|
| 目標硬體 | Mac mini，32 GB 統一記憶體；VLM 以原生 Ollama / LM Studio 跑在宿主機 |
| 片長 | 會超過 5 分鐘；所有呼叫以「每次最多幾張影格」(`llm.max_frames_per_call`) 為上限切分 |
| 雲端 / 地端 | 處理流程完全一致，僅 prompt 模式不同；後端差異只在 `llm` 設定 |
| 關鍵幀 | 模型只能引用影格 ID（`F0001`），不接受自由時間碼 |
| 覆蓋率 | `two_pass` 以 fine / coarse 兩層涵蓋全片，不留未分析時段 |
| 續跑 | 快取以設定指紋（含模式、模型、取樣、prompt 與來源雜湊）為鍵 |

## 現況

P0：純函式核心與單元測試。尚未串接 ffmpeg、Whisper 與 VLM。

| 模組 | 職責 |
|---|---|
| `vpp/config.py` | 設定校驗、checkpoint 指紋 |
| `vpp/planning.py` | 固定切片、區間正規化、兩層覆蓋規劃、影格預算切分 |
| `vpp/timeline.py` | 音訊時間軸與停頓標記 |
| `vpp/parsing.py` | 從模型輸出取出 JSON，失敗即拋錯 |
| `vpp/keyframes.py` | 影格 ID 索引與關鍵幀校驗 |

## 測試

```bash
pip install -e ".[dev]"
pytest
```
