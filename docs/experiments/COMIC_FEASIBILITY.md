# 實驗規格：漫畫輸入的可行性

| 項目 | 內容 |
|---|---|
| 狀態 | 程式已寫好、以假模型測過；**尚未用真實模型與真實漫畫跑過** |
| 目標產出 | A：從漫畫產生**影片**生成提示詞（把分鏡動起來） |
| 輸入 | 數張圖片，依閱讀順序給；每張是一頁，一頁可以有一格或多格 |
| 範圍 | 只讀實驗。不改 `vpp run`、`observation.json`、Gate；不影響既有執行目錄的指紋 |
| 指令 | `vpp experiment comic`（跑）、`vpp experiment comic-score`（算結果） |

## 1. 為什麼先做實驗

影片流程的核心是「同一鏡頭內的表演轉折（beat）」。漫畫的轉折發生在**格與格之間**，格與格之間沒畫出來的動作要靠推測，而影片流程的規則明文禁止推測。在動 schema、Gate 之前，先用少量真實頁面回答四個問題，答案決定後續設計。

## 2. 假設與判定標準

每一項都由人逐筆判定（`judgments.yaml`），程式只負責計數，不自己判斷對錯。

| 代號 | 問題 | 判定單位 | 判定值 | 建議門檻（**待你確認**） | 不通過代表 |
|---|---|---|---|---|---|
| H1 | 能不能把一頁切成格，並排出閱讀順序 | 每頁 × 每種方法（cv、vlm） | `ok` / `wrong_count` / `wrong_box` / `wrong_order` | 至少一種方法 `ok` ≥ 80% | 要人工分格，或另找分格模型 |
| H2 | 現有的角色掃描（`cast.md`，未修改）能不能跨格、跨頁認出同一個角色 | 每格 | `ok` / `wrong` | `ok` ≥ 80% | 角色掃描提示詞要為畫風重寫 |
| H3 | RTMO 姿態模型能不能量到畫出來的人 | 每格 | `ok` / `partial` / `wrong` / `no_people` | 有人的格中 `ok`+`partial` ≥ 70% | 漫畫流程不用姿態；不擋後續 |
| H4a | 模型能不能描述跨格的表演轉折 | 每個 beat | `ok` / `partial` / `wrong` | `ok` ≥ 60% | 觀察提示詞要重新設計，或改成逐格描述 |
| H4b | 模型能不能把「畫出來的」與「推測的」分開寫 | 每個 beat | `yes` / `no` | `yes` ≥ 90% | 推測內容會被當成原作事實，違反可追溯原則 |

決策規則：

- H1、H2、H4a、H4b 都通過：開始設計漫畫流程的 schema 與 Gate。
- H3 不通過：漫畫流程不接姿態，其他照常。
- 有任何一筆沒判定：`comic-score` 回報 INCOMPLETE（結束碼 3），不給 PASS。
- 樣本只有 3–5 頁時，結果只能當方向參考，不能當作準確率。

## 3. 流程

```mermaid
flowchart TD
    IMG([圖片 1..N，依閱讀順序]) --> LOAD["讀圖、記 sha256"]
    LOAD --> CV["H1 分格：cv<br/>白色欄距切割 + 排序規則"]
    LOAD --> VLM["H1 分格：vlm<br/>comic_panels.md"]
    CV --> PICK{"--panels<br/>cv / vlm / whole"}
    VLM --> PICK
    PICK --> CROP["每格裁圖 C0101、C0102…"]
    CROP --> CAST["H2 角色掃描<br/>沿用 cast.md、cast.absorb，逐格、依序"]
    CROP --> POSE["H3 姿態<br/>沿用 RTMO（pose.model）"]
    CAST --> OBS["H4 跨格轉折<br/>comic_observe.md，逐頁"]
    OBS --> OUT[("experiment.json<br/>report.html<br/>judgments.yaml")]
    POSE --> OUT
    OUT --> HUMAN{{"人：填 judgments.yaml"}}
    HUMAN --> SCORE["comic-score → score.md"]
```

- 格的代號是 `C` + 頁碼兩位 + 格序兩位，例如 `C0103` 是第 1 頁第 3 格。超過 99 頁或一頁超過 99 格時直接拒絕執行。
- 閱讀方向 `--direction rtl|ltr` **必填**，沒有預設值：日漫是右到左，美漫、條漫是左到右，猜錯會讓 H1 和 H4 全錯。
- cv 分格用的排序規則：上下重疊超過較矮格的一半就算同一列，列由上而下，列內依方向排。**已知限制**：一列裡再上下切的格（例如右邊一大格、左邊上下兩小格），順序可能不對，這正是 H1 要量的。
- H4 每次送一頁的格（超過 `llm.max_frames_per_call - 1` 格時分批），並附上緊接在前面的那一格當作銜接（標成「銜接用」，可能是前一頁的最後一格）。H2 的角色名單沒有經過人工覆核，這一點和影片流程不同，判讀 H4 時要考慮進去。
- 提示詞前面會加上 `prompt_mode` 的模式說明（和影片觀察相同）；角色掃描照影片流程的做法，不加。

## 4. 每一步的輸出

| 檔案 | 內容 |
|---|---|
| `experiment.json` | 全部結果：輸入圖片的 sha256、設定、提示詞 sha256、每頁兩種分格、每格角色、姿態、每頁 beat、呼叫次數與狀態 |
| `checkpoints/*.json` | 每次模型呼叫的檢查點；提示詞、模型、圖片沒變時重跑會沿用 |
| `pages/`、`panels/`、`overlays/` | 頁面、裁好的格、畫上框與骨架的圖 |
| `report.html` | 給人看的報告：每頁兩種分格並排、每格的角色與骨架、每個 beat |
| `judgments.yaml` | 判定表。重跑時只會補上新的項目，**已填的判定不會被覆寫** |
| `score.md` | `comic-score` 的結果 |

## 5. 執行方式（在有模型的機器上）

```powershell
lms load <你的視覺模型> -c 16384 --parallel 1 --gpu max --identifier <config.yaml 的 llm.model> -y
vpp experiment comic page01.jpg page02.jpg page03.jpg --config config.yaml --direction rtl --out comic-exp
# 開 comic-exp\report.html 對照著填 comic-exp\judgments.yaml
vpp experiment comic-score comic-exp
```

- `--panels cv`（預設）決定後面 H2–H4 用哪一種分格；兩種分格都會跑、都會讓你判定。已經是一格一張圖時用 `--panels whole`。
- 想比較兩種分格對後續的影響，用不同的 `--out` 各跑一次。
- 沒有姿態模型或沒裝 `pose` 套件時，H3 記為 skipped 並說明原因，其他照跑；也可以用 `--skip-pose` 直接跳過。
- 需要 OpenCV（`pip install -e ".[camera]"` 或 `".[dev]"`）。

## 6. 版權與資料

- 漫畫圖片只在本機處理，送到 `config.yaml` 設定的模型端點。用雲端端點時，圖片會送出本機。
- 實驗輸出目錄有原圖的副本與裁圖，**不要提交進 repo**。
- 測試只用程式畫的假頁面，repo 裡沒有任何漫畫圖片。

## 7. 已知限制

- 姿態、分格、角色名單都沒有人工覆核就往下送；H4 的品質受前面影響。
- 對白框、狀聲詞不讀（沒有 OCR）。H4 可能因此誤解劇情。
- cv 分格假設格與格之間有淺色欄距。滿版跨頁、無框格會被當成一格。
