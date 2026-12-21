"""驗證人類 client 使用公開資料重算每位玩家的揭示。"""

import unittest

from bcproto.client.session import ClientDisplay, ClientSession
from bcproto.rules import make_commit


class ClientRevealTests(unittest.TestCase):
    def setUp(self):
        self.session = ClientSession()
        self.session.player_id = "p1"
        self.session.set_secret("0427")
        self.salt = "ab" * 16
        self.session.handle_commits({"commits": {
            "p1": self.session.commit,
            "p2": make_commit("1234", self.salt),
        }})

    def reveal(self, secret="1234", **fields):
        msg = {"type": "REVEALED", "player": "p2", "secret": secret,
               "salt": self.salt, "verdict": "OK", "bad_turns": []}
        msg.update(fields)
        return msg

    def test_other_player_commit_mismatch_is_shown(self):
        msg = self.reveal(secret="5678")
        result = self.session.verify_revealed(msg)
        self.assertEqual(result["local_verdict"], "BAD_COMMIT")
        self.assertFalse(result["consistent"])
        display = ClientDisplay()
        display.handle(msg)
        display.handle_reveal_verification(result)
        self.assertIn("p2（伺服器：OK；本地：BAD_COMMIT；不一致）", display.render())

    def test_other_player_public_feedback_is_verified(self):
        self.session.handle_turn_result({
            "turn_id": 1, "guess": "1234", "results": [
                {"player": "p2", "a": 0, "b": 0},
            ],
        })
        result = self.session.verify_revealed(self.reveal())
        self.assertEqual(result["local_verdict"], "INCONSISTENT")
        self.assertEqual(result["local_bad_turns"], [1])
        self.assertFalse(result["consistent"])

    def test_matching_and_missing_reveal(self):
        self.assertTrue(self.session.verify_revealed(self.reveal())["consistent"])
        msg = self.reveal(secret=None, salt=None, verdict="NO_REVEAL")
        result = self.session.verify_revealed(msg)
        self.assertEqual(result["local_verdict"], "NO_REVEAL")
        self.assertTrue(result["consistent"])

    def test_unknown_or_invalid_commit_does_not_claim_verification(self):
        for commitment in (None, "bad"):
            with self.subTest(commitment=commitment):
                if commitment is None:
                    self.session.commits.pop("p2", None)
                else:
                    self.session.commits["p2"] = commitment
                with self.assertRaisesRegex(ValueError, "承諾值") as error:
                    self.session.verify_revealed(self.reveal())
                display = ClientDisplay()
                display.handle(self.reveal())
                display.handle_reveal_verification_error(str(error.exception))
                self.assertIn("本地驗證失敗", display.render())

    def test_missing_own_public_commit_is_reported(self):
        self.session.handle_commits({"commits": {"p2": self.session.commits["p2"]}})
        with self.assertRaisesRegex(ValueError, "公開承諾值"):
            self.session.verify_revealed({
                "player": "p1", "secret": "0427", "salt": self.session.salt,
                "verdict": "OK", "bad_turns": [],
            })

    def test_display_clears_reveal_results_for_new_game(self):
        display = ClientDisplay()
        display.handle(self.reveal())
        display.handle_reveal_verification(self.session.verify_revealed(self.reveal()))
        display.handle({"type": "GAME_START", "order": ["p1", "p2"], "rules": {}})
        self.assertEqual(display.reveals, [])

    def test_own_reveal_uses_own_commit_and_submitted_feedback(self):
        self.session.prepare_feedback(1, "1234")
        self.session.submit_feedback(1, 0, 0, confirmed=True)
        self.session.handle_commits({"commits": {"p1": "0" * 64}})
        result = self.session.verify_revealed({
            "player": "p1", "secret": "0427", "salt": self.session.salt,
            "verdict": "OK", "bad_turns": [],
        })
        self.assertEqual(result["local_verdict"], "INCONSISTENT")
        self.assertEqual(result["local_bad_turns"], [1])
        self.assertFalse(result["commit_consistent"])
        self.assertFalse(result["consistent"])


if __name__ == "__main__":
    unittest.main()
