# -*- coding: utf-8 -*-
"""C17：本組 AI 對課程參考 AI 的 N 局實驗。

每局重新啟動參考實作的伺服器（它自己 random.shuffle 輪轉順序），
由它用內建 AI 當 BOT-1，本組的 `bc.py ai` 以外部玩家身分連入。
局末從伺服器日誌取 GAME_START（辨識雙方 player_id 與先後手）與
GAME_OVER（名次、回合數）。
"""
import argparse, json, os, socket, subprocess, sys, time

ap = argparse.ArgumentParser()
ap.add_argument("--games", type=int, default=100)
ap.add_argument("--ref", required=True)
ap.add_argument("--ours", required=True)
ap.add_argument("--port0", type=int, default=5901)
ap.add_argument("--log-dir", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--guess-timeout", default="10")
ap.add_argument("--feedback-timeout", default="10")
ap.add_argument("--commit-timeout", default="10")
ap.add_argument("--reveal-timeout", default="5")
ap.add_argument("--max-turns", default="60")
a = ap.parse_args()

env = dict(os.environ, PYTHONIOENCODING="utf-8")
OUR_NAME, OUR_TEAM = "G07-AI", "G07"
os.makedirs(a.log_dir, exist_ok=True)


def listening(port, limit=20.0):
    end = time.time() + limit
    while time.time() < end:
        with socket.socket() as s:
            s.settimeout(0.4)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.2)
    return False


def newest_log(d, seen):
    files = {f for f in os.listdir(d) if f.endswith(".jsonl")} - seen
    return os.path.join(d, max(files)) if files else None


def read_game(path):
    start = over = None
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                msg = json.loads(line).get("msg", {})
            except ValueError:
                continue
            kind = msg.get("type")
            if kind == "GAME_START" and start is None:
                start = msg
            elif kind == "GAME_OVER":
                over = msg
    return start, over


rows, seen = [], set()
for i in range(a.games):
    port = a.port0 + (i % 80)
    srv = subprocess.Popen(
        [sys.executable, "-X", "utf8", a.ref, "server", "--host", "127.0.0.1",
         "--port", str(port), "--players", "2", "--bots", "1", "--games", "1",
         "--log-dir", a.log_dir, "--guess-timeout", a.guess_timeout,
         "--feedback-timeout", a.feedback_timeout, "--commit-timeout", a.commit_timeout,
         "--reveal-timeout", a.reveal_timeout, "--max-turns", a.max_turns],
        cwd=os.path.dirname(a.ref) or ".", env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = listening(port)
    ai = None
    if ok:
        ai = subprocess.Popen(
            [sys.executable, "-X", "utf8", "bc.py", "ai", "--host", "127.0.0.1",
             "--port", str(port), "--name", OUR_NAME, "--team", OUR_TEAM, "--quiet"],
            cwd=a.ours, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for proc in (p for p in (srv, ai) if p):
        try:
            proc.wait(timeout=240)
        except subprocess.TimeoutExpired:
            proc.kill()
            ok = False
    path = newest_log(a.log_dir, seen)
    row = {"game": i + 1, "port": port, "log": os.path.basename(path) if path else None}
    if path:
        seen.add(os.path.basename(path))
        start, over = read_game(path)
        if start and over:
            ours = next((p["id"] for p in start["players"]
                         if p["name"] == OUR_NAME and p["team"] == OUR_TEAM), None)
            ranks = {r["player"]: r["rank"] for r in over["ranking"]}
            firsts = [p for p, r in ranks.items() if r == 1]
            row.update(game_id=over["game_id"], reason=over["reason"], turns=over["turns"],
                       order=start["order"], ours=ours,
                       first_mover=(start["order"][0] == ours),
                       rank=ranks.get(ours),
                       score=(1.0 / len(firsts)) if ours in firsts else 0.0,
                       status=next((r["status"] for r in over["ranking"]
                                    if r["player"] == ours), None))
        else:
            row["error"] = "no GAME_START/GAME_OVER"
    else:
        row["error"] = "no log" if ok else "server/ai failed"
    rows.append(row)
    print(json.dumps(row, ensure_ascii=False), flush=True)

with open(a.out, "w", encoding="utf-8") as fh:
    json.dump(rows, fh, ensure_ascii=False, indent=1)
print("WROTE", a.out)
