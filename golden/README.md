# Golden set

影片不進 repo。這個目錄只放清單與標註。

一支新影片從剪片、標註、角色覆核到描述覆核的完整操作順序，見 [`docs/WALKTHROUGH.md`](../docs/WALKTHROUGH.md) 第 11 節；本文件說明各檔案的格式與指標的定義。

標註時用的角色代號（誰是 A、誰是 B）請記下來，執行時的角色覆核要用同一組。兩邊不一致時評分仍會自動對應，並在輸出與覆核頁提示，但報告讀起來會相反。

## 步驟

1. 產生標註頁，邊看影片邊標：

   ```bash
   vpp annotate /path/to/clip01.mp4
   ```

   用瀏覽器開啟輸出的 `clip01_annotate/index.html`（Chrome 或 Edge）。

   - 右邊先確認程式偵測到的剪接點：按「跳到」會停在新鏡頭第一格，再按「是」或「不是」。漏掉的，停在新鏡頭第一格按 `C`。清單的第一列是從 0 秒開始的第 1 個鏡頭，它不是剪接點、不會寫進 `shots`；每一列會顯示該鏡頭已標了幾個 beat，沒有 beat 的鏡頭會出現提醒。
   - 從頭播放。看到一個動作或反應的轉折開始時按 `B`，結束時按 `E`，接著選誰先動、勾類型、寫一句話描述。
   - 按「儲存」（`Ctrl+S`），存成本目錄的 `clip01.yaml`。瀏覽器不允許網頁自己寫入指定路徑，所以第一次要在對話框選檔案：頁面上會顯示完整路徑，按「複製路徑」貼到對話框的檔名欄即可。選過之後瀏覽器會記住，之後重新產生或重新開啟標註頁都不用再選，只會問一次是否允許寫入。選到的檔名和預期不同時會先警告。
   - 進度會自動記在瀏覽器裡。已有的 `clip01.yaml` 會被讀進來接著改，所以標註可以分次做、事後修。
   - 時間抓到大約的秒數即可，容許誤差見下方「評分」。頁面內的「操作說明與快速鍵」列出所有按鍵。
   - 影片要是瀏覽器能播放的格式（H.264 的 mp4 最保險）。
   - 標註檔預設對應 `golden/<影片檔名>.yaml`，從 repo 根目錄執行；要指定別的檔案用 `--golden`。

   用語（beat、剪接點、景別等）見 [`docs/GLOSSARY.md`](../docs/GLOSSARY.md)。只想快速瀏覽整支影片時，可用 `vpp sheet /path/to/clip01.mp4 --fps 2` 產生縮圖總表。

2. 在 `manifest.yaml` 登記影片（`path` 與 `url` 擇一）：

   ```yaml
   videos:
     - id: clip01
       path: ~/videos/clip01.mp4
       sha256: <vpp golden check 會印出來，貼回這裡>
       source: 自拍 / 來源與授權
   ```

3. 每支影片寫一份 `<id>.yaml`：

   ```yaml
   video: clip01
   characters: 2          # 角色數，initiator 只能用 A、B…
   shots: [12.4]          # 剪接點（秒），單鏡頭寫 []
   beats:
     - start: 3.0         # 必填
       end: 5.5           # 必填
       initiator: A       # 選填：誰先動
       tags: [gaze, contact]   # 選填：gaze / expression / posture / contact
       note: A 轉頭看向 B，右手搭上 B 的左肩   # 選填，人工覆核時對照用
   ```

4. 檢查：

   ```bash
   vpp golden check golden
   ```

## 評分

```bash
vpp eval score --golden golden/clip01.yaml --pred <觀察輸出.json> --out <輸出目錄>
vpp eval compare <舊>/metrics.json <新>/metrics.json
```

| 指標 | 定義 |
|---|---|
| `shot_precision` / `shot_recall` | 剪接點在 ±0.5 秒內算命中，一對一配對；用來調整 `sampling.scene_threshold` |
| `beat_precision` / `beat_recall` | beat 起點在 ±1.0 秒內算命中，一對一配對 |
| `beat_start_mae` | 命中 beat 的起點平均誤差（秒），越低越好 |
| `initiator_accuracy` | 命中 beat 中主動者正確的比例；模型的角色代號任意，取最佳對應 |

| `description_correct_rate` | 人工覆核為 correct 的比例（只計已覆核的筆數） |

## 批次評測

```bash
vpp eval batch golden --config config.yaml --out eval/2026-12-07-baseline
vpp eval compare eval/<舊>/summary.json eval/<新>/summary.json
```

- 逐支處理 `manifest.yaml` 中本機找得到、且有標註檔的影片；其餘標為 skipped。
- 每支影片的執行目錄在 `<out>/runs/<id>/`，評分在 `<out>/<id>/`，覆核檔固定為 `golden/reviews/<id>.yaml`。
- `summary.md` 是每支影片一列加上彙總列；次數類指標加總，其餘取有值影片的平均。
- 設定沒變時會沿用既有的執行結果；想沿用舊結果做新的評分，把舊的 `runs/` 複製到新的輸出目錄即可。
- 結束碼 0 表示至少一支完成評分且沒有錯誤。

管線健康度指標（單支與批次都會產出）：

| 指標 | 定義 |
|---|---|
| `segment_ok_rate` | 分析成功的區間比例 |
| `coverage_ok` | 成功分析涵蓋的片長比例 |
| `answer_retries` | 因回覆無法解析而重試的次數，越低越好 |
| `rejected_references` | 模型引用了沒看過的影格而被拒絕的次數，越低越好 |
| `model_seconds_per_video_minute` | 每分鐘影片花在觀察階段模型呼叫的秒數，越低越好 |

## 人工覆核

描述是否正確無法自動評分，由人逐筆判定。覆核檔放在 `golden/reviews/<id>.yaml`，進 repo。

```bash
vpp eval score --golden golden/clip01.yaml --pred <執行目錄>/observation.json \
    --out <輸出目錄> --reviews golden/reviews/clip01.yaml
```

1. 第一次執行會把每一筆命中的 beat 加進覆核檔，`verdict` 為空，並在輸出目錄產生覆核頁 `review.html`。加上 `--video <影片路徑>` 時，覆核頁可以直接播放每一筆標註的那一段。
2. 用 Chrome 或 Edge 開啟 `<輸出目錄>/review.html`。每筆把標註、模型描述與關鍵幀並排；按 `1`、`2`、`3` 判為正確、部分、錯誤，判為部分或錯誤時可以勾錯誤類型、寫備註。
3. 按「儲存」（`Ctrl+S`）寫回覆核檔。和標註頁一樣，第一次要在對話框選檔案（頁面上有完整路徑可複製），之後會記住。不想用覆核頁時，也可以對照 `<輸出目錄>/eval_report.md` 直接編輯覆核檔：

   ```yaml
   verdict: partial        # correct | partial | wrong
   errors: [gaze]          # 選填：direction, body_part, contact, expression, gaze, order, invented, missing
   comment: 方向對，視線錯   # 選填
   ```

4. 再執行一次同樣的指令，`metrics.json` 就會有 `description_correct_rate` 與各錯誤類型的次數。

規則：

- 一筆判定只對「這個標註 beat 加上這段描述文字」有效。模型下次寫出不同文字就要重新覆核；文字完全相同才會沿用。
- 已判定的紀錄一律保留；未判定且已不對應目前結果的紀錄會被清掉。
- 覆核檔每次執行都會被重寫，行內 `#` 註解不會保留，備註請寫在 `comment`。
- `vpp golden check` 會一併檢查 `reviews/` 下的檔案格式。
