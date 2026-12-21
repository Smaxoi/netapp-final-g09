# -*- coding: utf-8 -*-
"""T1：本組 client 與 ai 一起連課程參考實作，跑 N 局並留存日誌。

參考實作主持（--players 3 --bots 1），它自己的內建 AI 當 BOT-1，本組的
bc.py client（人類客戶端，stdin 餵輸入）與 bc.py ai 各以外部玩家連入。
一局裡同時出現兩種本組身分，正好對上 T1 的「client + ai 對參考實作」。
"""
import argparse, itertools, json, os, socket, subprocess, sys, time

ap = argparse.ArgumentParser()
ap.add_argument("--games", type=int, default=3)
ap.add_argument("--ref", required=True)
ap.add_argument("--ours", required=True)
ap.add_argument("--port0", type=int, default=5951)
ap.add_argument("--log-dir", required=True)
ap.add_argument("--client-log-dir", required=True)
a = ap.parse_args()

env = dict(os.environ, PYTHONIOENCODING="utf-8")
for d in (a.log_dir, a.client_log_dir):
    os.makedirs(d, exist_ok=True)

GUESSES = ["0123", "4567", "8901", "2345", "6789", "0135", "2467", "8024",
           "1357", "9753", "0246", "1468", "3579", "0482", "5913"]


def listening(port, limit=20.0):
    end = time.time() + limit
    while time.time() < end:
        with socket.socket() as s:
            s.settimeout(0.4)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.2)
    return False


def ours(cmd, port, extra):
    return [sys.executable, "-X", "utf8", "bc.py", cmd, "--host", "127.0.0.1",
            "--port", str(port)] + extra


for i in range(a.games):
    port = a.port0 + i
    srv = subprocess.Popen(
        [sys.executable, "-X", "utf8", a.ref, "server", "--host", "127.0.0.1",
         "--port", str(port), "--players", "3", "--bots", "1", "--games", "1",
         "--log-dir", a.log_dir],
        cwd=os.path.dirname(a.ref) or ".", env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace")
    if not listening(port):
        print("第 %d 局：伺服器沒起來" % (i + 1)); srv.kill(); continue

    ai = subprocess.Popen(
        ours("ai", port, ["--name", "G07-AI", "--team", "G07", "--quiet"]),
        cwd=a.ours, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

    cli = subprocess.Popen(
        ours("client", port, ["--name", "G07-明山", "--team", "G07",
                              "--client-log-dir", a.client_log_dir]),
        cwd=a.ours, env=env, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace")
    # 秘密數字，之後交替送出一個喊數與一個空行（空行＝接受預填回報）
    feed = ["027%d" % (i + 1)] + list(
        itertools.chain.from_iterable((g, "") for g in GUESSES * 8))
    try:
        out, _ = cli.communicate("\n".join(feed) + "\n", timeout=300)
    except subprocess.TimeoutExpired:
        cli.kill(); out, _ = cli.communicate()
    for p in (ai, srv):
        try:
            p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill()
    print("第 %d 局：client rc=%s ai rc=%s server rc=%s" % (i + 1, cli.returncode,
                                                           ai.returncode, srv.returncode))
    tail = [l for l in (out or "").splitlines() if l.strip()][-3:]
    for l in tail:
        print("     ", l)
