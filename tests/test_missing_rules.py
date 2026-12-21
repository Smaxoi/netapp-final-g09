"""驗證 GAME_START 缺少必要 rules 欄位時，客戶端顯示清楚錯誤訊息並主動關閉連線。"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

from bcproto.client.session import AsyncInput, run


class MissingRulesTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_commit_timeout_prints_error_and_closes(self) -> None:
        client_closed = False

        async def mock_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal client_closed
            try:
                await reader.readline()  # HELLO
                writer.write(b'{"type": "WELCOME", "protocol": "BC/1.0", "player_id": "p1"}\n')
                game_start = {
                    "type": "GAME_START",
                    "game_id": "g-missing-timeout",
                    "players": ["p1", "p2"],
                    "order": ["p1", "p2"],
                    "rules": {
                        "guess_timeout": 60,
                        "feedback_timeout": 60,
                        "reveal_timeout": 15,
                        # 故意省略 commit_timeout
                    },
                }
                writer.write((json.dumps(game_start) + "\n").encode("utf-8"))
                await writer.drain()

                # 確認 client 端主動關閉連線（EOF）
                data = await asyncio.wait_for(reader.read(1024), timeout=2.0)
                client_closed = (data == b"")
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(mock_server, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def fake_get_line(self, timeout=None) -> str:
            return "1234"

        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            args = argparse.Namespace(
                host="127.0.0.1",
                port=port,
                name="Self",
                team="G07",
                client_log_dir=tmpdir,
            )
            async with server:
                with patch.object(sys, "stdout", buf), \
                     patch.object(AsyncInput, "get_line", fake_get_line):
                    # 若內部沒攔住，這裡會直接噴 KeyError 讓測試 ERROR
                    await run(args)

        output = buf.getvalue()
        print("=== CLIENT OUTPUT ===")
        print(output)

        self.assertTrue(client_closed, "客戶端在發現缺少 commit_timeout 後未主動關閉連線")
        self.assertIn("commit_timeout", output, f"錯誤訊息未明確指出缺少 commit_timeout！輸出：\n{output}")
        self.assertNotIn("Traceback", output, "不應將未處理的例外追蹤印給人類玩家")


if __name__ == "__main__":
    unittest.main(verbosity=2)