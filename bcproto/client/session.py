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
from ..validators import valid_feedback, valid_number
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

    def verify_revealed(self, msg: dict) -> dict | None:
        """C14：本地重算 REVEALED，不盲信 server 的 verdict。

        非自己玩家的揭示回傳 None；自己的揭示回傳本地判定、server 判定
        以及兩者是否一致。
        """
        revealed_player = msg.get("player_id", msg.get("player"))
        if self.player_id is not None and revealed_player != self.player_id:
            return None
        if self.commit is None:
            raise ValueError("尚未建立 COMMIT，無法驗證揭示")

        secret = msg.get("secret")
        salt = msg.get("salt")
        local_verdict, local_bad_turns = verify_reveal(
            self.commit, self.records, secret, salt
        )
        server_verdict = msg.get("verdict")
        server_bad_turns = msg.get("bad_turns", [])
        return {
            "player": revealed_player,
            "local_verdict": local_verdict,
            "local_bad_turns": local_bad_turns,
            "server_verdict": server_verdict,
            "server_bad_turns": server_bad_turns,
            "consistent": (
                local_verdict == server_verdict
                and local_bad_turns == server_bad_turns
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
            self.order = list(msg.get("order", []))
            self.rules = dict(msg.get("rules", {}))
            self.candidates = {
                player_id: list(ALL_NUMBERS)
                for player_id in self.order
                if player_id != self.player_id
            }
            self.events.append(f"遊戲開始，輪轉順序：{' → '.join(self.order)}")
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

    @staticmethod
    def _format_results(results: list[dict]) -> str:
        return ", ".join(
            f"{row.get('player', row.get('player_id'))} {row.get('a')}A{row.get('b')}B"
            for row in results
        ) or "無回報"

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
                f"{r.get('player')}={r.get('verdict')}" for r in self.reveals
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
    from .ui import confirm_feedback
    _make_stdout_encoding_safe()

    session = ClientSession()
    display = ClientDisplay()
    input_reader = AsyncInput()
    writer = None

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
                display.handle(msg)
                # 每局都重新設定秘密；輸入錯誤會留在提示迴圈，不會送出半成品。
                player_id = session.player_id
                session = ClientSession()
                session.player_id = player_id
                while True:
                    print("請輸入本局秘密（四位不重複數字）：", end="", flush=True)
                    try:
                        line = await read_user_line()
                        if line is None:
                            continue
                        secret = parse_secret_input(line)
                        break
                    except ValueError as exc:
                        print(f"輸入錯誤：{exc}")
                await send(session.set_secret(secret))
            elif kind == "PING":
                await send(pong(msg["nonce"]) if "nonce" in msg else pong())
            elif kind == "TURN":
                display.handle(msg)
                if msg.get("guesser") != session.player_id:
                    continue
                while True:
                    print(f"第 {msg.get('turn_id')} 回合，請輸入喊數：", end="", flush=True)
                    try:
                        line = await read_user_line()
                        if line is None:
                            continue
                        value = parse_secret_input(line)
                        break
                    except ValueError as exc:
                        print(f"輸入錯誤：{exc}")
                await send(build_guess(msg["turn_id"], value))
            elif kind == "GUESS_MADE":
                display.handle(msg)
                if session.secret is None or session.player_id not in msg.get("responders", []):
                    continue
                turn_id, guessed_value = msg["turn_id"], msg["guess"]
                draft = session.prepare_feedback(turn_id, guessed_value)
                print(f"回合 {turn_id}，對方喊數 {guessed_value}，預填回報 {draft['a']}A{draft['b']}B")
                while True:
                    line = await read_user_line()
                    if line is None:
                        continue
                    answer = line.strip()
                    if not answer:
                        await send(session.submit_feedback(turn_id))
                        break
                    try:
                        a, b = parse_feedback_input(answer)
                        changed = (a, b) != (draft["a"], draft["b"])
                        if changed:
                            confirmed = await confirm_feedback(
                                input_reader, turn_id, guessed_value, {"a": a, "b": b}
                            )
                            if not confirmed:
                                print("已取消修改，請重新輸入；直接按 Enter 可採用預填值。")
                                continue
                        await send(session.submit_feedback(turn_id, a, b, confirmed=changed))
                        break
                    except ValueError as exc:
                        print(f"輸入錯誤：{exc}")
            elif kind == "TURN_RESULT":
                display.handle(msg)
                print(display.render())
            elif kind == "CHAT":
                display.handle(msg)
                entry = display.chat[-1]
                print(f"聊天｜{entry['from']}：{entry['text']}")
            elif kind == "REVEAL_REQUEST":
                display.handle(msg)
                try:
                    await send(session.reveal_message())
                except ValueError as exc:
                    print(f"無法揭示秘密：{exc}")
            elif kind == "REVEALED":
                display.handle(msg)
                try:
                    result = session.verify_revealed(msg)
                    if result is not None:
                        print(f"本地揭示驗證：{result['local_verdict']}（與伺服器一致：{result['consistent']}）")
                except ValueError as exc:
                    print(f"本地揭示驗證失敗：{exc}")
            elif kind in {"LOBBY", "GAME_OVER", "ERROR"}:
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
        if writer is not None:
            writer.close()
            wait_closed = getattr(writer, "wait_closed", None)
            if wait_closed is not None:
                await wait_closed()
        if "logger" in locals():
            logger.close()
