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
| `shot_precision` / `shot_recall` | 剪接點在 ±0.5 秒內算命中，一對一配對 |
| `beat_precision` / `beat_recall` | beat 起點在 ±1.0 秒內算命中，一對一配對 |
| `beat_start_mae` | 命中 beat 的起點平均誤差（秒），越低越好 |
| `initiator_accuracy` | 命中 beat 中主動者正確的比例；模型的角色代號任意，取最佳對應 |

描述是否正確無法自動評分：`eval_report.md` 會把 `note` 與模型描述並排，由人判讀。
