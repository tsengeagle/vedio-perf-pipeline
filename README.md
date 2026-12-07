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
| 平台 | Windows、macOS、Linux 原生執行，不依賴 Docker；ffmpeg 由使用者安裝於 PATH |
| 續跑 | 快取以設定指紋（含模式、模型、取樣、prompt 與來源雜湊）為鍵 |

## 現況

全部階段已可執行：場景偵測、觀察（取樣、呼叫 VLM、依影格 ID 擷取原片關鍵幀）、生成卡、完整表演短文、一致性審查，以及 G1–G7 Gate 總表。

| 狀態 | 項目 |
|---|---|
| 已用假的 OpenAI 相容伺服器做整合測試 | 切分、續跑、重試、BLOCKED / TRUNCATED / INVALID / FAILED 標記、兩階段取樣、評分、生成卡、短文、審查、Gate 總表 |
| 尚未用真實模型驗證 | 任何 VLM 的實際輸出品質、`response_format` 在 Ollama / LM Studio 上的相容性 |
| 尚未執行過 | `vpp/audio.py`（faster-whisper）；測試以注入的假轉錄器代替 |

## 使用

```bash
vpp run /path/to/clip.mp4 --config config.yaml
```

結束碼 0 表示所有區間都分析成功；2 表示有區間未完成（見報告），再執行一次只會重試未完成的區間。

輸出在 `<影片名>_output/run-<指紋>/`：

| 檔案 | 內容 |
|---|---|
| `report.md` | 來源資訊、執行狀態、未完成區間、每個 beat 的描述與原片關鍵幀 |
| `observation.json` | 剪接點與 beat（秒），可直接交給 `vpp eval score --pred` |
| `health.json` | 區間狀態統計、成功覆蓋率、重試次數、被拒絕的引用數、耗時與 token |
| `keyframes/*.png` | 原解析度證據幀，檔名含影格 ID 與時間碼 |
| `windows/w0001.json` | 每次呼叫的檢查點，含模型原始回覆 |

區間狀態：

| 狀態 | 意義 | 處理 |
|---|---|---|
| OK | 回覆通過解析與校驗 | |
| BLOCKED | 後端拒答或內容過濾 | 不改寫重送，僅記錄 |
| TRUNCATED | 輸出達到 `max_tokens` | 調高 `max_tokens` 或調低 `max_frames_per_call` |
| INVALID | 重試後仍無法解析成約定的 JSON | 檢查點內保留原始回覆 |
| FAILED | 連線或 HTTP 錯誤 | 訊息含後端回傳內容 |

## 剪接點

剪接點預設由 ffmpeg 的場景變化分數決定（`sampling.scene_threshold`，預設 0.3），不由模型判斷；同一支影片、同一門檻、同一版 ffmpeg 的結果固定。

- 偵測到的剪接點會告知模型（以它看得到的影格 ID 表示），並要求 beat 不得跨越；跨越的 beat 會讓 G5 判 FAIL。
- `two_pass` 下，每個剪接點前後一秒一律精讀。
- 每個 beat 會標上所屬的 Shot 編號。
- 溶接與淡入淡出是漸變，通常偵測不到。誤判偏多時調高門檻，漏判偏多時調低，並用 golden set 的 `shot_precision` / `shot_recall` 驗證。
- 設 `sampling.scene_detection: false` 可改回採用模型回報的剪接點。

## 生成卡

```bash
vpp cards <影片名>_output/run-<指紋> --config config.yaml   # 對已完成的觀察產生卡
vpp run /path/to/clip.mp4 --config config.yaml --cards       # 觀察全部成功後接著產生卡
```

每個 beat 一張卡，輸出在執行目錄的 `cards/`：

| 檔案 | 內容 |
|---|---|
| `index.md` | 卡片清單、未產出的卡、建議最先測試的卡 |
| `card_001.md` | 來源、必須保留與允許變更、生成設計項目、英文 Prompt、驗收條件、原片證據幀 |
| `card_001.prompt.txt` | 只有英文 Prompt，可直接貼入影片模型或交給腳本 |
| `card_001.json` | 結構化資料與檢查點 |

程式會擋下的情況（視為無效並重試）：Prompt 任一區塊空白、含中日韓文字、引用其他卡或鏡頭、驗收條件不是三到五項。
驗收條件引用了該 beat 沒有的證據幀時，該引用會被清除並計數。所有卡的生成驗收狀態固定為「待驗證」。

生成卡階段只讀文字，不看影格；它有自己的檢查點，換生成卡用的模型不會讓觀察結果重跑。

## 短文、審查與 Gate

```bash
vpp run /path/to/clip.mp4 --config config.yaml --full   # 全部階段；結束碼 0 代表 DoD 達成
vpp narrative <執行目錄> --config config.yaml            # 完整表演短文 -> narrative.md
vpp review <執行目錄> --config config.yaml               # 一致性審查 -> review.json
vpp gates <執行目錄>                                     # 重算 gates.md / gates.json
```

每個指令結束時都會重算 Gate 總表。Gate 只讀執行目錄裡的檔案，判定依據如下：

| Gate | 判定依據 | 性質 |
|---|---|---|
| G1 Source Integrity | 來源檔名、雜湊、片長、解析度、取樣方式、音訊狀態、覆蓋率皆已記錄 | 規則 |
| G2 Performance Coverage | 所有區間分析成功且有 beat；有拒答區間為 BLOCKED，其他失敗為 FAIL | 規則（只看覆蓋率） |
| G3 Evidence Integrity | 每個 beat 至少一張關鍵幀，檔案存在且為 PNG | 規則 |
| G4 Spatial Consistency | 主動者都在角色清單內；加上模型審查未指出空間矛盾 | 規則＋模型審查 |
| G5 Temporal Consistency | beat 依序、不跨剪接點、關鍵幀順序與範圍正確；加上模型審查未指出時間矛盾 | 規則＋模型審查 |
| G6 Prompt Independence | 每個 beat 都有卡，卡與目前觀察一致，11 區塊皆為英文且未引用其他卡 | 規則 |
| G7 Verification Readiness | 每張卡三到五項驗收條件，皆有時間範圍，至少一項對應原片證據幀 | 規則 |

- 沒執行的階段一律 BLOCKED，不會被當成通過。
- G4、G5 的 PASS 表示規則檢查通過且模型審查未指出矛盾；這是模型判斷，不是人工確認，總表裡會寫明。
- 觀察內容改變後，舊的審查、短文與卡會被判定為過期。
- DoD：G1–G7 全部 PASS，且報告、關鍵幀、短文、生成卡齊全。生成影片的驗收狀態另計，固定為「待驗證」。

短文、審查與生成卡共用 `cards.llm` 指定的文字模型（未設定時用 `llm`）。

後端若回 HTTP 400 表示不支援結構化輸出，請在設定加上 `llm.response_format: "none"`。

| 模組 | 職責 |
|---|---|
| `vpp/config.py` | 設定校驗、checkpoint 指紋 |
| `vpp/planning.py` | 固定切片、區間正規化、兩層覆蓋規劃、影格預算切分 |
| `vpp/timeline.py` | 音訊時間軸與停頓標記 |
| `vpp/parsing.py` | 從模型輸出取出 JSON，失敗即拋錯 |
| `vpp/keyframes.py` | 影格 ID 索引與關鍵幀校驗 |
| `vpp/media.py` | ffprobe 來源資訊、逐時間碼抽幀、原解析度 PNG、音軌抽取、場景偵測 |
| `vpp/store.py` | 原子寫檔、以指紋為鍵的執行目錄 |
| `vpp/golden.py` | golden set 清單與標註的格式校驗 |
| `vpp/humanreview.py` | 人工覆核檔的讀寫與統計 |
| `vpp/scoring.py` | 剪接點與 beat 的配對評分、兩次執行比較 |
| `vpp/sheet.py` | 帶影格 ID 與時間碼的 HTML 縮圖總表 |
| `vpp/llm.py` | OpenAI 相容呼叫、傳輸層重試、結果狀態判定 |
| `vpp/schema.py` | 模型回覆的格式 |
| `vpp/assemble.py` | 影格 ID 轉時間、跨區間去重 |
| `vpp/pipeline.py` | 主流程與檢查點 |
| `vpp/report.py` | 報告輸出 |
| `vpp/cards.py` | 生成卡階段：格式校驗、Prompt 組裝、索引 |
| `vpp/textstages.py` | 完整表演短文、一致性審查 |
| `vpp/gates.py` | G1–G7 判定與 DoD |
| `vpp/audio.py` | faster-whisper 轉錄 |
| `vpp/prompts/` | 觀察與粗掃提示詞、兩種模式的差異段落 |
| `vpp/cli.py` | `vpp run`、`cards`、`narrative`、`review`、`gates`、`doctor`、`probe`、`sheet`、`golden check`、`eval score`、`eval compare` |

Golden set 的提供方式與指標定義見 `golden/README.md`。

## 安裝

| 平台 | ffmpeg |
|---|---|
| Windows | `winget install Gyan.FFmpeg` |
| macOS | `brew install ffmpeg` |
| Linux | 套件管理器安裝 `ffmpeg` |

```bash
pip install -e ".[dev,audio]"
cp config.example.yaml config.yaml
vpp doctor --config config.yaml
```

## 測試

```bash
pip install -e ".[dev]"
pytest
```
