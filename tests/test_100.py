"""100 局 AI 策略實驗與統計。

執行：``python3 tests/test_100.py``

這是純規則實驗，不開 TCP port；使用實際 ``choose_guess``、``score`` 與
``filter_candidates``，因此可穩定測量策略本身，不受作業系統網路權限影響。
"""

from __future__ import annotations

import math
import random
import statistics
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bcproto.ai.stratagy import choose_guess
from bcproto.rules import ALL_NUMBERS, filter_candidates, score


GAMES = 100
MAX_TURNS = 120
SEED = 20261222
_CACHED_STATS: dict | None = None


def run_experiment(games: int = GAMES, seed: int = SEED, *, progress=None) -> dict:
    """執行 deterministic 的雙 AI 實驗，完成每局時可透過 progress 回報進度。"""
    rng = random.Random(seed)
    turns: list[int] = []
    winners: list[int | None] = []

    for game in range(games):
        secrets = rng.sample(ALL_NUMBERS, 2)
        candidates = [
            {"p2": list(ALL_NUMBERS)},
            {"p1": list(ALL_NUMBERS)},
        ]
        winner = None

        for turn_id in range(1, MAX_TURNS + 1):
            player = (turn_id - 1) % 2
            opponent = 1 - player
            opponent_id = f"p{opponent + 1}"
            guess = choose_guess(candidates[player])
            result = score(guess, secrets[opponent])
            candidates[player][opponent_id] = filter_candidates(
                candidates[player][opponent_id], guess, *result
            )
            if result == (4, 0):
                winner = player
                turns.append(turn_id)
                break
        else:
            turns.append(MAX_TURNS)
        winners.append(winner)
        if progress is not None:
            progress(game + 1, games)

    mean = statistics.mean(turns)
    sd = statistics.stdev(turns) if len(turns) > 1 else 0.0
    margin = 1.984 * sd / math.sqrt(len(turns))  # t(99), 95% CI
    return {
        "games": games,
        "completed": sum(winner is not None for winner in winners),
        "timeouts": sum(winner is None for winner in winners),
        "winner_counts": Counter(winner for winner in winners if winner is not None),
        "turns": turns,
        "mean_turns": mean,
        "sd_turns": sd,
        "ci95_turns": (mean - margin, mean + margin),
        "histogram": Counter(turns),
    }


def print_progress(completed: int, total: int) -> None:
    """定期顯示模擬進度，讓執行較久的測試有回饋。"""
    if completed == 1 or completed % 10 == 0 or completed == total:
        print(f"\n100 局模擬進度：{completed}/{total} 局", file=sys.stderr, flush=True)


def print_report(stats: dict) -> None:
    """輸出人類可讀的實驗報告。"""
    low, high = stats["ci95_turns"]
    print("100 局 AI 策略實驗結果")
    print(f"實驗局數：{stats['games']}")
    print(f"完成局數：{stats['completed']}")
    print(f"逾時局數：{stats['timeouts']}")
    print(
        "勝場：p1={}、p2={}".format(
            stats["winner_counts"].get(0, 0),
            stats["winner_counts"].get(1, 0),
        )
    )
    print(f"平均回合數：{stats['mean_turns']:.3f}")
    print(f"回合數標準差：{stats['sd_turns']:.3f}")
    print(f"平均回合數 95% 信賴區間：[{low:.3f}, {high:.3f}]")
    print(
        "回合數分布："
        + ",".join(f"{turn}:{count}" for turn, count in sorted(stats["histogram"].items()))
    )


class HundredGameExperimentTests(unittest.TestCase):
    def test_one_hundred_games_finish_with_statistics(self):
        global _CACHED_STATS
        stats = _CACHED_STATS or run_experiment(progress=print_progress)
        self.assertEqual(stats["games"], 100)
        self.assertEqual(stats["completed"], 100)
        self.assertEqual(stats["timeouts"], 0)
        self.assertEqual(len(stats["turns"]), 100)
        self.assertGreater(stats["sd_turns"], 0)
        self.assertLess(stats["ci95_turns"][0], stats["mean_turns"])
        self.assertGreater(stats["ci95_turns"][1], stats["mean_turns"])


if __name__ == "__main__":
    _CACHED_STATS = run_experiment(progress=print_progress)
    report = _CACHED_STATS
    print_report(report)
    unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(HundredGameExperimentTests)
    )
