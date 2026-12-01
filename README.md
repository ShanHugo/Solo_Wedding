# 一人份的婚禮 — TouchDesigner 視覺端

三幕式互動裝置的 TouchDesigner 專案。體驗者的動作由 Unity 端以攝影機追蹤並判定，
透過 OSC 告訴 TD 現在走到哪一幕哪一句，TD 負責所有投影畫面與背景音樂。

- 第一幕：誓詞 — 教堂十字光、燭火、心電圖
- 第二幕：照顧 — 餵食累積暖度，「我真的受不了了！」整片轉紅並爬滿裂痕，最後一句化開
- 第三幕：和解 — 體驗者抽牌決定燭火顏色，自我擁抱觸發金繕

## 環境

- **TouchDesigner 2025.33230 以上**（非商業版；TDMCP 需要這個版本，原本是在 2025.32460 上做的）
- MediaPipe 模型已包含在 `models/`（手部、姿勢、人像分割）
- 字型 `fonts/NotoSerifTC-VF.ttf` 已包含
- **NVIDIA Video Effects SDK**（必裝，見下）與一張 RTX 顯示卡
- 路徑全部是相對路徑，裝好上面的 SDK 之後開 `Effect.toe` 即可
- **TD 的 Python 需要另外裝 `mediapipe` 和 `Pillow`**，repo 裡沒有。用 TD 自己的 Python
  裝到使用者目錄（不會動到 TD 安裝資料夾，TD 內建的 numpy / cv2 仍然優先）：

  ```bash
  "<TD 安裝資料夾>/bin/python.exe" -m pip install --user mediapipe pillow
  ```

  用到它們的 8 個 callback 會在執行時用 `site.getusersitepackages()` 找到這個目錄，
  換機器、換使用者都不用改程式。少了它們，追蹤節點、`crackDraw1`、`ecgDraw1`、
  `kintsugiDraw1`、`verticalType1`（直式字幕）會在匯入時失敗，並連帶讓下游一串節點報
  `'NoneType' object has no attribute 'eval'`。
- MediaPipe 模型改由 Python 讀進記憶體再交給 MediaPipe（`model_asset_buffer`），
  因為 MediaPipe 自己的檔案讀取在 Windows 上打不開含中文的路徑。

> **非商業版不能輸出 H.264。** 錄影請錄 MJPEG `.mov`，再用 TD 內建的 ffmpeg
> （`C:\Program Files\Derivative\TouchDesigner\bin\ffmpeg.exe`，用 `h264_qsv`，
> 沒有 libx264）轉成 MP4。

### NVIDIA Video Effects SDK（這個專案跑不起來的第一原因）

第一幕的人像遮罩走的是 GPU，不是 MediaPipe。`care_first_state/body_sense/` 裡的
`nvBackground1` 是 **Nvidia Background TOP**，它需要另外去 NVIDIA 官網安裝
**Video Effects SDK**（Maxine 系列，起點：<https://developer.nvidia.com/maxine>），
而且要有 RTX 卡（本專案是在 RTX 5060 上設定的）。

**沒裝的話 `nvBackground1` 會直接報 `TensorRT not found`**，遮罩整條鏈就斷了，
下游五個消費端（剪影、裂痕遮罩、熱度遮罩等）全部跟著壞。

`effect_controller` 的 **`Usegpumask` 預設是開啟的**，所以這個依賴是硬的，不是選配。

**沒有 RTX 卡或不想裝 SDK 時的退路：把 `Usegpumask` 關掉**，遮罩會自動切回
MediaPipe（`bodySegment1` 只在這個開關為真時提早 return，關掉就恢復推論），
專案仍然可以跑。代價是當初換掉它的那些原因會回來：

| | NVIDIA Background | MediaPipe |
|---|---|---|
| 更新率 | 每幀 | 約 10 Hz |
| 耗時 | 0.41 ms CPU / 1.34 ms GPU | 單次推論最久到 460 ms |
| 準確度 | — | 會把牆上的冷氣機判定成人 |

> 當時同一天也裝了 **NVIDIA AR SDK 0.8.7.0**（`bodytrackCHOP` 需要），但那個節點
> 測完就沒有採用，**最終專案裡沒有它**，所以 AR SDK 不需要安裝。


## 與 Unity 端的 OSC 介面

Unity 專案：<https://github.com/ciel0412/OneManShow_Project>

TD 在 **port 7000** 接收（`scene_director/oscInFromUnity1`）。Unity 送到 `outIP:7000`。

| 位址 | 內容 |
|---|---|
| `/SceneID` | **實際送的是「第幾句」** |
| `/ScriptLine` | **實際送的是「第幾幕」** |
| `/SceneBK` | 背景代碼，目前固定 1 |
| `/FeedCount` | 第二幕餵食的累積次數 |
| `/CardID` | 抽到的卡，0=還沒抽、1=A 缺角的圓、2=B 海邊的夕陽、3=C 暗處的一束光、4=D 夜空 |
| `/Alive` | 每幀 +1 的心跳，用來分辨「Unity 當掉」與「值沒變」 |

> **前兩個位址是對調的。** 這是 Unity 端既有的行為，雙方講好**由 TD 配合**，
> 所以 `oscSync1` 的 `Actchannel` 設成 `ScriptLine`、`Linechannel` 設成 `SceneID`。
> 看起來很怪，但是刻意的 —— 不要「修正」它，除非 Unity 端也同步改。

幕/句都是 1 起算。**Unity 不在劇目中時兩個都送 0**，TD 收到 act 0 就進待機畫面；
`000 → 111` 這個邊緣會讓 TD 的時間軸重頭開始，也就是「下一位體驗者」的循環。

`unity_live` 單獨使用並不可靠（沒收到 `/Alive` 時它會退化成「有沒有 cook」的猜測，
任何 cook 都會讓它變真）。判斷連線請一律同時看 `unity_connected`。

## 目錄

| | |
|---|---|
| `Effect.toe` | **本體，唯一的真實來源**，用 TouchDesigner 開這個 |
| `scripts/` | 由 `Effect.toe` 自動產生的可讀原始碼（46 個 Python、26 個 GLSL、5 個表格） |
| `Effect.toe.dir/` | `toeexpand` 的完整展開，含每一個參數值 |
| `tools/export_scripts.py` | 產生 `scripts/` 的工具 |
| `audio/` | 三幕的 BGM（MP3 原檔 + 無縫循環 WAV） |
| `fonts/` `models/` | 字型與 MediaPipe 模型 |
| `export/` | 專案摘要與簡報用文件 |
| `effect_shots/` | 過程截圖 |

`scripts/` 和 `Effect.toe.dir/` 都是**產生出來的**，改它們 TouchDesigner 不會知道。
改完 `.toe` 之後重新產生（TouchDesigner 要先關閉）：

```bash
rm -rf Effect.toe.dir scripts
"C:/Program Files/Derivative/TouchDesigner/bin/toeexpand.exe" Effect.toe
"C:/Program Files/Derivative/TouchDesigner/bin/python.exe" -I tools/export_scripts.py
```

## 不在這個 repo 裡的東西

- **`render/`（約 2 GB）** — 完整走一遍的錄影。備案影片是
  `full_run_master.mp4`（65 MB，含 BGM）。另外兩個 `.mov` 是中間產物，
  其中 `full_run_take1_oldburst.mov` 的第二幕是修正前的錯誤行為。**存在雲端。**
- **`package/`** — `audio/` 的重複複本加一個測試用 zip。
- **Unity 端的中文字型（262 MB）** — `Assets/Art Asset/fonts/NatoSansTC/`。
  她的場景有引用這些 GUID，但檔案**從來沒有被 commit 過**（單檔 136 MB，
  超過 GitHub 的 100 MB 上限）。**換機器時必須用隨身碟手動複製**，
  否則中文字幕會是空的。

## 已知問題

目前沒有未解決的已知問題。下面是 2026-11-03 修掉的項目，留著當紀錄：

1. **第三幕的句長太短（`lineTrack1`）。** 原本 `Act3line2start` / `Act3line3start`
   是沒調過的 10 / 20 秒，而 Unity 的第三幕兩句實測約 18 和 23 秒，TD 會跑到前面再被
   follow-unity 往回 seek，字幕倒退再前進。**已改成 50 / 100**，與第一幕一致，
   讓 TD 穩定慢於體驗者、永遠只被往前拉。`onSetupParameters` 裡的預設值也一起改了，
   重跑 setup 不會變回 10 / 20。
2. **`Bgmmaster` 已調回 0.5**（參數預設值，也是 `bgmState1` 的 fallback）。
   原本是桌上工作時調小的 0.097。進場館後依現場音響再微調。
3. **待機時除錯面板不再顯示 MISMATCH。** Unity 待機時 `/SceneBK` 仍送 1，所以 TD 的
   000 和 Unity 的 001 永遠對不上。`oscSync1` 現在只看 act：雙方都是 0 就算同步，
   面板顯示 `STANDBY (both idle)`。`synced` / `mismatch_seconds` 沒有被其他節點引用，
   改動只影響顯示。
4. **`last_error` 現在帶時間戳**（`[t=123.4s] ...`，`absTime.seconds`），舊的過期值已全部清掉。
   它仍然不會自動清除，但現在看得出是什麼時候寫進去的。
5. **模型與套件路徑寫死在原本那台機器**（`C:/Users/Student/...`），README 說的
   「全部是相對路徑」其實不成立。已改成 `project.folder + '/models/...'` 與
   `site.getusersitepackages()`。（`scene_director/unityWatch1` 是手動執行的除錯工具，
   仍指向舊的暫存 log，不影響演出。）
6. **`pressState1` 在「沒有手但正在等待按壓」時整個 cook 失敗**
   （`cannot access local variable 'y'`）。手不在畫面中就不再把 `y` 寫進歷史。

## AI 協作（TDMCP）

`/project1/tdmcp` 是 Derivative 官方的 MCP server（[TDMCP](https://github.com/TouchDesigner/TDMCP) 1.1.58），
讓 Claude 等 AI agent 直接檢視和修改這個專案。預設只接受本機連線、port 13316、需要驗證：
第一次連線時 TD 會跳出同意面板，按 Allow 才會開放控制。

- Claude Desktop / Claude Code：安裝 release 裡的 `derivative_tdmcp.plugin`（連線與 skills 都在裡面），
  不要再另外 `claude mcp add`，否則工具會重複出現。
- 它的 `execute_code` 可以在 TD 裡執行任意 Python，連線權限等同一個 shell。
- `tools/export_scripts.py` 解析不了 TDMCP 內兩個較大的 DAT（`mcp_server_ext`、`menu_values`），
  會列為 UNRESOLVED；那是 TDMCP 本身的程式，不影響本專案。

## 操作面板

`scene_director` 的 **ManualControl** 分頁可以不接 Unity 單獨排練：
手動選幕/選句、加餵食、強制裂開與釋放、鎖卡與選卡、觸發擁抱、BGM 靜音與總音量，
以及 `Resetall`。手動選幕和 `Resetall` 都會把該幕的時間規歸零。

**Show** 分頁有「開啟預覽視窗」「關閉預覽視窗」兩個按鈕，直接開關 `preview_window_large`
（`masterOut1` 的 1280×720 獨立視窗，標題 Ceremony Output），不用進到 `scene_director` 裡面。
