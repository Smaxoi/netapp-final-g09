"""B8/B9/B16：遊戲引擎的基礎設施。**這個檔案由彭明山一個人改。**

目前完成的是不依賴協定層的三塊：

* **B8** `broadcast()`、`broadcast_lobby()`、`audience()`——廣播對象的判定規則
  （§11.3）只寫在這裡一次，協定層的 `on_chat` 直接呼叫 `broadcast()` 就好，
  不必自己判斷誰該收。
* **B9** `wait_until()`——把「協定層改欄位 + 敲鐘」轉成遊戲迴圈的 `await`。
* **B16** `log()` / `log_raw()` / `open_log()` / `close_log()`——§5.6 的
  JSON Lines 日誌，一局一檔，每筆立即 flush。

* **B10–B15** `run_game()` 的五階段流程：大廳、承諾、回合循環、一致性檢查、
  淘汰與終局揭示、名次。

階段之間用 `self.phase` 交棒。協定層的 `check_message()` 讀的就是這個欄位，
所以換階段等於同時換掉「現在接受哪些訊息」——這是兩層之間唯一的約定。
"""

import asyncio
import json
import os
import random
import sys
import threading
import time
import uuid

from ..errors import TIMEOUT
from ..rules import compute_ranking, filter_candidates, verify_reveal

#: 開監聽埠時要不要設 `SO_REUSEADDR`（§5.3-7）。
#:
#: 兩個平台的同名選項語意**不一樣**，不能一律設 True：
#:
#: * POSIX：只放寬「前一個 socket 還在 TIME_WAIT」的限制。自我測試連續開關
#:   十幾個埠，不設會 bind 失敗，所以這裡要設。
#: * Windows：允許綁到**正在被使用中**的埠。第二隻 server 會靜悄悄地綁上
#:   同一個埠、兩隻同時在聽，玩家散落在兩邊，而且誰都不報錯——12/22 主持
#:   時手滑開兩隻就會變成「大家都連上了但開不了局」。Windows 的監聽埠本來
#:   就不會卡在 TIME_WAIT，不需要這個選項。
#:
#: 這條跟 asyncio 自己的預設規則一致（`base_events.py` 的 `create_server`）。
REUSE_ADDRESS = os.name == "posix" and sys.platform != "cygwin"

#: `LOBBY.min_players` 固定為 2（§11.2）；`max_players` 才是 `--players`。
MIN_PLAYERS = 2

#: `--bots` 啟動的 AI 報的組別。規範只規定名稱為 BOT-1…BOT-K（§5.3-4），
#: 但 12/22 跳組對玩時要認得出來是誰的子行程，所以不用 `--team` 的預設 G00。
BOT_TEAM = "G07"

#: 回收子行程的等待上限（秒）。terminate 等這麼久沒死就 kill。
BOT_STOP_TIMEOUT = 5.0


class GameMixin:
    """大廳、回合循環、揭示、名次與日誌。狀態欄位一律在 `Server.__init__`。"""

    # ==================================================================
    # B9：把「改欄位 + changed.set()」轉成 await
    # ==================================================================

    async def wait_until(self, cond, timeout: float | None = None) -> bool:
        """等 `cond()` 為真，或等到逾時。

        協定層收到合法訊息後會改欄位再呼叫 `changed.set()`，我們被喚醒、
        重新評估 `cond()`。回傳 `True` 表示條件成立，`False` 表示逾時。

        `timeout` 為 `None` 時無限等待（大廳等人就是這種）。所有時限選項都必須
        接受小數秒數（§5.2），所以這裡一律當 float 用。

        實作上有一個必須小心的競態：`changed` 是共用的 Event，我們得先
        `clear()` 再 `await wait()`，否則會被上一次的訊號立刻喚醒而空轉。
        但 `clear()` 與 `await` 之間協定層可能剛好 `set()`，那個訊號就被我們
        自己清掉了。**所以 `clear()` 之後必須再檢查一次 `cond()`**——這一行就是
        防止整局卡死 60 秒的關鍵。
        """
        if cond():
            return True

        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout

        while True:
            self.changed.clear()

            # clear() 可能清掉了剛剛才來的訊號，所以重新檢查一次。
            if cond():
                return True

            if deadline is None:
                remaining = None
            else:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return False

            try:
                await asyncio.wait_for(self.changed.wait(), remaining)
            except asyncio.TimeoutError:
                # 逾時的瞬間條件也可能剛好成立，再確認一次才回報逾時。
                return cond()

            if cond():
                return True

    # ==================================================================
    # B8：廣播
    # ==================================================================

    def audience(self) -> list:
        """本次廣播該送給誰（§11.3）。

        對象是**所有已完成 `HELLO` 且仍連線**的玩家，**包括已被猜中、棄權、
        被取消資格但仍在線上的人**——他們要看得到後續戰況與終局名次。
        只有在承諾階段被移出本局的玩家（`status == "REMOVED"`，未送承諾
        或已斷線，見 §12.2-3）不在其內。

        這個判斷只寫在這裡一次，協定層不用自己重複一遍。
        """
        return [p for p in self.players.values()
                if p.joined and p.conn is not None and not p.conn.closed]

    def broadcast(self, msg: dict) -> None:
        """把一則訊息送給 `audience()` 裡的每個人。

        簽名固定為 `broadcast(msg: dict) -> None`：協定層的 `on_chat` 也會呼叫。
        逐一送出，單一連線送不出去不影響其他人（§5.3-1）。
        日誌由 `conn.send()` 自己寫，這裡不重複記錄。
        """
        for p in self.audience():
            p.conn.send(msg)

    def broadcast_lobby(self) -> None:
        """大廳成員變動時廣播 `LOBBY`（§11.2）。

        大廳清單**依加入順序**排列（終局名次才依名次、對局中才依輪轉順序）。
        `self.players` 是 dict，插入順序就是加入順序，直接走訪即可。
        """
        self.broadcast({
            "type": "LOBBY",
            "players": [{"id": p.pid, "name": p.name,
                         "team": p.team, "kind": p.kind}
                        for p in self.players.values() if p.joined],
            "min_players": MIN_PLAYERS,
            "max_players": self.a.players,
        })

    def close_all_conns(self) -> None:
        """一局結束後關閉本局所有連線（§5.3-6），含未完成 `HELLO` 的。

        只是「排入關閉」：`Conn.close()` 把哨兵放進傳送佇列的最後面，前面
        已排入的訊息仍會照 FIFO 送出。真正送完要等 `drain_conns()`。
        """
        for conn in list(self.conns):
            conn.close()

    async def drain_conns(self, timeout: float = 3.0) -> None:
        """等到待送資料真的寫進 socket 為止（§5.3-6）。

        **沒有這一步，最後一則 `GAME_OVER` 會送不出去。** `conn.send()` 只是
        放進佇列，真正寫 socket 的是 `Conn` 的 writer task；`close_all_conns()`
        是同步的，排完關閉就回來了。接著 `run_game()` 結束、`serve()` 結束、
        `asyncio.run()` 收尾時把剩下的 task 一律取消——writer task 吃到
        `CancelledError` 會走 `_abort_transport()`，**佇列裡還沒送的全部丟掉**。
        伺服器日誌裡有 GAME_OVER（日誌是同步寫的），玩家卻什麼都沒收到。

        這個洞之所以躲過先前所有測試，是因為 `--bots K` 時 `stop_bots()` 裡的
        `await` 剛好把控制權讓給事件迴圈，writer task 趁那幾個排程回合把東西
        送完了。`--bots 0` 時 `stop_bots()` 兩個迴圈都是空的，**整個協程碰不到
        任何 await**，不會讓出控制權，於是行程帶著滿佇列直接結束。靠排程的
        巧合不算修好：助教是在 Ubuntu + Python 3.10 評分，不同版本的收尾順序
        不一樣，本機過不代表那邊過。

        設上限是因為對方可能根本不讀（TCP 送不出去，`drain()` 會一直卡著）。
        等不到就放棄往下走，不讓一個壞掉的客戶端拖住整台伺服器（§5.3-1）。
        取消這個等待不會取消 writer task（見 `Conn.wait_closed()`），所以放棄
        等待之後它仍可能把東西送出去，只是我們不再為它停留。
        """
        conns = list(self.conns)
        if not conns:
            return
        waits = asyncio.gather(*(conn.wait_closed() for conn in conns),
                               return_exceptions=True)
        try:
            await asyncio.wait_for(waits, timeout)
        except asyncio.TimeoutError:
            # 3.11 起 asyncio.TimeoutError 就是內建的 TimeoutError，
            # 寫 asyncio.TimeoutError 兩邊都接得到，3.10 也不例外。
            pass

    # ==================================================================
    # B16：§5.6 的 JSON Lines 日誌
    # ==================================================================

    @staticmethod
    def new_game_id() -> str:
        """本局識別碼。需符合 §9 的 ``[A-Za-z0-9_-]{1,64}``。"""
        return uuid.uuid4().hex[:12]

    def open_log(self, game_id: str) -> None:
        """為這一局開一個日誌檔。

        規範要求**一局恰好一個檔案**、檔名包含 `game_id`、UTF-8 編碼，且
        **日誌目錄中只能有伺服器的日誌**（客戶端的日誌要寫到別的地方）。

        在大廳一開放就呼叫，不是等開局才呼叫——`HELLO` 與 `WELCOME` 也是
        「本局收送的訊息」，必須記進去。
        """
        self.close_log()
        os.makedirs(self.a.log_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(self.a.log_dir, f"{stamp}-{game_id}.jsonl")
        self.logf = open(path, "w", encoding="utf-8")

    def log(self, direction: str, peer: str, msg: dict) -> None:
        """記一則收送的訊息。

        欄位名稱與結構必須完全一致（§5.6）：`ts`（Unix 秒，可含小數）、
        `dir`（`send` / `recv`）、`peer`（對方 `player_id`，完成 `HELLO` 前
        寫 `IP:埠號`）、`msg`（訊息物件本身）。

        每筆寫入後**必須立即 flush**——助教會在對局進行中讀這個檔，
        而且行程若被強制結束，沒 flush 的內容會整段消失。
        """
        if self.logf is None:
            return
        record = {"ts": round(time.time(), 3), "dir": direction,
                  "peer": peer, "msg": msg}
        self.logf.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.logf.flush()

    def log_raw(self, direction: str, peer: str, text: str) -> None:
        """記一則無法解析的輸入：`msg` 欄位寫成 `{"raw": "…"}`（§5.6）。"""
        self.log(direction, peer, {"raw": text})

    def close_log(self) -> None:
        if self.logf is not None:
            self.logf.close()
            self.logf = None

    # ==================================================================
    # 小工具：誰還在、誰走了
    # ==================================================================

    def joined_players(self) -> list:
        """本局仍算數的玩家（承諾階段被移出的不算）。"""
        return [p for p in self.players.values() if p.joined]

    def alive_ids(self, order: list) -> list:
        """依輪轉順序排列的存活者 `pid`。`TURN.alive` 要的就是這個。"""
        return [pid for pid in order if self.players[pid].status == "ALIVE"]

    def gone(self, pid: str) -> bool:
        """連線已斷——等他回應沒有意義，條件要提早放行。"""
        conn = self.players[pid].conn
        return conn is None or conn.closed

    def depart(self, player, status: str) -> None:
        """讓一位玩家離場，記下離場回合。

        `out_turn` 必須有值，否則 §11.3 的 `GAME_OVER` 檢查會擋下來——
        只有 `SURVIVOR` 的 `out_turn` 可以是 null。
        """
        player.status = status
        if player.out_turn is None:
            player.out_turn = self.turn_id

    def sweep_disconnected(self, alive: list, forfeited: list) -> list:
        """把「本回合義務已盡、但連線已斷」的人補判為當回合棄權。

        兩個離場判定點各有死角：`settle_turn()` 只走回報者，`announce_skip()`
        只看喊數者。兩邊都抓不到同一種人——**送出合法 `GUESS` 或 `FEEDBACK`
        之後才斷線的玩家**。他沒有違規，所以不會被那兩個判定點判掉，卻會一路
        維持 `ALIVE` 到下一回合輪到他當回報者，才因為沒回報而出局。

        晚一回合有兩個後果：`play_phase()` 的 `len(alive) <= 1` 多算一個人，
        兩人局要多跑一個回合才結束；而且 `depart()` 記的 `out_turn` 晚一回合，
        若那個多出來的回合剛好有別人被猜中，兩人的相對名次就會顛倒。`FORFEIT`
        本來就涵蓋斷線，所以在回合結束時補這一刀。

        回傳的名單依**輪轉順序**排列（§11.3）——`alive` 本身就是這個順序。
        """
        for pid in alive:
            player = self.players[pid]
            if player.status == "ALIVE" and self.gone(pid):
                self.depart(player, "FORFEIT")
                forfeited.append(pid)

        rank = {pid: i for i, pid in enumerate(alive)}
        forfeited.sort(key=lambda pid: rank[pid])
        return forfeited

    # ==================================================================
    # B10：LOBBY
    # ==================================================================

    async def lobby_phase(self) -> bool:
        """等人到齊。回傳 False 表示人數不足以開局。

        離開條件有兩個（§11.2、§5.3）：人數達 `--players` 自動開局，或莊家在
        主控台輸入 `start` 且至少 2 人。這裡無限等待，不設時限——大廳本來就
        沒有時限，而 `wait_until(cond, None)` 正好表達這件事。
        """
        self.phase = "LOBBY"
        self.broadcast_lobby()

        def ready():
            joined = len(self.joined_players())
            return joined >= self.a.players or (self.manual_start and joined >= MIN_PLAYERS)

        await self.wait_until(ready, None)
        return len(self.joined_players()) >= MIN_PLAYERS

    # ==================================================================
    # B11：COMMIT
    # ==================================================================

    async def commit_phase(self) -> list | None:
        """送 `GAME_START`、等承諾、移出未承諾者、送 `COMMITS`。

        回傳輪轉順序；人數不足以繼續時回傳 None（由 `run_game` 發 `ABORTED`）。

        輪轉順序**隨機**決定，不能用加入順序——先連進來的人若總是先喊數，
        就等於多拿一次資訊優勢。`GAME_START.players` 的排列必須與 `order`
        一致（§11.2 會檢查），所以兩者一起產生。
        """
        self.phase = "COMMIT"
        players = self.joined_players()
        for p in players:
            p.status = "ALIVE"          # 協定層要 ALIVE 才收 COMMIT
        random.shuffle(players)

        self.broadcast({
            "type": "GAME_START",
            "game_id": self.game_id,
            "players": [{"id": p.pid, "name": p.name, "team": p.team, "kind": p.kind}
                        for p in players],
            "order": [p.pid for p in players],
            "rules": {
                "guess_timeout": self.a.guess_timeout,
                "feedback_timeout": self.a.feedback_timeout,
                "commit_timeout": self.a.commit_timeout,
                "reveal_timeout": self.a.reveal_timeout,
                "max_turns": self.a.max_turns,
                "max_skips": self.a.max_skips,
            },
        })

        # 斷線的人不會再送承諾，把他們也當成「已定案」，否則整局會白等
        # commit_timeout 秒。
        def settled():
            return all(p.commit is not None or self.gone(p.pid) for p in players)

        await self.wait_until(settled, self.a.commit_timeout)

        # §12.2-3：「將未送出承諾**或已斷線者**移出本局」。兩款都要做。
        #
        # 「已斷線」這一款容易漏掉，因為它跟承諾無關：送出合法 COMMIT 之後
        # 才斷線的人，`p.commit` 不是 None，只檢查承諾是抓不到的。漏掉的
        # 後果不是少送一則訊息，是**開局人數算錯**——兩人局裡一人承諾後
        # 斷線，order 仍是 2，MIN_PLAYERS 檢查過關，於是照常發 COMMITS
        # 開打，實際上只有一個人在場。規範要的是 ABORTED。
        #
        # 會這樣是因為上面的 settled() 把斷線者當成「已定案」好提早放行，
        # 不必白等 commit_timeout 秒；但「不再等他」跟「把他移出」是兩回事，
        # 前者做了，後者也得做。
        #
        # ERROR 只送給仍連線的人。§13 把「承諾逾時而被移出本局」列在
        # `TIMEOUT` 底下且為致命，所以要送給當事人（不廣播）；只改 status
        # 不送的話，對方永遠不知道自己為何不在局裡。已斷線的送不出去，
        # 規範也只要求通知「仍連線者」。
        for p in players:
            if p.commit is None or self.gone(p.pid):
                p.status = "REMOVED"    # 移出本局，之後連廣播都收不到
                if p.conn is not None and not p.conn.closed:
                    p.conn.error(TIMEOUT)   # fatal，送完自動關連線

        order = [p.pid for p in players if p.status == "ALIVE"]
        if len(order) < MIN_PLAYERS:
            return None

        self.broadcast({
            "type": "COMMITS",
            "order": order,
            "commits": {pid: self.players[pid].commit for pid in order},
        })
        return order

    # ==================================================================
    # B12：回合循環（§12.3）
    # ==================================================================

    async def play_phase(self, order: list) -> str:
        """跑回合直到剩下一人或回合數用盡，回傳 `GAME_OVER.reason`。"""
        self.phase = "PLAY"
        pos = 0

        while True:
            alive = self.alive_ids(order)
            if len(alive) <= 1:
                return "LAST_PLAYER"
            if self.turn_id >= self.a.max_turns:
                return "MAX_TURNS"

            while self.players[order[pos % len(order)]].status != "ALIVE":
                pos += 1
            guesser = order[pos % len(order)]
            pos += 1

            self.turn_id += 1
            await self.run_turn(guesser, alive)

    async def run_turn(self, guesser: str, alive: list) -> None:
        """一個回合：`TURN` → 等 `GUESS` → `GUESS_MADE` → 等 `FEEDBACK`
        → 一致性檢查 → `TURN_RESULT` → 淘汰揭示。

        `results` 與三個名單欄位都依**輪轉順序**排列（§11.3）。`results`
        不能照 `self.feedback` 的插入順序走——那是 `FEEDBACK` 的**抵達**
        順序，誰的網路快誰就排前面，同一局重跑一次排法還會不一樣。
        """
        guess = await self.collect_guess(guesser, alive)
        if guess is None:
            self.announce_skip(guesser, alive)
            return

        responders = [pid for pid in alive if pid != guesser]
        await self.collect_feedback(guesser, guess, responders)
        eliminated, forfeited, disqualified = self.settle_turn(guess, responders)
        forfeited = self.sweep_disconnected(alive, forfeited)

        self.broadcast({
            "type": "TURN_RESULT",
            "turn_id": self.turn_id,
            "guesser": guesser,
            "guess": guess,
            "skipped": False,
            "results": [{"player": pid, "a": self.feedback[pid][0],
                         "b": self.feedback[pid][1]}
                        for pid in responders if pid in self.feedback],
            "eliminated": eliminated,
            "forfeited": forfeited,
            "disqualified": disqualified,
        })

        if eliminated:
            await self.collect_reveals([self.players[pid] for pid in eliminated], "ELIMINATED")

    async def collect_guess(self, guesser: str, alive: list) -> str | None:
        """開喊數窗，等 `GUESS`。逾時或斷線回傳 None。"""
        self.guesser = guesser
        self.cur_guess = None
        self.guess_open = True
        self.broadcast({"type": "TURN", "turn_id": self.turn_id,
                        "guesser": guesser, "alive": alive})

        await self.wait_until(lambda: not self.guess_open or self.gone(guesser),
                              self.a.guess_timeout)
        self.guess_open = False
        return self.cur_guess

    def announce_skip(self, guesser: str, alive: list) -> None:
        """沒喊數的回合。連續未喊達 `--max-skips` 即判棄權（§12.3）。

        `skipped` 與 `guess is None` 必須同真同假，而且 `results` 一定是空的
        ——§11.3 會檢查這兩件事。

        跳過的回合沒有回報者，所以這一輪斷線的人只能靠 `sweep_disconnected()`
        抓。`forfeited` 依輪轉順序排。
        """
        player = self.players[guesser]
        if not self.gone(guesser):
            # §12.3-3 的措辭是「喊數者**若仍連線**，其連續跳過次數加 1」。
            # 斷線者這一回合就判棄權，計數器對他已經沒有意義；照加不影響
            # 行為，但數字會出現在日誌裡，跟規範對不上。
            player.skips += 1
        forfeited = []
        if player.skips >= self.a.max_skips or self.gone(guesser):
            self.depart(player, "FORFEIT")
            forfeited.append(guesser)
        forfeited = self.sweep_disconnected(alive, forfeited)

        self.broadcast({
            "type": "TURN_RESULT",
            "turn_id": self.turn_id,
            "guesser": guesser,
            "guess": None,
            "skipped": True,
            "results": [],
            "eliminated": [],
            "forfeited": forfeited,
            "disqualified": [],
        })

    async def collect_feedback(self, guesser: str, guess: str, responders: list) -> None:
        """開回報窗，等所有回報者送出 `FEEDBACK`。

        **收齊之前一則都不公開**（§3、§14）。先洩漏任何一筆，後面的人就能
        據此反推並編造自己的回報，三道防線的第一道就破了。所以這裡只負責
        等，公開一律留給 `TURN_RESULT`。
        """
        self.players[guesser].skips = 0
        self.responders = responders
        self.feedback = {}
        self.fb_open = True
        self.broadcast({"type": "GUESS_MADE", "turn_id": self.turn_id,
                        "guesser": guesser, "guess": guess, "responders": responders})

        await self.wait_until(
            lambda: all(pid in self.feedback or self.gone(pid) for pid in responders),
            self.a.feedback_timeout)
        self.fb_open = False

    # ==================================================================
    # B13：每回合的公開一致性檢查（第一道防線）
    # ==================================================================

    def settle_turn(self, guess: str, responders: list) -> tuple:
        """用本回合的回報刪減候選集合，決定誰離場。

        對每位回報者維護「與他全部歷史回報都相容」的候選集合，從 5040 個開始
        逐回合刪減。**集合變成空集，表示沒有任何秘密數字能同時滿足他講過的
        每一句話**——那是數學上的矛盾，不是運氣問題，所以當回合取消資格。

        回報 4A0B 表示被猜中；沒回報的則依 §12.3 判棄權。
        """
        eliminated, forfeited, disqualified = [], [], []

        for pid in responders:
            player = self.players[pid]
            if pid not in self.feedback:
                self.depart(player, "FORFEIT")
                forfeited.append(pid)
                continue

            a, b = self.feedback[pid]
            player.records.append((self.turn_id, guess, a, b))
            player.cands = filter_candidates(player.cands, guess, a, b)

            if not player.cands:
                self.depart(player, "DQ")
                disqualified.append(pid)
            elif (a, b) == (4, 0):
                self.depart(player, "GUESSED")
                eliminated.append(pid)

        return eliminated, forfeited, disqualified

    # ==================================================================
    # B14／B15：揭示（第二、三道防線）
    # ==================================================================

    async def collect_reveals(self, players: list, reason: str) -> None:
        """向指定玩家要揭示，驗證後廣播 `REVEALED`。

        `REVEAL_REQUEST` **只送給當事人**，不廣播。驗證結果才公開。

        驗證不通過一律取消資格：沒揭示是 `NO_REVEAL`、秘密與承諾值對不上是
        `BAD_COMMIT`、歷史回報重算不符是 `INCONSISTENT`（並附上出錯的回合）。
        """
        self.reveal_wait = {p.pid for p in players}
        for p in players:
            if p.conn is not None and not p.conn.closed:
                p.conn.send({"type": "REVEAL_REQUEST", "reason": reason})

        await self.wait_until(lambda: not self.reveal_wait, self.a.reveal_timeout)
        self.reveal_wait = set()

        for p in players:
            secret, salt = p.reveal if p.reveal is not None else (None, None)
            verdict, bad_turns = verify_reveal(p.commit, p.records, secret, salt)
            if verdict != "OK":
                self.depart(p, "DQ")
            self.broadcast({
                "type": "REVEALED",
                "player": p.pid,
                "secret": secret,
                "salt": salt,
                "verdict": verdict,
                "bad_turns": bad_turns,
            })

    async def end_phase(self, order: list | None = None) -> None:
        """終局揭示：仍存活者也要驗，通過才算 `SURVIVOR`（§14）。"""
        self.phase = "END"
        # 依輪轉順序取存活者，不用 self.players 的加入順序。§12.3-9 對回合中
        # 的揭示明寫「依輪轉順序逐一驗證」，終局沒重述，但兩處用同一個順序
        # 才一致；而且加入順序在別組眼中是隨機的，日誌對不起來。
        # order 省略時退回加入順序，而不是空名單——漏掉存活者會讓終局
        # 一個 REVEALED 都不送。
        pids = order if order is not None else list(self.players)
        survivors = [self.players[pid] for pid in pids
                     if self.players[pid].status == "ALIVE"]
        if survivors:
            await self.collect_reveals(survivors, "GAME_END")
        for p in survivors:
            if p.status == "ALIVE":
                p.status = "SURVIVOR"

    # ==================================================================
    # 終局訊息
    # ==================================================================

    def broadcast_game_over(self, reason: str, order: list | None = None) -> None:
        """名次由 `compute_ranking()` 算（§14.3 的標準競賽排名）。

        **送進去的順序必須是輪轉順序，不能是加入順序。**§11.3 要求「名次
        相同的玩家與取消資格的玩家，在 ranking 中各自依輪轉順序排列」，而
        compute_ranking() 用的是穩定排序——同鍵者保持輸入順序，取消資格者
        也照輸入順序接在最後。也就是說輸入順序直接決定並列者的輸出順序。

        餵 joined_players()（也就是加入順序）進去，並列者就會照誰先連線排。
        輪轉順序是洗過牌的，兩者幾乎一定不同，別組拿我們的日誌對名次會對
        不起來。order 省略時才退回加入順序。
        """
        pids = order if order is not None else list(self.players)
        players = [self.players[pid] for pid in pids if self.players[pid].joined]
        rows = compute_ranking([(p.pid, p.status, p.out_turn) for p in players])
        self.broadcast({
            "type": "GAME_OVER",
            "game_id": self.game_id,
            "reason": reason,
            "turns": self.turn_id,
            "ranking": [{"player": pid, "status": status, "out_turn": out_turn, "rank": rank}
                        for pid, status, out_turn, rank in rows],
        })

    def broadcast_aborted(self) -> None:
        """人數不足以開局或繼續。`turns` 與 `ranking` 必須是 0 與空陣列（§11.3）。"""
        self.broadcast({"type": "GAME_OVER", "game_id": self.game_id,
                        "reason": "ABORTED", "turns": 0, "ranking": []})

    # ==================================================================
    # B10–B15：主流程
    # ==================================================================

    async def run_game(self) -> None:
        """主持一局：LOBBY → COMMIT → PLAY → END → OVER。

        `finally` 裡的三件事不論中途怎麼結束都要做：標記 `OVER`（協定層看到
        就不再收任何訊息）、關閉本局所有連線（§5.3-6，含從未送 `HELLO` 的）、
        關掉日誌檔。
        """
        self.game_id = self.new_game_id()
        self.open_log(self.game_id)
        try:
            await self.start_bots()
            if not await self.lobby_phase():
                self.broadcast_aborted()
                return
            order = await self.commit_phase()
            if order is None:
                self.broadcast_aborted()
                return
            reason = await self.play_phase(order)
            await self.end_phase(order)
            self.broadcast_game_over(reason, order)
        finally:
            self.phase = "OVER"
            self.games_played += 1
            self.close_all_conns()
            await self.drain_conns()   # GAME_OVER 要真的送出去才算結束
            await self.stop_bots()
            self.close_log()

    # ==================================================================
    # B18：行程生命週期（§5.3-6、§5.3-7、§5.3-8）
    # ==================================================================

    async def serve(self) -> None:
        """開埠、連續主持 `--games` 局，然後讓行程自行結束。

        規範點名的三件事都在這裡：

        * **`SO_REUSEADDR`**（§5.3-7）。自我測試會連續開關同一個埠，在 POSIX
          不設這個選項會卡在前一次的 TIME_WAIT 而 bind 失敗。**Windows 不能
          設**，理由見 `REUSE_ADDRESS`。
        * **`--games` 迴圈**（§5.3-6）。`0` 表示不限；做完指定局數就回傳，
          監聽埠與主控台執行緒都不留，行程自行結束。
        * **主控台只在真的終端機才讀**（§5.3-8）。stdin 是 `/dev/null`、`NUL`、
          管線或已關閉時完全不讀，伺服器照樣正常運作。

        局與局之間監聽埠一直開著，所以上一局結束後連進來的人會留在大廳等
        下一局。`run_game()` 自己會在 `finally` 裡關掉本局所有連線並遞增
        `games_played`，這裡只負責「開場前清乾淨、散場後收乾淨」。
        """
        loop = asyncio.get_running_loop()
        server = await asyncio.start_server(
            self.handle_conn, self.a.host, self.a.port,
            reuse_address=REUSE_ADDRESS)

        bound = ", ".join(self._socket_names(server))
        games = "不限" if self.a.games == 0 else str(self.a.games)
        self._say(f"BC/1.0 server 監聽 {bound}；--players {self.a.players}、--games {games}")
        if self._stdin_is_console():
            self._say("主控台：輸入 start 可在 2 人以上時提早開局")
            threading.Thread(target=self._console_loop, args=(loop,),
                             daemon=True, name="bc-console").start()

        try:
            while self.a.games == 0 or self.games_played < self.a.games:
                self.reset_for_new_game()
                await self.run_game()
                self._say(f"第 {self.games_played} 局結束（game_id={self.game_id}）")
        finally:
            server.close()
            await server.wait_closed()
            self.close_all_conns()
            await self.drain_conns()
            self.close_log()

    # ==================================================================
    # B17：--bots 子行程（§5.3-4）
    # ==================================================================

    async def start_bots(self) -> None:
        """啟動 K 個本組 `ai` 子行程，名稱依序 BOT-1…BOT-K（§5.3-4）。

        三個容易踩到的點：

        * **連哪裡。** `--host 0.0.0.0` 是「監聽所有介面」，不是一個可以連的
          位址，所以這種情況要連 `127.0.0.1`；其餘照 `--host` 連。
        * **`stdin` 必須是 DEVNULL。** 子行程跟伺服器共用同一個終端機，
          若讓它繼承 stdin，兩邊會搶同一份輸入，莊家的 `start` 可能被 AI 吃掉。
        * **一個 bot 起不來不能拖垮整台伺服器**（§5.3-1）。起不來就只警告，
          大廳照樣等其他玩家。

        子行程的環境另外指定 UTF-8：Windows 把伺服器的 stdout 導向檔案或管線
        時，子行程繼承到的是系統 ANSI 編碼（這台是 cp932），AI 印中文會直接
        `UnicodeEncodeError` 死掉。帶 `--quiet` 是為了不讓 K 個 AI 的輸出蓋掉
        莊家主控台，環境變數則是連 traceback 都不會被編碼問題二次傷害。
        """
        if not self.a.bots or self.bot_procs:
            return
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        for index in range(1, self.a.bots + 1):
            name = f"BOT-{index}"
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self.bot_command(name),
                    stdin=asyncio.subprocess.DEVNULL, env=env)
            except OSError as exc:          # 找不到解譯器、權限不足…
                self._say(f"warning: 無法啟動 {name}：{exc}", stream=sys.stderr)
                continue
            self.bot_procs.append(proc)
        if self.bot_procs:
            self._say(f"已啟動 {len(self.bot_procs)}/{self.a.bots} 個 AI 子行程"
                      f"（BOT-1…BOT-{self.a.bots}）→ "
                      f"{self.bot_host()}:{self.a.port}")

    def bot_host(self) -> str:
        """子行程要連的位址（§5.3-4）。

        `0.0.0.0` 與 `::` 是「監聽所有介面」的意思，不是可以連的位址，
        這種情況要改連回環位址；其餘照 `--host` 連。
        """
        return "127.0.0.1" if self.a.host in ("0.0.0.0", "::", "") else self.a.host

    def bot_command(self, name: str) -> list:
        """啟動一個 `ai` 子行程的完整命令。

        `--quiet` 是為了不讓 K 個 AI 的輸出蓋掉莊家主控台；
        `--team` 不用預設的 G00，12/22 跳組對玩時要認得出來是誰的 AI。
        """
        return [sys.executable, self._entry_script(), "ai",
                "--host", self.bot_host(), "--port", str(self.a.port),
                "--name", name, "--team", BOT_TEAM, "--quiet"]

    async def stop_bots(self) -> None:
        """一局結束後回收子行程（§5.3-4）。

        先 `terminate()`，等 `BOT_STOP_TIMEOUT` 秒，還活著就 `kill()`。
        全部 terminate 完才一起等，K 個 bot 的等待時間不會疊加。

        **一定要收。** `--games 0` 時每局都起 K 個，不收就一局漏 K 個殭屍行程；
        而且 §5.3-6 要求主持完指定局數後行程自行結束，留著沒收的子行程會讓
        `asyncio.run()` 在收尾時卡住。
        """
        procs, self.bot_procs = self.bot_procs, []
        for proc in procs:
            if proc.returncode is None:
                try:
                    proc.terminate()
                except (ProcessLookupError, OSError):
                    pass                    # 自己已經結束了
        for proc in procs:
            if not await self._reap(proc):
                try:
                    proc.kill()
                except (ProcessLookupError, OSError):
                    pass
                await self._reap(proc)

    @staticmethod
    async def _reap(proc) -> bool:
        """等一個子行程結束；逾時回 False。"""
        try:
            await asyncio.wait_for(proc.wait(), BOT_STOP_TIMEOUT)
        except (asyncio.TimeoutError, TimeoutError):
            return False
        return True

    @staticmethod
    def _entry_script() -> str:
        """本組程式的進入點。

        §6.4-1 的前置檢查直接執行根目錄的 `bc.py`，所以正常情況下
        `sys.argv[0]` 就是它。萬一不是（例如從別處匯入這個套件），
        退回套件旁邊的 `bc.py`，而不是猜一個名字。
        """
        argv0 = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
        if os.path.basename(argv0) == "bc.py" and os.path.isfile(argv0):
            return argv0
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return os.path.join(root, "bc.py")

    # ------------------------------------------------------------------
    # 主控台（§5.3-8）
    # ------------------------------------------------------------------

    @staticmethod
    def _stdin_is_console() -> bool:
        """stdin 是不是真的終端機。

        POSIX 上 `isatty()` 就夠了。Windows 不行：`NUL` 也是字元裝置，
        `isatty()` 對它一樣回 True，所以 `stdin=DEVNULL` 啟動的伺服器會被
        誤判成有主控台。只有真的 console 才拿得到 console mode，用這個補判。
        """
        stdin = sys.stdin
        if stdin is None:
            return False
        try:
            if not stdin.isatty():
                return False
            fd = stdin.fileno()
        except (OSError, ValueError):
            return False
        if os.name != "nt":
            return True
        try:
            import ctypes
            import msvcrt

            mode = ctypes.c_ulong()
            handle = msvcrt.get_osfhandle(fd)
            return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
        except (OSError, ValueError, AttributeError, ImportError):
            return False

    def _console_loop(self, loop) -> None:
        """在獨立的 daemon 執行緒裡讀主控台命令（§5.3-8）。

        不用 `loop.run_in_executor()`：`asyncio.run()` 收尾時會 join 預設執行緒
        池，而 `readline()` 會一直卡著等按鍵，行程就永遠不會結束——正好違反
        §5.3-6 的「主持完指定局數後行程必須自行結束」。daemon 執行緒不會被
        join，所以該結束的時候結束得掉。

        迴圈在 EOF 自然結束（`for line in sys.stdin`）。
        """
        try:
            for line in sys.stdin:
                command = line.strip().lower()
                if command == "start":
                    loop.call_soon_threadsafe(self._request_start)
                elif command:
                    self._say(f"未知的主控台命令：{command!r}（只支援 start）",
                              stream=sys.stderr)
        except (OSError, ValueError):
            # stdin 中途被關掉：不讀就是了，不能影響對局。
            pass

    def _request_start(self) -> None:
        """主控台的 `start`：在事件迴圈裡改欄位，然後敲鐘。

        `lobby_phase()` 的 `ready()` 讀 `manual_start`，所以這裡一定要
        `changed.set()`，否則大廳會繼續睡到有人加入才醒。
        """
        self.manual_start = True
        self.changed.set()

    # ------------------------------------------------------------------
    # 局與局之間
    # ------------------------------------------------------------------

    def reset_for_new_game(self) -> None:
        """清掉上一局的狀態，讓大廳重新開放（§5.3-6）。

        只在 `run_game()` 之前呼叫，中間沒有 await，所以不會清掉兩局之間
        剛連進來的人：那時還沒有人能完成 `HELLO`。連線本身不清空，只丟掉
        已關閉的——監聽埠一直開著，新連線要留給下一局。
        """
        self.phase = "LOBBY"
        self.turn_id = 0
        self.guesser = None
        self.guess_open = False
        self.cur_guess = None
        self.fb_open = False
        self.responders = []
        self.feedback = {}
        self.reveal_wait = set()
        self.players = {}
        self.next_id = 1
        self.manual_start = False
        self.game_id = None
        self.conns = {conn for conn in self.conns if not conn.closed}
        self.changed.set()

    # ------------------------------------------------------------------
    # 給莊家看的輸出
    # ------------------------------------------------------------------

    @staticmethod
    def _say(text: str, *, stream=None) -> None:
        """印一行給莊家看的訊息，絕不讓它弄掉伺服器。

        Windows 把 stdout 導向檔案或管線時用的是系統 ANSI 編碼（這台機器是
        cp932），中文可能編不出來而拋 `UnicodeEncodeError`。伺服器不能因為
        一行提示字就當掉（§5.3-1），所以編不出來就退回 ASCII 轉義。
        """
        if stream is None:
            stream = sys.stdout
        try:
            print(text, file=stream, flush=True)
        except UnicodeEncodeError:
            print(text.encode("ascii", "backslashreplace").decode("ascii"),
                  file=stream, flush=True)
        except (OSError, ValueError):
            pass            # stdout 被關掉也不該影響對局

    @staticmethod
    def _socket_names(server) -> list:
        """監聽中的位址，純粹為了印出來給莊家看。"""
        names = []
        for sock in server.sockets or ():
            try:
                host, port = sock.getsockname()[:2]
            except OSError:          # pragma: no cover - 極少見
                continue
            names.append(f"[{host}]:{port}" if ":" in str(host) else f"{host}:{port}")
        return names or ["?"]
