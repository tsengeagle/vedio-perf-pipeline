# 交接文件

適用對象：接手維護或繼續開發 `vpp` 的人。使用方式見 [`README.md`](../README.md)，一步一步的操作範例見 [`WALKTHROUGH.md`](WALKTHROUGH.md)，本文件說明為什麼這樣設計、哪裡還沒驗證、接下來該做什麼。

最後更新：2026-12-08

## 1. 一句話現況

程式功能齊全、206 個測試在三個平台通過，已在 Windows 上對真實模型跑通一支 35.5 秒的短片（clip02）與一支 217 秒的長片。**2026-12-08 起主流程改為：先逐鏡頭認角色、由人覆核，再逐人觀察、依「誰在動」合併成 beat。** 在 clip02 上，描述的人工覆核正確率由 0.333 升到 0.833（各 6 筆、單次執行，見 9.0）。較早的長片問題（beat 太瑣碎、語音被判為沒有語音、動作細節是概括而非畫面事實）見 9.1。

| 項目 | 狀態 |
|---|---|
| Repo | `tsengeagle/video-perf-pipeline`；2026-12-07 由 `vedio-perf-pipeline` 更名，舊網址會自動轉址 |
| 程式碼位置 | `main`；PR #1–#28 皆已合併。#22–#28 是本文件 9.0 所述的角色掃描與覆核、逐人觀察、合併改造、代號防護、window 改名為 segment、覆核頁畫框 |
| CI | `main` 的最新 commit（PR #28 的合併）通過 |
| 真實執行 | 2026-12-07 在 Windows（RTX 4060 Ti 8 GB、32 GB RAM、LM Studio）完成第一次；結果見 9.1 |
| Golden set | 建立中。clip02 已標註（8 個 beat、5 個剪接點）並完成兩輪描述覆核，標註、清單與覆核檔都已提交（PR #21、#27）。clip01、clip03 未做（見 9.3） |

已具備的能力：

| 類別 | 內容 |
|---|---|
| 觀察 | 場景偵測、兩階段取樣、依影格上限切分、截斷時自動切半重試、原片關鍵幀、Shot 與 Beat 編號；角色掃描（逐鏡頭認人）、角色覆核頁（含模型方框與手畫方框）、逐人觀察、依「誰在動」合併 |
| 音訊 | 語音逐字稿與停頓（faster-whisper）、有聲音／靜音時間軸（ffmpeg） |
| 文字階段 | 生成卡、完整表演短文、一致性審查（可指定獨立的審查模型，可選擇對照證據影格） |
| 治理 | G1–G7 總表與 DoD、檢查點與續跑、五種模型結果狀態 |
| 評測 | 標註頁、縮圖總表、標註校驗、單支與批次評分、兩次結果比較、人工覆核檔、管線健康度指標 |
| 操作 | 環境檢查（含實際看圖測試）、資料夾批次執行、中間檔清理 |

### 接手時先確認

- 本機既有的 clone 若仍指向舊名稱，執行 `git remote set-url origin https://github.com/tsengeagle/video-perf-pipeline.git`。
- 雲端工作階段的 repo 存取是綁定名稱的；以舊名稱建立的工作階段需要重新加入 `video-perf-pipeline` 才能推送或呼叫 GitHub API。
- 工作目錄名稱若仍是 `vedio-perf-pipeline` 不影響執行，套件名稱是 `vpp`。

## 2. 背景與已定案決策

原始做法是把 `dual-mode-prompt.md` 貼進對話介面手動分析。`規劃.md` 與 `討論.md` 提出單檔 `pipeline.py` 加 Docker 的草稿；本專案把它重構成可測試的套件。兩份舊文件已被本文件與 README 取代，僅供追溯。

| 決策 | 內容 | 理由 |
|---|---|---|
| 目標硬體 | Mac mini 32 GB；VLM 以原生 Ollama 或 LM Studio 執行 | 使用者指定 |
| 後端的啟動與模型載入 | 不由 `vpp` 處理，只寫在 README | 管線維持後端中立，只認 OpenAI 相容端點；各後端的啟動與載入方式不同 |
| 首次驗證硬體 | Windows，RTX 4060 Ti 8 GB VRAM、32 GB RAM | Mac mini 暫時無法使用；8 GB 偏緊，參數要保守 |
| 首次驗證的後端 | LM Studio | 該機器的網路連不上 Ollama 的模型下載主機，Hugging Face 可用 |
| 起步模型 | Qwen2.5-VL 7B（實際使用 `qwen2.5-vl-7b-instruct-abliterated`，Q4_K_S） | 兩台機器都放得下；更大的模型待 golden set 比較 |
| 視窗不跨剪接點 | 每個鏡頭各自切視窗 | 模型一次只看同一個鏡頭的影格，beat 就不會跨越剪接點（PR #6） |
| 重試時告知原因 | 回覆未通過校驗時，把上次的回覆與錯誤訊息附在重試請求中 | 盲目重試常重犯同樣的錯；clip02 生成卡由 12/13 提升到 13/13（單次比較） |
| 審查模型 | `review.llm` 可獨立指定；`review.frames` 可讓它對照證據影格 | 讓不同的模型檢查觀察結果，避免同一個模型審查自己（PR #9、#10） |
| beat 的單位 | `beats.unit: phase`：鏡頭為外框，鏡頭內描述相近的相鄰區間合併，上限 15 秒 | 每個區間固定回報一個 beat，beat 的形狀其實是區間的形狀，長片上過於瑣碎。分組用文字相似度的規則而不是模型：7B 模型實測只合併每批的前幾筆 |
| 氣氛與對話 | 氣氛是模型判斷，另立欄位並標明非觀察；對話直接取自語音轉錄，不經模型改寫 | 使用者要求；轉錄文字不能被模型捏造 |
| 標註方式 | 人看影片獨立標註；標註頁只預先標出剪接點候選，不預填模型的 beat | 預填會讓標註被模型的切法帶著走，量出來的數字偏樂觀 |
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
    PL --> W[依影格上限切成 segments]
    W -->|影格 + 音訊 + 剪接點 + 前段狀態| O[VLM 觀察 segments/sNNNN.json]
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

觀察階段是唯一從影片取樣影格的階段。生成卡、短文、審查讀 `observation.json`；其中審查在 `review.frames` 開啟時會另外附上已存下來的證據幀，其餘都是純文字。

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
| `phases.py` | 把逐段記錄合併成動作階段：分組（純；逐人觀察的記錄看「在動的人是否相同」，其餘看描述相似度）、請模型改寫每組的描述與氣氛、把轉錄的對話分配給 beat | 網路、檔案 |
| `cast.py` | 角色掃描：每個鏡頭取樣幾張影格問「有誰」，以外觀描述核對代號（`settle`）；逐張影格問方框（`locate`）；讀取並套用人工覆核（`apply_review`）；把確認過的方框轉成位置文字（`confirmed_places`） | 網路、檔案 |
| `castpage.py`、`cast.html` | 角色覆核頁：單一 HTML 檔，改角色描述與代號、合併、各鏡頭在場的人、修正或手畫方框；存檔在瀏覽器端完成 | 檔案 |
| `people.py` | 逐人觀察：對在場的每個人各問一筆（有沒有動、做了什麼、最後的姿勢），由回答決定主動者，轉成與一般觀察相同的形狀 | 網路 |
| `reviewpage.py`、`review.html` | 描述覆核頁；執行的角色代號和標註不同時會提示並改用標註的代號顯示 | 檔案 |
| `textstages.py` | 短文與一致性審查 | 網路、檔案 |
| `gates.py` | G1–G7 與 DoD；只讀執行目錄 | 檔案 |
| `golden.py`、`humanreview.py`、`sheet.py` | golden set 校驗、人工覆核檔、縮圖總表 | 檔案 |
| `annotate.py`、`annotate.html` | 標註頁：單一 HTML 檔，內嵌影片位址、偵測到的剪接點與既有標註；存檔在瀏覽器端完成，沒有伺服器 | 檔案 |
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
6. **模型結果與傳輸錯誤分開處理。** 傳輸錯誤重試；拒答與截斷不重試；無法解析或未通過校驗的回覆有限次重試（重試時附上上次的回覆與錯誤原因），仍失敗就標 INVALID 並保留原文。
7. **兩種模式共用同一條程式路徑。** 模式只決定載入 `prompts/modes/` 下哪個檔案。
8. **寫檔都是原子的，文字一律 UTF-8，外部指令不經 shell。** 這是跨平台與續跑的基礎。

## 5. 測試策略

| 層級 | 方式 | 位置 |
|---|---|---|
| 純函式 | 直接單元測試 | `test_config`、`test_planning`、`test_timeline`、`test_parsing`、`test_keyframes`、`test_scoring`、`test_humanreview`、`test_golden` |
| 媒體 | 真實 ffmpeg 對 lavfi 合成影片 | `test_media`、`test_sheet`、`test_scenes`、`test_annotate` |
| 媒體 | 靜音偵測（真實 ffmpeg 對合成音訊） | `test_extras` |
| 流程 | 假的 OpenAI 相容伺服器（`tests/fake_llm.py`），可排程每次回覆 | `test_pipeline`、`test_cards`、`test_gates`、`test_cli`、`test_doctor`、`test_split_and_batch`、`test_extras` |

- 假伺服器會記錄每個請求，測試可以斷言「模型被告知了什麼」與「呼叫了幾次」。
- CI 設 `VPP_REQUIRE_FFMPEG=1`，缺 ffmpeg 時測試失敗而不是略過。
- 測試共用的設定在 `tests/test_pipeline.py` 的 `make_cfg`；它預設關閉語音轉錄與聲音活動，需要時個別打開。
- CI 只在 PR 與推送到 `main` 時執行。

CI 抓到過的跨平台問題，改相關程式時請留意：

| 問題 | 處理 |
|---|---|
| 新舊版 ffmpeg 對「時間碼超過片尾」的回報方式不同（結束碼 0 但不出檔，或非 0） | `media._grab` 把片尾一秒內的失敗視為「沒有這一格」，其他位置才算錯誤 |
| Windows 檔名不能含 `<` `>` | 測試改用其他特殊字元 |
| Windows 的 `time.monotonic()` 約 16 毫秒才跳一次，快速呼叫會量到 0 | 模型呼叫耗時改用 `time.perf_counter()` |

## 6. 驗證狀態

已在真實環境確認（Windows、LM Studio、clip02，皆為少數幾次執行的結果）：

| 項目 | 結果 |
|---|---|
| 真實 VLM 能否輸出觀察 JSON | 可以。15 個視窗全部 OK，13 個 beat，沒有 beat 跨越剪接點 |
| 模型是否讀得到影格 | `vpp doctor` 的 model test 對 `qwen2.5-vl-7b-instruct-abliterated` 與 `google/gemma-4-e4b` 都通過 |
| `response_format: json_schema` 在 LM Studio | 可用（上述兩個模型） |
| 生成卡、短文、審查、Gate | 跑通；13/13 張卡 OK，G1–G7 PASS，DoD 達成 |
| 場景偵測 | clip02 的 5 個剪接點人工看過皆為真的硬切；門檻由 0.3 降到 0.05 結果不變 |
| README 的 Windows 安裝步驟 | Python、ffmpeg、虛擬環境、`pip install -e` 可用；Ollama 那兩行在該機器的網路下無法下載模型 |

仍未驗證：

| 項目 | 風險 | 怎麼驗證 |
|---|---|---|
| 觀察內容是否正確 | 高；已看到錯誤描述、相鄰 beat 重複、角色代號互換（見 9.1） | golden set 評分加人工覆核 |
| 觀察階段在 context 16384 下的行為 | 中；clip02 的觀察是在 LM Studio 自動載入（context 128000）時跑的，之後只有文字階段在 16384 下跑過 | 以 16384 重跑觀察，確認沒有輸入被截掉、並記錄耗時 |
| `response_format: json_schema` 在 Ollama 的相容性 | 中；不支援時整批 FAILED | `vpp doctor` 的 model test |
| Ollama 的 context 長度 | 中；據我所知 OpenAI 相容端點無法在請求中設定 `num_ctx`，超量會被靜默截斷，**此點未查證** | 比較 8 張與 16 張影格的結果品質 |
| `audio.py` 的轉錄品質 | 中；第一次實跑（217 秒的日語素材）語音偵測判定整支沒有語音，逐字稿為空，所以轉錄出來的文字品質仍未驗證。關掉語音偵測時 Whisper 會對非語音的聲音產生重複字串之類的幻覺，所以預設保持開啟 | 用確定有清楚對白的短片跑一次（Tears of Steel 為英語，設 `audio.language: en`） |
| `beats.unit: phase` 的效果 | 中；實跑一次，103 筆逐段記錄合併為 38 個 beat、38 次改寫全部 OK，但合併得對不對、`similarity` 0.5 是否合適都沒有量過 | golden set 的 beat 精確率與召回率，比較 `segment` 與 `phase` |
| `two_pass` 與長片 | 中；真實模型只跑過 35.5 秒的 `fixed` | 跑 clip03（整支 Tears of Steel） |
| 靜音門檻 -35 dB | 低；有配樂或環境音的影片可能整段判為有聲音 | 看 `sound_activity.json` 是否合理 |
| 截斷後切半重試的實際效果 | 低；邏輯已測，clip02 沒有觸發 | 看 `segments_split` 與切半區間的描述是否連貫 |
| 重試時告知原因 | 低；真實模型只在生成卡階段觸發過 | 觀察與審查階段出現 INVALID 時看重試是否修正 |
| 標註頁以 `file://` 開啟時的存檔對話框 | 低；只透過本機 HTTP 伺服器在 Chrome 實測過，失敗時會退回下載 | 實際標註時確認 |
| 提示詞品質 | 未知 | golden set 加人工覆核 |
| 逐人觀察與新合併在其他影片上的效果 | 高；只在 clip02 量過，且每次執行的切法會變（取決於模型對「有沒有動」的判斷） | 補齊 golden set 後批次評分，同一設定跑數次 |
| 把人工確認的方框位置交給逐人觀察是否有幫助 | 未知；功能已合併（PR #28），還沒有用帶方框的覆核重跑過 | 使用者在覆核頁補框存檔後重跑 clip02，比較描述覆核 |
| Qwen3-VL 的方框座標 | 低；要求 0–1000 的相對座標時實測可用，沒有對照官方文件 | 查文件或換解析度比對 |
| 覆核頁以 `file://` 開啟時的行為 | 低；自動化只透過本機 HTTP 伺服器測過（影片不會載入），使用者實際以 `file://` 操作並存檔成功 | 持續由實際使用確認 |

## 7. 已知限制

- 文字形式的拒答會被歸為 INVALID 而不是 BLOCKED。
- TRUNCATED 的區間會自動切半重試，但只切兩層；切半後任一半失敗，整個區間算失敗，重跑時會從頭再試。切點兩側的 beat 可能被拆成兩個。
- 抽幀每張影格啟動一次 ffmpeg；5 分鐘、2 FPS 約 600 次。相對推論時間可忽略，但不是零。
- 送給模型的縮圖與 `audio.wav` 預設留在執行目錄；用 `vpp clean` 或 `vpp run --clean` 刪除。
- 跨區間去重的規則是「後一區間的 beat 起點落在前一區間的時間範圍內、與既有 beat 起點相差 1 秒內、主動者不衝突」，快節奏內容仍可能誤併。
- 一致性審查與短文超過 40 個 beat 會分段；跨段的矛盾審查抓不到。
- G2 只檢查覆蓋率，不檢查兩個角色的描述粒度是否對等。
- `phase` 的分組只看相鄰描述的文字重疊，不看畫面。模型換一種說法描述同一個動作會被切開，兩個不同動作用了相近的句子會被併在一起。
- 逐人觀察的記錄改以「在動的人是否相同」分組：beat 的邊界只會落在區間的邊界上（模型回報的動作起訖影格幾乎都是區間的第一張與最後一張）；同一個人不停下來就換一件事做，分不出來；所有人都沒動的區間併成一個長 beat，不受 `max_seconds` 限制。
- 逐人觀察只描述在場名單上的人。名單漏了誰（常是背景裡又小又暗的人，模型掃描會漏，人看縮圖也會漏），後面就不會寫到誰。
- 背景人物常被模型略過不回報（程式補上「模型沒有回報這個人」並在合併時略去），或被套上另一個人的姿勢。
- 逐人觀察的合併只有在記錄寫到表情改變或對話時才寫氣氛；clip02 上氣氛欄位全部留白。
- 評分會自動找執行與標註之間最佳的角色代號對應；不是原樣對應時會在評分輸出與覆核頁提示。對應是由配對到的主動者推得的，配對太少時可能推不出來。
- 合併後的描述與氣氛由文字模型改寫，可能漏掉或扭曲原本的內容；`observation.json` 的 `segment_beats` 保留了合併前的記錄供查對。
- 語音轉錄只處理說話。呼吸、嘆息、笑聲等非語言的聲音不會被轉出來，沒有語者分離，對話不標示是誰說的。
- G4、G5 依賴模型審查，審查模型本身可能漏報。
- `review.frames` 讓審查模型對照證據影格。在 clip02（13 個 beat、36 張影格）以 `google/gemma-4-e4b` 連跑三次，一次指出 2 項與畫面不符（人工核對屬實），另兩次 0 項；已知的錯誤描述（沒人碰的果汁盒被寫成吃零食）三次都沒有被指出。它能抓到一部分錯誤，但不穩定也不完整，不能取代 golden set 與人工覆核。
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
| G4、G5 | 原文未定義判定方法；實作為規則檢查加模型審查。`review.frames` 開啟時，含義擴大為「記錄自身不矛盾，且與證據影格相符」 |
| 觀察多了 `camera` 與 `setting` 欄位 | 生成卡的攝影與風格區塊需要 |
| 每個 beat 的 Before/Transition/After | 提示詞要求盡量提供，但不強制；沒有任何有效關鍵幀時自動補起點影格 |
| 多支影片 | `vpp run` 給資料夾時逐支處理，彼此獨立，不合併角色或情節 |

## 9. 接下來的工作

先看 9.0：那是目前定案要做的兩個方向與這台機器的現況。9.1 之後是較早排定的工作，依序進行，前一步的結果決定後一步怎麼做。

### 9.0 現在要做的事（2026-12-08 第二次定案）

本節取代同一天較早寫的版本。較早定的兩個方向中，方向一「改善提問的提示詞」由下面的流程改造接手並完成第一輪，原文留在本節後段供查；方向二「驗證音訊擷取能力」還沒開始。

#### 已完成：角色先行的流程（PR #22–#28）

使用者的判斷是：認角色需要人介入，先把「誰是誰」定下來，後面的不確定性會少很多。現在的流程：

1. **角色掃描**（`cast.scan`，預設開）：每個鏡頭取樣 4 張影格，問有幾個人、各自的外觀與位置，逐鏡頭累積角色表。
2. **方框**（`cast.boxes`，預設開）：逐張取樣影格問每個人在哪裡，只用於覆核。
3. **人工覆核**（`cast.review`，預設開）：`vpp run` 停下來（結束碼 3），使用者在 `cast_review.html` 改角色、各鏡頭在場的人、修正或手畫方框，存成 `cast_review.json`，再執行同一個指令。
4. **逐人觀察**（`observe.per_person`，預設關）：每個區間對在場的每個人各問一筆。
5. **合併**（`beats.unit: phase`）：在動的人相同的相鄰區間併成一個 beat，再請模型改寫。

使用者對 beat 的定義（2026-12-08）：角色有比較明顯的動作，或角色之間的互動；動作少的鏡頭用一個長 beat 描述；出現太短的次要角色可以不進；細微動作與表情等提高取樣率之後再看。

#### clip02 的結果

模型 `qwen3-vl-8b-instruct-abliterated`，都是單次執行，樣本很小，只能看方向。各列同時改了不只一個變數，無法分出各自的貢獻。

| 流程 | beat 數（標註 8） | precision | recall | 起點誤差（秒） | 主動者（可評筆數） |
|---|---|---|---|---|---|
| 只有模型，舊觀察 | 未記錄 | 0.500 | 0.625 | 未記錄 | 未記錄 |
| 角色覆核 + 舊觀察 | 9 | 0.556 | 0.625 | 0.325 | 1.000（5） |
| 角色覆核 + 逐人觀察，舊合併 | 15 | 0.533 | 1.000 | 0.177 | 1.000（7） |
| 角色覆核 + 逐人觀察 + 新合併 | 6 | 1.000 | 0.750 | 0.000 | 1.000 |

描述的人工覆核（`golden/reviews/clip02.yaml`）：舊基準 6 筆中 2 筆正確（0.333，7B 模型、舊流程）；新流程 6 筆中 5 筆正確、1 筆部分（0.833）。扣分的那一筆是鏡頭 3 的在場名單漏了背景的年輕人，PR #28 就是為了補這個洞。

仍然漏掉的兩個標註：13.5 秒（同一個人從起身換成說話、轉頭）與 33.6 秒（喝完飲料回到瞄準）。鏡頭 3 的「緩緩搖頭」時間對到了，內容沒有寫出來。

#### 這一輪學到的事（提示詞與模型行為）

- 提示詞裡給完整的 JSON 範例，模型會照抄範例的內容；改成欄位說明。
- 回覆格式裡的選填欄位會被省略；需要的欄位一律設為必填。
- 模式說明文字（`prompts/modes/`，為動作描述而寫）放進角色掃描的系統提示，模型會漏掉一個人、方框回空；角色掃描與方框都不帶模式文字。
- 影格標籤（`[F0012 | 6.00s]`）會讓方框的回答變空；方框一次只給一張影格、不加標籤。
- 「框出名單上的角色」回空，「框出每一個人再說是誰（或其他）」可用。
- 合併時給完整的角色表，模型會把不在場的人寫進描述；只給該鏡頭在場的人。
- 氣氛若不限制依據，每個 beat 都寫成「緊張、戒備」；現在只有記錄裡有表情改變或對話時才寫。
- 「有沒有動」的標準若不收緊，背景人物的微小晃動會把 beat 切碎；收緊後細微動作（搖頭）又會被判成沒動。這是取捨，還沒有兩全的做法。
- 角色覆核沿用模型給的代號，可能和標註檔的代號相反（clip02 就是）。評分會自動對應，但覆核頁逐筆對照時看起來每一筆都寫錯人；PR #25 加了提示並改用標註的代號顯示。

#### 下一步（依序）

1. **使用者在 clip02 的覆核頁補框並存檔**，然後重跑、評分、做描述覆核，看位置資訊有沒有幫助。覆核頁在 `C:/Users/tsengeagle/videos/tears-of-steel/clip02_people/run-e0e3f01bfb90/cast_review.html`。注意存檔時沒有標成 ✕ 的方框都算確認過；鏡頭 2 背景那個人的方框目前被標成 A（年長者），應該是 B。
2. 提高取樣率，處理細微動作與那兩個漏掉的 beat；模型呼叫時間會增加，要一起量。
3. 補齊 golden set（9.3），否則所有結論都只來自 clip02 一支。
4. 較大的一步：整條管線的操作介面（選影片、選參數、認角色、覆核、接著觀察），需要本機伺服器。使用者提過這個方向，決定先只做角色覆核頁。
5. 驗證音訊擷取能力（方向二，見下）。clip02 的聲音活動時間軸整段都是「有聲音」，對切 beat 沒有幫助。

#### 這台 Windows 機器上目前的狀態

| 項目 | 狀態 |
|---|---|
| 分支 | `main`，含 PR #28；沒有未提交的修改 |
| `config.yaml`（不進版控） | 模型已改為 `qwen3-vl-8b-instruct-abliterated`；`beats.unit: "phase"`；**沒有** `observe.per_person`，直接用它跑會做角色掃描與覆核，但觀察是舊的方式 |
| 實驗用設定 | `C:/Users/tsengeagle/Videos/my-test/model_compare/staged_observe_clip02/config_people.yaml`：同上再加 `observe.per_person: true`。同一個資料夾有這一輪的實驗腳本 |
| LM Studio | 載入 `qwen3-vl-8b-instruct-abliterated`，context 16384、parallel 1。執行 `lms` 前要先 `unset BUN_INSPECT` |
| clip02 的執行目錄 | `C:/Users/tsengeagle/videos/tears-of-steel/clip02_people/run-e0e3f01bfb90/`：最新一次，角色代號與標註一致（A 年長者、B 年輕人）；`cast_review.young_is_A.json` 是對調前的備份。同層的 `eval_review/` 是評分與描述覆核頁。`clip02_review/` 是較早的覆核（舊觀察） |
| 執行 Python | 用 repo 的 `.venv`（系統的 Python 沒有 pydantic）。完整測試約 5 分鐘 |
| 在 shell 裡操作執行目錄 | 區間檢查點的資料夾已改名為 `segments/`；舊的執行目錄開啟時會自動搬過來。這台機器的 Bash heredoc 會把反斜線減半，含反斜線的腳本要寫成檔案再執行 |
| 長片的執行目錄 | `C:/Users/tsengeagle/Videos/my-test/sspd-095-ub-part1_output/run-d5dbf3bd0491/`，仍是 7B、舊流程的結果（103 筆逐段記錄 → 38 個 beat）；剪接點門檻 0.2 的 3 個候選未經人工確認 |

#### 較早的方向一：改善提問的提示詞（原文，已由上面的流程接手）

起因：使用者用 217 秒的長片測試，發現模型把俯臥看成仰臥，人物的正反前後辨識不如預期。

已做的實驗（2026-12-08）：取該片 0、0.5、1、1.5、2 秒共 5 張影格，問「躺著的人臉朝哪、看到身體哪一面、是什麼姿勢」，以 JSON schema 限定選項，temperature 0.2，每種設定問 3 次。正確答案是俯臥（胸口朝床面、臀部抬高、頭轉向一側靠在枕頭上）。下表是答對俯臥的次數。

| 模型 | 圖寬 | 原本問法 | 加上姿勢定義 | 每次耗時 |
|---|---|---|---|---|
| `qwen2.5-vl-7b-instruct-abliterated`（現用） | 512 | 0 / 3 | 3 / 3 | 約 3 秒 |
| 同上 | 1024 | 0 / 3 | 1 / 3 | 約 3 秒 |
| `qwen3-vl-8b-instruct-abliterated` | 512 | 0 / 3 | 1 / 3 | 約 4 秒 |
| 同上 | 1024 | 0 / 3 | 3 / 3 | 約 4 秒 |
| `opengvlab_internvl3_5-14b` | 512 | 0 / 3 | 3 / 3 | 約 25 秒 |
| `google/gemma-4-e4b` | 512 | 0 / 3 | 1 / 3 | 約 13 秒 |
| 同上 | 1024 | 0 / 3 | 1 / 3 | 約 14 秒 |

「加上姿勢定義」是在問題前加這段：

```text
判斷前先讀這三個定義，以軀幹為準，不以頭為準：
- 俯臥：胸腹貼著床面，背部與臀部朝上。俯臥的人通常把頭轉向一邊，所以會看到側臉；看到側臉不代表側臥。
- 仰臥：背部貼著床面，胸腹朝上。
- 側臥：只有一側的肩膀與髖部貼著床面，胸腹朝向畫面的左方或右方，兩肩上下相疊。
```

從這次實驗得到的：

- 問法的影響比模型大。原本的問法下四顆模型沒有一次答對，答錯的幾乎都是「側臥」：每一次回答的臉部朝向都是側面，模型就照臉歸類。
- 只有 InternVL 14B 在原本的問法下就穩定回報「看到背部」；兩顆 Qwen 即使結論答對，「看到身體哪一面」也常填錯，所以它們的改善可能只是順著定義回答。
- 放大圖片沒有一致的效果（7B 變差、Qwen3-VL 變好）。
- `gemma-4-e4b-it-uncensored` 不能看圖。`huihui-qwen3.8-27b-abliterated`（16.5 GB）在這台機器上載得起來、`vpp doctor` 通過（38 秒），但顯示卡只放得下不到一半，8 秒的片段跑了 10 分鐘沒完成一個區間，另一次被系統以記憶體不足中止，**沒有取得任何姿勢回答**。

還沒做、接手後要做的：

1. **對照測試**：上面的定義特別強調「看到側臉不代表側臥」，可能只是把模型推向回答俯臥。要再測正確答案是仰臥、側臥的鏡頭，確認不會被誤答成俯臥。需要使用者提供該片中確定姿勢的時間點。
2. 對照測試通過後，把姿勢定義寫進 `vpp/prompts/observe.md`（現在的提示詞沒有任何姿勢定義，只有「明確區分畫面左右與角色自身左右」）。可一併考慮讓每個角色回報結構化的姿勢欄位，而不是只寫在自由描述裡。提示詞列入執行指紋，改了會重跑整個觀察。
3. 同一支影片還有兩個觀察階段的問題可以一起看：`initiator` 在 103 筆記錄中全部空白；每個區間固定回報剛好一個 beat。
4. 只有在提示詞救不回來時才換模型。InternVL 14B 是目前看得最準的，代價是慢約 7 倍（217 秒的影片觀察約 27 分鐘會變成約 3 小時）。
5. 樣本只有一個鏡頭、每格 3 次，結論只能當方向。改提示詞前後要用同一批影格比較，最好等 golden set 有數字。

實驗的影格、每次的原始回答與腳本在 `C:\Users\tsengeagle\Videos\my-test\model_compare\`（`posture_first2s\results.jsonl`、`posture_test.py`）。腳本用法：先用 `lms load` 載入模型，再執行 `python posture_test.py <模型 id> <posture_first2s 目錄> <輸出.jsonl> 512,1024 3`；環境變數 `PROMPT=v2` 會加上姿勢定義。

#### 方向二：驗證音訊擷取能力（尚未開始）

現況：

- 語音轉錄第一次實跑時在 faster-whisper 呼叫 PyAV 處失敗，PR #15 已改為自行讀取 WAV 取樣，修正後可以執行。Whisper `large-v3-turbo` 已下載到 Hugging Face 快取。
- 在 217 秒的測試片上，語音偵測（Silero VAD）判定整支沒有語音：門檻 0.5 與 0.3 都是 0 秒，降到 0.15 也只有 1.7 秒。逐字稿是空的。
- 這不是語言設定造成的：語音偵測不分語言，`audio.language` 只在偵測到語音之後才用到。讓 Whisper 自行判斷每 30 秒的語言，結果每段都不同（英語 0.89、韓語 0.49、俄語 0.39、日語 0.36…），是對非語音的聲音硬猜的樣子。
- 關掉語音偵測時，Whisper 輸出長串重複的音節和每 30 秒一句的短句，是幻覺，不可用。所以 `vad_filter` 保持開啟。
- 結論：**轉錄出來的文字品質到現在仍未驗證過**，對話欄位（每句歸給所在的 beat）只有測試覆蓋。沒有人聽過那支片確認裡面有沒有說話。

接手後要做的：

1. 使用者正在找有清楚對白的短片。拿到後設 `audio.enabled: true` 與正確的 `audio.language` 跑一次，人工核對 `report.md` 的逐字稿與每個 beat 的「對話」是否正確、時間是否對得上。
2. 如果片中確實有人說話但逐字稿是空的，取那幾秒單獨測（關掉語音偵測、只轉該段），分辨是偵測太保守還是聲音本身轉不出來。若是前者，把語音偵測的門檻做成設定檔選項（現在寫死在 `vpp/audio.py`：`vad_filter=True`、`min_silence_duration_ms=500`）。
3. 範圍要先講清楚：只處理說話。呼吸、嘆息、笑聲等非語言的聲音不會轉出來，沒有語者分離；使用者提過對話對氣氛判斷很重要，非語言聲音需要另一類模型，尚未評估。

單獨測轉錄的腳本在 `C:\Users\tsengeagle\Videos\my-test\model_compare\transcribe_test.py`。

### 9.1 第一次真實執行的結果（2026-12-07，已完成）

環境：Windows 11、RTX 4060 Ti 8 GB、32 GB RAM、LM Studio、`qwen2.5-vl-7b-instruct-abliterated`、`MODE_LOCAL_RAW`、`fixed` 取樣 2 FPS、每次 8 張影格、縮圖寬 512、語音轉錄關閉。素材 clip02 是 Tears of Steel 的 117.0–152.5 秒，重新編碼為 H.264 的 mp4。

| 階段 | 結果 |
|---|---|
| 觀察 | 15 個視窗全部 OK，13 個 beat，6 個鏡頭，沒有 beat 跨越剪接點 |
| 生成卡 | 13/13 OK（含告知原因的重試；盲目重試時為 12/13） |
| Gate | G1–G7 全部 PASS，DoD 達成 |

過程中發現並修正的問題：

| PR | 問題 | 修正 |
|---|---|---|
| #4 | 沒有肢體接觸的 beat，生成卡的 `contact_mechanics` 留空，17 張有 10 張 INVALID | 提示詞規定沒有接觸時的寫法。第一版在提示詞放了例句，結果每張卡都照抄成捏造的事實；例句已移除 |
| #5 | 驗收條件的證據幀一次列多個 ID 會被整筆丟掉，或缺證據、缺時間範圍，G7 不過 | 保留清單中存在的影格；回覆不可驗收時重試 |
| #6 | 視窗跨越剪接點，模型把兩個鏡頭寫成一個 beat，G5 不過 | 每個鏡頭各自切視窗 |
| #7 | 重試時模型不知道錯在哪，重犯同樣的錯 | 重試請求附上上次的回覆與校驗錯誤 |
| #8 | LM Studio 自動載入用了 context 128000、parallel 4，佔用約 20 GB，執行兩度因記憶體不足被中止 | 只改文件：README 說明如何明確載入（context 16384、parallel 1）。管線不負責啟動後端 |
| #9、#10 | 同一個 7B 模型審查自己的觀察，G4 在兩次執行間會翻轉 | `review.llm` 與 `review.frames` |
| #11 | 標註時很難把時間對回影片 | 標註頁 `vpp annotate`、術語表 |
| #15 | 217 秒的長片產出 103 個 beat，每個剛好是一個區間；語音轉錄第一次實跑就因 faster-whisper 與 PyAV 版本不合而失敗 | `beats.unit: phase`、氣氛與對話欄位；轉錄改為自行讀取 WAV 取樣，不經 PyAV |

**Gate 全綠不代表內容正確。** 這次結果中已看到、Gate 抓不到的問題：

- 錯誤描述：最後一個鏡頭畫面中有一個沒人碰的果汁盒，觀察寫成角色「開始吃手邊的零食」；另有兩個 beat 寫「頭部和身體被桌子遮擋」，但影格中臉與上半身清楚可見。
- 相鄰 beat 的描述幾乎相同（視窗重疊的部分沒有被去重）。
- 角色代號在不同視窗之間互換。
- 生成卡的 `time_range` 格式不一致，部分欄位直接照抄提示詞中的佔位文字。

以上都是少數幾次執行看到的現象，還沒有數字；處理順序等 golden set 的結果決定（見 9.4）。

該機器上的檔案（不在 repo）：

| 路徑 | 內容 |
|---|---|
| `~/videos/tears-of-steel/tears_of_steel_720p.mov` | 原片，734 秒，1280×534，24 FPS |
| `~/videos/tears-of-steel/clip02.mp4` | golden set 的 clip02 |
| `~/videos/tears-of-steel/clip02_main/run-19a62b96a6b5/` | 目前最新的完整執行結果；同層的 `review_*`、`cards_blind_retry` 是比較用的備份 |
| `~/videos/tears-of-steel/clip02_annotate/index.html` | clip02 的標註頁 |
| `config.yaml`（repo 根目錄，已列入 `.gitignore`） | 上述設定 |

在新機器或新素材上做第一次執行時，照下面的步驟。

第一次用保守設定，一次只引入一個變數：

```yaml
llm:
  api_base: "http://localhost:11434/v1"   # LM Studio：http://localhost:1234/v1
  api_key: "local-no-key-needed"
  model: "qwen2.5vl:7b"                   # 填後端實際的模型名稱
  max_frames_per_call: 8
  max_tokens: 4096
prompt_mode: "MODE_LOCAL_RAW"   # 或 MODE_CLOUD_SFW
sampling:
  strategy: "fixed"
  fine_fps: 2.0
  coarse_fps: 0.5
  vlm_image_max_width: 512
audio:
  enabled: false
  sound_activity: true
```

| 步驟 | 指令 | 看什麼 |
|---|---|---|
| 1 | `vpp doctor --config config.yaml` | 每一行都要 PASS；`model test` 失敗時照訊息處理 |
| 2 | `vpp run <20–30 秒短片> --config config.yaml` | `health.json` 的 `segments_by_status` |
| 3 | 同一指令加 `--full` | `gates.md`；觀察結果會沿用，只多跑文字階段 |
| 4 | `audio.enabled: true` 並設定 `audio.language` 後重跑 | 報告的音訊狀態、提示中是否出現逐字稿；會開新的執行目錄 |
| 5 | 換一支超過 5 分鐘的影片，`strategy: "two_pass"` | `plan.json` 的精讀與粗讀分布、總耗時 |

依結果判斷：

| 現象 | 可能原因 | 處理 |
|---|---|---|
| `model test` 提示改用 `none` | 後端不支援結構化輸出 | 設 `llm.response_format: "none"` |
| `model test` 顏色答錯 | 模型不支援影像，或載入了純文字版本 | 確認模型名稱 |
| 區間全部 FAILED | 連線、逾時或後端錯誤 | 看 `segments/s0001.json` 的 `detail`；逾時就調高 `llm.timeout` |
| `segments_split` 偏高或仍有 TRUNCATED | 每次影格太多或輸出上限太低 | `max_frames_per_call` 降到 4，或調高 `max_tokens` |
| INVALID 偏多 | 模型寫不出約定的 JSON | 看檢查點的 `raw`；若是格式小錯，考慮精簡觀察格式（見 9.5） |
| 描述只涵蓋部分影格，或 JSON 殘缺但沒有標 TRUNCATED | 後端 context 長度不足，輸入被靜默截掉 | 查 Ollama 的 context 長度設定並調高；降低影格數 |
| `rejected_references` 偏高 | 模型編造影格 ID | 降低影格數；檢查提示中的影格標籤是否清楚 |
| 速度極慢 | 模型退到 CPU | 確認 Ollama 使用 GPU；降低影格數與縮圖寬度 |
| 速度極慢但 GPU 滿載，或系統記憶體被吃光、執行被中止 | 後端載入模型時 context 長度過大（LM Studio 自動載入實測為 128000、parallel 4，佔用約 20 GB） | 照 README「準備後端：啟動與載入模型」明確載入，用 `lms ps` 確認 |

回報時請附：`vpp doctor` 的輸出、`health.json`、`gates.md`、`report.md`；有非 OK 的區間再附對應的 `segments/sNNNN.json`。

### 9.2 clip02 的標註與評分（已完成；以下是 2026-12-08 第一次評分時的記錄）

標註、清單與兩輪描述覆核都已提交（PR #21、#27），最新的數字見 9.0。下面保留第一次評分的結果作為舊流程的基準。

2026-12-08 使用者完成標註：8 個 beat、5 個剪接點，`vpp golden check golden` 通過。以它對 2026-12-07 的執行結果（`run-19a62b96a6b5`，`beats.unit` 為 `segment`、13 個 beat）做了第一次評分，單次執行、單支影片，數字只能看方向：

| 指標 | 結果 | 說明 |
|---|---|---|
| `shot_precision` / `shot_recall` | 1.000 / 1.000 | 5 個剪接點全部命中 |
| `beat_precision` | 0.538 | 13 個預測命中 7 個；多出來的 6 個多半是同一個動作被相鄰區間重複描述 |
| `beat_recall` | 0.875 | 8 個標註命中 7 個；漏掉的是 22.9–26.3 秒那個鏡頭（B 轉頭看向後方），模型在該鏡頭沒有產出任何 beat |
| `beat_start_mae` | 0.345 秒 | |
| `initiator_accuracy` | 無法計算 | 13 個預測只有 1 個填了主動者，且沒有配對到 |
| `description_correct_rate` | 尚無 | 7 筆配對待人工覆核 |

還沒做的：描述的人工覆核（下面第 4 步）、以 `beats.unit: phase` 重跑後比較、提交標註檔。第一個鏡頭（0–2.875 秒）是事後補標的；標註頁現在會列出每個鏡頭已標的 beat 數，並記住存檔的檔案（PR #16；存檔對話框的流程只能人工在瀏覽器確認）。

步驟（第 1、3 步已完成）：

1. 用 Chrome 或 Edge 開啟 clip02 的標註頁（沒有就在 repo 根目錄執行 `vpp annotate <clip02.mp4 的路徑>`），照 `golden/README.md` 標完，存成 `golden/clip02.yaml`。
2. `golden/manifest.yaml` 中 clip02 的 `source` 目前寫「授權待確認」。Tears of Steel 據記憶為 CC BY 3.0（© Blender Foundation | mango.blender.org），**未能查證**（官方網站拒絕自動化讀取）；請人工確認後改掉。
3. `vpp golden check golden`。
4. `vpp eval score --golden golden/clip02.yaml --pred <執行目錄>/observation.json --out eval/clip02 --reviews golden/reviews/clip02.yaml`，再依 `golden/README.md` 做人工覆核。
5. 把 `golden/manifest.yaml`、`golden/clip02.yaml`、`golden/reviews/clip02.yaml` 開 PR 提交。

標註不是一次定案：已存的標註檔重新產生標註頁時會被讀回來，可以分次做、事後修。標註頁的 JavaScript 沒有自動化測試，只有人工在 Chrome 實測；Python 測試涵蓋頁面內嵌的資料與存檔格式。改動 `annotate.html` 後要在瀏覽器手動走一遍。

### 9.3 補齊 golden set

| id | 內容 | 狀態 |
|---|---|---|
| clip01 | 單一鏡頭、兩人有肢體接觸的短片 | 素材尚未取得，需自備（clip02 幾乎沒有接觸，量不到 `contact`） |
| clip02 | 含剪接的對戲（Tears of Steel 片段） | 已標註；描述覆核兩輪（舊流程 0.333、新流程 0.833），見 9.0 |
| clip03 | 超過 5 分鐘的長片（整支 Tears of Steel，`two_pass`） | 原片已下載，尚未執行與標註 |

用語見 `docs/GLOSSARY.md`。

### 9.4 取得基準

跑 `vpp eval batch golden --config config.yaml --out eval/baseline`，完成第一輪人工覆核後再跑一次。之後任何調整都用 `vpp eval compare` 對照兩份 `summary.json`。

只有 clip02 一支時數字很粗，只能看出明顯的差距；7B 模型的結果每次執行都不同，比較時同一設定至少跑數次。

### 9.5 視基準結果再做

依 golden set 的數字決定先後，每一項都要比較前後，不要只憑單次觀感，一次只改一個變數。

- 觀察品質：錯誤描述、相鄰 beat 重複、角色代號互換（見 9.1）。可考慮的方向依序是調整提示詞、把觀察拆成「先列 beat 起訖」與「再逐個描述」兩次呼叫、換更大的模型。
- 審查模型：比較純文字審查、`review.frames` 搭配 `google/gemma-4-e4b`、以及 27B 的視覺模型（8 GB VRAM 放不下，速度未量），看誰指出的問題與標註相符。
- 生成卡：`time_range` 格式、照抄佔位文字。
- 以 context 16384 重跑觀察並記錄耗時；開啟語音轉錄跑一次。
- 校正 `scene_threshold`、`silence_db`、`max_frames_per_call` 的預設值。
- 在 Mac mini 上重跑同一份 golden set，並比較更大的 VLM。
- 訂出各指標的合格門檻，寫成本機 Gate。

## 10. 常見修改怎麼做

| 想做的事 | 改哪裡 | 注意 |
|---|---|---|
| 調整提示詞 | `vpp/prompts/*.md` | 觀察與粗掃的提示詞屬於指紋，改了會開新的執行目錄；其他提示詞只讓對應階段重跑 |
| 調整兩種模式的差異 | `vpp/prompts/modes/` | `MODE_X.md` 用於觀察與短文，`MODE_X.cards.md` 用於生成卡 |
| 新增觀察欄位 | `schema.py`、`prompts/observe.md`、`assemble.py` | 假伺服器的預設回覆在 `tests/fake_llm.py` |
| 調整 beat 的合併 | `phases.py`、`prompts/merge.md`、設定檔的 `beats` | 合併的檢查點在 `phases/`，以送出的內容為鍵；不重跑觀察 |
| 新增設定欄位 | `config.py` | 不影響觀察階段輸入輸出的欄位（例如整個 `cards`、`review`、`beats` 區塊）要加進 `_FINGERPRINT_EXCLUDE` |
| 換審查模型或讓它看畫面 | 設定檔的 `review.llm`、`review.frames` | 只重跑審查；對照畫面的提示詞在 `prompts/review_frames.md` |
| 調整標註頁 | `vpp/annotate.html`、`vpp/annotate.py` | 存檔格式要與 `golden.py` 的 `Annotation` 一致；改完在瀏覽器手動測 |
| 新增 Gate 規則 | `gates.py` | 理由欄要寫明檢查了什麼、沒檢查什麼 |
| 新增模型結果狀態 | `llm.py` 的 `_interpret` | 同時更新 `gates.py` 對該狀態的 PASS、FAIL、BLOCKED 歸類 |
| 新增指令 | `cli.py` | 錯誤統一轉成結束碼 1；有缺口用 2 |
| 新增評測指標 | `scoring.py` 的 `DIRECTION` | 標明越高越好或越低越好；次數類指標加進 `_COUNTS`，批次彙總才會加總而不是平均 |
| 調整截斷後的切半行為 | `pipeline.py` 的 `MAX_SPLIT_DEPTH`、`MIN_FRAMES_TO_SPLIT` | 切半後的合併在 `_merge_halves` |
| 新增可清理的中間檔 | `pipeline.py` 的 `INTERMEDIATE` | 只能列可重新產生、且不被 Gate 讀取的檔案 |
