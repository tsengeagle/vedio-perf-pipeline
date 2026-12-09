# 流程相依性：哪些步驟要照順序，哪些可以單獨做或重做

這份文件回答三個問題：

1. 一支影片從頭到尾有哪些步驟，誰要等誰。
2. 哪些動作可以單獨執行，不用管其他步驟。
3. 重跑同一個動作時，哪些會沿用上次的結果，哪些會重做，改了什麼會讓什麼失效。

內容依 2026-12-09 的 `main`（`f588e36`）對照程式碼寫成。操作步驟見 [`WALKTHROUGH.md`](WALKTHROUGH.md) 第 11 節，設計與不變式見 [`HANDOVER.md`](HANDOVER.md)。

## 1. 重點

- **硬性的順序只有一條主線**：剪接點 → 角色掃描 → 角色覆核（人）→ 觀察 → 文字階段（生成卡、短文、審查）→ Gate。其中「角色掃描」與「觀察」是同一個 `vpp run`，中間停下來等人。
- **`observation.json` 是分界**。它之前的步驟都在 `vpp run` 裡，要讀影片；它之後的步驟只讀 `observation.json`（與已存下來的證據幀），彼此不相依，順序可以任意。
- **每個會呼叫模型的步驟都有檢查點**，重跑同一個指令只補沒完成的部分。可以放心重複執行。
- **有兩個地方要等人**：角色覆核（擋住觀察）、描述覆核（不擋任何步驟，但要在產生生成卡之前做，更正才會用上）。
- **標註、評分、ComfyUI 生成是選做的**，不做不影響主線。
- 對照程式碼時發現兩個狀態判定的問題，已在 #50 修正，經過記在第 7 節。

## 2. 全流程

編號與 `vpp ui` 上的步驟一致。實線是必要的相依，虛線是「有就用」。

```mermaid
flowchart TD
    V([影片檔])

    S1["1 剪接偵測<br/>(同時量鏡頭運動)"]
    S2{{"2 確認剪接點（人，選做）<br/>vpp annotate"}}
    S3["3 角色掃描<br/>vpp run 第一次"]
    S4{{"4 角色覆核（人）<br/>cast_review.json"}}
    B5{{"5 標註 beat（人，選做）<br/>vpp annotate"}}
    S5["6 觀察<br/>vpp run 第二次"]
    OBS[("observation.json<br/>+ keyframes/")]
    S6{{"7 描述覆核（人）<br/>golden/reviews/*.yaml"}}
    S7["8 評分（選做）<br/>vpp eval score"]
    S8["9 生成卡、短文、一致性審查<br/>vpp text"]
    G["Gate G1–G7<br/>vpp gates"]
    S9["10 ComfyUI 生成（選做）<br/>vpp generate"]
    S10["11 報告（只讀）"]

    V --> S1 --> S3 --> S4 --> S5 --> OBS
    S1 --> S2
    S2 -. "--cuts-from：確認過的剪接點" .-> S3
    S4 -. "誰先動從確認過的角色選" .-> B5
    B5 -. "--beats-from：標的 beat" .-> S5
    OBS --> S7
    B5 -. "有標 beat 才算分數" .-> S7
    S7 -- "產生描述覆核頁" --> S6
    OBS --> S8
    S6 -. "--reviews：依更正改寫描述" .-> S8
    S8 --> G
    OBS --> G
    S8 -- "cards/" --> S9
    OBS --> S10
    S8 --> S10

    classDef human fill:#fde68a,stroke:#92400e,color:#1f2937
    classDef optional stroke-dasharray: 5 4
    class S2,S4,B5,S6 human
    class S2,B5,S7,S9 optional
```

| 步驟 | 指令 | 一定要先有 | 有就會用 | 產出 |
|---|---|---|---|---|
| 1 剪接偵測 | `vpp run` 的開頭；介面的「加入影片」 | 影片 | `--scene-threshold` | `shots.json`、`camera.json` |
| 2 確認剪接點 | `vpp annotate`（標註頁的剪接點部分） | 剪接偵測 | 既有的標註檔 | `golden/<影片>.yaml` 的 `shots`（是）與 `not_cuts`（不是）；每個候選都要回答才能存 |
| 3 角色掃描 | `vpp run`（第一次） | 剪接點 | 標註的剪接點 | `cast.json`、`cast_review.html`；結束碼 3 |
| 4 角色覆核 | 瀏覽器開覆核頁，存檔 | 角色掃描 | 姿態骨架、服裝欄位 | `cast_review.json` |
| 5 標註 beat | `vpp annotate`（同一頁的 beat 部分） | 角色覆核存檔（介面上） | 確認過的角色 | `golden/<影片>.yaml` 的 `beats` |
| 6 觀察 | `vpp run`（同一個指令再跑一次） | 角色覆核存檔 | 標註的 beat、音訊、鏡頭與姿態量測 | `observation.json`、`keyframes/`、`report.md`、`health.json` |
| 7 描述覆核 | `vpp eval score --reviews R` 產生頁面，人逐筆判定 | `observation.json` | 標註 | `golden/reviews/<影片>.yaml` |
| 8 評分 | `vpp eval score --golden G` | `observation.json`、標了 beat 的標註 | 描述覆核的判定 | `metrics.json`、`eval_report.md` |
| 9 文字階段 | `vpp text <執行目錄> [--reviews R]` | `observation.json` | 描述覆核的更正 | `cards/`、`narrative.md`、`review.json`、`gates.md` |
| 10 ComfyUI 生成 | `vpp generate <執行目錄>` | 至少一張成功的生成卡、`comfyui.workflow` | 卡片的第一張證據幀 | `generated/` |
| 11 報告 | 介面的「開啟報告」 | `observation.json` | 其餘產出 | 無（只讀） |

幾個容易誤會的地方：

- **剪接點要在角色掃描之前定，beat 要在角色覆核之後標。** 剪接點決定鏡頭怎麼切，角色掃描以後的一切都是逐鏡頭的，剪接點一改就另開執行目錄；beat 的「誰先動」要從確認過的角色選。所以同一份標註檔分兩次存：先只有剪接點，覆核後再補 beat。還有偵測到的候選沒回答「是」或「不是」時不能存檔：以前存檔會把它當成「不是剪接點」，整支影片因此變成一個鏡頭、角色掃描整個重做。
- **7 與 8 是同一個指令**。`vpp eval score` 不給 `--golden` 時不算分數，只把每一筆描述排進覆核檔並產生覆核頁；所以描述覆核不需要標註。
- **`cast.review: false` 時沒有第 4 步**（第 5 步的 beat 也就沒有確認過的角色可選），`vpp run` 一次跑完，直接採用模型認的角色。**`cast.scan: false` 時第 3、4 步都沒有**，角色由各區間自己回報。
- **`vpp run --full` 等於 6 之後接著做 9**，但它不讀描述覆核檔；要讓更正生效得用 `vpp text --reviews`。執行目錄裡已經有 `corrections.json` 時，`--full` 會沿用它。
- 觀察有區間沒成功時，`vpp run --cards`／`--full` 不會往下做文字階段；`vpp text` 則不檢查這一點，有 `observation.json` 就做。

## 3. `vpp run` 內部

步驟 1、3、4、6 都在這一個指令裡。下圖的每個方塊是一個檢查點檔案，重跑時存在就沿用（條件見第 5 節）。

```mermaid
flowchart TD
    V([影片檔]) --> FP["執行指紋<br/>設定 + 提示詞 + 影片雜湊"]
    FP --> RD[("run-指紋/")]

    V --> AU["語音轉錄<br/>audio_timeline.json"]
    V --> SA["聲音活動<br/>sound_activity.json"]
    V --> SC["剪接點<br/>shots.json"]
    ANN[/"標註檔"/] -. "--cuts-from" .-> SC

    SC --> PL["規劃<br/>plan.json"]
    V -- "two_pass：粗掃（模型）" --> PL
    SC --> CAM["鏡頭運動<br/>camera.json"]
    SC --> CS["角色掃描，逐鏡頭（模型）<br/>cast/sNNNN.json → cast.json"]

    CS -. "cast.look" .-> LOOK["服裝分欄（模型）<br/>cast/looks.json"]
    CS -. "pose.enabled" .-> POSE["姿態<br/>pose.json"]
    CS -. "cast.boxes" .-> BOX["方框（模型）<br/>cast/bNNNN.json"]
    CS --> PAGE["cast_review.html"]
    LOOK --> PAGE
    POSE --> PAGE
    BOX --> PAGE
    PAGE --> HR{{"人：cast_review.json<br/>沒有就停在這裡（結束碼 3）"}}

    PL --> SEG["切成區間"]
    ANN -. "--beats-from：在 beat 邊界切開" .-> SEG

    HR --> TOLD["告知內容<br/>角色、在場名單、位置、量測"]
    CAM --> TOLD
    POSE --> TOLD

    SEG --> OB["觀察，逐區間（模型）<br/>segments/sNNNN.json"]
    TOLD --> OB
    AU --> OB
    SA --> OB
    SC --> OB

    OB --> ASM["組裝：影格 ID 轉秒、去重、鏡頭編號"]
    ASM -. "beats.unit: phase 或有標的 beat" .-> PH["合併改寫（模型）<br/>phases/pNNNN.json"]
    ASM --> KF["keyframes/*.png"]
    PH --> KF
    KF --> OUT[("observation.json、health.json<br/>source.json、report.md")]

    classDef human fill:#fde68a,stroke:#92400e,color:#1f2937
    class HR human
```

要點：

- **角色覆核之前就會做完的事**：音訊、剪接點、規劃（`two_pass` 時含粗掃的模型呼叫）、鏡頭運動、角色掃描、服裝分欄、姿態、方框。第一次 `vpp run` 停下來時這些都已存檔，第二次不重做。
- **角色掃描是逐鏡頭、有先後的**：每個鏡頭會被告知「到目前為止認出的角色」，所以不能跳著做，也不能只重做中間一個鏡頭而不影響後面的代號。
- **觀察也是逐區間、有先後的**：每個區間會帶上前一個區間結束時的狀態。但重問某個區間時，後面已經成功的區間不會跟著重問。
- **組裝之後的部分每次 `vpp run` 都重做**：影格轉秒、合併、抽關鍵幀 PNG、寫 `observation.json`、`health.json`、`report.md`。不呼叫模型（合併改寫有自己的檢查點），所以很快，但檔案時間會更新（介面因此不以檔案時間判斷過期，見第 7 節）。
- **鏡頭運動需要剪接點**：`sampling.scene_detection: false` 且沒有 `--cuts-from` 時不量。
- **姿態量測要有人確認過角色才會交給觀察**；`cast.review: false` 時只量、不告知。

## 4. `observation.json` 之後

```mermaid
flowchart TD
    OBS[("observation.json")]
    KF[("keyframes/")]
    ANN[/"標註檔（選用）"/]

    OBS --> SCORE["vpp eval score<br/>metrics.json、eval_report.md、review.html"]
    ANN -.-> SCORE
    SCORE --> HR{{"人：描述覆核<br/>golden/reviews/*.yaml"}}
    HR -. "下次評分讀回判定" .-> SCORE

    HR -. "vpp text --reviews" .-> COR["依更正改寫描述（模型）<br/>corrections.json"]
    OBS --> COR

    OBS --> CARDS["vpp cards（模型）<br/>cards/card_NNN.*"]
    OBS --> NARR["vpp narrative（模型）<br/>narrative.md"]
    OBS --> REV["vpp review（模型）<br/>review.json"]
    COR -.-> CARDS
    COR -.-> NARR
    COR -.-> REV
    KF -. "review.frames" .-> REV

    OBS --> GATES["vpp gates<br/>gates.md、gates.json"]
    KF --> GATES
    CARDS --> GATES
    NARR --> GATES
    REV --> GATES

    CARDS --> COMFY["vpp generate<br/>generated/"]
    KF -. "工作流程要第一張證據幀時" .-> COMFY

    classDef human fill:#fde68a,stroke:#92400e,color:#1f2937
    class HR human
```

要點：

- **生成卡、短文、審查三者互不相依**，都只讀 `observation.json`（加上 `corrections.json`，有的話）。可以只做其中一個，順序任意。`vpp text` 只是依序把三個都做了再算 Gate。
- **更正要先於這三者**：`corrections.json` 是它們的輸入。描述覆核改了之後，要重跑 `vpp text --reviews` 才會用上。
- **評分與文字階段互不相依**：評分看的是模型的原描述（`observation.json` 本身），不看 `corrections.json`。
- **Gate 只讀檔案、不呼叫模型**，任何時候都可以重算。還沒做的階段會讓對應的 Gate 是 BLOCKED，不會報錯。
- **ComfyUI 生成只需要生成卡**，不需要短文、審查或 Gate 通過。

## 5. 重跑時會發生什麼

### 5.1 各步驟的檢查點

| 步驟 | 檢查點 | 沿用的條件 | 不符合時 |
|---|---|---|---|
| 語音轉錄、聲音活動 | `audio_timeline.json`、`sound_activity.json` | 檔案存在 | 重做 |
| 剪接點 | `shots.json`；給 `--cuts-from` 時，執行目錄外另有 `cuts-<門檻>.json` 記偵測結果 | 檔案存在；標註的剪接點與偵測不同時以標註為準 | 重新偵測 |
| 規劃 | `plan.json` | 檔案存在 | 重做（`two_pass` 會重新粗掃） |
| 鏡頭運動 | `camera.json` | `camera.fps` 與各鏡頭的起訖相同 | 重量 |
| 角色掃描 | `cast/sNNNN.json`（每個鏡頭一個） | 該鏡頭狀態為 OK | 只重問沒成功的鏡頭 |
| 服裝分欄 | `cast/looks.json`（每個角色一筆） | 提示詞、模型、角色、取樣影格、方框都相同 | 只重問不符的角色 |
| 方框 | `cast/bNNNN.json` | 提示詞、模型、角色名單相同 | 該鏡頭重問 |
| 姿態 | `pose.json` | 模型檔、`pose.*`、各鏡頭與取樣影格相同 | 重量 |
| 角色覆核 | `cast_review.json` | 檔案存在；服裝欄位是新填的而覆核沒看過時仍會停下 | 停下等人 |
| 觀察 | `segments/sNNNN.json`（每個區間一個） | 狀態 OK、起訖相同、「告知內容」相同 | 只重問不符的區間 |
| 合併改寫 | `phases/pNNNN.json` | 提示詞、模型、這一組的內容相同 | 只重寫不符的組 |
| 改寫更正 | `corrections.json`（每個 beat 一筆） | 提示詞、模型、原描述、判定、備註相同 | 只重寫不符的 beat |
| 生成卡 | `cards/card_NNN.json` | 狀態 OK，且提示詞、模型、這個 beat 的輸入文字相同 | 只重做不符的卡 |
| 短文 | `narrative.json` | 狀態 OK，且提示詞、模型、觀察內容相同 | 整篇重寫 |
| 審查 | `review.json` | 同上；`review.frames` 時再加圖寬與每次張數 | 整份重做 |
| ComfyUI | `generated.json`（每張卡一筆） | 狀態 OK、填好的工作流程相同、成品檔案還在 | 只重做不符的卡 |

沒有檢查點、每次都重做的：組裝、關鍵幀 PNG、`observation.json`、`health.json`、`source.json`、`report.md`、Gate、評分。都不呼叫模型。

`vpp clean` 刪掉的縮圖與 `audio.wav` 不是檢查點；之後要重問某個區間時會重新抽圖。

### 5.2 改了什麼，什麼要重做

由重到輕分四層。

```mermaid
flowchart LR
    A["A 換執行目錄<br/>全部從頭"] --> B["B 同目錄，區間重新觀察<br/>角色掃描與覆核保留"]
    B --> C["C 只重新合併<br/>觀察保留"]
    C --> D["D 只重做文字階段<br/>observation.json 不變"]
```

| 層 | 改了什麼 | 結果 |
|---|---|---|
| **A 換執行目錄** | 影片內容；`prompt_mode`；`llm` 的端點、模型、temperature、`max_tokens`、`max_frames_per_call`、`response_format`；`sampling.*`（含 `--scene-threshold`）；`audio.*`；提示詞 `observe.md`、`pass1.md`、`modes/*.md`；`cast.scan` 開關、`cast.md`、`cast.frames_per_shot`、`cast.review` 開關；`observe.per_person` 開關與 `people.md`；標註的剪接點與偵測結果不同；`--out` 指到別處 | 指紋不同，另開 `run-<指紋>/`。角色掃描、角色覆核、觀察、文字階段全部重做。舊目錄原封不動，改回設定就回到舊目錄 |
| **B 區間重新觀察** | 角色覆核存檔的內容（角色、在場名單、確認的位置、服裝欄位）；`cast.look` 開關；`pose.enabled` 開關或量測結果；`camera.enabled` 開關或量測結果；`observe.details` 開關與 `people_details.md` | 「告知內容」不同，所有區間重問。角色掃描與角色覆核不重做 |
| **B′ 部分區間重新觀察** | 標註的 beat 邊界（`--beats-from`）；上次沒成功的區間 | 只有起訖變動或狀態不是 OK 的區間重問 |
| **C 只重新合併** | `beats.unit`、`beats.similarity`、`beats.max_seconds`；`merge.md`、`merge_people.md` | 區間不重問。分組變了的組重新改寫。beat 變了，文字階段要重跑 |
| **D 只重做文字階段** | `cards.llm`（卡、短文；`review.llm` 沒另設時連審查）；`review.llm`、`review.frames`（只有審查）；`modes/*.cards.md`、`cards.md`、`narrative.md`、`review.md`；描述覆核的判定與備註（經 `vpp text --reviews`） | `observation.json` 不變，只有鍵不符的卡、短文或審查重做 |
| **不影響任何結果** | `llm.api_key`、`llm.timeout`、`llm.max_retries`；`comfyui.*`（只影響第 10 步） | 全部沿用 |

B、C 兩層發生後，`observation.json` 的內容變了，舊的短文與審查會被 Gate 判為過期，內容不符的卡會被判為與觀察不一致；重跑 `vpp text` 即可。

**不在任何鍵裡的東西**：後端載入模型時的 context 長度。改了它之後結果可能不同，但管線看不出來，會沿用舊檢查點；要比較請用 `--out` 另開目錄。

### 5.3 想重做某一步時怎麼做

| 想重做 | 做法 |
|---|---|
| 角色掃描（讓模型重認） | 介面的「重新掃描角色」：刪掉 `cast/*.json`、`cast.json`、`cast_review.html`，把 `cast_review.json` 另存為 `cast_review.previous.json`，再跑 `vpp run`。之後要重新覆核 |
| 角色覆核 | 重開覆核頁改完存檔，再跑 `vpp run`；只有觀察與之後的步驟重做 |
| 某個區間的觀察 | 刪掉 `segments/sNNNN.json` 再跑 `vpp run` |
| 全部的觀察，但保留角色 | 刪掉 `segments/` 再跑 `vpp run` |
| 某一張生成卡 | 刪掉 `cards/card_NNN.json` 再跑 `vpp cards` |
| 短文或審查 | 刪掉 `narrative.json` 或 `review.json` 再跑對應指令 |
| 整支影片從頭 | 用 `--out` 指到新目錄，或刪掉整個 `run-<指紋>/` |

溫度不是 0 時，重問得到的回答不保證與上次相同。

## 6. 可以單獨做、可以重複做的動作

### 6.1 不依賴執行目錄，隨時可做

| 動作 | 需要 | 重複執行 |
|---|---|---|
| `vpp doctor` | 設定檔；後端要開著才會全過 | 無副作用（會送一次測試圖給模型，`--skip-model-test` 可略過） |
| `vpp probe` | 影片 | 無副作用 |
| `vpp sheet` | 影片 | 覆寫 `<影片>_sheet/` |
| `vpp annotate` | 影片 | 重新產生標註頁；已存的標註檔會被讀回來接著標 |
| `vpp golden check` | `golden/` | 無副作用 |
| `vpp eval compare A B` | 兩份 `metrics.json` 或 `summary.json` | 無副作用 |
| `vpp ui` | 設定檔 | 只是把其他指令包起來；一次只跑一個工作 |

### 6.2 只需要 `observation.json`，彼此獨立

`vpp cards`、`vpp narrative`、`vpp review`、`vpp eval score`、`vpp gates`、報告頁。這幾個可以任意順序、任意次數執行，互不影響；唯一的例外是 Gate 讀前三者的結果，所以它們變了之後要重算 Gate（`vpp cards`、`vpp narrative`、`vpp review`、`vpp text` 結束時都會自動重算）。

### 6.3 需要前一步的產出

| 動作 | 前一步 |
|---|---|
| 觀察 | 角色覆核存檔（`cast.review: true` 時） |
| `vpp text --reviews` 的改寫 | 描述覆核檔裡有判定 |
| `vpp generate` | 至少一張狀態 OK 的生成卡 |
| `vpp eval batch` | `golden/manifest.yaml` 指到本機有的影片，且有標註檔；等待角色覆核的影片會略過 |

### 6.4 重複執行是否安全

| 動作 | 重複執行同一個指令 |
|---|---|
| `vpp run` | 安全。只補沒完成的鏡頭與區間；組裝與報告重寫。中途停掉（含停掉 `vpp ui`）後重跑會接續 |
| `vpp text`、`vpp cards`、`vpp narrative`、`vpp review` | 安全。鍵相同的不重問 |
| `vpp generate` | 安全。已經用同樣內容產過的卡不重做；失敗的卡會重試 |
| `vpp eval score` | 安全。有判定的覆核項目一律保留；沒判定且已對不上目前描述的項目會被移除；覆核檔會被重寫（行內註解不保留） |
| `vpp gates` | 安全。純計算 |
| `vpp clean` | 安全。只刪可重新產生的縮圖與 `audio.wav` |
| 介面的「重新掃描角色」 | **會丟掉進度**：角色掃描的檢查點被刪，角色覆核要重做（舊的另存為 `cast_review.previous.json`） |
| 改設定後再跑 `vpp run` | 視第 5.2 節而定；落在 A 層時是另一個執行目錄，等於從頭 |

## 7. 對照程式碼時發現的問題（已在 #50 修正）

寫這份文件時發現兩處狀態判定與實際相依不一致。兩項都在 #50 修正；#50 合併之前的版本仍有這些行為。

### 7.1 用了描述覆核的更正之後，Gate 無法通過

- **現象**：`vpp text <執行目錄> --reviews R` 之後，只要覆核檔裡有任何一筆判定對得上這次觀察，G4、G5 會是 BLOCKED（「一致性審查結果已過期」），短文被算成未交付；有改寫過描述的 beat，G6、G7 會是 FAIL（「卡與目前的觀察不一致」）。DoD 不成立，重跑也一樣。
- **原因**：生成卡、短文、審查是從「套用更正後」的觀察寫出來的，Gate 比對時用的卻是原始的 `observation.json`。
- **修正**：Gate 改用同一份套用更正後的觀察去比對這三者；G1–G5 的規則檢查仍看模型原本的觀察。更正再改過而還沒重跑 `vpp text` 時，Gate 會正確地判為過期。
- **確認方式**：以測試用的假模型跑完整流程重現並驗證修正。沒有在真實執行目錄上確認。

### 7.2 介面用檔案時間判斷「是不是上一次觀察的」

- **現象**（讀程式碼的推論，沒有實際操作重現）：`vpp run` 每次都會重寫 `observation.json`，即使內容沒變。介面原本比的是檔案時間，於是把生成卡與短文、評分都當成上一次觀察的；再跑 `vpp text` 時短文命中檢查點不重寫，標示不會消失。
- **修正**：改比內容。短文看 `narrative.json` 記下的觀察雜湊；`metrics.json` 多記一個 `observation_sha`，沒有這個欄位的舊檔照舊用檔案時間判斷。

每一步各次執行的時間與結果，另由 #51 加入的 `history.jsonl` 記錄並顯示在介面上；它只供人看，不參與上面任何判斷。
