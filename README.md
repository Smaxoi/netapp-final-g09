# 多人幾A幾B網路對戰系統（BC/1.0）

網路應用軟體設計 期末專題 · 第 07 組（組別代碼 `G07`）

<https://github.com/Smaxoi/netapp-final-g09>

以 Python 3 實作一支可同時扮演**伺服器（莊家）**、**人類玩家客戶端**與 **AI 代理人**的程式，
嚴格遵守課程定義的 **BC/1.0 應用層通訊協定**，使任何兩組的程式都能跨越網際網路直接連線對玩。

> 本專題的核心要求是**互通性**：全班各組的程式只要遵守同一份協定，就必須能彼此連線、
> 共同完成一局多人猜數字遊戲。

---

## 組員與分工

| 學號 | 姓名 | 負責模組 |
|---|---|---|
| `B1329009` | 彭明山 | **B 遊戲引擎**：共用運算、五階段狀態機、回合循環、逾時、一致性檢查、揭示驗證、名次、日誌 |
| `B1329023` | 古晏慈 | **C 玩家端**：人類玩家客戶端、AI 代理人與喊數策略、實驗與統計 |
| `B1329036` | 唐偉捷 | **A 協定層**：JSON Lines 框架、23 種訊息、15 種錯誤碼與檢查順序、連線管理與防護 |

---

## 遊戲規則摘要

- **秘密數字**：四個 ASCII 數字字元，四位**兩兩相異**，允許首位為 0（例 `0275`）。合法數字共 10×9×8×7 = **5040** 個。
- **幾 A 幾 B**：
  - `A` = 數字與位置皆正確的個數
  - `B` = 數字正確但位置不對的個數
  - 合法回報須滿足 `A + B ≤ 4`，且**不可能出現 3A1B**，故合法回報恰有 14 種。
- **回合流程**：輪到的玩家喊出一個合法四位數 → 其餘每位存活玩家依自己的秘密回報幾 A 幾 B
  → 伺服器**收齊後一次公開**所有回報 → 回報 `4A0B` 者被猜中而淘汰（可繼續觀看）。
- **名次**：最早被猜出者名次最後，最後留在場上者獲勝。採標準競賽排名（並列同名次，下一名次跳號）。

| 終局狀態 | 意義 | 名次規則 |
|---|---|---|
| `SURVIVOR` | 終局仍存活且揭示驗證通過 | 第 1 名 |
| `GUESSED` | 被猜中淘汰且揭示驗證通過 | 排在存活者之後，淘汰回合越晚越前 |
| `FORFEIT` | 斷線、回報逾時、連續未喊數達上限 | 排在所有 `GUESSED` 之後 |
| `DQ` | 回報自相矛盾、揭示與承諾不符、未揭示 | 取消名次 |

---

## 公平機制：承諾—揭示

伺服器**不知道任何人的秘密數字**，因此採用密碼學的承諾—揭示（commit–reveal）機制，
使別組撰寫的莊家程式不必被信任。

開局時每位玩家產生 16 位元組的隨機鹽值，只送出 SHA-256 承諾值：

```python
import hashlib, secrets

salt = secrets.token_hex(16)          # 32 個小寫十六進位字元
commit = hashlib.sha256(f"{secret}:{salt}".encode("ascii")).hexdigest()
```

> 鹽值**必須**用 `secrets` 模組產生，不可用 `random`。
> 測試向量：秘密 `0275` + 鹽值 `2eb6594c74b9b9d71e2d9b5bd14300df`
> → `6b05c8fe4113aa24833fcbd089d33f0fe48ff68eb0a7d7fff87319a394338721`

**三道防線**讓不實回報必然被發現：

1. **公開一致性檢查（每回合）**：伺服器為每位回報者計算 5040 個合法數字中仍與其所有歷史回報相容者；候選集合變成空集即當回合取消資格。
2. **淘汰時揭示**：被判定猜中者立即送出秘密與鹽值，伺服器驗證承諾值並以揭示的秘密重算其每一筆歷史回報。
3. **終局揭示**：終局仍存活者同樣揭示並接受驗證。

---

## 系統架構

星狀的主從式架構。莊家就是伺服器，所有玩家（包括 AI 代理人）都以客戶端身分經由 TCP 連入。
伺服器只擔任裁判，從頭到尾不知道任何人的秘密數字。

```
                      ┌────────────────┐
                      │  bc.py server  │  莊家／裁判
                      └───────┬────────┘
            ┌─────────────┬───┴───┬─────────────┐
            │             │       │             │
      ┌─────┴─────┐ ┌─────┴────┐ ┌┴─────────┐ ┌─┴────────┐
      │ client 人 │ │ ai  BOT-1│ │ ai BOT-2 │ │ 他組程式 │
      └───────────┘ └──────────┘ └──────────┘ └──────────┘
          遠端           本機子行程              跨組連入
```

- 只繳交**一支 `bc.py`**，以子命令決定身分。
- 伺服器以 `--bots K` 指定 AI 玩家時，自動以**子行程**啟動 K 個本組程式的 `ai` 身分，名稱依序為 `BOT-1` 至 `BOT-K`。
- AI 子行程與遠端玩家走**完全相同**的協定，差別只在於連線來自本機。

系統架構圖、並行模型與訊息／錯誤處理的設計報告章節已整理為
[Markdown](docs/系統架構與協定設計.md) 與 [PDF](docs/系統架構與協定設計.pdf)，
內含兩張可匯入全組報告的 SVG，以及對應程式位置與 §13 檢查順序。
安裝 `requirements-dev.txt` 後，可用 `python -X utf8 tools/build_protocol_report.py` 重建圖表與 PDF。

### 對局狀態機

```
LOBBY ──► COMMIT ──► PLAY ──► END ──► OVER
 大廳      承諾       對局    終局揭示   結束
```

| 階段 | 伺服器送出 | 接受的客戶端訊息 | 離開條件 |
|---|---|---|---|
| `LOBBY` | `WELCOME`、`LOBBY` | `HELLO` | 人數達 `--players`，或莊家輸入 `start` 且至少 2 人 |
| `COMMIT` | `GAME_START`、`COMMITS` | `COMMIT` | 全員送出承諾或逾時；剩不到 2 人以 `ABORTED` 結束 |
| `PLAY` | `TURN`、`GUESS_MADE`、`TURN_RESULT`、`REVEAL_REQUEST`、`REVEALED` | `GUESS`、`FEEDBACK`、`REVEAL` | 存活玩家不超過 1 人，或回合數達 `max_turns` |
| `END` | `REVEAL_REQUEST`、`REVEALED` | `REVEAL` | 存活者完成揭示或逾時 |
| `OVER` | `GAME_OVER` | 無 | 關閉所有連線；`--games` 未滿則回到 `LOBBY` |

`CHAT`、`PING`、`PONG`、`BYE` 在完成 `HELLO` 後的**任何階段**都可以送出。

---

## 安裝

需要 **Python 3.10 以上**，可在 Windows、macOS 與 Linux 執行。

```bash
python -m venv .venv
```

```bash
pip install -r requirements.txt
```

---

## 執行方式

程式進入點一律為儲存庫根目錄的 `bc.py`，以子命令決定身分。

### 伺服器（莊家）

```bash
python bc.py server --port 5040 --players 4 --bots 2
```

| 選項 | 預設值 | 意義 |
|---|---|---|
| `--host` | `0.0.0.0` | 伺服器監聽的位址 |
| `--port` | `5040` | TCP 埠號 |
| `--players` | `2` | 本局玩家總數（2–6，含 AI）；人數到齊即自動開局 |
| `--bots` | `0` | 伺服器自動啟動的 AI 玩家數（0 ≤ K ≤ N） |
| `--guess-timeout` | `60` | 喊數時限（秒） |
| `--feedback-timeout` | `60` | 回報時限（秒） |
| `--commit-timeout` | `30` | 送出承諾值時限（秒） |
| `--reveal-timeout` | `15` | 揭示時限（秒） |
| `--max-turns` | `120` | 回合數上限 |
| `--max-skips` | `3` | 連續逾時未喊數幾次即視為棄權 |
| `--games` | `1` | 連續舉辦的局數，0 表示不限 |
| `--log-dir` | `logs` | 日誌目錄 |

所有時限選項都接受小數秒數（例如 `1.5`）。
伺服器另提供主控台命令 **`start`**，讓莊家在至少 2 人加入時提早開局。

### 人類玩家客戶端

```bash
python bc.py client --host 127.0.0.1 --port 5040 --name G07-小明 --team G07
```

### AI 代理人

```bash
python bc.py ai --host 127.0.0.1 --port 5040 --name G07-AI --team G07 --quiet
```

| 選項 | 預設值 | 意義 |
|---|---|---|
| `--host` | 必填 | 伺服器位址 |
| `--port` | `5040` | TCP 埠號 |
| `--name` | 必填 | 玩家名稱，1–20 字，同局不可重複 |
| `--team` | `G00` | 組別代碼，例如 `G07` |
| `--client-log-dir` | `client-logs` | 人類及 AI 客戶端日誌目錄 |
| `--quiet` | — | （僅 `ai`）減少輸出 |

每次 AI 連線都會建立獨立的 `ai-*.jsonl` 日誌，記錄傳送和接收的協定訊息；`--quiet` 不影響日誌。

> 12/22 跨組對玩時，玩家名稱須以組別代碼開頭：`G07-AI`、`G07-小明`。

---

## 介面操作說明

### 人類玩家客戶端操作流程

1. **設定秘密數字**：開局時輸入四位相異數字，或按 Enter 隨機產生；程式自動計算並送出承諾值（鹽值只存在記憶體中）。
2. **輪到喊數**：依提示輸入四位數，程式先在本地檢查格式，並顯示剩餘時間。
3. **需要回報時**：畫面顯示對方的喊數與自己的秘密，**預填自動計算的幾 A 幾 B**，確認後送出；若修改數值會要求再次確認。
4. **揭示**：收到 `REVEAL_REQUEST` 時由程式自動完成，不需人類介入。
5. **被淘汰後**轉為觀看模式，仍可看到所有公開資訊與聊天。

等待輸入時仍會即時顯示新訊息，並自動回應 `PING`。

---

## 專案結構

```
.
├── bc.py                     # 唯一進入點（server / client / ai 三個子命令）
├── requirements.txt          # 執行時相依套件（目前為空，只用標準函式庫）
├── requirements-dev.txt      # 開發與排版工具
├── README.md                 # 本說明文件
├── 設計報告-G07.pdf           # §6.2 的設計報告（23 頁，五章合併）
├── bcproto/                  # 實作本體（約 3600 行）
│   ├── wire.py               # JSON Lines 框架、4096 位元組上限   │ 唐偉捷
│   ├── validators.py         # 欄位型別與值的基本驗證             │ 唐偉捷
│   ├── messages.py           # 23 種訊息的結構、建構與檢查        │ 唐偉捷
│   ├── errors.py             # 15 種錯誤碼與 fatal 判定           │ 唐偉捷
│   ├── rules.py              # 共用運算：候選集合、承諾—揭示、名次 │ 彭明山
│   ├── server/
│   │   ├── __init__.py       # Server／Player 的狀態契約（共用）
│   │   ├── checks.py         # §13 的檢查順序                    │ 唐偉捷
│   │   ├── net.py            # NetMixin：連線管理與各 on_* 處理器 │ 唐偉捷
│   │   └── game.py           # GameMixin：五階段流程、廣播、日誌  │ 彭明山
│   ├── client/
│   │   ├── ui.py             # 並行輸入與畫面                    │ 古晏慈
│   │   ├── session.py        # 人類玩家的對局流程                │ 古晏慈
│   │   └── logging.py        # 客戶端 JSON Lines 日誌            │ 古晏慈
│   └── ai/
│       ├── agent.py          # AI 代理人的連線與訊息處理         │ 古晏慈
│       └── stratagy.py       # 喊數策略                          │ 古晏慈
├── logs/                     # 伺服器日誌（每局一檔，JSON Lines）
├── docs/
│   ├── 系統架構與協定設計.md  # 設計報告第一章（唐偉捷，含兩張 SVG 圖）
│   ├── 報告/                 # 設計報告第二～五章的 Markdown 原始檔
│   ├── figures/              # 第一章的架構與並行模型圖
│   ├── 部署與登記.md          # 啟動、連線與登記步驟
│   ├── 協定陷阱核對.md        # 規範與回歸案例
│   └── evidence/             # 測試輸出、日誌與外網連通證據
├── tools/                    # 實驗、探測與排版工具
└── tests/                    # 307 項單元與整合測試
```

`Server` 由兩個人共用，但切成三個檔案：狀態契約（`server/__init__.py`）、訊息驗證（`net.py`、`checks.py`，唐偉捷）、遊戲流程（`game.py`，彭明山）。分工沿「訊息驗證」與「遊戲流程」的接縫切開，而不是照 `server`／`client`／`ai` 切——後者會變成 40/35/25 的不平均分配。

設計報告為 **`設計報告-G07.pdf`**（23 頁，五章）。該檔由 `tools/build_report.py` 以各章的
Markdown 原始檔重新排版合併而成，統一為黑白版面：

| 章 | 內容 | 原始檔 |
|---|---|---|
| 一 | 系統架構、並行模型與協定處理 | `docs/系統架構與協定設計.md` |
| 二 | 伺服器狀態機、穩健性與測試 | `docs/報告/報告草稿-彭明山.md` |
| 三 | AI 策略與客戶端設計 | `docs/報告/報告草稿-古晏慈.md` |
| 四 | 100 局實驗 | `docs/報告/報告草稿-100局實驗.md` |
| 五 | 組員分工與貢獻比例 | `docs/報告/報告草稿-分工與貢獻.md` |

各章的 Markdown 原始檔保留在 `docs/報告/`（唐偉捷那章在 `docs/系統架構與協定設計.md`，因為他的 `tools/build_protocol_report.py` 以該路徑為輸入），改完重跑合併腳本即可。全組期末投影片仍需另行完成。

---

## 日誌格式

伺服器將每局收送的每一則訊息寫入 `--log-dir` 目錄中的一個 **JSON Lines** 檔案，
檔名包含 `game_id`，**一局一檔**，UTF-8 編碼，每筆紀錄寫入後立即 flush。

```json
{"ts": 1791474054.218, "dir": "send", "peer": "p1", "msg": {"type": "TURN", "turn_id": 1, "guesser": "p3", "alive": ["p3", "p2", "p1"]}}
```

| 欄位 | 意義 |
|---|---|
| `ts` | Unix 時間（秒，可含小數） |
| `dir` | `send` 或 `recv` |
| `peer` | 對方的 `player_id`（完成 `HELLO` 前則寫 `IP:埠號`） |
| `msg` | 訊息物件本身；無法解析的輸入以 `{"raw": "…"}` 記錄 |

> 日誌目錄中**只能有伺服器的日誌**。客戶端以相同格式另行保存自己的日誌，位置自訂，
> 但**不得寫入伺服器的日誌目錄**。

---

## AI 策略

AI 為每位存活對手維護一個候選集合，並以**每一則 `TURN_RESULT`** 更新（不只是自己喊數的結果）。

- **基準策略**：鎖定候選最少的對手，從其候選中挑選能把候選切成最多組的數字，
  即 Kooi (2005) 的「最多劃分」（most parts）準則。
- **多人局的取捨**：一次喊數同時測試所有對手，但只有喊中某人的候選才有機會當場猜中他，
  因此必須在「累積對全場的資訊」與「立即猜中一人」之間取捨。

2026/12/21 以課程參考實作主持 **100 局**兩人對局（對手為參考實作自己的 AI），
本組勝率 **58.00%**（標準誤 4.96 個百分點，95% CI 48.28%–67.72%）、平均名次 **1.420**、
平均回合數 **9.440**；先手勝率 72.92%、後手 44.23%。100 局皆正常結束，`ERROR` 0 筆，
雙方揭示判定全部 `OK`。點估計高於評分門檻 0.45，但信賴區間涵蓋 50%，
尚不足以宣稱顯著優於參考 AI。方法、逐局資料與重跑指令見
[C17 100 局實驗](docs/evidence/c17-100games-20261221/說明.md)。

---

## 測試

### 本組測試

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

測試包含協定層、CLI、遊戲引擎、玩家端，以及實際啟動 AI 子行程完成連續兩局的整合測試。
其中 100 局策略模擬耗時較長。最新本機結果見 [本機驗證](docs/evidence/本機驗證.md)。
PDF §16.3 的 bool、ASCII 數字、TCP 切行、Windows 編碼及 §13 fatal 判定，
另有 [核對紀錄與整合案例](docs/協定陷阱核對.md)。

### 協定自我測試工具

課程提供的 `bc_selftest.py` 共 **48 項**檢查，須另行取得。
以下假設放在 `bc_selftest/bc_selftest.py`；`--server` 明確指定本專案根目錄的入口：

```bash
python -X utf8 bc_selftest/bc_selftest.py --server "python -X utf8 bc.py server" --port 5600 --json result.json
```

加上 `--skip-bots` 可略過最花時間的純 AI 對局一節（只跑 38 項）。
2026/12/16 已重跑完整 48 項，全部通過、0 略過，包含 2～6 人各 10 局 AI 對戰。
原始 [完整輸出](docs/evidence/official-selftest-20261216/stdout.txt) 與
[逐項結果](docs/evidence/official-selftest-20261216/results.json) 已保存。
此腳本測試本機 TCP；外部連通與完整跨組對局另外驗收。

### 對照課程參考實作

課程另提供參考實作 `bc.py`（`BC-ref/0.9`），本機實測通過上述 48 項。開發期間以它當測試對象：

```bash
python <參考實作路徑>/bc.py server --port 5040 --players 3 --bots 1
```

它支援 `--bot-cmd`，可直接把本組的 AI 當 bot 啟動，作為互通測試台：

```bash
python <參考實作路徑>/bc.py server --players 2 --bots 1 --bot-cmd "python bc.py ai --host {host} --port {port} --name {name}"
```

> 參考實作僅作為測試對象與規範的釐清依據，不納入本儲存庫，本組程式自行實作。

測試網路連通性：

```bash
nc -vz 主機 5040
```

```powershell
Test-NetConnection 主機 -Port 5040
```

亦可從外部網路執行本組工具並保存 TCP 連通證據：

```bash
python tools/check_endpoint.py --host HOST --port 5040 --output docs/evidence/external-tcp.json
```

工具只連線後關閉，不加入大廳。部署與登記流程見 [部署與登記](docs/部署與登記.md)。
TCP 成功仍須另外確認完整協定對局與助教外部驗收。

Windows 背景啟動可使用 `tools/start_server.ps1 -Port 8000`；4 人到齊自動開局，
不讀取主控台命令。執行狀態放 `runtime/`，正式伺服器日誌仍放 `logs/`。
目前路由器把對外 TCP 5040 轉到本機 8000；外部玩家使用 5040，server 的本機監聽仍為 8000。

---

## 時程

| 日期 | 事項 | 檢核內容 |
|---|---|---|
| 11/10 | **檢查點一** | `client` 與 `ai` 連上參考伺服器，完成至少 3 局，繳交日誌<br>（當日另需上台簡報設計與規劃，5 分鐘） |
| 12/1 | **檢查點二** | `server` 通過自我測試工具全部 48 項，並與至少一組完成互通對局 |
| 12/15 | 登記對玩伺服器 | 繳交位址與埠號，由助教測試可否連入 |
| 12/22 | 繳交全部成果 | 全班跨組對玩；AI 錦標賽 |
| 12/23–12/29 | 展示與個人問答 | 依預約時段，每組約 20 分鐘 |

---

## 生成式 AI 工具使用聲明

### 協定層與部署工具（唐偉捷）

| 工具 | 用途 | 範圍 |
|---|---|---|
| OpenAI Codex | 協助理解規範、協定層與入口實作、測試、部署工具及技術文件整理 | A1～A13、S8 及其測試；`tools/check_endpoint.py`、`tools/start_server.ps1`、README、進度表、`docs/` 技術文件，以及系統／協定報告章節、圖表與 `tools/build_protocol_report.py` |

### 玩家端與 AI 策略（古晏慈）

| 工具 | 用途 | 範圍 |
|---|---|---|
| OpenAI Codex、Google Gemini、Google Antigravity | 協助理解規範、撰寫與除錯程式、測試、整理實驗結果及報告 | 人類客戶端、AI 代理人與喊數策略；`tests/` 中玩家端、AI 策略、日誌及相容性相關測試程式；100 局實驗與統計、AI 策略及客戶端設計報告；AI 啟動與 `--bots` 驗證 |

### 遊戲引擎（彭明山）

| 工具 | 用途 | 範圍 |
|---|---|---|
| Claude、Claude Code | 協助遊戲引擎的開發、除錯與測試 | 共用運算（`bcproto/rules.py`）、`bcproto/server/game.py` 的五階段狀態機、回合循環、逾時、一致性檢查、揭示驗證、名次與日誌；`tests/test_rules.py`、`test_game_flow.py`、`test_server_state.py`、`test_server_bots.py` |
| Claude、Claude Code | 協助撰寫實驗、排版與檢查工具 | `tools/c17_experiment.py`、`tools/c17_stats.py`、`tools/t1_vs_reference.py`、`tools/md2pdf.py`、`tools/check_error_order.py` |
| Claude、Claude Code | 協助整理專案文件與設計報告 | `進度表.md`、`規範檢核表.md`、`任務依賴表.md`、`Server狀態契約.md`、`實作計畫.md`、README 的架構與測試章節；`docs/報告/` 下的彭明山、100 局實驗與分工貢獻三章；`docs/evidence/` 中 C17、T1 與 §13 核對的說明 |
| Claude、Claude Code | 協助逐款核對規範條文與程式 | §11.3、§12、§13 的逐款核對；據此修正 §12.2-3 的斷線移出、§11.3 的名次並列順序，並補上對應的回歸測試 |

完整聲明另併入設計報告。

> 依規範 7.2 節，可以使用生成式 AI 工具輔助開發，但必須說明使用的工具、用途與範圍。
> 每位組員都要能解釋所繳交的每一段程式。

---

## 參考文獻

- Blum, M. (1983). Coin flipping by telephone.
- Knuth, D. E. (1976). The computer as Master Mind.
- Kooi, B. (2005). Yet another Mastermind strategy.
- National Institute of Standards and Technology. (2015). *Secure Hash Standard (SHS)*, FIPS PUB 180-4.
