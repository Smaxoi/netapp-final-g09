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

    def write(self, data):
        self.messages.append(json.loads(data))

    async def drain(self):
        pass

    def close(self):
        pass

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
            "feedback_timeout": 1}, "order": ["p1", "p2"]})
        await self.input.queue.put("0427")
        await self.wait_for_type("COMMIT")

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

            await asyncio.wait_for(wait_for_text("預填回報 0A2B"), 1)
            await self.input.queue.put("0 0")
            await asyncio.wait_for(wait_for_text("修改回報 0A0B"), 1)
            await self.input.queue.put("y")
            await self.wait_for_type("FEEDBACK")
        self.assertIn("自己的秘密 0427，對方喊數 1234，預填回報 0A2B", output.getvalue())
        self.assertIn("自己的秘密 0427，對方喊數 1234，修改回報 0A0B", output.getvalue())
        self.assertIn({"type": "FEEDBACK", "turn_id": 1, "a": 0, "b": 0}, self.writer.messages)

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
