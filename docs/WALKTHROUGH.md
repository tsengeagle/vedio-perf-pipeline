# 操作範例：從準備模型到看完結果

這份文件帶你把一支短片從頭跑到尾。內容是 2026-12-07 實際做過的一次執行，指令、輸出與耗時都取自那次結果。各指令的完整選項見 [`README.md`](../README.md)，用語見 [`GLOSSARY.md`](GLOSSARY.md)。

範例環境：

| 項目 | 內容 |
|---|---|
| 作業系統 | Windows 11，PowerShell |
| 硬體 | RTX 4060 Ti 8 GB VRAM、32 GB RAM |
| 後端 | LM Studio |
| 模型 | `qwen2.5-vl-7b-instruct-abliterated`（Q4_K_S，約 5.4 GB） |
| 影片 | Tears of Steel 的一段 35.5 秒片段，以下稱 clip02 |

macOS、Linux 或改用 Ollama 時，流程相同，只有「準備模型」那一步的指令不同。

整體順序：

```text
安裝 → 準備模型 → 寫設定檔 → 準備影片 → 檢查環境 → 執行 → 看結果 → 收尾
```

> 第 0–10 節記錄的是 2026-12-07 第一次執行，用的是當時的模型與流程。2026-12-08 之後建議的做法多了「角色覆核」「逐人觀察」與「描述覆核」，**要處理一支新影片請直接看第 11 節**；安裝、準備模型與剪片的細節仍然參照第 0–4 節。
>
> 不想記指令的話，11.4 之後的步驟都可以在 `vpp ui` 開的網頁裡做（見 README「操作介面」）：標註與兩種覆核的頁面相同，差別是存檔不用選檔案、頁面不會是舊的。

## 0. 安裝（只做一次）

```powershell
winget install Python.Python.3.12
winget install Gyan.FFmpeg
# 重新開啟 PowerShell 讓 PATH 生效

git clone https://github.com/tsengeagle/video-perf-pipeline.git
cd video-perf-pipeline
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev,audio]"
```

之後每次開新的 PowerShell，都要先進到 repo 目錄並執行 `.venv\Scripts\Activate.ps1`，`vpp` 指令才找得到。

本文件的指令以 Windows 的 PowerShell 寫成。在 macOS 上安裝見 README 的「macOS（zsh）逐步」；之後各節的 `vpp` 與 `lms` 指令相同，只有三處不同：啟用環境用 `source .venv/bin/activate`、路徑用正斜線（例如 `~/Movies/clip.mp4`）、PowerShell 的 `Copy-Item` 換成 `cp`。Mac 上還沒有用真實模型實際走過這份文件。

## 1. 準備模型

`vpp` 不會幫你啟動後端或載入模型，這一步要自己做。

### 1.1 下載模型

安裝 [LM Studio](https://lmstudio.ai/)，在它的搜尋頁找一個**看得懂圖片**的模型並下載。範例用的是 Qwen2.5-VL 7B 的 GGUF 版本。下載後確認：

```powershell
lms ls
```

```text
LLM                                   PARAMS    ARCH       SIZE        DEVICE
qwen2.5-vl-7b-instruct-abliterated    7B        qwen2vl    5.81 GB     Local
```

第一欄就是之後要用的模型名稱。

挑模型的原則：

- 必須支援影像。純文字模型在第 4 步的檢查會失敗。
- 檔案大小要小於 VRAM，並留 2 GB 左右的餘裕。8 GB 的顯示卡適合 7B 左右、Q4 量化的模型。
- 處理成人素材（`MODE_LOCAL_RAW`）時，一般版本的模型可能拒答，需要 abliterated 或 uncensored 的版本。

### 1.2 啟動伺服器並載入模型

```powershell
lms server start
lms load qwen2.5-vl-7b-instruct-abliterated -c 16384 --parallel 1 --gpu max --identifier qwen2.5-vl-7b-instruct-abliterated -y
lms ps
```

```text
IDENTIFIER                            MODEL                                 STATUS    SIZE       CONTEXT    PARALLEL
qwen2.5-vl-7b-instruct-abliterated    qwen2.5-vl-7b-instruct-abliterated    IDLE      5.81 GB    16384      1
```

確認 `CONTEXT` 是 16384、`PARALLEL` 是 1。

**一定要用上面的指令明確載入，不要等 LM Studio 在第一次請求時自動載入。** 自動載入實測會用 context 128000、parallel 4，佔用約 20 GB 系統記憶體，執行到一半會因記憶體不足被中止。

每次重開機或關掉 LM Studio 之後，這一小節要重做。

## 2. 寫設定檔

```powershell
Copy-Item config.example.yaml config.yaml
```

把 `config.yaml` 改成下面的內容。這是第一次執行建議的保守設定：

```yaml
llm:
  api_base: "http://localhost:1234/v1"            # LM Studio；Ollama 是 http://localhost:11434/v1
  api_key: "local-no-key-needed"
  model: "qwen2.5-vl-7b-instruct-abliterated"     # 與 lms ps 的 IDENTIFIER 相同
  max_frames_per_call: 8                          # 每次給模型看幾張影格
  max_tokens: 4096

prompt_mode: "MODE_LOCAL_RAW"                     # 或 MODE_CLOUD_SFW

sampling:
  strategy: "fixed"                               # 短片用 fixed；超過 5 分鐘再考慮 two_pass
  coarse_fps: 0.5
  fine_fps: 2.0                                   # 每秒取 2 格
  scene_threshold: 0.3
  vlm_image_max_width: 512                        # 給模型看的縮圖寬度

audio:
  enabled: false                                  # 先關閉語音轉錄，流程跑通後再開
  sound_activity: true
```

`config.yaml` 已列入 `.gitignore`，不會被提交。

## 3. 準備影片

### 3.1 取得影片

把影片放在一個自己的資料夾。產出物預設會放在影片旁邊，所以不要放在 repo 裡面。

```powershell
New-Item -ItemType Directory -Force $HOME\videos\tears-of-steel
cd $HOME\videos\tears-of-steel
curl.exe -L -O https://download.blender.org/demo/movies/ToS/tears_of_steel_720p.mov
```

使用任何影片前，請自行確認它的授權允許你的用途。

### 3.2 確認影片資訊

```powershell
vpp probe $HOME\videos\tears-of-steel\tears_of_steel_720p.mov
```

會顯示片長、解析度、FPS、編碼、有無音軌。原片是 734 秒，直接跑會很久，第一次請先剪一段 30 秒左右的。

### 3.3 挑一段並剪出來

先產生縮圖總表，瀏覽整支影片找想要的段落：

```powershell
vpp sheet $HOME\videos\tears-of-steel\tears_of_steel_720p.mov --fps 2
```

用瀏覽器開啟 `tears_of_steel_720p_sheet\index.html`，每張縮圖下方有時間。範例選的是 117.0 到 152.5 秒，兩個角色、有幾次換鏡頭。

用 ffmpeg 剪出來，同時轉成瀏覽器也能播放的格式（H.264 加 AAC）：

```powershell
ffmpeg -ss 117.0 -i tears_of_steel_720p.mov -t 35.5 -c:v libx264 -crf 18 -c:a aac clip02.mp4
```

- `-ss` 是起點秒數，`-t` 是長度（152.5 − 117.0 = 35.5）。
- 剪出來的片段時間從 0 開始。之後所有報告與標註的時間都是「片段內的秒數」。

確認結果：

```powershell
vpp probe clip02.mp4
```

```json
{
  "duration": 35.5,
  "width": 1280,
  "height": 534,
  "fps": 24.0,
  "video_codec": "h264",
  "has_audio": true
}
```

## 4. 檢查環境

回到 repo 目錄執行：

```powershell
cd <repo 目錄>
vpp doctor --config config.yaml
```

```text
[PASS] python >= 3.11: 3.12.10
[PASS] ffmpeg: C:\Users\...\WinGet\Links\ffmpeg.EXE
[PASS] ffprobe: C:\Users\...\WinGet\Links\ffprobe.EXE
[PASS] config: config.yaml
[PASS] llm backend: model 'qwen2.5-vl-7b-instruct-abliterated' available
[PASS] model test: sees images and answers as JSON with response_format=json_schema (left='red', right='blue')
```

每一行都要是 PASS 才往下。常見的失敗：

| 訊息 | 原因 | 處理 |
|---|---|---|
| `llm backend unreachable` | 伺服器沒開 | 回到 1.2 執行 `lms server start` |
| `model '...' is not listed` | 模型沒載入，或名稱與設定檔不同 | 用 `lms ps` 對照 `llm.model` |
| `model test` 顏色答錯 | 模型看不懂圖 | 換成支援影像的模型 |
| `model test` 提示改用 `none` | 後端不支援結構化輸出 | 設 `llm.response_format: "none"` |

## 5. 執行

```powershell
vpp run $HOME\videos\tears-of-steel\clip02.mp4 --config config.yaml --full
```

`--full` 表示一路做到底：

| 順序 | 階段 | 做什麼 | 範例耗時 |
|---|---|---|---|
| 1 | 場景偵測、抽幀 | ffmpeg 找剪接點，每秒取 2 格 | 數秒 |
| 2 | 觀察 | 模型分批看影格，寫下每個 beat（15 次呼叫） | 約 9 分鐘（見下方說明） |
| 3 | 生成卡 | 每個 beat 一張卡（13 張） | 每張約 16 秒 |
| 4 | 短文、審查 | 寫表演短文，檢查記錄是否自相矛盾 | 審查約 15 秒；短文未單獨量測 |
| 5 | Gate | 產生 G1–G7 總表 | 即時 |

觀察階段的 9 分鐘是在模型以過大的 context 載入時量到的，照 1.2 明確載入後應該更快，尚未重新量測。

執行中可以知道的事：

- **畫面上會逐行顯示進度**，例如 `[review] beats 1-13`。
- **可以中斷**：按 `Ctrl+C` 或關掉視窗都沒關係。再執行同一行指令會從中斷的地方接續，已完成的部分不會重做。
- **結束碼**：0 表示 DoD 達成；2 表示跑完但有缺口，看 `gates.md`；1 表示執行錯誤。

也可以分段執行，效果相同：

```powershell
vpp run clip02.mp4 --config config.yaml            # 只做觀察
vpp run clip02.mp4 --config config.yaml --cards    # 再加生成卡
vpp run clip02.mp4 --config config.yaml --full     # 再加短文與審查
```

## 6. 看結果

產出在影片旁邊的 `clip02_output\run-<一串英數字>\`。那串英數字是由設定、提示詞、影片內容算出來的；改了設定再跑，會開一個新的資料夾，舊結果不會被蓋掉。

建議依這個順序看：

### 6.1 `gates.md`：先看有沒有過

```text
| Gate | 名稱 | 狀態 | 理由 |
| G1 | Source Integrity | PASS | clip02.mp4，35.50s，1280x534，FPS 24.000；…成功分析覆蓋率 100.0% |
| G2 | Performance Coverage | PASS | 15 個區間全部完成，覆蓋率 100.0%，13 個 beat。… |
| G3 | Evidence Integrity | PASS | 36 張原片 PNG 皆存在且可開啟，…觀察階段拒絕了 2 個無效引用 |
| G4 | Spatial Consistency | PASS | 規則檢查通過；模型審查（…）對 13 個 beat 未指出矛盾。審查為模型判斷，非人工確認 |
| G5 | Temporal Consistency | PASS | （同上） |
| G6 | Prompt Independence | PASS | 13 張卡皆有完整 11 區塊的英文 Prompt，未引用其他卡或鏡頭 |
| G7 | Verification Readiness | PASS | 13 張卡各有三到五項含時間範圍的驗收條件，且至少一項對應原片證據幀。… |

**DoD：達成**
```

有 FAIL 或 BLOCKED 時，理由欄會寫出原因。

### 6.2 `report.md`：每個 beat 寫了什麼

開頭是來源資訊與執行狀態，接著列出剪接點，然後是每個 beat：

```text
## 剪接點（來源：ffmpeg scene score > 0.3）

2.88s, 17.92s, 22.92s, 26.29s, 28.79s

### Shot 01 / Beat 001：0.00s – 2.00s

- 主動者：unknown　標籤：gaze, expression

A 正用一挺機槍對準前方，頭部微微前傾，眼睛緊盯著目標。他的表情看起來很專注。

**F0001 @ 0.00s（before）** A 正用一挺機槍對準前方
![F0001](keyframes/F0001_0000.00s.png)
```

每段描述下方附有證據幀。用支援 Markdown 預覽的編輯器（例如 VS Code）開啟，可以直接看到圖片。

**這一步要用自己的眼睛核對描述與圖片是否相符。** 範例這次 Gate 全數通過，但內容有錯：

- 最後一個鏡頭的桌上有一個沒人碰的果汁盒，描述卻寫角色「開始吃手邊的零食」。
- 有兩個 beat 寫「頭部和身體部分被桌子遮擋」，但證據幀中臉與上半身清楚可見。
- 相鄰的 beat 描述幾乎相同。

Gate 檢查的是格式完整、記錄不自相矛盾，不檢查描述是否正確。

### 6.3 `cards\`：生成卡

`cards\index.md` 是清單，並建議最先測試哪一張：

```text
| 卡 | 來源時間 | 策略 | 時長 | 標題 |
| card_004 | 7.38s–10.38s | T2V | 3s | 角色 A 從躺臥轉為坐起的動作與視線變化 |
…
## 建議最先測試
card_004：角色 A 從躺臥轉為坐起的動作與視線變化
```

每張卡有三個檔案：

| 檔案 | 用途 |
|---|---|
| `card_004.md` | 給人看的完整卡片：來源、必須保留與允許變更的項目、英文 Prompt、驗收條件、證據幀 |
| `card_004.prompt.txt` | 只有英文 Prompt，可以整份複製貼到影片生成模型 |
| `card_004.json` | 檢查點，含模型的原始回覆，除錯時才需要 |

Prompt 分成 11 個區塊，開頭長這樣：

```text
Character Definition:
A is a character wearing blue winter clothing, partially obscured by a table.

Spatial Arrangement:
The scene takes place in a dimly lit indoor environment with blurred columns and walls visible in the background. …

Initial State:
A lies down on their back, head low, face partially obscured by the table.
```

卡片的內容完全來自觀察記錄，所以觀察寫錯的地方，卡片也會跟著錯。使用前請先對照 `report.md` 的證據幀。

### 6.4 其他檔案

| 檔案 | 內容 |
|---|---|
| `narrative.md` | 完整表演短文，把所有 beat 依時間寫成一篇 |
| `keyframes\` | 原解析度的證據幀，檔名是影格 ID 加時間，例如 `F0039_0011.38s.png` |
| `health.json` | 各區間的狀態統計、重試次數、耗時 |
| `observation.json` | 觀察結果的資料檔，評分用 |
| `segments\s0001.json` | 每次觀察呼叫的檢查點，含模型原始回覆；某個區間失敗時看這裡的 `detail` |

## 7. 收尾

刪除可以重新產生的中間檔（送給模型的縮圖等），報告、卡片與證據幀會保留：

```powershell
vpp clean $HOME\videos\tears-of-steel\clip02_output\run-<一串英數字>
```

不再使用模型時，釋放顯示卡記憶體：

```powershell
lms unload --all
lms server stop
```

## 8. 選用：讓另一個模型對照畫面審查

預設的審查由同一個模型只看文字做。想讓另一個看得懂圖的模型對照證據幀檢查，在 `config.yaml` 加上：

```yaml
review:
  frames: true
  llm:
    api_base: "http://localhost:1234/v1"
    model: "google/gemma-4-e4b"
    max_frames_per_call: 8
```

8 GB 的顯示卡放不下兩個模型，所以要在觀察跑完後手動換模型，再只重跑審查：

```powershell
lms unload --all
lms load google/gemma-4-e4b -c 16384 --parallel 1 --gpu max --identifier google/gemma-4-e4b -y
vpp review $HOME\videos\tears-of-steel\clip02_output\run-<一串英數字> --config config.yaml
```

`vpp review` 會重跑審查並更新 `gates.md`，觀察、生成卡、短文都沿用。範例中 13 個 beat、36 張證據幀約需 2 分鐘。

它抓到的問題會在 `gates.md` 標示「與畫面不符」。實測它能抓到一部分錯誤（上面「被桌子遮擋」那兩個），但同樣的輸入三次只有一次指出，果汁盒的錯誤三次都沒抓到，所以不能取代人工核對。

做完記得換回原本的模型（重做 1.2）。

## 9. 選用：標註與評分

想用數字衡量結果好壞，需要先由人標出正確答案：

```powershell
vpp annotate $HOME\videos\tears-of-steel\clip02.mp4
```

用瀏覽器開啟產生的 `clip02_annotate\index.html`，邊看影片邊標剪接點與 beat，存成 repo 的 `golden\clip02.yaml`。之後的檢查與評分步驟見 [`golden/README.md`](../golden/README.md)。

## 10. 換一支影片時

模型已載入、設定檔不變的話，只需要重複第 3 步（準備影片）與第 5、6 步：

```powershell
vpp run <新影片> --config config.yaml --full
```

一次處理整個資料夾的影片：

```powershell
vpp run <資料夾> --config config.yaml --full
```

每支影片各自產生自己的輸出資料夾，彼此獨立。

## 11. 目前建議的流程：一支新影片從標註到描述覆核

這一節是 2026-12-08 在 clip02 上實際走過的流程。和前面各節的差別是：模型先認角色，由你確認誰是誰、每個鏡頭有誰在場，之後模型才逐人描述；最後由你逐筆判定描述對不對。

整體順序：

```text
載入模型 → 設定 → 剪片 → 確認剪接點 → 登記 → 執行（停在角色覆核）→ 角色覆核 → 標 beat → 再執行 → 評分 → 描述覆核 → 再評分 → 提交
```

人要動手的有三處：標註（11.3）、角色覆核（11.6）、描述覆核（11.9）。以 35 秒的片段來說，模型執行合計約 10 分鐘。

下面用 `clipNN` 代表新片段的名稱，請換成你取的名字；`$V` 代表影片所在的資料夾。

```powershell
$V = "$HOME\videos\tears-of-steel"
```

### 11.1 載入模型

```powershell
lms server start
lms load qwen3-vl-8b-instruct-abliterated -c 16384 --parallel 1 --gpu max --identifier qwen3-vl-8b-instruct-abliterated -y
lms ps
```

確認 `CONTEXT` 是 16384、`PARALLEL` 是 1。重開機或關掉 LM Studio 之後要重做。

執行期間請關掉用不到的程式與瀏覽器分頁：8 GB VRAM、32 GB RAM 的機器在模型載入後記憶體很緊，不夠時執行會被中斷（中斷後再跑同一個指令會接續，不會重做）。

### 11.2 設定

`config.yaml` 需要有這幾項：

```yaml
llm:
  model: "qwen3-vl-8b-instruct-abliterated"

beats:
  unit: "phase"          # 把相鄰區間併成 beat
  similarity: 0.5
  max_seconds: 15

observe:
  per_person: true       # 逐人觀察：對在場的每個人各問一筆
```

`cast.scan`、`cast.boxes`、`cast.review` 預設都是開的，不用寫。其餘欄位照第 2 節。

改設定（模型、取樣、提示詞模式等）等於一次新的執行：會開新的執行目錄，角色要重新掃描、重新覆核。

### 11.3 剪片

照第 3.3 節用縮圖總表挑段落、用 ffmpeg 剪出來。建議 20–40 秒、兩個角色。

```powershell
vpp sheet $V\tears_of_steel_720p.mov --fps 2
ffmpeg -ss <起點秒數> -i $V\tears_of_steel_720p.mov -t <長度秒數> -c:v libx264 -crf 18 -c:a aac $V\clipNN.mp4
vpp probe $V\clipNN.mp4
```

### 11.4 標註

從 repo 根目錄執行：

```powershell
vpp annotate $V\clipNN.mp4
```

用 Chrome 或 Edge 開啟 `$V\clipNN_annotate\index.html`，確認剪接點、標 beat，存成 `golden\clipNN.yaml`。操作細節見 [`golden/README.md`](../golden/README.md)。

> 2026-12-10 起的順序：這一步**只確認剪接點**（每個候選都按「是」或「不是」，否則不能存檔），存檔後就去執行與角色覆核（11.5、11.6）；**角色覆核存檔之後再回到同一頁標 beat**，「誰先動」從覆核確認過的角色選，代號自然一致。用 `vpp ui` 操作時，介面在角色覆核存檔前不開放標 beat。下面關於 beat 的說明仍然適用，只是改在角色覆核之後做。

兩件事請在這一步就決定：

- **角色代號。** 誰是 A、誰是 B，寫在每個 beat 的說明裡（例如「A 起身」）。之後的角色覆核要用同一組代號。
- **beat 的粒度。** 角色有比較明顯的動作，或角色之間有互動，才算一個 beat；動作少的鏡頭用一個長 beat 描述；出現太短的次要角色可以不標。

說明請寫你在畫面上看到的事。事後發現寫得不準可以改，重新產生標註頁會把已存的內容讀回來。

### 11.5 登記並檢查

在 `golden\manifest.yaml` 加一筆：

```yaml
  - id: clipNN
    path: ~/videos/tears-of-steel/clipNN.mp4
    sha256: <先留空，下一個指令會印出來>
    source: "來源、時間範圍與授權"
```

```powershell
vpp golden check golden
```

把印出來的 sha256 貼回 `manifest.yaml`，再執行一次，直到全部 PASS。

### 11.6 執行到角色覆核

```powershell
vpp run $V\clipNN.mp4 --config config.yaml
```

這次不加 `--full`：先確認觀察的品質，生成卡與短文之後再做。

程式會偵測剪接點、逐鏡頭認角色、逐張影格問方框，然後停下來（結束碼 3），印出三行指示，其中有覆核頁與存檔的完整路徑：

```text
$V\clipNN_output\run-<指紋>\cast_review.html     覆核頁
$V\clipNN_output\run-<指紋>\cast_review.json     存檔位置
```

用 Chrome 或 Edge 開啟 `cast_review.html`。

**上半部：全片的角色**

- 改外觀描述，寫到你自己能分辨兩個人為止。
- **把代號調成和標註一致。** 模型給的代號是照出現順序排的，常常和你標註時用的相反；在代號的下拉選單選另一個代號，兩個角色就會互換。
- 模型把同一個人認成兩個角色時，用「其實是同一個人，併入…」。
- 路人或一閃而過的人勾「次要」，就不會進描述。

**下半部：每個鏡頭**

- 每個鏡頭列出在場的人。認錯就改、多列就移除、漏掉就按「新增在場的人」。
- 影格上的方框是模型認為每個人所在的位置。框錯了就點框左上角的代號：每點一下換成下一個角色，最後是 ✕（框到的不是人，或位置不對）。
- **模型漏掉的人，直接在影格上按住滑鼠拖出方框**（雙線框），他會自動加進這個鏡頭的在場名單。背景裡又小又暗的人最容易被漏掉，請每個鏡頭都看一下背景。
- 存檔時沒有標成 ✕ 的方框，都視為你確認過的位置，會連同時間一起告訴模型。所以錯的框一定要改掉或標成 ✕。
- 每個鏡頭確認後按「確認」；全部確認才能存檔。

按「儲存」。第一次要在對話框選檔案：按頁面上的「複製路徑」，貼到對話框的檔名欄。

在場名單漏了誰，後面就不會寫到誰，這一步值得多花一點時間。

### 11.7 再執行一次

同一個指令：

```powershell
vpp run $V\clipNN.mp4 --config config.yaml
```

這次會讀你存的角色覆核，接著逐人觀察、合併成 beat。35 秒的片段約 6 分鐘。

之後修改角色覆核再執行，只會重做觀察與之後的步驟，角色掃描不重跑。要修改時重新開啟同一個 `cast_review.html`（先重新整理頁面），改完存檔。

結果在同一個執行目錄：

| 檔案 | 內容 |
|---|---|
| `report.md` | 每個 beat 的時間、主動者、描述與關鍵幀 |
| `observation.json` | 同樣的內容，給評分用 |
| `health.json` | 每個區間的狀態；`segments_by_status` 應該全部是 OK |

### 11.8 評分

```powershell
vpp eval score --golden golden\clipNN.yaml --pred $V\clipNN_output\run-<指紋>\observation.json --out $V\clipNN_output\eval --video $V\clipNN.mp4 --reviews golden\reviews\clipNN.yaml
```

會印出剪接點與 beat 的命中率、主動者正確率，並產生描述覆核頁 `$V\clipNN_output\eval\review.html`。

如果印出一行 `labels: the run's A is the annotation's B ...`，表示角色覆核的代號和標註相反。分數不受影響，覆核頁也會改用標註的代號顯示；但最好回到 11.6 把代號調一致再跑，之後看報告才不會混淆。

各指標的定義見 [`golden/README.md`](../golden/README.md)。

### 11.9 描述覆核

用 Chrome 或 Edge 開啟 `review.html`。**如果這個頁面之前就開著，先重新整理**：每次評分都會重新產生頁面，舊分頁上的內容可能已經不是最新的結果。

每一筆把你的標註、模型的描述與關鍵幀並排：

- 按 `1` 正確、`2` 部分、`3` 錯誤；`P` 播放這一段影片；`N` 寫備註。
- 只判斷描述和畫面是否相符，不用在意措辭。**正確**：主要動作、誰做的、方向都對。**部分**：有對有錯，或漏了重點。**錯誤**：主要動作不對，或寫了畫面上沒有的事。
- 判為部分或錯誤時，請在備註寫下實際是什麼（例如「A 是從仰臥的姿勢起身」）。這些備註是之後改進的依據。

按「儲存」寫回 `golden\reviews\clipNN.yaml`，然後再執行一次 11.8 的指令，`description_correct_rate` 才會算出來。

一筆判定只對完全相同的描述文字有效。重跑之後模型寫出不同的文字，就要重新判定那幾筆。

### 11.10 提交

把這三個檔案開 PR 提交：

```text
golden\clipNN.yaml
golden\manifest.yaml
golden\reviews\clipNN.yaml
```

### 11.11 遇到狀況時

| 現象 | 處理 |
|---|---|
| 執行到一半停住或被中斷 | 再執行同一個指令，會從沒做完的地方接續 |
| 執行印出 `[paused] the cast scan is done and needs your review` | 正常。照 11.6 覆核角色並存檔，再執行同一個指令 |
| 執行說角色覆核檔的鏡頭和這次執行不符 | 剪接點變了（例如改了 `scene_threshold`）。重新開啟這次執行的 `cast_review.html` 再存一次 |
| 覆核頁不能直接寫檔 | 瀏覽器不支援時會改成下載，請把下載的檔案移到頁面顯示的路徑 |
| 描述覆核頁上每一筆的角色都和標註相反 | 代號不一致，見 11.8 |
| 某個人在某個鏡頭完全沒被寫到 | 該鏡頭的在場名單沒有他，回到 11.6 補上 |
| 區間出現 FAILED 或 INVALID | 看執行目錄的 `segments\sNNNN.json` 的 `detail` |

遇到問題時，README 的「常見狀況」與 `docs/HANDOVER.md` 第 9.1 節有對照表。
