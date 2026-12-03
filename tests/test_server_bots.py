"""B17 的單元測試：`--bots` 子行程的命令、位址與局末回收（§5.3-4）。

規範只規定四件事：K 個本組程式的 `ai` 子行程、名稱依序 `BOT-1` 至 `BOT-K`、
`--host` 為 `0.0.0.0` 時連 `127.0.0.1`、**一局結束後回收這些子行程**。
這四件事各有一組測試。

真的去 spawn Python 解譯器太慢也太脆弱，所以這裡只測「命令組得對不對」與
「回收邏輯對不對」；`--bots 2 --players 2` 真的跑完一局是 T3 的工作。
"""

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bcproto.server import Server
from bcproto.server import game as game_module
from bcproto.server.game import BOT_TEAM


def make_args(**overrides):
    """§5.2 規定的預設值；名稱與預設值不得更改。"""
    args = dict(host="0.0.0.0", port=5040, players=3, bots=0,
                guess_timeout=60.0, feedback_timeout=60.0,
                commit_timeout=30.0, reveal_timeout=15.0,
                max_turns=120, max_skips=3, games=1, log_dir="logs")
    args.update(overrides)
    return SimpleNamespace(**args)


class FakeProc:
    """假子行程。`stop_bots()` 只用到 returncode / terminate / kill / wait。

    `stubborn=True` 模擬收到 terminate 卻不肯死的子行程——這種情況
    `stop_bots()` 必須升級成 kill，否則 §5.3-6 要求的「行程自行結束」會卡住。
    """

    def __init__(self, stubborn=False, already_dead=False):
        self.returncode = 0 if already_dead else None
        self.stubborn = stubborn
        self.terminated = 0
        self.killed = 0

    def terminate(self):
        self.terminated += 1
        if not self.stubborn:
            self.returncode = -15

    def kill(self):
        self.killed += 1
        self.returncode = -9

    async def wait(self):
        while self.returncode is None:
            await asyncio.sleep(3600)        # 永遠不結束，等 stop_bots 逾時
        return self.returncode


class BotCommandTest(unittest.TestCase):
    """命令列與連線位址（§5.3-4 前半）。"""

    def test_names_are_bot_1_to_bot_k(self):
        server = Server(make_args(bots=3))
        names = [c[c.index("--name") + 1]
                 for c in (server.bot_command(f"BOT-{i}") for i in (1, 2, 3))]
        self.assertEqual(names, ["BOT-1", "BOT-2", "BOT-3"])

    def test_command_runs_our_own_bc_py_ai(self):
        server = Server(make_args(bots=1))
        command = server.bot_command("BOT-1")
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(Path(command[1]).name, "bc.py")
        self.assertEqual(command[2], "ai")

    def test_wildcard_host_becomes_loopback(self):
        # 0.0.0.0 是「監聽所有介面」，不是可以連的位址。
        for host in ("0.0.0.0", "::", ""):
            with self.subTest(host=host):
                self.assertEqual(Server(make_args(host=host)).bot_host(), "127.0.0.1")

    def test_explicit_host_is_kept(self):
        self.assertEqual(Server(make_args(host="192.168.0.9")).bot_host(), "192.168.0.9")

    def test_port_and_team_are_passed(self):
        command = Server(make_args(bots=1, port=5041)).bot_command("BOT-1")
        self.assertEqual(command[command.index("--port") + 1], "5041")
        self.assertEqual(command[command.index("--team") + 1], BOT_TEAM)
        self.assertIn("--quiet", command)   # K 個 AI 的輸出不該蓋掉莊家主控台


class StartBotsTest(unittest.TestCase):

    def test_no_bots_spawns_nothing(self):
        server = Server(make_args(bots=0))
        asyncio.run(server.start_bots())
        self.assertEqual(server.bot_procs, [])


class StopBotsTest(unittest.TestCase):
    """局末回收（§5.3-4 後半）。"""

    def setUp(self):
        # 正式的 5 秒是給真子行程的，單元測試不必真的等。
        self.real_timeout = game_module.BOT_STOP_TIMEOUT
        game_module.BOT_STOP_TIMEOUT = 0.05
        self.addCleanup(setattr, game_module, "BOT_STOP_TIMEOUT", self.real_timeout)

    def test_official_timeout_is_a_few_seconds(self):
        self.assertGreaterEqual(self.real_timeout, 1.0)

    def test_terminate_is_enough_for_well_behaved_bots(self):
        server = Server(make_args(bots=2))
        procs = [FakeProc(), FakeProc()]
        server.bot_procs = list(procs)
        asyncio.run(server.stop_bots())
        self.assertEqual([p.terminated for p in procs], [1, 1])
        self.assertEqual([p.killed for p in procs], [0, 0])

    def test_stubborn_bot_is_killed(self):
        server = Server(make_args(bots=1))
        proc = FakeProc(stubborn=True)
        server.bot_procs = [proc]
        asyncio.run(server.stop_bots())
        self.assertEqual(proc.killed, 1)

    def test_already_dead_bot_is_not_signalled(self):
        server = Server(make_args(bots=1))
        proc = FakeProc(already_dead=True)
        server.bot_procs = [proc]
        asyncio.run(server.stop_bots())
        self.assertEqual((proc.terminated, proc.killed), (0, 0))

    def test_list_is_emptied_so_next_game_spawns_again(self):
        # --games 0 時每局都要起新的 K 個；沒清空就一局漏 K 個殭屍行程。
        server = Server(make_args(bots=2))
        server.bot_procs = [FakeProc(), FakeProc()]
        asyncio.run(server.stop_bots())
        self.assertEqual(server.bot_procs, [])


if __name__ == "__main__":
    unittest.main()
