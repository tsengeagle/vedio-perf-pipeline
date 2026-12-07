# 交接文件

適用對象：接手維護或繼續開發 `vpp` 的人。使用方式見 [`README.md`](../README.md)，本文件說明為什麼這樣設計、哪裡還沒驗證、接下來該做什麼。

最後更新：2026-12-07（PR #1）

## 1. 一句話現況

程式功能齊全、140 個測試在三個平台通過，但**從未對真實模型跑過**。下一件事是在目標機器上跑第一支真實短片。

## 2. 背景與已定案決策

原始做法是把 `dual-mode-prompt.md` 貼進對話介面手動分析。`規劃.md` 與 `討論.md` 提出單檔 `pipeline.py` 加 Docker 的草稿；本專案把它重構成可測試的套件。兩份舊文件已被本文件與 README 取代，僅供追溯。

| 決策 | 內容 | 理由 |
|---|---|---|
| 目標硬體 | Mac mini 32 GB；VLM 以原生 Ollama 或 LM Studio 執行 | 使用者指定 |
| 起步模型 | `qwen2.5vl:7b` | 32 GB 下最穩；更大的模型待 golden set 比較 |
| 片長 | 會超過 5 分鐘 | 所以切分單位是「每次呼叫的影格數」而不是秒數 |
| 平台 | Windows、macOS、Linux 原生；不用 Docker | 使用者要求跨平台；macOS 的容器用不到 GPU |
| 雲端與地端 | 流程完全一致，只差模式提示詞；雲端也上傳影格 | 使用者明確決定 |
| 拒答處理 | 標為 BLOCKED，不改寫重送 | 可追溯；不做規避 |
| 關鍵幀 | 模型只能引用影格 ID | 自由時間碼會產生不存在的畫面 |
| 剪接點 | ffmpeg 場景分數決定 | 可重現；不佔模型的注意力 |
| Golden set | 影片不進 repo，只進標註與覆核檔 | 檔案大小與授權 |

## 3. 架構

```mermaid
flowchart TD
    V[來源影片] --> P[probe + sha256]
    P --> FP[指紋 = 設定 + 提示詞 + 影片雜湊]
    FP --> RD[(run-指紋/)]
    V --> SC[場景偵測 shots.json]
    V --> AU[音訊時間軸 audio_timeline.json]
    SC --> PL[規劃 plan.json]
    V -->|two_pass 粗掃| PL
    PL --> W[依影格上限切成 windows]
    W -->|影格 + 音訊 + 剪接點 + 前段狀態| O[VLM 觀察 windows/wNNNN.json]
    V --> SA[聲音活動 sound_activity.json]
    AU --> O
    SA --> O
    SC --> O
    O --> AS[組裝：影格 ID 轉秒、去重、Shot 編號]
    AS --> KF[原片 PNG keyframes/]
    AS --> OBS[observation.json / report.md / health.json]
    OBS --> C[生成卡 cards/]
    OBS --> N[短文 narrative.md]
    OBS --> R[一致性審查 review.json]
    OBS & KF & C & N & R --> G[gates.md]
    OBS --> E[eval score + 人工覆核]
```

觀察階段是唯一看影格的階段。生成卡、短文、審查都是純文字，讀 `observation.json`。

### 模組

| 模組 | 職責 | 有無副作用 |
|---|---|---|
| `config.py` | 設定校驗、指紋 | 純 |
| `planning.py` | 固定切片、區間清洗、兩層覆蓋規劃、影格預算切分 | 純 |
| `timeline.py` | 音訊時間軸與停頓 | 純 |
| `parsing.py` | 從模型輸出取 JSON，失敗即拋錯 | 純 |
| `keyframes.py` | 影格 ID 索引與關鍵幀校驗 | 純 |
| `schema.py` | 觀察與粗掃的回覆格式 | 純 |
| `assemble.py` | 影格 ID 轉時間、跨區間去重 | 純 |
| `scoring.py` | 評分與比較 | 純 |
| `media.py` | ffprobe、抽幀、PNG、音軌、場景偵測 | 呼叫 ffmpeg |
| `store.py` | 原子寫檔、執行目錄 | 檔案 |
| `llm.py` | OpenAI 相容呼叫（標準函式庫）、狀態判定 | 網路 |
| `audio.py` | faster-whisper 轉錄 | 載入模型 |
| `pipeline.py` | 觀察階段主流程與檢查點 | 全部 |
| `cards.py` | 生成卡階段 | 網路、檔案 |
| `textstages.py` | 短文與一致性審查 | 網路、檔案 |
| `gates.py` | G1–G7 與 DoD；只讀執行目錄 | 檔案 |
| `golden.py`、`humanreview.py`、`sheet.py` | golden set 校驗、人工覆核檔、縮圖總表 | 檔案 |
| `report.py` | 報告輸出 | 純 |
| `cli.py` | 指令列 | |
| `prompts/` | 提示詞；`modes/` 下是兩種模式的差異段落 | |

## 4. 必須維持的不變式

改程式時請不要破壞這幾條，測試也是圍繞它們寫的。

1. **證據只能來自模型看過的影格。** beat 起訖、關鍵幀、剪接點、審查指出的 beat 編號、驗收條件的證據幀，全部經過「是否存在」的校驗，不存在就拒絕並計數。
2. **影格 ID 與時間碼一一對應。** 抽幀是逐時間碼擷取，證據 PNG 與模型看到的縮圖是同一格。
3. **全片每一秒都有歸屬。** `two_pass` 的非轉折區段走粗讀，不會跳過；粗掃失敗的區段改精讀。
4. **檢查點以輸入為鍵。** 觀察用整體指紋；生成卡、短文、審查用各自的鍵（提示詞、模型、觀察內容雜湊）。輸入一變就不沿用。
5. **不能判定就不是 PASS。** 沒執行的階段是 BLOCKED；後續階段的結果過期時視同沒執行。
6. **模型結果與傳輸錯誤分開處理。** 傳輸錯誤重試；拒答與截斷不重試；無法解析的回覆有限次重試後標 INVALID 並保留原文。
7. **兩種模式共用同一條程式路徑。** 模式只決定載入 `prompts/modes/` 下哪個檔案。
8. **寫檔都是原子的，文字一律 UTF-8，外部指令不經 shell。** 這是跨平台與續跑的基礎。

## 5. 測試策略

| 層級 | 方式 | 位置 |
|---|---|---|
| 純函式 | 直接單元測試 | `test_config`、`test_planning`、`test_timeline`、`test_parsing`、`test_keyframes`、`test_scoring`、`test_humanreview`、`test_golden` |
| 媒體 | 真實 ffmpeg 對 lavfi 合成影片 | `test_media`、`test_sheet`、`test_scenes` |
| 流程 | 假的 OpenAI 相容伺服器（`tests/fake_llm.py`），可排程每次回覆 | `test_pipeline`、`test_cards`、`test_gates`、`test_cli` |

- 假伺服器會記錄每個請求，測試可以斷言「模型被告知了什麼」與「呼叫了幾次」。
- CI 設 `VPP_REQUIRE_FFMPEG=1`，缺 ffmpeg 時測試失敗而不是略過。
- CI 曾抓到兩個跨平台問題：新舊版 ffmpeg 對「時間碼超過片尾」的回報方式不同；Windows 檔名不能含 `<` `>`。

## 6. 尚未驗證

| 項目 | 風險 | 怎麼驗證 |
|---|---|---|
| 真實 VLM 能否穩定輸出觀察 JSON | 高；欄位多，7B 模型可能常 INVALID 或 TRUNCATED | 跑短片看 `health.json` 的狀態分布與重試數 |
| `response_format: json_schema` 在 Ollama、LM Studio 的相容性 | 中；不支援時整批 FAILED | `vpp doctor` 的 model test 會實測並提示是否改成 `none` |
| Ollama 的 context 長度 | 中；據我所知 OpenAI 相容端點無法在請求中設定 `num_ctx`，超量會被靜默截斷，**此點未查證** | 比較 8 張與 16 張影格的結果品質 |
| `audio.py` | 中；從未執行，參數沿用草稿 | 用有語音的短片跑一次 |
| 場景門檻 0.3 | 低；可調 | golden set 的 `shot_precision`、`shot_recall` |
| 提示詞品質 | 未知 | golden set 加人工覆核 |

## 7. 已知限制

- 文字形式的拒答會被歸為 INVALID 而不是 BLOCKED。
- TRUNCATED 的區間會自動切半重試，但只切兩層；切半後任一半失敗，整個區間算失敗，重跑時會從頭再試。切點兩側的 beat 可能被拆成兩個。
- 抽幀每張影格啟動一次 ffmpeg；5 分鐘、2 FPS 約 600 次。相對推論時間可忽略，但不是零。
- 送給模型的縮圖與 `audio.wav` 預設留在執行目錄；用 `vpp clean` 或 `vpp run --clean` 刪除。
- 跨區間去重的規則是「後一區間的 beat 起點落在前一區間的時間範圍內、與既有 beat 起點相差 1 秒內、主動者不衝突」，快節奏內容仍可能誤併。
- 一致性審查與短文超過 40 個 beat 會分段；跨段的矛盾審查抓不到。
- G2 只檢查覆蓋率，不檢查兩個角色的描述粒度是否對等。
- G4、G5 依賴模型審查，審查模型本身可能漏報。
- 音訊有語音逐字稿、停頓，以及以音量判定的「有聲音／靜音」時間軸；無法分辨聲音的種類（呼吸、嘆氣、音樂），也沒有語者分離。靜音門檻 -35 dB 未以真實素材校正。
- 溶接與淡入淡出通常偵測不到。
- 「建議最先測試」的卡是依證據完整度與時長排序，不是內容判斷。
- 人工覆核的判定只對完全相同的描述文字有效；換模型或提示詞後要重新覆核。
- `health.json` 的 `llm_calls`、`tokens`、`elapsed_seconds` 只計本次執行，續跑時數字較小；`model_seconds` 是所有區間的累計，評測用的是它。
- macOS 的 CI runner 在私有 repo 的計費分鐘數是 Linux 的 10 倍。CI 只在 PR 與推送到 `main` 時執行，沒開 PR 的分支不會被測試。

## 8. 與 `dual-mode-prompt.md` 的差異

| 差異 | 說明 |
|---|---|
| 新增「角色一律為成年的原創角色，不得出現真實人物姓名或可識別身份」 | 寫在 `prompts/cards.md`，兩種模式都適用 |
| SFW 生成卡條文 | 原文是「確保可通過雲端影片模型審查」；改為「產出的英文 Prompt 不得包含裸露或成人內容」，約束內容本身 |
| G4、G5 | 原文未定義判定方法；實作為規則檢查加模型審查 |
| 觀察多了 `camera` 與 `setting` 欄位 | 生成卡的攝影與風格區塊需要 |
| 每個 beat 的 Before/Transition/After | 提示詞要求盡量提供，但不強制；沒有任何有效關鍵幀時自動補起點影格 |
| 多支影片 | `vpp run` 給資料夾時逐支處理，彼此獨立，不合併角色或情節 |

## 9. 接下來的工作

依序進行，前一步的結果決定後一步怎麼做。

1. **第一次真實執行。** 在目標機器上 `vpp doctor` 通過後，用 30 秒內的短片跑 `vpp run --full`。保存 `gates.md`、`health.json`、`report.md`。
2. **穩定度調整。** 依狀態分布調整 `max_frames_per_call`、`max_tokens`、`response_format`。若 INVALID 仍多，考慮精簡觀察的 JSON 格式，或把觀察拆成兩次呼叫。
3. **建立 golden set。** 三支 SFW 短片：單鏡雙人接觸、含剪接的對戲、超過 5 分鐘的長片。流程見 `golden/README.md`。
4. **取得基準。** 跑 `vpp eval batch`，完成第一輪人工覆核後再跑一次。之後任何調整都用 `vpp eval compare` 對照兩份 `summary.json`。
5. **視基準結果再做的項目：**
   - 比較更大的 VLM。
   - 訂出各指標的合格門檻並寫成本機 Gate。

## 10. 常見修改怎麼做

| 想做的事 | 改哪裡 | 注意 |
|---|---|---|
| 調整提示詞 | `vpp/prompts/*.md` | 觀察與粗掃的提示詞屬於指紋，改了會開新的執行目錄；其他提示詞只讓對應階段重跑 |
| 調整兩種模式的差異 | `vpp/prompts/modes/` | `MODE_X.md` 用於觀察與短文，`MODE_X.cards.md` 用於生成卡 |
| 新增觀察欄位 | `schema.py`、`prompts/observe.md`、`assemble.py` | 假伺服器的預設回覆在 `tests/fake_llm.py` |
| 新增設定欄位 | `config.py` | 不影響模型輸入輸出的欄位要加進 `_FINGERPRINT_EXCLUDE` |
| 新增 Gate 規則 | `gates.py` | 理由欄要寫明檢查了什麼、沒檢查什麼 |
| 新增模型結果狀態 | `llm.py` 的 `_interpret` | 同時更新 `gates.py` 對該狀態的 PASS、FAIL、BLOCKED 歸類 |
| 新增指令 | `cli.py` | 錯誤統一轉成結束碼 1；有缺口用 2 |
