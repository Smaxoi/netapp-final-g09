"""測試人類客戶端在 Windows cp932 輸出重導環境下不會因 UnicodeEncodeError 崩潰。"""

from __future__ import annotations

import argparse
import asyncio
import io
import sys
import tempfile
import unittest
from unittest.mock import patch

from bcproto.client.session import AsyncInput, run


class WindowsRedirectEncodingTests(unittest.IsolatedAsyncioTestCase):
    """模擬 Windows 終端機重導到檔案（sys.stdout 為 cp932 + strict）的情境。"""

    def _make_cp932_stdout(self) -> tuple[io.BytesIO, io.TextIOWrapper]:
        raw_buf = io.BytesIO()
        # Windows 輸出重導到檔案時，預設為本地窄字元集（如 cp932）且 errors='strict'
        wrapper = io.TextIOWrapper(raw_buf, encoding="cp932", errors="strict", write_through=True)
        return raw_buf, wrapper

    async def test_connection_failed_close_reason_does_not_crash_on_cp932(self) -> None:
        """驗證連線失敗印出 display.close_reason 時，在 cp932 下不會拋出 UnicodeEncodeError。"""
        # 取得一個必定沒人監聽的本機 port
        temp_sock = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        unused_port = temp_sock.sockets[0].getsockname()[1]
        temp_sock.close()
        await temp_sock.wait_closed()

        raw_buf, fake_stdout = self._make_cp932_stdout()
        with tempfile.TemporaryDirectory() as tmpdir:
            args = argparse.Namespace(
                host="127.0.0.1",
                port=unused_port,
                name="G07-Human",
                team="G07",
                client_log_dir=tmpdir,
            )
            with patch.object(sys, "stdout", fake_stdout):
                # 修好前：會在 print(display.close_reason) 拋出 UnicodeEncodeError
                # 修好後：自動轉為 backslashreplace 安全輸出，不崩潰
                await run(args)

        output = raw_buf.getvalue().decode("cp932")
        self.assertTrue(len(output) > 0, "預期應輸出連線中斷原因，但 stdout 為空")

    async def test_full_game_output_with_unicode_arrows_and_chinese_on_cp932(self) -> None:
        """驗證對局中印出輪轉箭頭 (→)、繁體中文與致命錯誤時，cp932 重導全程安全。"""

        async def mock_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                await reader.readline()  # HELLO
                writer.write(b'{"type": "WELCOME", "protocol": "BC/1.0", "player_id": "p1"}\n')
                # GAME_START 必須合乎 BC/1.0：players 是物件陣列，rules 六個
                # 欄位一個都不能少（見 bcproto/messages.py 的 _PLAYER 與 _RULES）。
                # 客戶端依伺服器給的時限倒數，不自行填預設值，所以這裡要送齊。
                writer.write(
                    b'{"type": "GAME_START", "game_id": "g-win", '
<<<<<<< HEAD
                    b'"players": ["p1", "p2"], "order": ["p1", "p2"], '
=======
                    b'"players": [{"id": "p1", "name": "P1", "team": "T1", "kind": "human"}, '
                    b'{"id": "p2", "name": "P2", "team": "T2", "kind": "ai"}], '
                    b'"order": ["p1", "p2"], '
>>>>>>> 9af6dd46222c849369ebd4d70e25d9320ec9ba5f
                    b'"rules": {"guess_timeout": 60, "feedback_timeout": 60, '
                    b'"commit_timeout": 30, "reveal_timeout": 15, '
                    b'"max_turns": 120, "max_skips": 3}}\n'
                )
                await writer.drain()
                await asyncio.wait_for(reader.readline(), timeout=2.0)  # COMMIT

                # 送出含中文的 CHAT 與致命 ERROR（觸發 render() 印出 '→' 與繁體中文）
                writer.write('{"type": "CHAT", "from": "p2", "text": "測試繁體中文與箭頭符號"}\n'.encode("utf-8"))
                writer.write('{"type": "ERROR", "code": "TIMEOUT", "message": "超時斷線測試", "fatal": true}\n'.encode("utf-8"))
                await writer.drain()
                await asyncio.sleep(0.05)
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(mock_server, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        inputs = iter(["1234"])

        async def fake_get_line(self, timeout=None) -> str:
            return next(inputs)

        raw_buf, fake_stdout = self._make_cp932_stdout()
        with tempfile.TemporaryDirectory() as tmpdir:
            args = argparse.Namespace(
                host="127.0.0.1",
                port=port,
                name="G07-Human",
                team="G07",
                client_log_dir=tmpdir,
            )
            async with server:
                with patch.object(sys, "stdout", fake_stdout), \
                     patch.object(AsyncInput, "get_line", fake_get_line):
                    await run(args)

        output = raw_buf.getvalue().decode("cp932")
        self.assertIn("TIMEOUT", output)


if __name__ == "__main__":
    unittest.main(verbosity=2)
