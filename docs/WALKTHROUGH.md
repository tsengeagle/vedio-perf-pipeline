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

遇到問題時，README 的「常見狀況」與 `docs/HANDOVER.md` 第 9.1 節有對照表。
