# video-perf-pipeline

把參考短片拆解成可追溯的表演觀察、原片關鍵幀、表演短文，以及可獨立使用的 AI 影片生成 Prompt 卡。命令列工具名稱為 `vpp`，在 Windows、macOS、Linux 原生執行。

- 操作範例（從準備模型到看完結果）：[`docs/WALKTHROUGH.md`](docs/WALKTHROUGH.md)
- 流程相依性（哪些步驟要照順序、哪些可以單獨做或重做）：[`docs/PIPELINE_FLOW.md`](docs/PIPELINE_FLOW.md)
- 交接與設計說明：[`docs/HANDOVER.md`](docs/HANDOVER.md)
- Golden set 與評測：[`golden/README.md`](golden/README.md)
- 術語表：[`docs/GLOSSARY.md`](docs/GLOSSARY.md)
- 實驗：漫畫輸入的可行性（`vpp experiment comic`）：[`docs/experiments/COMIC_FEASIBILITY.md`](docs/experiments/COMIC_FEASIBILITY.md)
- 原始需求：[`dual-mode-prompt.md`](dual-mode-prompt.md)（`規劃.md`、`討論.md` 為早期草稿，僅供追溯）

## 驗證狀態

| 項目 | 狀態 |
|---|---|
| 單元與整合測試（266 個） | 三個平台的 CI 通過（Windows、macOS、Linux） |
| ffmpeg 抽幀、關鍵幀、場景偵測、靜音偵測 | 以真實 ffmpeg 對合成影片測試 |
| 真實模型的完整流程 | 已在 Windows（RTX 4060 Ti 8 GB、LM Studio、Qwen3-VL 8B）跑通兩支短片與一支長片。**macOS 上還沒有用真實模型跑過** |
| 輸出內容是否正確 | 未量測；已知有錯誤描述，Gate 抓不到。需要 golden set（標註中） |
| 結構化輸出的相容性 | LM Studio 可用；Ollama 未驗證 |
| 長片與 `two_pass`、faster-whisper 轉錄（`vpp/audio.py`） | 未對真實素材執行 |

細節與接下來的工作見 [`docs/HANDOVER.md`](docs/HANDOVER.md)。

## 安裝

需要 Python 3.11 以上，以及 PATH 上的 `ffmpeg` 與 `ffprobe`。

| 平台 | 安裝 ffmpeg |
|---|---|
| Windows | `winget install Gyan.FFmpeg` |
| macOS | `brew install ffmpeg` |
| Linux | 以套件管理器安裝 `ffmpeg` |

```bash
pip install -e ".[dev,pose,camera]"    # 要語音轉錄再加 audio
cp config.example.yaml config.yaml     # config.yaml 已列入 .gitignore
vpp doctor --config config.yaml
```

| 選用套件組 | 裝了什麼 | 用在哪裡 |
|---|---|---|
| `dev` | pytest、numpy、OpenCV | 跑測試 |
| `pose` | numpy、onnxruntime | 姿態偵測（另需模型檔） |
| `camera` | numpy、OpenCV | 鏡頭偵測；沒裝會略過 |
| `audio` | faster-whisper | 語音轉錄 |

`vpp doctor` 逐項回報 PASS 或 FAIL，全部通過再往下。VLM 後端（Ollama 或 LM Studio）要先在本機啟動並載入模型，做法見「準備後端：啟動與載入模型」。

其中「model test」會送一張左紅右藍的測試圖給模型，確認它看得到圖、且後端接受設定的 `response_format`；不接受時會直接提示該改成 `"none"`。不想送出請求可加 `--skip-model-test`。

### Windows（PowerShell）逐步

```powershell
winget install Python.Python.3.12
winget install Gyan.FFmpeg
winget install Ollama.Ollama
# 重新開啟 PowerShell 讓 PATH 生效
ollama pull qwen2.5vl:7b

git clone https://github.com/tsengeagle/video-perf-pipeline.git
cd video-perf-pipeline
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev,pose,camera]"
Copy-Item config.example.yaml config.yaml
vpp doctor --config config.yaml
vpp ui --config config.yaml            # 在瀏覽器操作；純指令列見「快速開始」
```

- `Activate.ps1` 被執行原則擋下時，先執行 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`。
- 音訊轉錄預設用 CPU（`audio.device: cpu`），不需要另外安裝 CUDA 函式庫。
- 改用 LM Studio 時，略過 Ollama 那兩行，照下一節準備後端。

### macOS（zsh）逐步

**還沒有在 Mac 上實際跑過完整流程**：CI 在 macOS 上通過全部測試（用假的模型伺服器），真實模型的執行只在 Windows 做過。下面的步驟照 Windows 的做法對應寫成，第一次在 Mac 上做時，卡住的地方請記回 `docs/HANDOVER.md`。

```bash
brew install python@3.12 ffmpeg
brew install --cask lm-studio          # 或從 lmstudio.ai 下載；開啟一次，讓它安裝 lms 指令

git clone https://github.com/tsengeagle/video-perf-pipeline.git
cd video-perf-pipeline
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,pose,camera]"    # 要語音轉錄再加 audio
cp config.example.yaml config.yaml
vpp doctor --config config.yaml
vpp ui --config config.yaml            # 在瀏覽器操作；純指令列見「快速開始」
```

- 之後每次開新的終端機，先進到 repo 目錄並執行 `source .venv/bin/activate`。
- 模型：在 LM Studio 下載和 `config.yaml` 的 `llm.model` 對應的視覺模型，照下一節的 `lms` 指令載入（指令在兩個平台相同）。Apple Silicon 的記憶體是 CPU 與 GPU 共用的，模型佔多少看「活動監視器」的記憶體壓力；16 GB 的機器建議從 8B 以下的模型開始。
- 姿態模型（選用）要另外下載，見「姿態偵測」一節的指令。
- 影片預設在 `~/Movies` 找（Windows 是 `~/Videos`）；放在別處就用介面的「加入影片」填完整路徑。
- 設定檔與提示詞兩個平台通用。路徑在 `config.yaml` 裡寫成 `~/...` 或正斜線即可。

### 換一台機器接著做

repo 裡沒有、要自己帶過去或重新準備的東西：

| 東西 | 在哪裡 | 怎麼處理 |
|---|---|---|
| `config.yaml` | repo 根目錄，不進版控 | 複製過去，或從 `config.example.yaml` 重寫。`llm.model` 要改成新機器上載入的模型名稱 |
| 影片 | 你自己放的位置 | 複製過去。檔案內容相同，執行指紋就相同 |
| 執行目錄 `<影片檔名>_output/` | 影片旁邊 | 想沿用已經做過的角色掃描、角色覆核、觀察，就連同影片一起複製，並保持在影片旁邊。不複製就在新機器重跑 |
| 標註與描述覆核 | `golden/*.yaml`、`golden/reviews/*.yaml` | 已提交的會跟著 repo；還沒提交的要另外複製 |
| 姿態模型 | `~/.vpp/models/rtmo-s/end2end.onnx` | 在新機器重新下載 |
| 處理過的影片清單 | `~/.vpp/videos.json`、repo 根目錄的 `.vpp-ui.json` | 不用帶：裡面是舊機器的絕對路徑。在新機器用「加入影片」加回來 |

要留意：模型、取樣率、圖寬、剪接門檻、提示詞任一項不同，執行指紋就不同，會另開執行目錄而不是沿用複製過去的那一個。不同機器上同一個模型的回答也不保證一樣，兩邊的成績要分開記。

### 準備後端：啟動與載入模型

`vpp` 只呼叫 OpenAI 相容端點，不會啟動伺服器，也不會載入、切換或卸載模型。這些要在執行前自己做好，`vpp doctor` 只負責確認端點連得上、模型看得到圖。

載入時最需要留意的是 context 長度與同時處理的請求數。兩者決定後端佔用多少記憶體，而後端的預設值未必適合你的機器。

LM Studio（已在 Windows、RTX 4060 Ti 8 GB、32 GB RAM 上實測；`lms` 指令在 macOS 相同，尚未在 Mac 上實測）：

```powershell
lms server start
lms load qwen2.5-vl-7b-instruct-abliterated -c 16384 --parallel 1 --gpu max --identifier qwen2.5-vl-7b-instruct-abliterated -y
lms ps        # CONTEXT 與 PARALLEL 兩欄要符合上面的設定
```

- `--identifier` 要和 `config.yaml` 的 `llm.model` 相同。
- 不要等第一次請求讓 LM Studio 自動載入。實測它用了 context 128000、parallel 4，`llama-server` 佔用約 20 GB 記憶體，執行中途因系統記憶體不足被中止。改成上面的設定後，同一支短片的生成卡每次呼叫從 40–60 秒變成約 16 秒（單次比較，未控制其他變因）。
- `vpp` 一次只送一個請求，`--parallel` 設 1 即可。
- context 太小時輸入會被截掉。16384 已用生成卡階段實測可用；觀察階段（`max_frames_per_call: 8`、`vlm_image_max_width: 512`）在這個設定下尚未重跑確認。若描述只涵蓋部分影格，先檢查這裡。
- context 長度不在執行指紋內。改了它之後要比較結果，請用 `--out` 指到另一個輸出目錄，否則會沿用舊的檢查點。

Ollama 的 context 長度設定方式不同，尚未在真機驗證，見 `docs/HANDOVER.md` 第 6 節。

文字階段使用另一個模型（`cards.llm`）時，VRAM 不夠同時放兩個模型的機器要分兩次執行，中間自己換模型：

```powershell
vpp run clip.mp4 --config config.yaml          # 觀察，用 llm.model
lms unload --all
lms load <文字模型> -c 16384 --parallel 1 --gpu max --identifier <cards.llm.model> -y
vpp run clip.mp4 --config config.yaml --full   # 觀察沿用檢查點，只跑生成卡、短文、審查
```

## 快速開始

第一次使用請照 [`docs/WALKTHROUGH.md`](docs/WALKTHROUGH.md) 一步一步做（處理一支新影片、含角色覆核與描述覆核的完整流程在第 11 節）；下面是已經準備好之後的最短指令。

```bash
vpp run /path/to/clip.mp4 --config config.yaml --full
```

第一次執行會在認完角色後停下來，請照畫面上的指示開啟覆核頁、確認角色並存檔，再執行同一個指令（見「角色覆核」）。

輸出在影片旁的 `<影片名>_output/run-<指紋>/`。先看 `gates.md`，再看 `report.md`。

第一次請用 30 秒內的短片。常見狀況：

| 現象 | 處理 |
|---|---|
| 區間全部 FAILED，原因含 HTTP 400 | 後端不接受結構化輸出，設定 `llm.response_format: "none"` |
| `health.json` 的 `segments_split` 偏高，或 INVALID 偏多 | 調低 `llm.max_frames_per_call`（例如 8），或調高 `llm.max_tokens` |
| 剪接點誤判多 / 漏判多 | 調高 / 調低 `sampling.scene_threshold` |
| 速度極慢，或系統記憶體被吃光 | 後端載入模型時的 context 長度過大；見「準備後端：啟動與載入模型」 |
| 找不到 faster-whisper | `pip install -e ".[audio]"`，或設定 `audio.enabled: false` |

## 操作介面

```
vpp ui
```

在 repo 根目錄執行，會在本機開一個網頁（預設 `http://127.0.0.1:8770/`，只接受本機連線），列出處理過的影片，並把一支影片要做的事依 `docs/WALKTHROUGH.md` 第 11 節的順序排成一列：剪接偵測、確認剪接點（選做）、角色掃描、角色覆核、標註 beat（選做）、觀察、描述覆核、評分（選做）、生成卡與短文、ComfyUI 生成（選做）、報告。做過的步驟前面有 ✓ 與完成時間，接下來要做的標 ▶。「角色掃描」與「觀察」背後是同一個 `vpp run`：第一次跑到角色覆核停下（第 11 節的「執行」），覆核存檔後再跑才寫出描述（第 11 節的「再執行」）。下一步該按的按鈕會標成藍色。

- **處理過的影片**：首頁最上面列出這台電腦標註過或執行過的影片（含用指令做的），最近處理的排在前面，每列顯示標註、進度、評分的狀態；點一列展開它的步驟。啟動時會自動尋找：已知影片所在的資料夾、`golden/manifest.yaml` 指到的位置、使用者的「影片」資料夾與它的下一層，凡是旁邊有 `_output` 執行結果、`_annotate` 標註頁，或 `golden/` 裡有同名標註的都算。`vpp run` 與 `vpp annotate` 也會把處理過的影片記在 `~/.vpp/videos.json`，所以放在別處的影片之後也找得到。按「重新尋找」可以再找一次；「從清單移除」的影片不會被自動找回來。
- **標註分兩次做**：剪接點在角色掃描之前確認（剪接點決定鏡頭怎麼切，改了就要另開執行目錄、角色掃描重做），beat 在角色覆核存檔之後才標（「誰先動」從確認過的角色選）。兩次都在同一個標註頁、存到同一個檔。偵測到的每個候選剪接點都要按「是」或「不是」才能存檔；「不是」的記在 `not_cuts`，下次不會再問。標註裡的剪接點和目前結果用的不同時，總覽會先提醒你下一次執行會整個重做。
- **標註是選做的**：只有重要的影片才需要手標。沒有標註時，剪接點用偵測到的，beat 由模型切，描述覆核照樣可以做（逐筆覆核模型的每一個 beat），更正照樣回饋給生成卡。有標註時，角色掃描與觀察會改用你在標註裡確認的剪接點（和偵測結果相同就沿用原本的執行目錄，不同才會另開一個），beat 也以你標的為準：觀察的區間會在你標的 beat 邊界切開，同一個 beat 裡的記錄合併成一段描述，你標的 beat 跨越剪接點時照樣合成一個（G5 不把它算成問題）；你沒標到的時間仍由模型自己切。標註改了以後按「重新觀察」，只有邊界變動的區間會重新觀察，角色掃描與角色覆核不必重做。並且多一個「評分」可以按。beat 怎麼切沒有標準答案，所以 beat 的精確率與召回率只是參考，介面的清單看的是描述正確率。
- **調整設定**：頁面最上面顯示目前的設定檔與主要設定，展開「調整設定」可以直接改觀察取樣（`sampling.fine_fps`，2 是每 0.5 秒一格）、每次請求的圖數、圖寬、剪接偵測門檻、模型、逐人觀察、beat 單位、姿態偵測等。儲存會改寫設定檔本身，檔案裡的註解會保留；有工作在執行時不能改。每一項旁邊寫了改動的代價：取樣、圖數、圖寬、門檻、模型改了會另開一個執行目錄，角色掃描與覆核要重做。
- **加入影片**：貼上路徑或按「瀏覽…」。加入時會偵測剪接點；用設定檔的門檻一個都找不到時，會自動改用較低的門檻再找（0.2、0.1），並提示要把 `sampling.scene_threshold` 改成同一個值，執行時切出的鏡頭才會一致。
- **標註、角色覆核、描述覆核**：和各指令產生的是同一個頁面，但從介面開啟時每次都重新產生（不會看到舊版），按「儲存」直接寫到管線讀取的位置，不用在對話框選檔案。
- **角色掃描、觀察與評分**：在背景跑對應的 `vpp run`、`vpp eval score`，輸出顯示在頁面下方；一次只跑一個。角色掃描停在角色覆核，覆核存檔後回總覽按「開始觀察」。角色掃描做過之後可以按「重新掃描角色」讓模型重認一次（已存的角色覆核會另存為 `cast_review.previous.json`，要重新覆核）。關掉瀏覽器分頁不影響進行中的工作；停掉 `vpp ui` 會一起停掉它，已完成的鏡頭與區間有存檔，重新啟動後按同一個按鈕接續。
- 影片清單記在 repo 根目錄的 `.vpp-ui.json`（不進版控）；影片與結果的位置和用指令時相同，兩種方式可以混著用。

- **生成卡與短文**：觀察完成後按「產生生成卡與短文」，在背景跑 `vpp text <執行目錄>`（生成卡、完整表演短文、一致性審查，最後更新 G1–G7 檢查）；只讀現有的觀察結果，不會重跑觀察。做過描述覆核的話，判定為部分正確或錯誤、且在 comment 寫了更正的描述，會先由模型依你的更正改寫，生成卡、短文與一致性審查用的是改寫後的描述（卡片上會註明「描述來源」，改了什麼列在報告頁的「人工更正的描述」）；`observation.json`、觀察報告與評分仍是模型的原描述。判定不正確但沒寫更正的，內容不會修正，卡片上會註明。描述覆核在產生之後又改過時，這一步會標示要重新產生。重新觀察之後，舊的生成卡與短文會標示為上一次觀察的，要重新產生。
- **報告**：按「開啟報告」會開一個獨立的閱讀頁，左邊選觀察報告、短文、檢查結果或任一張生成卡；證據幀直接顯示，生成卡的 Prompt 有「複製」按鈕。

選項：`--config`（預設 `config.yaml`）、`--port`、`--no-browser`。介面不會改設定檔，也不負責載入模型（見「準備後端」）；頁面上的「檢查環境與模型」等同 `vpp doctor`。

## 指令

| 指令 | 用途 |
|---|---|
| `vpp text <執行目錄> [--config C] [--reviews 覆核檔]` | 對一個觀察完成的執行目錄依序產生生成卡、短文、一致性審查並更新 Gate；等同分別執行 `vpp cards`、`vpp narrative`、`vpp review`。給 `--reviews`（例如 `golden/reviews/clip04.yaml`）時，先依覆核的更正改寫被判定不正確的描述，寫成 `corrections.json` 與 `corrections.md` |
| `vpp ui [--config C] [--port N] [--no-browser]` | 本機網頁介面：把下面各指令與三個標註／覆核頁整合在一起（見「操作介面」） |
| `vpp doctor --config C [--skip-model-test]` | 檢查 Python、ffmpeg、設定檔、後端與模型（含一次實際的看圖測試）、faster-whisper |
| `vpp probe VIDEO` | 顯示片長、解析度、FPS、編碼、有無音軌 |
| `vpp run VIDEO或資料夾 --config C [--out DIR] [--cards] [--full] [--clean]` | 觀察階段；`--cards` 加生成卡；`--full` 再加短文與審查；`--clean` 結束後刪除中間檔。給資料夾時逐支處理其中的影片，各自獨立交付 |
| `vpp cards RUN --config C` | 每個 beat 產生一張生成卡 |
| `vpp narrative RUN --config C` | 完整表演短文 |
| `vpp review RUN --config C` | 空間與時間一致性的模型審查（供 G4、G5）；`review.frames` 開啟時也對照證據影格 |
| `vpp gates RUN` | 重算 G1–G7 總表 |
| `vpp clean RUN` | 刪除可重新產生的中間檔（縮圖、`audio.wav`）；檢查點、證據幀與報告保留，仍可續跑 |
| `vpp sheet VIDEO [--fps 2]` | 帶影格 ID 與時間碼的 HTML 縮圖總表 |
| `vpp annotate VIDEO [--golden FILE] [--threshold 0.3]` | 標註頁：邊看影片邊確認剪接點、標 beat，直接存成 golden 標註檔 |
| `vpp golden check [DIR]` | 檢查 golden set 清單、標註與覆核檔 |
| `vpp eval score [--golden G] --pred P --out DIR [--reviews R]` | 對照標註評分；不給 `--golden` 時不評分，只把這次觀察的每一筆描述排進覆核檔並產生描述覆核頁 |
| `vpp run <影片> --cuts-from G` | 用標註檔 `G` 裡確認過的剪接點取代偵測到的（只限單一影片） |
| `vpp run <影片> --scene-threshold 0.07` | 這一次執行用這個剪接偵測門檻，取代設定檔的 `sampling.scene_threshold`。介面會自動帶上你在「剪接偵測」那一步為這支影片設的門檻 |
| `vpp run <影片> --beats-from G` | beat 以標註檔 `G` 裡標的為準，模型只負責描述；標的 beat 可以跨越剪接點（只限單一影片） |
| `vpp eval batch [DIR] --config C --out DIR` | 對 golden set 中本機有的影片逐支執行、評分並彙總 |
| `vpp eval compare A.json B.json` | 比較兩次評分（單支的 `metrics.json` 或批次的 `summary.json`） |

結束碼：

| 碼 | 意義 |
|---|---|
| 0 | 要求的階段全部成功；`run --full` 與 `gates` 則代表 DoD 達成 |
| 1 | 執行錯誤（找不到檔案、設定無效、缺少工具） |
| 2 | 執行完成但有缺口；看 `gates.md` 與 `report.md`，重跑同一指令只會重試未完成的部分 |
| 3 | 角色掃描完成，等人覆核；照印出的指示開啟覆核頁、存檔，再執行同一指令（見「角色覆核」） |

## 設定

完整範例見 `config.example.yaml`。打錯欄位名或數值不合理時會直接報錯。

| 欄位 | 預設 | 說明 |
|---|---|---|
| `llm.api_base` | 必填 | OpenAI 相容端點；Ollama 為 `http://localhost:11434/v1`，LM Studio 為 `http://localhost:1234/v1` |
| `llm.model` | 必填 | 視覺模型名稱 |
| `llm.api_key` | `local-no-key-needed` | 雲端端點才需要 |
| `llm.max_frames_per_call` | 16 | 每次呼叫最多幾張影格 |
| `llm.max_tokens` | 4096 | 單次輸出上限 |
| `llm.temperature` | 0.2 | |
| `llm.timeout` | 300 | 秒 |
| `llm.max_retries` | 2 | 連線錯誤與無法解析的回覆各自最多重試幾次 |
| `llm.response_format` | `json_schema` | 可設 `json_object` 或 `none` |
| `prompt_mode` | 必填 | `MODE_CLOUD_SFW` 或 `MODE_LOCAL_RAW`；流程相同，只差提示詞 |
| `sampling.strategy` | `two_pass` | `two_pass`：粗掃定位後精讀，其餘粗讀；`fixed`：全片精讀 |
| `sampling.coarse_fps` / `fine_fps` | 0.5 / 2.0 | 粗讀與精讀的取樣率 |
| `sampling.chunk_seconds` | 25 | 單一區段最長秒數 |
| `sampling.overlap_seconds` | 2 | 相鄰呼叫的重疊 |
| `sampling.vlm_image_max_width` | 768 | 送給模型的縮圖寬度；證據幀仍為原解析度 |
| `sampling.scene_detection` | `true` | 以 ffmpeg 偵測剪接點；`false` 改用模型回報 |
| `sampling.scene_threshold` | 0.3 | 場景變化分數門檻 |
| `audio.enabled` | `true` | 是否轉錄語音（需要 faster-whisper） |
| `audio.sound_activity` | `true` | 是否以音量偵測「有聲音／靜音」時間軸（只需要 ffmpeg；只表示有無聲音，不代表內容） |
| `audio.silence_db` / `min_silence_seconds` | -35 / 0.5 | 低於此音量、持續此秒數以上視為靜音 |
| `audio.model_size` / `device` / `compute_type` | `large-v3-turbo` / `cpu` / `int8` | faster-whisper 參數 |
| `audio.language` | 自動偵測 | 例如 `ja`、`zh`、`en` |
| `audio.min_pause_seconds` | 1.0 | 超過此長度的無語音標為停頓 |
| `beats.unit` | `segment` | beat 的單位。`segment`：每個觀察區間一個 beat；`phase`：同一鏡頭內描述相近的相鄰區間合併成一個 beat，再由模型改寫成一段描述並加上氣氛 |
| `beats.similarity` | 0.5 | `phase` 時，相鄰兩段描述的文字重疊比例達到這個值才算同一階段（0–1）；調高切得較細 |
| `beats.max_seconds` | 15 | `phase` 時單一 beat 的長度上限，同一動作持續更久會被切開 |
| `cast.scan` | `true` | 觀察之前先逐鏡頭認一次人，定出全片的角色與每個鏡頭在場的人，觀察時直接告知，不再由每個區間各自判斷。每個鏡頭多一次模型呼叫 |
| `cast.frames_per_shot` | 4 | 角色掃描時每個鏡頭給模型看幾張影格，不超過 `llm.max_frames_per_call` |
| `cast.review` | `true` | 角色掃描後停下來等人覆核，見下方「角色覆核」。無人值守（例如批次執行）時設為 `false`，管線直接採用模型認的結果 |
| `cast.boxes` | `true` | 覆核時另外逐張影格問模型每個角色在哪裡，把方框畫在覆核頁上。每張取樣影格多一次呼叫；只用於覆核，`cast.review` 關閉時不做 |
| `observe.per_person` | `false` | 角色確認後，每個區間改成對在場的每個人各問一筆（有沒有動、做了什麼、最後的姿勢），誰先動由程式從回答判斷；姿勢另外以選項題問（站著、坐著、蹲著、跪著、趴著、仰躺、側躺、看不出來）。搭配 `beats.unit: phase` 時，同一鏡頭內「在動的人相同」的相鄰區間併成一個 beat，所有人都沒動的區間併成一個長 beat（不受 `beats.max_seconds` 限制）。需要 `cast.scan`；鏡頭沒有在場名單時該區間照舊觀察 |
| `cards.llm` | 沿用 `llm` | 生成卡、短文、審查用的文字模型，欄位同 `llm` |
| `review.llm` | 沿用 `cards.llm` | 只換一致性審查（G4、G5）的模型，欄位同 `llm` |
| `review.frames` | `false` | 審查時另外附上每個 beat 的證據影格，檢查文字記錄與畫面是否相符；審查模型必須看得懂圖。每次最多送 `max_frames_per_call` 張，寬度同 `sampling.vlm_image_max_width` |

改動模式、模型、取樣、音訊設定、提示詞或來源影片，會產生新的執行目錄。改 `beats` 不會讓觀察重跑，只重新合併；合併後 beat 變了，生成卡、短文、審查要重跑。改 `cards.llm` 或 `review.llm` 不會讓觀察重跑；改 `review.llm` 只會重跑審查，生成卡與短文沿用。

### 角色覆核

模型認錯人時，整個鏡頭的描述都會跟著錯，而人看幾張影格就能判斷。預設的流程因此分成兩段，中間由你確認角色：

1. `vpp run` 掃描完角色就停下來（結束碼 3），並印出覆核頁 `cast_review.html` 與存檔位置。
2. 用瀏覽器開啟覆核頁。上半是全片的角色：可以改外觀描述、互換代號、把兩個代號合併成一個人、標成次要（不進描述）。下半是每個鏡頭取樣的影格與在場的人，影格上的方框是模型認為每個角色所在的位置（和在場名單是分開問的，兩者不一致的鏡頭要特別留意）：認錯就改、漏掉就加、多列就移除，確認後按「確認」。模型漏掉的人（常是背景裡又小又暗的人）可以直接在影格上按住滑鼠拖出方框，他會自動加進該鏡頭的在場名單。存檔時沒有標成 ✕ 的方框都視為你確認過的位置；開啟 `observe.per_person` 時，這些位置會連同時間一起告訴模型。
3. 每個鏡頭都確認後儲存成執行目錄裡的 `cast_review.json`，再執行同一個 `vpp run` 指令，管線以你確認的結果接著觀察。

之後修改覆核結果再重跑，只有觀察與之後的步驟重做，角色掃描不重跑。經人覆核的執行結果在 `observation.json` 的 `cast.source` 記為 `human`，評分的 `metrics.json` 以 `cast_source` 標示，不要和無人覆核的結果直接比較。整個資料夾批次執行時，每支影片都會各自停在覆核；`vpp eval batch` 遇到等待覆核的影片會略過。不需要人看的執行請設 `cast.review: false`。

### 姿態偵測（選用）

視覺模型描述的是「這種動作通常長什麼樣」，容易寫出畫面上沒有的手勢；姿態模型量的是關節實際在哪裡。`pose.enabled: true` 時：

1. 角色掃描之後，用 RTMO 每秒量 4 格（`pose.fps`）每個人的 17 個關節，只用 CPU，結果存在 `pose.json`。開關這個設定不會換執行目錄，角色掃描不必重做。
2. 角色覆核頁的方框改用姿態模型量到的人形外框，框裡畫出骨架（白點是手腕）；代號沿用視覺模型給重疊方框的代號，認錯就照原本的方式點代號改掉。存檔後骨架就跟著你確認的角色走，兩個人交錯時也是。
3. 觀察的每一次請求會多一段「姿態量測」：手在不在臉旁、有沒有舉過肩、人有沒有橫向移動、兩個人的左右順序有沒有換。模型被要求不得寫出與它矛盾的動作。加了這一段，各區間會重新觀察。

量到的只說不受鏡頭影響、或已經扣掉鏡頭影響的事：手相對於自己的臉和肩、兩人的左右順序；橫向移動會先扣掉鏡頭的橫移（用遮掉人之後的背景量）。鏡頭的推近、拉遠、變焦目前量不到，所以身形變大只會說「走近鏡頭，或鏡頭在推拉」。人有一部分在畫面外時不說位置；手被衣服蓋住或在畫面外時會直說量不到。沒有做角色覆核（`cast.review: false`）時沒有人確認骨架是誰，就不會交給觀察。

安裝：`pip install -e ".[pose]"`（numpy、onnxruntime），並把 RTMO 的 ONNX 模型放到 `pose.model` 指的位置（預設 `~/.vpp/models/rtmo-s/end2end.onnx`）。模型來自 OpenMMLab 的 MMPose（Apache-2.0），下載 `rtmo-s_8xb32-600e_body7-640x640` 的 ONNX 壓縮檔後解開取出 `end2end.onnx`。缺套件或缺模型時，執行會印出 `[pose] skipped: …` 然後照常進行。

下載模型（約 36 MB）：

```bash
# macOS、Linux
mkdir -p ~/.vpp/models/rtmo-s && cd ~/.vpp/models/rtmo-s
curl -LO https://download.openmmlab.com/mmpose/v1/projects/rtmo/onnx_sdk/rtmo-s_8xb32-600e_body7-640x640-dac2bf74_20231211.zip
unzip -j rtmo-s_*.zip '*end2end.onnx'
```

```powershell
# Windows
New-Item -ItemType Directory -Force "$HOME\.vpp\models\rtmo-s" | Out-Null; Set-Location "$HOME\.vpp\models\rtmo-s"
Invoke-WebRequest https://download.openmmlab.com/mmpose/v1/projects/rtmo/onnx_sdk/rtmo-s_8xb32-600e_body7-640x640-dac2bf74_20231211.zip -OutFile rtmo-s.zip
Expand-Archive rtmo-s.zip -DestinationPath unpacked
Get-ChildItem unpacked -Recurse -Filter end2end.onnx | Copy-Item -Destination .
```

### 鏡頭偵測

和剪接點一起，量每個鏡頭裡攝影機做了什麼：橫移或橫搖、上下移動或俯仰、推近或拉遠、手持晃動、固定。做法是逐格追蹤背景上的點，取多數點共同的位移與縮放；不問模型，36 秒的影片約 4 秒。

- 預設開啟，需要 OpenCV：`pip install -e ".[camera]"`。沒有安裝時這一步會略過並在記錄裡說明。
- 量到的結果會告訴觀察（讓模型不把鏡頭的移動寫成人的移動）、寫進報告的「鏡頭運動（量測）」、顯示在描述覆核頁，並交給生成卡當運鏡的依據。
- 分不出來的兩件事會並列：橫移與橫搖、推近與變焦。背景看不清楚，或畫面大半被移動的人佔滿時，會寫「量不準」而不給數字。
- 設定：`camera.enabled`、`camera.fps`（預設每秒 4 格）。

### 服裝分欄與逐人細節（選用）

兩個開關，都在介面的「調整設定」裡，預設關閉：

| 設定 | 做什麼 | 在哪裡看、哪裡改 |
|---|---|---|
| `cast.look` | 角色掃描後，每個主要角色多問一次，分七欄記錄：性別（男性、女性、看不出來三選一）、上身、下身、鞋襪、配件與手持物、頭髮、體型與膚色。沒有穿寫「沒有穿」，畫面裡看不到寫「看不到」。有確認過的方框時，會先把那個人從畫面裁出來再問 | 角色覆核頁每個角色下方的七個欄位，可以直接改（性別用選的）；存檔後以你改的為準 |
| `observe.details` | 逐人觀察時，每個人多回答四欄：表情、手腳位置、肌肉與皮膚、服裝狀態（和登記的有什麼不同） | 報告、描述覆核頁每一筆下方收合的「細節」、生成卡的輸入。不混進描述，也不列入描述的判定 |

要留意：細節欄位是模型逐人回答的，沒有量測可以對照。「肌肉與皮膚」只有近景與特寫才看得出來，中景與遠景多半會是「看不出來」。開啟 `observe.details` 後每次觀察要寫的字大約加倍，時間也會增加。兩個開關都不會讓角色掃描與角色覆核重做；改動後各區間會重新觀察。

### 交給 ComfyUI 生成（選用）

生成卡做好之後，可以把每一張卡交給 ComfyUI 產圖或產影片。用哪個模型、產的是圖還是影片，全部由你在 ComfyUI 裡做好的工作流程決定，vpp 只負責把卡片的內容填進去、排進佇列、等它做完、把成品抓回來。

1. 在 ComfyUI 裡把工作流程做到能跑，然後把**正向提示詞的文字欄位改成 `{{prompt}}`**，用選單的 Workflow → Export (API) 匯出成 JSON（一般的「Save」存的是編輯器格式，不能用）。
2. 在設定檔寫上位置（介面的「調整設定」也能填）：
   ```yaml
   comfyui:
     api_base: "http://127.0.0.1:8188"
     workflow: "C:/path/to/workflow_api.json"
   ```
3. 介面按「交給 ComfyUI 生成」，或執行 `vpp generate <執行目錄> --config config.yaml`。成品存在執行目錄的 `generated/card_NNN/`，報告頁的「生成結果（ComfyUI）」可以直接看圖或播放影片。

工作流程裡可以用的佔位字（寫在節點的文字欄位裡；整個欄位只有一個佔位字時，填進去的是數字而不是文字）：

| 佔位字 | 內容 |
|---|---|
| `{{prompt}}` | 這張卡的完整提示詞（必要） |
| `{{width}}`、`{{height}}` | 寬度來自 `comfyui.width`（預設 832），高度依卡片的畫面比例算，都取 16 的倍數 |
| `{{frames}}`、`{{seconds}}` | 卡片的秒數，以及秒數 × `comfyui.fps`（預設 16）再加 1 的格數 |
| `{{seed}}` | `comfyui.seed` 加上卡片的序號；同一張卡不改設定就會得到一樣的結果 |
| `{{image}}` | 這張卡的第一張關鍵幀，會先上傳到 ComfyUI（圖生影片用；放在 Load Image 節點的 image 欄位） |
| `{{name}}`、`{{title}}` | 卡片的編號（例如 `card_003`）與標題 |

已經用同樣內容產過的卡不會重做；某一張失敗（例如記憶體不足）會記下原因，其他的照常進行。顯示卡記憶體不大時，先在 LM Studio 把視覺模型卸載再生成，兩邊同時佔用會不夠。

## 輸出

| 檔案 | 內容 |
|---|---|
| `gates.md` / `gates.json` | G1–G7 判定、交付項目、DoD |
| `report.md` | 來源資訊、執行狀態、未完成區間、每個 beat 的描述與原片關鍵幀 |
| `observation.json` | 角色、場景、剪接點、beat（秒）；可直接交給 `vpp eval score --pred`。`beats.unit: phase` 時另含 `segment_beats`（合併前的逐段記錄），每個 beat 的 `sources` 指回它們；有語音轉錄時每個 beat 有 `dialogue` |
| `health.json` | 區間狀態統計、成功覆蓋率、重試次數、被拒絕的引用數、耗時與 token |
| `keyframes/*.png` | 原解析度證據幀，檔名含影格 ID 與時間碼 |
| `narrative.md` | 完整表演短文 |
| `cards/index.md` | 卡片清單、未產出的卡、建議最先測試的卡 |
| `cards/card_NNN.md` | 來源、必須保留與允許變更、生成設計項目、英文 Prompt、驗收條件、證據幀 |
| `cards/card_NNN.prompt.txt` | 只有英文 Prompt，可直接貼入影片模型或交給腳本 |
| `source.json`、`shots.json`、`plan.json`、`audio_timeline.json`、`sound_activity.json`、`review.json` | 各階段的中間結果 |
| `cast.json`、`cast/sNNNN.json`、`cast/sNNNN/*.jpg`、`cast/bNNNN.json` | 角色掃描的結果（模型原本的回答）、每個鏡頭的檢查點與取樣影格、各影格的方框 |
| `generated/`、`generated.json`、`generated.md` | ComfyUI 依生成卡產出的圖或影片、每張卡的結果記錄、可在報告頁看的清單 |
| `pose.json` | 姿態偵測量到的每個人的外框與關節（`pose.enabled` 時） |
| `cast_review.html`、`cast_review.json` | 角色覆核頁，以及人確認後的角色與各鏡頭在場的人 |
| `segments/sNNNN.json`、`phases/pNNNN.json`、`cards/card_NNN.json`、`narrative.json` | 檢查點，含模型原始回覆 |

## 狀態

每次模型呼叫的結果：

| 狀態 | 意義 | 處理 |
|---|---|---|
| OK | 回覆通過解析與校驗 | |
| BLOCKED | 後端回報拒答或內容過濾 | 只記錄，不改寫重送 |
| TRUNCATED | 輸出達到 `max_tokens` | 觀察階段會自動把該區間切成兩半重試（最多切兩層，少於 4 張影格不切）；仍失敗才標此狀態，此時調高 `max_tokens` 或調低 `max_frames_per_call` |
| INVALID | 重試後仍無法解析成約定格式 | 檢查點內保留原始回覆 |
| FAILED | 連線或 HTTP 錯誤 | 訊息含後端回傳內容 |

以文字寫出的拒答沒有機器可判讀的標記，會被歸為 INVALID。

## Gate

| Gate | 判定依據 | 性質 |
|---|---|---|
| G1 Source Integrity | 來源檔名、雜湊、片長、解析度、取樣方式、音訊狀態、覆蓋率皆已記錄 | 規則 |
| G2 Performance Coverage | 所有區間分析成功且有 beat | 規則（只看覆蓋率） |
| G3 Evidence Integrity | 每個 beat 至少一張關鍵幀，檔案存在且為 PNG | 規則 |
| G4 Spatial Consistency | 主動者都在角色清單內，且模型審查未指出空間矛盾 | 規則＋模型審查 |
| G5 Temporal Consistency | beat 依序、不跨剪接點、關鍵幀順序與範圍正確，且模型審查未指出時間矛盾 | 規則＋模型審查 |
| G6 Prompt Independence | 每個 beat 都有卡，卡與目前觀察一致，11 區塊皆為英文且未引用其他卡 | 規則 |
| G7 Verification Readiness | 每張卡三到五項驗收條件，皆有時間範圍，至少一項對應原片證據幀 | 規則 |

- PASS：該項檢查已執行並通過。FAIL：檢查未通過。BLOCKED：無法判定（後端拒答，或該階段尚未執行）。
- G4、G5 的 PASS 是模型判斷，不是人工確認。
- `review.frames` 開啟時，「記錄與證據影格不符」也算進 G4（位置、姿態、接觸、物件）或 G5（先後變化）；`review.json` 中這類問題標為 `basis: frames`。審查模型只看得到各 beat 的證據影格，不是整段影片。
- 觀察內容改變後，舊的審查、短文與卡會被判為過期或不一致。
- DoD：G1–G7 全部 PASS，且報告、關鍵幀、短文、生成卡齊全。
- 生成影片本身的驗收不在本工具範圍內，狀態固定為「待驗證」。

## 開發

```bash
pip install -e ".[dev]"
pytest
```

CI（`.github/workflows/test.yml`）在 PR 與推送到 `main` 時於 Ubuntu、macOS、Windows 執行全部測試；沒有開 PR 的分支不會觸發。
