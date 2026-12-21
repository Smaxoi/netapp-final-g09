"""人類玩家的協定狀態與 C12 回報流程。"""

from __future__ import annotations

import asyncio
import secrets
import json
import os
import time
import uuid

from ..messages import build_client_message, commit, feedback, guess as build_guess, reveal
from ..rules import ALL_NUMBERS, filter_candidates, make_commit, score, verify_reveal
from ..validators import valid_feedback, valid_hex32, valid_hex64, valid_number
from ..wire import MAX_LINE, decode_line, encode
from .ui import AsyncInput, parse_feedback_input, parse_secret_input
from ..messages import hello, pong


def _make_stdout_encoding_safe() -> None:
    """避免 Windows cp932 重導輸出時，client 因中文提示而崩潰。"""
    try:
        import sys
        sys.stdout.reconfigure(errors="backslashreplace")
    except (AttributeError, OSError, ValueError):
        # 測試替身或已關閉的輸出串流可能沒有 reconfigure。
        pass


class ClientJSONLLogger:
    """C16：寫入 client 專用目錄的 JSON Lines 日誌。"""

    def __init__(self, log_dir: str = "client-logs", peer: str = "server"):
        self.log_dir = os.fspath(log_dir)
        if os.path.abspath(self.log_dir) == os.path.abspath("logs"):
            raise ValueError("客戶端日誌不得寫入 server 的 logs 目錄")
        self.peer = peer
        os.makedirs(self.log_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.path = os.path.join(self.log_dir, f"{stamp}-{uuid.uuid4().hex[:12]}.jsonl")
        self.file = open(self.path, "w", encoding="utf-8")

    def log(self, direction: str, msg: dict, peer: str | None = None) -> None:
        if direction not in {"send", "recv"}:
            raise ValueError("direction 必須是 send 或 recv")
        record = {"ts": round(time.time(), 3), "dir": direction,
                  "peer": peer or self.peer, "msg": msg}
        self.file.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.file.flush()

    def log_raw(self, direction: str, text: str, peer: str | None = None) -> None:
        self.log(direction, {"raw": text}, peer)

    def close(self) -> None:
        if not self.file.closed:
            self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class ClientSession:
    """保存本局秘密，並處理預填回報與修改確認。"""

    def __init__(self):
        self.secret: str | None = None
        self.salt: str | None = None
        self.commit: str | None = None
        self.player_id: str | None = None
        self.records: list[tuple[int, str, int, int]] = []
        self.commits: dict[str, str] = {}
        self.commits_received = False
        self.public_records: dict[str, list[tuple[int, str, int, int]]] = {}
        self._feedback_drafts: dict[int, tuple[str, int, int]] = {}

    def handle_welcome(self, msg: dict) -> None:
        """記住 server 分配的 player_id，供本地揭示驗證使用。"""
        self.player_id = msg.get("player_id")

    def set_secret(self, secret: str) -> dict:
        """設定秘密並建立 COMMIT；秘密必須是四位不重複 ASCII 數字。"""
        if not valid_number(secret):
            raise ValueError("秘密必須是四位不重複 ASCII 數字")
        self.secret = secret
        self.salt = secrets.token_hex(16)
        self.commit = make_commit(secret, self.salt)
        self.records.clear()
        self._feedback_drafts.clear()
        return commit(self.commit)

    def reveal_message(self) -> dict:
        """建立 REVEAL；尚未設定秘密時拒絕送出。"""
        if self.secret is None or self.salt is None:
            raise ValueError("尚未設定秘密")
        return reveal(self.secret, self.salt)

    @staticmethod
    def chat_message(text: str) -> dict:
        """建立聊天訊息；命令列介面以 ``/chat 內容`` 呼叫。"""
        return build_client_message("CHAT", text=text)

    def prepare_feedback(self, turn_id: int, guess: str) -> dict:
        """依自己的秘密預填 FEEDBACK，並保存草稿供畫面修改。"""
        if self.secret is None:
            raise ValueError("尚未設定秘密")
        if not valid_number(guess):
            raise ValueError("對方喊數格式錯誤")
        a, b = score(guess, self.secret)
        self._feedback_drafts[turn_id] = (guess, a, b)
        return feedback(turn_id, a, b)

    def submit_feedback(
        self,
        turn_id: int,
        a: int | None = None,
        b: int | None = None,
        *,
        confirmed: bool = False,
    ) -> dict:
        """送出預填或修改後的回報。

        若玩家修改了預填值，必須以 ``confirmed=True`` 二次確認。
        """
        draft = self._feedback_drafts.get(turn_id)
        if draft is None:
            raise ValueError("找不到該回合的回報草稿")
        _, expected_a, expected_b = draft
        actual_a = expected_a if a is None else a
        actual_b = expected_b if b is None else b
        if not valid_feedback(actual_a, actual_b):
            raise ValueError("FEEDBACK 的 (a,b) 不合法")
        changed = (actual_a, actual_b) != (expected_a, expected_b)
        if changed and not confirmed:
            raise ValueError("修改自動計算結果需要二次確認")
        self._feedback_drafts.pop(turn_id, None)
        self.records.append((turn_id, draft[0], actual_a, actual_b))
        return feedback(turn_id, actual_a, actual_b)

    def handle_commits(self, msg: dict) -> None:
        """保存各玩家公開的承諾值。"""
        self.commits = dict(msg.get("commits", {}))
        self.commits_received = True

    def handle_turn_result(self, msg: dict) -> None:
        """保存各玩家的公開回報，供揭示時重算。"""
        guess = msg.get("guess")
        if guess is None:
            return
        for row in msg.get("results", []):
            player = row.get("player", row.get("player_id"))
            self.public_records.setdefault(player, []).append(
                (msg["turn_id"], guess, row["a"], row["b"])
            )

    def verify_revealed(self, msg: dict) -> dict:
        """依承諾及回報紀錄，重算任一玩家的揭示判定。"""
        revealed_player = msg.get("player_id", msg.get("player"))
        own_reveal = revealed_player == self.player_id
        commitment = self.commit if own_reveal else self.commits.get(revealed_player)
        if not valid_hex64(commitment):
            raise ValueError(f"缺少玩家 {revealed_player} 的有效承諾值")
        if own_reveal and self.commits_received and not valid_hex64(self.commits.get(revealed_player)):
            raise ValueError(f"缺少玩家 {revealed_player} 的有效公開承諾值")

        secret = msg.get("secret")
        salt = msg.get("salt")
        if (secret is None) != (salt is None) or (
            secret is not None and (not valid_number(secret) or not valid_hex32(salt))
        ):
            raise ValueError(f"玩家 {revealed_player} 的揭示格式錯誤")
        records = self.records if own_reveal else self.public_records.get(revealed_player, [])
        local_verdict, local_bad_turns = verify_reveal(
            commitment, records, secret, salt
        )
        server_verdict = msg.get("verdict")
        server_bad_turns = msg.get("bad_turns", [])
        broadcast_commit = self.commits.get(revealed_player)
        commit_consistent = (broadcast_commit == commitment
                             if own_reveal and broadcast_commit is not None else None)
        return {
            "player": revealed_player,
            "local_verdict": local_verdict,
            "local_bad_turns": local_bad_turns,
            "server_verdict": server_verdict,
            "server_bad_turns": server_bad_turns,
            "commit_consistent": commit_consistent,
            "consistent": (
                local_verdict == server_verdict
                and local_bad_turns == server_bad_turns
                and commit_consistent is not False
            ),
        }


class ClientDisplay:
    """C13：保存並呈現 server 廣播的對局資訊。"""

    def __init__(self):
        self.phase = "LOBBY"
        self.lobby_players: list[dict] = []
        self.order: list[str] = []
        self.alive: list[str] = []
        self.turn_id: int | None = None
        self.guesser: str | None = None
        self.current_guess: str | None = None
        self.responders: list[str] = []
        self.turn_results: list[dict] = []
        self.eliminated: list[str] = []
        self.forfeited: list[str] = []
        self.disqualified: list[str] = []
        self.reveals: list[dict] = []
        self.ranking: list[dict] = []
        self.events: list[str] = []
        self.closed = False
        self.close_reason: str | None = None
        self.rules: dict = {}
        self.turn_started: float | None = None
        self.turn_timeout: float | None = None
        self.candidates: dict[str, list[str]] = {}
        self.chat: list[dict] = []
        self.player_id: str | None = None

    def handle(self, msg: dict) -> None:
        """接收一則 server 訊息並更新畫面狀態。"""
        kind = msg.get("type")
        if kind == "WELCOME":
            # 保存身分，讓後續 GAME_START 初始化時只建立「對手」候選集合。
            self.player_id = msg.get("player_id")
        elif kind == "LOBBY":
            self.phase = "LOBBY"
            self.lobby_players = list(msg.get("players", []))
            self.events.append(f"大廳：{len(self.lobby_players)} 位玩家")
        elif kind == "GAME_START":
            self.phase = "COMMIT"
            self.reveals.clear()
            self.turn_results.clear()
            self.eliminated.clear()
            self.forfeited.clear()
            self.disqualified.clear()
            self.ranking.clear()
            self.turn_id = self.guesser = self.current_guess = None
            self.responders = []
            self.alive = []
            self.turn_started = self.turn_timeout = None
            self.order = list(msg.get("order", []))
            self.rules = dict(msg.get("rules", {}))
            self.candidates = {
                player_id: list(ALL_NUMBERS)
                for player_id in self.order
                if player_id != self.player_id
            }
            self.events.append(f"遊戲開始，輪轉順序：{' → '.join(self.order)}")
        elif kind == "COMMITS":
            self.order = list(msg.get("order", self.order))
            self.candidates = {player_id: self.candidates[player_id]
                               for player_id in self.order if player_id in self.candidates}
        elif kind == "TURN":
            self.phase = "PLAY"
            self.turn_id = msg.get("turn_id")
            self.guesser = msg.get("guesser")
            self.alive = list(msg.get("alive", []))
            self.current_guess = None
            self.responders = []
            self.turn_started = time.monotonic()
            self.turn_timeout = self.rules.get("guess_timeout")
            self.events.append(f"第 {self.turn_id} 回合：{self.guesser} 喊數")
        elif kind == "GUESS_MADE":
            self.phase = "PLAY"
            self.turn_id = msg.get("turn_id")
            self.guesser = msg.get("guesser")
            self.current_guess = msg.get("guess")
            self.responders = list(msg.get("responders", []))
            self.turn_started = time.monotonic()
            self.turn_timeout = self.rules.get("feedback_timeout")
            self.events.append(
                f"{msg.get('guesser')} 猜 {self.current_guess}，回報者：{', '.join(self.responders)}"
            )
        elif kind == "TURN_RESULT":
            result = dict(msg)
            self.turn_results.append(result)
            self.eliminated.extend(msg.get("eliminated", []))
            self.forfeited.extend(msg.get("forfeited", []))
            self.disqualified.extend(msg.get("disqualified", []))
            guess_value = msg.get("guess")
            if guess_value is not None:
                for row in msg.get("results", []):
                    player_id = row.get("player", row.get("player_id"))
                    if player_id in self.candidates:
                        self.candidates[player_id] = filter_candidates(
                            self.candidates[player_id], guess_value,
                            row["a"], row["b"]
                        )
            for player_id in (
                msg.get("eliminated", [])
                + msg.get("forfeited", [])
                + msg.get("disqualified", [])
            ):
                self.candidates.pop(player_id, None)
            self.events.append(
                f"第 {msg.get('turn_id')} 回合判定：{self._format_results(msg.get('results', []))}"
            )
        elif kind == "CHAT":
            entry = {"from": msg.get("from", msg.get("player", "?")),
                     "text": msg.get("text", "")}
            self.chat.append(entry)
            self.events.append(f"聊天｜{entry['from']}：{entry['text']}")
        elif kind == "REVEALED":
            self.reveals.append(dict(msg))
            self.events.append(
                f"揭示判定：{msg.get('player')} → {msg.get('verdict')}"
            )
        elif kind == "GAME_OVER":
            self.phase = "OVER"
            self.ranking = list(msg.get("ranking", []))
            self.events.append(f"遊戲結束：{msg.get('reason')}")
        elif kind == "ERROR":
            code = msg.get("code", "UNKNOWN")
            message = msg.get("message", "伺服器回報錯誤")
            self.events.append(f"伺服器錯誤 [{code}]：{message}")
            if msg.get("fatal"):
                self.closed = True
                self.close_reason = f"伺服器致命錯誤 [{code}]：{message}"
                self.phase = "CLOSED"

    def connection_lost(self, error: BaseException | None = None) -> None:
        """C15：連線中斷時保存清楚的結束原因。"""
        self.closed = True
        self.phase = "CLOSED"
        detail = str(error).strip() if error else "伺服器已關閉連線"
        self.close_reason = f"連線已中斷：{detail}"
        self.events.append(self.close_reason)

    def handle_reveal_verification(self, result: dict) -> None:
        """保存本地驗證結果，讓後續畫面也顯示差異。"""
        self.reveals[-1]["local_verification"] = result

    def handle_reveal_verification_error(self, error: str) -> None:
        self.reveals[-1]["verification_error"] = error

    @staticmethod
    def _format_reveal(reveal: dict) -> str:
        player = reveal.get("player", reveal.get("player_id"))
        server = reveal.get("verdict")
        result = reveal.get("local_verification")
        if result is not None:
            local = result["local_verdict"]
            bad_turns = result["local_bad_turns"]
            detail = f"，不符回合 {bad_turns}" if bad_turns else ""
            if result["commit_consistent"] is False:
                detail += "，廣播承諾與本地承諾不同"
            agreement = "一致" if result["consistent"] else "不一致"
            return f"{player}（伺服器：{server}；本地：{local}{detail}；{agreement}）"
        error = reveal.get("verification_error", "尚未驗證")
        return f"{player}（伺服器：{server}；本地驗證失敗：{error}）"

    @staticmethod
    def _format_results(results: list[dict]) -> str:
        return ", ".join(
            f"{row.get('player', row.get('player_id'))} {row.get('a')}A{row.get('b')}B"
            for row in results
        ) or "無回報"

    def render_play(self, secret: str | None, deadline: float | None = None) -> str:
        """呈現目前回合與最近的公開喊數、回報。"""
        header = f"[{self.phase}] 回合 {self.turn_id or '-'} | 你的秘密: {secret or '尚未設定'}"
        if deadline is not None:
            remaining = max(0.0, deadline - time.monotonic())
            header += f" | 剩餘時間: {remaining:.1f}s"
        order = " -> ".join(self.order) or "尚未決定"
        candidates = ", ".join(f"{player}={len(values)}"
                               for player, values in self.candidates.items()) or "無"
        lines = ["=" * 50, header, f"輪轉: {order} | 候選數: {candidates}", "-" * 50]
        if self.turn_results:
            lines.append("[近期紀錄]")
            for result in self.turn_results[-10:]:
                turn_id = result.get("turn_id")
                guesser = result.get("guesser", "?")
                guess = result.get("guess")
                if guess is None:
                    lines.append(f"  R{turn_id} | {guesser} 喊數逾時或跳過")
                    continue
                responses = ", ".join(
                    f"{row.get('player', row.get('player_id'))}: {row.get('a')}A{row.get('b')}B"
                    for row in result.get("results", [])
                ) or "無回報"
                lines.append(f"  R{turn_id} | {guesser} 喊 {guess} -> {responses}")
        for label, players in (("淘汰", self.eliminated), ("棄權", self.forfeited),
                               ("取消資格", self.disqualified)):
            if players:
                lines.append(f"{label}: {', '.join(players)}")
        if self.turn_results or self.eliminated or self.forfeited or self.disqualified:
            lines.append("-" * 50)
        return "\n".join(lines)

    def render(self) -> str:
        """回傳可直接印到終端機的完整資訊摘要。"""
        lines = [f"階段：{self.phase}"]
        if self.turn_started is not None and self.turn_timeout is not None:
            remaining = max(0.0, self.turn_timeout - (time.monotonic() - self.turn_started))
            lines.append(f"剩餘時間：{remaining:.1f} 秒")
        if self.close_reason:
            lines.append(self.close_reason)
        if self.lobby_players:
            lines.append("大廳玩家：" + ", ".join(
                p.get("id", str(p)) if isinstance(p, dict) else str(p)
                for p in self.lobby_players
            ))
        if self.order:
            lines.append("輪轉順序：" + " → ".join(self.order))
        if self.turn_id is not None:
            lines.append(f"目前回合：{self.turn_id}，喊數者：{self.guesser}")
        if self.current_guess is not None:
            lines.append(f"目前喊數：{self.current_guess}；回報者：{', '.join(self.responders)}")
        if self.turn_results:
            result = self.turn_results[-1]
            guess_value = result.get("guess")
            guess_detail = f"，喊數 {guess_value}" if guess_value is not None else "，喊數逾時或跳過"
            lines.append(f"第 {result.get('turn_id')} 回合結果{guess_detail}："
                         f"{self._format_results(result.get('results', []))}")
        if self.candidates:
            lines.append("對手剩餘候選：" + ", ".join(
                f"{player_id}={len(cands)}"
                for player_id, cands in self.candidates.items()
                if player_id != self.player_id
            ))
        if self.chat:
            lines.append("聊天：" + "；".join(
                f"{entry['from']}：{entry['text']}" for entry in self.chat[-5:]
            ))
        if self.eliminated:
            lines.append("淘汰：" + ", ".join(self.eliminated))
        if self.forfeited:
            lines.append("棄權：" + ", ".join(self.forfeited))
        if self.disqualified:
            lines.append("取消資格：" + ", ".join(self.disqualified))
        if self.reveals:
            lines.append("揭示判定：" + "; ".join(
                self._format_reveal(r) for r in self.reveals
            ))
        if self.ranking:
            lines.append("最終名次：" + "; ".join(
                f"第 {r.get('rank')} 名 {r.get('player')} ({r.get('status')})"
                for r in self.ranking
            ))
        return "\n".join(lines)


async def run(args) -> None:
    """C1～C16 的人類客戶端入口。

    網路接收與終端輸入都以 async 方式進行；秘密與回報的實際計算交給
    :class:`ClientSession`，畫面狀態交給 :class:`ClientDisplay`。
    """
    _make_stdout_encoding_safe()

    session = ClientSession()
    display = ClientDisplay()
    input_reader = AsyncInput()
    writer = None
    prompt_task: asyncio.Task | None = None
    prompt_kind: str | None = None
    prompt_turn: int | None = None

    async def send(msg: dict) -> None:
        if writer is None:
            return
        writer.write(encode(msg))
        await writer.drain()
        logger.log("send", msg)

    async def read_user_line() -> str | None:
        """讀取輸入；在任何輸入提示中都支援 ``/chat 文字``。"""
        line = await input_reader.get_line()
        if line.strip().lower().startswith("/chat "):
            text = line.strip()[6:].strip()
            if text:
                try:
                    await send(session.chat_message(text))
                    print(f"聊天（自己）：{text}")
                except ValueError as exc:
                    print(f"聊天訊息錯誤：{exc}")
            return None
        return line

    def stop_prompt() -> None:
        nonlocal prompt_task, prompt_kind, prompt_turn
        if prompt_task is not None and not prompt_task.done():
            prompt_task.cancel()
        prompt_task = None
        prompt_kind = None
        prompt_turn = None

    def start_prompt(kind: str, turn_id: int | None, task) -> None:
        nonlocal prompt_task, prompt_kind, prompt_turn
        stop_prompt()
        prompt_kind, prompt_turn = kind, turn_id
        prompt_task = asyncio.create_task(task)

    def current_prompt(kind: str, turn_id: int | None, deadline: float) -> bool:
        return (asyncio.current_task() is prompt_task
                and prompt_kind == kind and prompt_turn == turn_id
                and time.monotonic() < deadline and not display.closed)

    async def prompt_line(deadline: float) -> str | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise asyncio.TimeoutError
        return await asyncio.wait_for(read_user_line(), remaining)

    async def prompt_secret(deadline: float) -> None:
        nonlocal session
        try:
            while current_prompt("COMMIT", None, deadline):
                print("請輸入本局秘密（四位不重複數字）：", end="", flush=True)
                line = await prompt_line(deadline)
                if line is None:
                    continue
                try:
                    secret = parse_secret_input(line)
                except ValueError as exc:
                    print(f"輸入錯誤：{exc}")
                    continue
                if current_prompt("COMMIT", None, deadline):
                    await send(session.set_secret(secret))
                return
        except asyncio.TimeoutError:
            print("承諾時間已到，停止等待輸入。")

    async def prompt_guess(turn_id: int, deadline: float) -> None:
        try:
            print(display.render_play(session.secret, deadline))
            while current_prompt("GUESS", turn_id, deadline):
                print(">> 輪到你喊數（四位不重複數字，或 /chat 訊息）：", end="", flush=True)
                line = await prompt_line(deadline)
                if line is None:
                    continue
                try:
                    value = parse_secret_input(line)
                except ValueError as exc:
                    print(f"輸入錯誤：{exc}")
                    continue
                if current_prompt("GUESS", turn_id, deadline):
                    await send(build_guess(turn_id, value))
                return
        except asyncio.TimeoutError:
            print(f"第 {turn_id} 回合喊數時間已到，停止等待輸入。")

    async def prompt_feedback(turn_id: int, guessed_value: str, deadline: float) -> None:
        draft = session.prepare_feedback(turn_id, guessed_value)
        print(display.render_play(session.secret, deadline))
        print(f">> {display.guesser} 喊數: {guessed_value}")
        print(f">> 系統試算: {draft['a']}A{draft['b']}B")
        print("-" * 50)
        try:
            while current_prompt("FEEDBACK", turn_id, deadline):
                print("請按 Enter 接受預填回報，或輸入 A B 修改（兩數字中間要有空格）：", end="", flush=True)
                line = await prompt_line(deadline)
                if line is None:
                    continue
                answer = line.strip()
                if not answer:
                    if current_prompt("FEEDBACK", turn_id, deadline):
                        await send(session.submit_feedback(turn_id))
                    return
                try:
                    a, b = parse_feedback_input(answer)
                    changed = (a, b) != (draft["a"], draft["b"])
                    if changed:
                        print(f"修改回報 {a}A{b}B；請輸入 y 確認")
                        confirmation = await prompt_line(deadline)
                        if confirmation is None:
                            continue
                        if confirmation.strip().lower() not in {"y", "yes", "是", "確認"}:
                            print("已取消修改，請重新輸入；直接按 Enter 可採用預填值。")
                            continue
                    if current_prompt("FEEDBACK", turn_id, deadline):
                        await send(session.submit_feedback(turn_id, a, b, confirmed=changed))
                    return
                except ValueError as exc:
                    print(f"輸入錯誤：{exc}")
        except asyncio.TimeoutError:
            print(f"第 {turn_id} 回合回報時間已到，停止等待輸入。")

    def prompt_failed(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            display.connection_lost(error)
            print(display.close_reason)
            if writer is not None:
                writer.close()

    def launch_prompt(kind: str, turn_id: int | None, coroutine) -> None:
        start_prompt(kind, turn_id, coroutine)
        prompt_task.add_done_callback(prompt_failed)

    try:
        logger = ClientJSONLLogger(getattr(args, "client_log_dir", "client-logs"))
        reader, writer = await asyncio.open_connection(
            args.host, args.port, limit=MAX_LINE - 1
        )
        await send(hello(args.name, args.team, "human"))
        print(f"已連線至 {args.host}:{args.port}，等待伺服器開始遊戲。")

        while True:
            raw = await reader.readline()
            if not raw:
                display.connection_lost()
                print(display.close_reason)
                break
            msg, error = decode_line(raw)
            if error:
                print(f"收到無法解析的伺服器訊息：{error}")
                continue
            if msg is None:
                continue
            logger.log("recv", msg)
            kind = msg.get("type")

            if kind == "WELCOME":
                session.handle_welcome(msg)
                display.handle(msg)
            elif kind == "GAME_START":
                stop_prompt()
                display.handle(msg)
                player_id = session.player_id
                session = ClientSession()
                session.player_id = player_id
                deadline = time.monotonic() + display.rules["commit_timeout"]
                launch_prompt("COMMIT", None, prompt_secret(deadline))
            elif kind == "COMMITS":
                stop_prompt()
                session.handle_commits(msg)
                display.handle(msg)
            elif kind == "PING":
                await send(pong(msg["nonce"]) if "nonce" in msg else pong())
            elif kind == "TURN":
                stop_prompt()
                display.handle(msg)
                if msg.get("guesser") != session.player_id:
                    continue
                turn_id = msg["turn_id"]
                deadline = time.monotonic() + display.rules["guess_timeout"]
                launch_prompt("GUESS", turn_id, prompt_guess(turn_id, deadline))
            elif kind == "GUESS_MADE":
                stop_prompt()
                display.handle(msg)
                if session.secret is None or session.player_id not in msg.get("responders", []):
                    continue
                turn_id, guessed_value = msg["turn_id"], msg["guess"]
                deadline = time.monotonic() + display.rules["feedback_timeout"]
                launch_prompt("FEEDBACK", turn_id,
                              prompt_feedback(turn_id, guessed_value, deadline))
            elif kind == "TURN_RESULT":
                if prompt_turn == msg.get("turn_id"):
                    stop_prompt()
                session.handle_turn_result(msg)
                display.handle(msg)
                print(display.render_play(session.secret))
            elif kind == "CHAT":
                display.handle(msg)
                entry = display.chat[-1]
                print(f"聊天｜{entry['from']}：{entry['text']}")
            elif kind == "REVEAL_REQUEST":
                stop_prompt()
                display.handle(msg)
                try:
                    await send(session.reveal_message())
                except ValueError as exc:
                    print(f"無法揭示秘密：{exc}")
            elif kind == "REVEALED":
                display.handle(msg)
                try:
                    result = session.verify_revealed(msg)
                    display.handle_reveal_verification(result)
                except ValueError as exc:
                    display.handle_reveal_verification_error(str(exc))
                print("揭示判定：" + display._format_reveal(display.reveals[-1]))
            elif kind in {"LOBBY", "GAME_OVER", "ERROR"}:
                if kind in {"LOBBY", "GAME_OVER"} or msg.get("fatal"):
                    stop_prompt()
                display.handle(msg)
                print(display.render())
                if kind == "ERROR" and msg.get("fatal"):
                    break
            else:
                # 未知伺服器訊息依協定忽略，但仍已寫入日誌。
                continue
    except (OSError, ValueError) as exc:
        display.connection_lost(exc)
        print(display.close_reason)
    finally:
        stop_prompt()
        if writer is not None:
            writer.close()
            wait_closed = getattr(writer, "wait_closed", None)
            if wait_closed is not None:
                await wait_closed()
        if "logger" in locals():
            logger.close()
