"""AI 喊數策略。

策略函式保持無網路狀態，讓 agent 只負責處理協定事件。
"""

from __future__ import annotations

import random

_MAX_GUESSES_TO_EVALUATE = 256

try:
    from bcproto.rules import ALL_NUMBERS, score
except ImportError:
    from rules import ALL_NUMBERS, score


def choose_guess(candidate_sets: dict[str, list[str]] | None = None) -> str:
    """以期望剩餘候選數選擇喊數。

    鎖定候選最少的對手，評估每個喊數的回報分割。若秘密在目前候選中
    均勻分布，下一回合候選數的期望值為 ``sum(size ** 2) / N``；
    選擇這個值最小的喊數，等價於最大化資訊獲益。候選很多時只均勻
    取樣 256 個合法喊數，以確保每回合能在時限內完成。
    """
    if candidate_sets:
        nonempty = [cands for cands in candidate_sets.values() if cands]
        if nonempty:
            target = min(nonempty, key=len)

            # 第一手尚無任何資訊；完整 5040 候選時直接使用固定合法開局，
            # 避免為了等價結果掃描 256 × 5040 次 score()。
            if len(target) == len(ALL_NUMBERS):
                return ALL_NUMBERS[0]

            best_guess = target[0]
            # key 越小越好：期望剩餘數、最壞分組、負分割數。
            best_key = (float("inf"), float("inf"), 0)

            if len(target) <= _MAX_GUESSES_TO_EVALUATE:
                guess_pool = target
            else:
                # 初始集合有 5040 組；均勻取樣避免第一回合做 25M 次比較。
                step = len(target) / _MAX_GUESSES_TO_EVALUATE
                guess_pool = [target[int(i * step)] for i in range(_MAX_GUESSES_TO_EVALUATE)]

            for guess in guess_pool:
                partitions: dict[tuple[int, int], int] = {}
                for secret in target:
                    result = score(guess, secret)
                    partitions[result] = partitions.get(result, 0) + 1

                sizes = list(partitions.values())
                expected_remaining = sum(size * size for size in sizes) / len(target)
                # 先最小化期望剩餘候選；同分時最小化最大分組，
                # 最後偏好多分割，讓結果穩定且更容易快速收斂。
                key = (expected_remaining, max(sizes), -len(sizes))
                if key < best_key:
                    best_key = key
                    best_guess = guess
            return best_guess
    return random.choice(ALL_NUMBERS)

