"""AI 客戶端日誌涵蓋收發、錯誤封包與連線結束。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bcproto.ai.agent import AIAgent
from bcproto.wire import encode


class FakeReader:
    def __init__(self, lines):
        self.lines = iter(lines)

    async def readline(self):
        return next(self.lines, b"")


class FakeWriter:
    def __init__(self, fail_drain=False):
        self.messages = []
        self.closed = False
        self.fail_drain = fail_drain

    def write(self, data):
        self.messages.append(json.loads(data))

    async def drain(self):
        if self.fail_drain:
            raise ConnectionError("connection lost")

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


class AILoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_quiet_agent_records_protocol_messages_and_bad_input(self):
        reader = FakeReader([
            encode({"type": "WELCOME", "protocol": "BC/1.0", "player_id": "p1"}),
            b"bad json\n",
            encode({"type": "PING", "nonce": "abc"}),
            encode({"type": "GAME_OVER", "reason": "LAST_PLAYER"}),
        ])
        writer = FakeWriter()

        async def connect(*args, **kwargs):
            return reader, writer

        with tempfile.TemporaryDirectory() as directory:
            agent = AIAgent("localhost", 5040, name="AI 測試", team="G07", quiet=True,
                            client_log_dir=directory)
            with patch("bcproto.ai.agent.asyncio.open_connection", connect):
                await agent.run()
            paths = list(Path(directory).glob("ai-*.jsonl"))
            self.assertEqual(len(paths), 1)
            rows = [json.loads(line) for line in paths[0].read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(row["dir"], row["msg"].get("type")) for row in rows], [
                ("send", "HELLO"), ("recv", "WELCOME"), ("recv", None),
                ("recv", "PING"), ("send", "PONG"), ("recv", "GAME_OVER"),
            ])
            self.assertEqual(rows[0]["msg"]["name"], "AI 測試")
            self.assertEqual(rows[2]["msg"]["raw"], "bad json\n")
            self.assertEqual(rows[4]["msg"]["nonce"], "abc")
            self.assertTrue(all(row["peer"] == "server" and isinstance(row["ts"], float)
                                for row in rows))
            self.assertTrue(writer.closed)
            self.assertIsNone(agent.logger)
            self.assertIsNone(agent.writer)

    async def test_multiple_connections_use_separate_logs(self):
        async def connect(*args, **kwargs):
            return FakeReader([]), FakeWriter()

        with tempfile.TemporaryDirectory() as directory:
            with patch("bcproto.ai.agent.asyncio.open_connection", connect):
                await asyncio.gather(*(AIAgent("localhost", 5040, name=name, quiet=True,
                                               client_log_dir=directory).run()
                                       for name in ("bot1", "bot2")))
            paths = list(Path(directory).glob("ai-*.jsonl"))
            self.assertEqual(len(paths), 2)
            names = {json.loads(path.read_text(encoding="utf-8"))["msg"]["name"] for path in paths}
            self.assertEqual(names, {"bot1", "bot2"})

    async def test_connection_failure_closes_log(self):
        writer = FakeWriter(fail_drain=True)

        async def connect(*args, **kwargs):
            return FakeReader([]), writer

        with tempfile.TemporaryDirectory() as directory:
            agent = AIAgent("localhost", 5040, quiet=True, client_log_dir=directory)
            with patch("bcproto.ai.agent.asyncio.open_connection", connect):
                with self.assertRaises(ConnectionError):
                    await agent.run()
            self.assertTrue(writer.closed)
            self.assertIsNone(agent.logger)
            self.assertIsNone(agent.writer)
            self.assertEqual(len(list(Path(directory).glob("ai-*.jsonl"))), 1)

    async def test_received_messages_are_flushed_before_cancellation(self):
        reading = asyncio.Event()
        waiting = asyncio.Event()
        writer = FakeWriter()

        class WaitingReader:
            async def readline(self):
                if not reading.is_set():
                    reading.set()
                    return encode({"type": "PING", "nonce": "before-stop"})
                waiting.set()
                await asyncio.Event().wait()

        async def connect(*args, **kwargs):
            return WaitingReader(), writer

        with tempfile.TemporaryDirectory() as directory:
            agent = AIAgent("localhost", 5040, quiet=True, client_log_dir=directory)
            with patch("bcproto.ai.agent.asyncio.open_connection", connect):
                task = asyncio.create_task(agent.run())
                await asyncio.wait_for(waiting.wait(), 1)
                task.cancel()
                await task
            path = next(Path(directory).glob("ai-*.jsonl"))
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(row["dir"], row["msg"]["type"]) for row in rows], [
                ("send", "HELLO"), ("recv", "PING"), ("send", "PONG"),
            ])
            self.assertTrue(writer.closed)
            self.assertIsNone(agent.logger)


if __name__ == "__main__":
    unittest.main()
