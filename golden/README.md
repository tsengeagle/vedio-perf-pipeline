# Golden set

影片不進 repo。這個目錄只放清單與標註。

## 步驟

1. 產生縮圖總表，對著影格 ID 與時間碼填標註：

   ```bash
   vpp sheet /path/to/clip01.mp4 --fps 2
   ```

   用瀏覽器開啟輸出的 `clip01_sheet/index.html`。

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

## 人工覆核

描述是否正確無法自動評分，由人逐筆判定。覆核檔放在 `golden/reviews/<id>.yaml`，進 repo。

```bash
vpp eval score --golden golden/clip01.yaml --pred <執行目錄>/observation.json \
    --out <輸出目錄> --reviews golden/reviews/clip01.yaml
```

1. 第一次執行會把每一筆命中的 beat 加進覆核檔，`verdict` 為空。
2. 開啟 `<輸出目錄>/eval_report.md`，每筆有標註、模型描述與關鍵幀並排。
3. 在覆核檔填寫每筆的判定：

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
