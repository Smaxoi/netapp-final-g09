"""人類 client 在等待終端輸入時仍須處理網路事件。"""

import asyncio
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from bcproto.client import session as client_session
from bcproto.rules import make_commit
from bcproto.wire import encode


class GameRulesTests(unittest.TestCase):
    def test_required_rules_and_values(self):
        valid = {"commit_timeout": 30, "guess_timeout": 60, "feedback_timeout": 60,
                 "reveal_timeout": 15, "max_turns": 120, "max_skips": 3}
        client_session._validate_game_rules({"rules": valid})
        for field in valid:
            with self.subTest(missing=field):
                incomplete = dict(valid)
                del incomplete[field]
                with self.assertRaisesRegex(ValueError, f"缺少 {field}"):
                    client_session._validate_game_rules({"rules": incomplete})
        for field in ("commit_timeout", "guess_timeout", "feedback_timeout", "reveal_timeout"):
            for value in (True, "30", None, 0, -1, float("inf"), float("nan"), 10**400):
                with self.subTest(field=field, value=value):
                    with self.assertRaisesRegex(ValueError, field):
                        client_session._validate_game_rules({"rules": {**valid, field: value}})
        for field in ("max_turns", "max_skips"):
            for value in (True, 0, -1, 1.5, "3"):
                with self.subTest(field=field, value=value):
                    with self.assertRaisesRegex(ValueError, field):
                        client_session._validate_game_rules({"rules": {**valid, field: value}})
        for rules in (None, [], "bad"):
            with self.subTest(rules=rules):
                with self.assertRaisesRegex(ValueError, "rules 必須是物件"):
                    client_session._validate_game_rules({"rules": rules})


class FakeReader:
    def __init__(self):
        self.lines = asyncio.Queue()

    async def readline(self):
        return await self.lines.get()

    async def send(self, msg):
        await self.lines.put(encode(msg))


class FakeWriter:
    def __init__(self):
        self.messages = []
        self.closed = False

    def write(self, data):
        self.messages.append(json.loads(data))

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


class FakeInput:
    def __init__(self):
        self.queue = asyncio.Queue()

    async def get_line(self):
        return await self.queue.get()


class ClientLiveInputTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.reader = FakeReader()
        self.writer = FakeWriter()
        self.input = FakeInput()
        self.log_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.log_dir.cleanup)
        args = SimpleNamespace(host="localhost", port=5040, name="human", team="G00",
                               client_log_dir=self.log_dir.name)

        async def connect(*_args, **_kwargs):
            return self.reader, self.writer

        self.input_patch = patch.object(client_session, "AsyncInput", return_value=self.input)
        self.connect_patch = patch.object(client_session.asyncio, "open_connection", connect)
        self.input_patch.start()
        self.connect_patch.start()
        self.addCleanup(self.input_patch.stop)
        self.addCleanup(self.connect_patch.stop)
        self.task = asyncio.create_task(client_session.run(args))
        await self.wait_for_type("HELLO")
        await self.reader.send({"type": "WELCOME", "player_id": "p1"})

    async def asyncTearDown(self):
        await self.reader.lines.put(b"")
        await asyncio.wait_for(self.task, 1)

    async def wait_for_type(self, kind):
        async def wait():
            while not any(msg["type"] == kind for msg in self.writer.messages):
                await asyncio.sleep(0.001)
        await asyncio.wait_for(wait(), 1)

    async def start_game(self, guess_timeout=1):
        await self.reader.send({"type": "GAME_START", "rules": {
            "commit_timeout": 1, "guess_timeout": guess_timeout,
            "feedback_timeout": 1, "reveal_timeout": 1,
            "max_turns": 120, "max_skips": 3}, "order": ["p1", "p2"]})
        await self.input.queue.put("0427")
        await self.wait_for_type("COMMIT")

    async def test_missing_commit_timeout_reports_protocol_error_and_closes(self):
        output = io.StringIO()
        with redirect_stdout(output):
            await self.reader.send({"type": "GAME_START", "order": ["p1", "p2"],
                                    "rules": {"guess_timeout": 60, "feedback_timeout": 60}})
            await asyncio.wait_for(self.task, 1)
        self.assertIn("伺服器協定錯誤：GAME_START.rules 缺少 commit_timeout", output.getvalue())
        self.assertTrue(self.writer.closed)
        self.assertFalse(any(msg["type"] == "COMMIT" for msg in self.writer.messages))

    async def test_invalid_timeout_reports_protocol_error_and_closes(self):
        output = io.StringIO()
        with redirect_stdout(output):
            await self.reader.send({"type": "GAME_START", "order": ["p1", "p2"],
                                    "rules": {"commit_timeout": 30, "guess_timeout": True,
                                              "feedback_timeout": 60, "reveal_timeout": 15,
                                              "max_turns": 120, "max_skips": 3}})
            await asyncio.wait_for(self.task, 1)
        self.assertIn("GAME_START.rules.guess_timeout 必須是大於 0 的有限數字", output.getvalue())
        self.assertTrue(self.writer.closed)
        self.assertFalse(any(msg["type"] == "COMMIT" for msg in self.writer.messages))

    async def test_ping_is_answered_while_guess_input_is_pending(self):
        await self.start_game()
        await self.reader.send({"type": "TURN", "turn_id": 1,
                                "guesser": "p1", "alive": ["p1", "p2"]})
        await asyncio.sleep(0.001)
        await self.reader.send({"type": "PING", "nonce": "while-prompting"})
        await self.wait_for_type("PONG")
        self.assertIn({"type": "PONG", "nonce": "while-prompting"}, self.writer.messages)
        self.assertFalse(any(msg["type"] == "GUESS" for msg in self.writer.messages))

    async def test_late_input_after_turn_result_does_not_send_guess(self):
        await self.start_game()
        await self.reader.send({"type": "TURN", "turn_id": 1,
                                "guesser": "p1", "alive": ["p1", "p2"]})
        await asyncio.sleep(0.001)
        await self.reader.send({"type": "TURN_RESULT", "turn_id": 1,
                                "guess": None, "results": []})
        await self.reader.send({"type": "PING", "nonce": "result-processed"})
        await self.wait_for_type("PONG")
        await self.input.queue.put("1234")
        await asyncio.sleep(0.01)
        self.assertFalse(any(msg["type"] == "GUESS" for msg in self.writer.messages))

    async def test_local_guess_deadline_rejects_late_input(self):
        await self.start_game(guess_timeout=0.02)
        await self.reader.send({"type": "TURN", "turn_id": 1,
                                "guesser": "p1", "alive": ["p1", "p2"]})
        await asyncio.sleep(0.04)
        await self.input.queue.put("1234")
        await asyncio.sleep(0.01)
        self.assertFalse(any(msg["type"] == "GUESS" for msg in self.writer.messages))

    async def test_feedback_prompt_shows_secret_and_modified_confirmation(self):
        output = io.StringIO()
        with redirect_stdout(output):
            await self.start_game()
            await self.reader.send({"type": "GUESS_MADE", "turn_id": 1,
                                    "guesser": "p2", "guess": "1234", "responders": ["p1"]})

            async def wait_for_text(text):
                while text not in output.getvalue():
                    await asyncio.sleep(0.001)

            await asyncio.wait_for(wait_for_text("系統試算: 0A2B"), 1)
            await self.input.queue.put("0 0")
            await asyncio.wait_for(wait_for_text("修改回報 0A0B"), 1)
            await self.input.queue.put("y")
            await self.wait_for_type("FEEDBACK")
        self.assertIn("[PLAY] 回合 1 | 你的秘密: 0427 | 剩餘時間:", output.getvalue())
        self.assertIn(">> p2 喊數: 1234", output.getvalue())
        self.assertIn(">> 系統試算: 0A2B", output.getvalue())
        self.assertIn("修改回報 0A0B", output.getvalue())
        self.assertIn({"type": "FEEDBACK", "turn_id": 1, "a": 0, "b": 0}, self.writer.messages)

    async def test_feedback_prompt_explains_input_and_reprompts_after_error(self):
        output = io.StringIO()
        prompt = "請按 Enter 接受預填回報，或輸入 A B 修改（兩數字中間要有空格）："
        with redirect_stdout(output):
            await self.start_game()
            await self.reader.send({"type": "GUESS_MADE", "turn_id": 1,
                                    "guesser": "p2", "guess": "1234", "responders": ["p1"]})

            async def wait_for_prompt(count):
                while output.getvalue().count(prompt) < count:
                    await asyncio.sleep(0.001)

            await asyncio.wait_for(wait_for_prompt(1), 1)
            await self.input.queue.put("1A2B")
            await asyncio.wait_for(wait_for_prompt(2), 1)
            await self.input.queue.put("")
            await self.wait_for_type("FEEDBACK")
        self.assertIn("輸入錯誤", output.getvalue())
        self.assertIn({"type": "FEEDBACK", "turn_id": 1, "a": 0, "b": 2}, self.writer.messages)

    async def test_guess_shows_all_players_feedback_when_result_arrives(self):
        output = io.StringIO()
        with redirect_stdout(output):
            await self.start_game()
            await self.reader.send({"type": "TURN", "turn_id": 1,
                                    "guesser": "p1", "alive": ["p1", "p2", "p3"]})
            await self.input.queue.put("1234")
            await self.wait_for_type("GUESS")
            await self.reader.send({"type": "GUESS_MADE", "turn_id": 1, "guesser": "p1",
                                    "guess": "1234", "responders": ["p2", "p3"]})
            await self.reader.send({"type": "TURN_RESULT", "turn_id": 1, "guesser": "p1",
                                    "guess": "1234", "results": [
                                        {"player": "p2", "a": 1, "b": 2},
                                        {"player": "p3", "a": 0, "b": 1},
                                    ]})
            await self.reader.send({"type": "PING", "nonce": "done"})
            await self.wait_for_type("PONG")
        self.assertIn("R1 | p1 喊 1234 -> p2: 1A2B, p3: 0A1B", output.getvalue())

    async def test_next_guess_shows_recent_turns_with_feedback(self):
        output = io.StringIO()
        with redirect_stdout(output):
            await self.start_game()
            await self.reader.send({"type": "TURN_RESULT", "turn_id": 1, "guesser": "p2",
                                    "guess": "1234", "results": [
                                        {"player": "p1", "a": 0, "b": 2},
                                    ]})
            await self.reader.send({"type": "TURN_RESULT", "turn_id": 2, "guesser": "p1",
                                    "guess": "5678", "results": [
                                        {"player": "p2", "a": 1, "b": 0},
                                    ]})
            await self.reader.send({"type": "TURN", "turn_id": 3,
                                    "guesser": "p1", "alive": ["p1", "p2"]})

            async def wait_for_prompt():
                while ">> 輪到你喊數" not in output.getvalue():
                    await asyncio.sleep(0.001)

            await asyncio.wait_for(wait_for_prompt(), 1)
        last_screen = output.getvalue().rsplit("=" * 50, 1)[-1]
        self.assertIn("[PLAY] 回合 3 | 你的秘密: 0427 | 剩餘時間:", last_screen)
        self.assertIn("輪轉: p1 -> p2 | 候選數: p2=", last_screen)
        self.assertIn("R1 | p2 喊 1234 -> p1: 0A2B", last_screen)
        self.assertIn("R2 | p1 喊 5678 -> p2: 1A0B", last_screen)

    def test_new_game_clears_old_history_and_public_order_is_used(self):
        display = client_session.ClientDisplay()
        display.handle({"type": "WELCOME", "player_id": "p1"})
        display.handle({"type": "GAME_START", "order": ["p1", "p2", "p3"], "rules": {}})
        display.handle({"type": "TURN_RESULT", "turn_id": 1, "guesser": "p1",
                        "guess": "1234", "results": [], "eliminated": ["p2"]})
        display.handle({"type": "GAME_START", "order": ["p1", "p2", "p3"], "rules": {}})
        display.handle({"type": "COMMITS", "order": ["p3", "p1"]})
        screen = display.render_play("0427")
        self.assertIn("輪轉: p3 -> p1 | 候選數: p3=5040", screen)
        self.assertNotIn("R1", screen)
        self.assertNotIn("淘汰", screen)

    async def test_received_commits_and_results_feed_reveal_verification(self):
        output = io.StringIO()
        with redirect_stdout(output):
            await self.start_game()
            salt = "ab" * 16
            await self.reader.send({"type": "COMMITS", "commits": {
                "p2": make_commit("1234", salt),
            }})
            await self.reader.send({"type": "TURN_RESULT", "turn_id": 1,
                                    "guess": "1234", "results": [
                                        {"player": "p2", "a": 0, "b": 0},
                                    ]})
            await self.reader.send({"type": "REVEALED", "player": "p2",
                                    "secret": "1234", "salt": salt,
                                    "verdict": "OK", "bad_turns": []})
            await self.reader.send({"type": "PING", "nonce": "done"})
            await self.wait_for_type("PONG")
        self.assertIn("p2（伺服器：OK；本地：INCONSISTENT，不符回合 [1]；不一致）",
                      output.getvalue())


if __name__ == "__main__":
    unittest.main()
