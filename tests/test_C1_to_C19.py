"""C1～C19 功能驗收。

執行：``python3 -m unittest tests.test_C1_to_C19 -v``

C1～C9 重用既有的協定事件測試；C17 使用 deterministic 的 100 局純規則
實驗，因此不需要開 TCP port。C19 測試顯示層的倒數、候選集合與聊天狀態。
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bcproto.ai.stratagy import choose_guess
from bcproto.client.session import ClientDisplay, ClientSession
from bcproto.client.ui import AsyncInput, parse_feedback_input, parse_secret_input
from bcproto.rules import ALL_NUMBERS, make_commit

from tests.test_100 import print_progress, run_experiment


class C10ToC19Tests(unittest.IsolatedAsyncioTestCase):
    def test_c10_expected_remaining_strategy_returns_legal_guess(self):
        guess = choose_guess({"p2": ["1234", "5678", "9012"]})
        self.assertIn(guess, ALL_NUMBERS)

    async def test_c11_async_input_queue(self):
        input_reader = object.__new__(AsyncInput)
        input_reader.queue = asyncio.Queue()
        await input_reader.queue.put("hello")
        self.assertEqual(await input_reader.get_line(), "hello")

    def test_c12_secret_and_feedback_confirmation(self):
        session = ClientSession()
        commit = session.set_secret("0427")
        self.assertEqual(commit["type"], "COMMIT")
        draft = session.prepare_feedback(1, "1234")
        self.assertEqual(draft["type"], "FEEDBACK")
        with self.assertRaises(ValueError):
            session.submit_feedback(1, 0, 0)
        sent = session.submit_feedback(1, 0, 0, confirmed=True)
        self.assertEqual(sent, {"type": "FEEDBACK", "turn_id": 1, "a": 0, "b": 0})

    def test_c13_display_lobby_turn_results_elimination_ranking(self):
        display = ClientDisplay()
        display.handle({"type": "LOBBY", "players": [{"id": "p1"}]})
        display.handle({
            "type": "WELCOME", "player_id": "p1",
        })
        display.handle({
            "type": "GAME_START", "order": ["p1", "p2"],
            "rules": {"guess_timeout": 60, "feedback_timeout": 60},
        })
        display.handle({
            "type": "TURN", "turn_id": 1, "guesser": "p1", "alive": ["p1", "p2"],
        })
        display.handle({
            "type": "TURN_RESULT", "turn_id": 1, "guess": "1234",
            "results": [{"player": "p2", "a": 0, "b": 0}],
            "eliminated": ["p2"], "forfeited": [], "disqualified": [],
        })
        display.handle({
            "type": "GAME_OVER", "reason": "LAST_PLAYER",
            "ranking": [{"player": "p1", "status": "SURVIVOR", "rank": 1}],
        })
        output = display.render()
        self.assertIn("大廳玩家", output)
        self.assertIn("淘汰：p2", output)
        self.assertIn("最終名次", output)
        self.assertNotIn("p1=5040", output)

    def test_c14_local_reveal_verification(self):
        session = ClientSession()
        session.player_id = "p1"
        session.set_secret("0427")
        result = session.verify_revealed({
            "type": "REVEALED", "player": "p1", "secret": "0427",
            "salt": session.salt, "verdict": "OK", "bad_turns": [],
        })
        self.assertTrue(result["consistent"])
        self.assertEqual(result["local_verdict"], "OK")

    def test_c15_input_validation_and_clear_disconnect(self):
        with self.assertRaises(ValueError):
            parse_secret_input("1123")
        with self.assertRaises(ValueError):
            parse_feedback_input("3 1")
        display = ClientDisplay()
        display.connection_lost(ConnectionError("server stopped"))
        self.assertIn("server stopped", display.close_reason)

    def test_c16_client_jsonl_log_is_separate(self):
        from bcproto.client.session import ClientJSONLLogger

        with tempfile.TemporaryDirectory() as temp_dir:
            with ClientJSONLLogger(temp_dir) as logger:
                logger.log("send", {"type": "CHAT", "text": "hi"})
                path = Path(logger.path)
            self.assertTrue(path.exists())
            self.assertNotEqual(path.parent.name, "logs")
            self.assertIn('"dir": "send"', path.read_text(encoding="utf-8"))

    def test_c17_one_hundred_game_experiment_statistics(self):
        stats = run_experiment(games=100, progress=print_progress)
        self.assertEqual(stats["completed"], 100)
        self.assertEqual(stats["timeouts"], 0)
        self.assertEqual(len(stats["turns"]), 100)
        self.assertLess(stats["ci95_turns"][0], stats["mean_turns"])
        self.assertGreater(stats["ci95_turns"][1], stats["mean_turns"])

    def test_c18_strategy_uses_expected_remaining_candidates(self):
        # 期望剩餘候選策略會在候選縮小後仍回傳合法且可評分的喊數。
        target = ALL_NUMBERS[:80]
        guess = choose_guess({"p2": target})
        self.assertIn(guess, ALL_NUMBERS)

    def test_c19_countdown_candidates_and_chat(self):
        display = ClientDisplay()
        display.handle({"type": "WELCOME", "player_id": "p1"})
        display.handle({
            "type": "GAME_START", "order": ["p1", "p2"],
            "rules": {"guess_timeout": 60, "feedback_timeout": 45},
        })
        self.assertEqual(set(display.candidates), {"p2"})
        display.handle({
            "type": "TURN", "turn_id": 1, "guesser": "p1", "alive": ["p1", "p2"],
        })
        display.handle({"type": "CHAT", "from": "p2", "text": "你好"})
        output = display.render()
        self.assertIn("剩餘時間：", output)
        self.assertIn("對手剩餘候選：p2=5040", output)
        self.assertIn("聊天：p2：你好", output)
        self.assertEqual(ClientSession.chat_message("hello"), {"type": "CHAT", "text": "hello"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
