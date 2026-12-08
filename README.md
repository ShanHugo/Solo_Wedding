# 一人份的婚禮 — TouchDesigner 視覺端

三幕式互動裝置的 TouchDesigner 專案，期末版本**只用 TD**：攝影機追蹤、手勢判定、
三幕時間軸、投影畫面與背景音樂都在 TD 裡完成，畫面直接給體驗者看。
（原本搭配的 Unity 端與 OSC 介面已移除，舊版見 git 歷史 `9479395`。）

- 第一幕：誓詞 — 教堂十字光、燭火、心電圖
- 第二幕：照顧 — 餵食累積暖度，「我真的受不了了！」整片轉紅並爬滿裂痕，最後一句化開
- 第三幕：和解 — 體驗者用手從四張牌中捏取一張，牌決定燭火顏色，自我擁抱觸發金繕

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


## 操作流程

1. 開啟 `Effect.toe`，畫面停在**待機**（一朵呼吸的燭火，BGM 降成背景音量）。
   燭火與第三幕的位置、形狀相同，結束時像是其他東西退去、只剩火留下；
   亮度與呼吸的深淺、快慢在 `standbyState1` 的 **Standby** 參數頁。
2. 體驗者就位後，在 `scene_director` 的 **Show** 分頁按 **「開始（第一幕）」**：
   解除所有排練鎖定、清空各幕狀態，從第一幕第一句開始跑。
3. 三幕依時間自動前進，**每人約 4–5 分鐘**（期中報告的設定）：

   | 幕 | 長度 | 台詞切換（秒，從該幕開始算） |
   |---|---|---|
   | 一 | 80 秒（`sceneTimer1` `Scene1duration`） | 0 / 27 / 54 |
   | 二 | 100 秒（`Scene2duration`） | 0 / 25 / 50「我真的受不了了！」/ 75 |
   | 三 | 直到結束條件 | 0 / 30 / 60 |

   台詞時間在 `lineTrack1` 的 LineSchedule 參數頁。第一幕的光、燭光等依「進度比例」計算，
   改長度會自動跟著縮放。
4. **自動回待機**：第三幕擁抱完成 15 秒後（金環擴張、收束播完），或第三幕滿 120 秒仍沒有擁抱，
   就自動淡回待機等下一位。設定在 `standbyState1` 的 **Autoend** 參數頁；
   開著排練鎖定（`Manualoverride`）時不會自動結束。也可以隨時按 **「回待機」**。

狀態存在 `scene_director` storage 的 `in_session`；`ManualControl` 分頁的
`Manualstandby` 可以強制待機開/關。

### 第三幕抽牌

第一句「請跟著直覺抽一張牌」時，桌面上方排著四張牌（只有圖、沒有字）：

| 牌 | 圖 |
|---|---|
| A 缺角的圓 | 缺了一角的圓 |
| B 海邊的夕陽 | 海平面上的半個太陽與倒影 |
| C 暗處的一束光 | 落進黑暗的一道光 |
| D 夜空 | 新月與閃爍的星 |

手移到牌上，那張牌會亮起；**在牌上開始捏取**（拇指食指）就拿起那張，其他三張淡出，
放進桌上的牌槽後鎖定、飛進胸口、點燃燭火，燭火顏色依抽到的牌（`cardPalette1`）。
在別處捏取不會拿起任何牌。牌的位置、大小在 `card_sense/cardState1` 的 **Deck** 參數頁，
畫面由 `card_visual/cardDeck1`（GLSL）繪製。若體驗者一直沒抽，第二句開始 3 秒後牌槽仍會依台詞鎖定
（`cardLockState1` 的 `Lockmode`），燭火維持預設的暖色。排練時可用 `Manualcard` 直接指定。

### 聲音（麥克風）

`/project1/voice_sense` 讀電腦預設的麥克風，整理成 `voiceOut1` 的
`volume`（0–1 音量）、`speaking`、`shout`（0–1 吶喊），各幕只讀這裡。之後若改由 Plugdata 用 OSC
送音量，只要在 `voiceState1` 加一個來源，不用改各幕。

- **第一幕**：唸誓詞時心跳線隨音量起伏，一開口就跳一下，越大聲跳得越快越大，十字光也跟著變亮。
  心跳線**只由說話驅動**，身體怎麼動都不會跳，沒說話就是平線（`pulseValue1` 的 `Pulsesource` 設為 `voice`；
  可改回 `body` 身體動作，或 `both` 取較強者）。
- **第二幕**：「我真的受不了了！」那一句吼得越大聲，畫面越紅、裂痕越多（只增不減，最後一句一起化開）。
  10 秒沒人吼就自動升到中等強度。參數在 `feedingState1` 的 **Burst** 頁。
- 靜音門檻取三者最高：`Quietdb`、環境底噪（最近 15 秒的第 20 百分位）、**TD 正在播的 BGM 音量**加
  `Bgmleakdb`。內建麥克風平常會自己靜音，一出聲就放行幾秒、連喇叭的 BGM 一起收進來，所以要比對 BGM：
  2026-12-07 在筆電實測，漏進來的 BGM 比輸出低 2–8 dB，人聲高 5–17 dB。喇叭音量或麥克風換了就要重調 `Bgmleakdb`。

**現場校準**（`voiceState1` 的 **Voice** 頁）：按 `Reset Peak`，正常講話後看 `peak_db`，
把 `Louddb` 設成該值；再按一次、用力吼，把 `Shoutfulldb` 設成吼的值，`Shoutdb` 設在兩者之間。
沒有麥克風時把 `Source` 改成 `test`，用 `Testdb` 模擬音量。

### 引導提示

體驗者看的是 TD 的畫面，所以每個需要他做動作的步驟都有一行提示，在畫面底部置中淡入。
**只有卡住才會出現**：在該步驟停留超過 `Idleseconds`（預設 6 秒）還沒做到才淡入，一做到就淡出，
知道怎麼做的人不會看到。

| 幕 | 提示 | 什麼時候算做到 |
|---|---|---|
| 一 | 對著麥克風，唸出誓詞 | 累計說話 1.5 秒（`voiceOut1` 的 `speaking`） |
| 一 | 雙手在胸前合十 | `handPose1` 的 `hands_joined_strict` |
| 二 | 伸手捏起碗裡的光 | `feedingState1` 開始 `carrying` |
| 二 | 把光送到嘴邊 | 餵食次數增加 |
| 二 | 大聲喊出「我真的受不了了！」 | 偵測到吶喊 |
| 二 | 雙手慢慢往下壓 | 烏雲散去（爆發維持 `Burstholdseconds` 後才開始計時） |
| 三 | 伸手捏起一張牌 | 抽到牌 |
| 三 | 把牌放進桌上的牌槽 | 牌鎖定 |
| 三 | 雙手抱住自己 | `embraceState1` 的 `embraced` |

邏輯在 `scene_director/guideState1`（**Guide** 參數頁可關閉提示、調整等待秒數與淡入淡出），
文字是 `guideText1`，下面墊一層模糊的黑字 `guideShadowText1` 讓它在第二幕的亮色背景上也看得清楚，
接在 `addSubtitle1` 和 `standbyCross1` 之間。第二幕的按壓手勢（`wearinessState1` 的 `Reliefmode`）
已改成 `both`：往下壓可以驅散烏雲，最後一句台詞仍會保底散開。

## 目錄

| | |
|---|---|
| `Effect.toe` | **本體，唯一的真實來源**，用 TouchDesigner 開這個 |
| `scripts/` | 由 `Effect.toe` 自動產生的可讀原始碼（Python、GLSL、表格） |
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

## 已知問題

目前沒有未解決的已知問題。下面是 2026-11-03 修掉的項目，留著當紀錄（第 1、3 項描述的是還有 Unity 時的情況）：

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
   `site.getusersitepackages()`。
6. **`pressState1` 在「沒有手但正在等待按壓」時整個 cook 失敗**
   （`cannot access local variable 'y'`）。手不在畫面中就不再把 `y` 寫進歷史。
7. **TD 開著約 12 分鐘沒人合十，第一幕整片變白**（2026-12-01 修正）。`effectController1` 的
   `vow` 以指數衰減趨近 0，最後卡在 1.5e-323 這種次正規數，寫進 CHOP 時變成 inf，
   `s1Grade1` 就把畫面洗成白色。現在小於 1e-6 直接歸零（`_settle`），`pulseValue1` 的
   `activity` 也一併處理。
8. **排練跳到第二幕時立刻爆發變紅**。跳幕的那一個 frame 仍用舊時鐘算句子（第二幕第 4 句），
   `feedingState1` 把它當成「我真的受不了了！」鎖住。現在台詞觸發至少要維持 0.25 秒。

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

`scene_director` 的 **ManualControl** 分頁可以單獨排練：
手動選幕/選句、加餵食、強制裂開與釋放、鎖卡與選卡、觸發擁抱、BGM 靜音與總音量，
以及 `Resetall`。手動選幕和 `Resetall` 都會把該幕的時間規歸零。

**Show** 分頁有「開始（第一幕）」「回待機」（見操作流程），以及「開啟預覽視窗」「關閉預覽視窗」兩個按鈕，直接開關 `preview_window_large`
（`masterOut1` 的 1280×720 獨立視窗，標題 Ceremony Output），不用進到 `scene_director` 裡面。
