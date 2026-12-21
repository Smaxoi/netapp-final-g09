"""S8 整合驗收：真正的 Server 與 AI 子行程經入口分派完成連續兩局。"""

import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bc
from bcproto.messages import hello, validate_server_message
from bcproto.server import Server
from bcproto.wire import decode_line, encode

ROOT = Path(__file__).resolve().parents[1]


class CLIIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cp950_console_keeps_wire_and_logs_in_utf8(self):
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        with tempfile.TemporaryDirectory() as temp:
            # Disable UTF-8 mode and force strict cp950 for the console only.
            # Neither wire bytes nor JSONL files may inherit that encoding.
            env = dict(os.environ, PYTHONUTF8="0", PYTHONIOENCODING="cp950:strict")
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-X", "utf8=0", str(ROOT / "bc.py"),
                "server", "--host", "127.0.0.1", "--port", str(port),
                "--players", "2", "--bots", "0", "--log-dir", temp,
                cwd=ROOT, env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            writer = None
            try:
                # The first console line is printed after start_server binds.
                self.assertTrue(await asyncio.wait_for(proc.stdout.readline(), 10))
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", port), 3)

                async def receive():
                    raw = await asyncio.wait_for(reader.readline(), 3)
                    self.assertTrue(raw)
                    msg, error = decode_line(raw)
                    self.assertIsNone(error, raw)
                    self.assertIsNone(validate_server_message(msg), msg)
                    return msg, raw

                name, text, nonce = "唐偉捷😀", "中文聊天🙂", "測試🔔"
                writer.write(encode(hello(name, "G07", "human")))
                await writer.drain()
                welcome, _ = await receive()
                lobby, raw_lobby = await receive()
                self.assertEqual(welcome["type"], "WELCOME")
                self.assertEqual(lobby["players"][0]["name"], name)
                self.assertIn(name.encode("utf-8"), raw_lobby)
                writer.write(encode({"type": "CHAT", "text": text})
                             + encode({"type": "PING", "nonce": nonce}))
                await writer.drain()
                chat, raw_chat = await receive()
                self.assertEqual(chat, {"type": "CHAT", "from": welcome["player_id"], "text": text})
                self.assertIn(text.encode("utf-8"), raw_chat)
                self.assertEqual((await receive())[0], {"type": "PONG", "nonce": nonce})
                paths = list(Path(temp).glob("*.jsonl"))
                self.assertEqual(len(paths), 1)
                raw_log = paths[0].read_bytes()
                self.assertFalse(raw_log.startswith(b"\xef\xbb\xbf"))
                self.assertIn(name.encode("utf-8"), raw_log)
                self.assertIn(text.encode("utf-8"), raw_log)
                records = [json.loads(line) for line in raw_log.decode("utf-8").splitlines()]
                self.assertTrue(any(r["dir"] == "recv" and r["msg"].get("name") == name
                                    for r in records))
                self.assertTrue(any(r["dir"] == "send" and r["msg"].get("nonce") == nonce
                                    for r in records))
                self.assertIsNone(proc.returncode)
            finally:
                if writer is not None:
                    writer.close()
                    try:
                        await asyncio.wait_for(writer.wait_closed(), 3)
                    except (OSError, asyncio.TimeoutError):
                        pass
                # This encoding check intentionally stops in the lobby, with no
                # bots; the separate two-game test covers normal game shutdown.
                if proc.returncode is None:
                    try:
                        proc.terminate()
                    except ProcessLookupError:
                        pass
                try:
                    await asyncio.wait_for(proc.communicate(), 5)
                except asyncio.TimeoutError:
                    if proc.returncode is None:
                        proc.kill()
                    await asyncio.wait_for(proc.communicate(), 5)

    async def test_server_entry_runs_two_games_with_real_bot_processes(self):
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        with tempfile.TemporaryDirectory() as temp:
            args = bc.parse_args([
                "server", "--host", "127.0.0.1", "--port", str(port),
                "--players", "2", "--bots", "2", "--games", "2",
                "--commit-timeout", "5", "--guess-timeout", "5",
                "--feedback-timeout", "5", "--reveal-timeout", "5",
                "--max-turns", "40", "--log-dir", temp,
            ])
            server = Server(args)
            with patch("bcproto.server.Server", return_value=server):
                with contextlib.redirect_stdout(io.StringIO()):
                    await asyncio.wait_for(bc.run(args), timeout=40)
            await asyncio.gather(*(conn.wait_closed() for conn in tuple(server.conns)))
            self.assertEqual(server.games_played, 2)
            self.assertEqual(server.phase, "OVER")
            self.assertEqual(server.bot_procs, [])
            paths = list(Path(temp).glob("*.jsonl"))
            self.assertEqual(len(paths), 2)
            for path in paths:
                records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
                self.assertTrue(records)
                for record in records:
                    self.assertEqual(set(record), {"ts", "dir", "peer", "msg"})
                sent = [r["msg"] for r in records if r["dir"] == "send"]
                for msg in sent:
                    self.assertIsNone(validate_server_message(msg), msg)
                    self.assertNotEqual(msg["type"], "ERROR", msg)
                over = [m for m in sent if m["type"] == "GAME_OVER"]
                self.assertEqual(len(over), 2)  # One copy for each bot.
                self.assertIn(over[0]["reason"], {"LAST_PLAYER", "MAX_TURNS"})
                self.assertTrue(all(row["status"] in {"SURVIVOR", "GUESSED"}
                                    for row in over[0]["ranking"]), over[0])
                self.assertIn(over[0]["game_id"], path.name)


if __name__ == "__main__":
    unittest.main()
