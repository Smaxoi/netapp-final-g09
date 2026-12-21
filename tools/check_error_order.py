"""§13 錯誤碼與檢查順序的黑箱檢查器。

規範 §13 規定「同一則訊息可能同時觸犯多個錯誤，伺服器必須依下列順序檢查，
只回應第一個符合的錯誤碼，讓測試結果具有唯一性」。這支程式每一題都**故意
同時觸犯兩個以上的錯誤**，看伺服器回哪一個——只犯一個錯的訊息測不出順序。

全程只透過 TCP 送 JSON Lines，不 import 伺服器的任何模組，所以也可以指向
別組的伺服器：

    python -X utf8 tools/check_error_order.py                 # 自動起本組伺服器
    python -X utf8 tools/check_error_order.py --host 1.2.3.4 --port 5040 --no-spawn

回傳碼 0 表示全部相符。
"""

import argparse
import asyncio
import hashlib
import json
import sys

PASS = FAIL = 0


def commit_of(secret: str, salt: str) -> str:
    return hashlib.sha256((secret + salt).encode()).hexdigest()


def score(secret: str, guess: str) -> tuple[int, int]:
    a = sum(s == g for s, g in zip(secret, guess))
    return a, len(set(secret) & set(guess)) - a


async def recv(r):
    return json.loads(await asyncio.wait_for(r.readline(), 10))


async def send(w, msg):
    w.write((json.dumps(msg) + "\n").encode())
    await w.drain()


async def until(r, kind):
    while True:
        msg = await recv(r)
        if msg["type"] == kind:
            return msg


async def hello(host, port, name):
    r, w = await asyncio.open_connection(host, port)
    await send(w, {"type": "HELLO", "protocol": "BC/1.0", "name": name,
                   "team": "G07", "kind": "human"})
    return r, w, (await recv(r))["player_id"]


def check(label, got, want):
    global PASS, FAIL
    good = got == want
    PASS, FAIL = PASS + good, FAIL + (not good)
    print("  %s %-38s 回 %-24s 應為 %s"
          % ("OK " if good else "NG ", label, got, want))


async def spawn(port, players):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-X", "utf8", "bc.py", "server",
        "--players", str(players), "--port", str(port),
        "--commit-timeout", "60", "--guess-timeout", "60",
        "--feedback-timeout", "60",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    await asyncio.sleep(1.5)
    return proc


async def handshake_checks(host, port):
    """§12.1-2、§12.1-3：握手前後的錯誤。"""
    r, w = await asyncio.open_connection(host, port)
    await send(w, {"type": "HELLO", "protocol": "BC/2.0", "name": "",
                   "team": "G07", "kind": "human"})
    # 版本與值同時錯；§12.1-3 的順序是版本先於值
    check("HELLO 版本錯+值錯", (await recv(r))["code"], "VERSION_UNSUPPORTED")
    w.close()

    r, w = await asyncio.open_connection(host, port)
    await send(w, {"type": "PING"})
    msg = await recv(r)
    # §12.1-2：握手前的 PING／BYE／未知類型一律 UNEXPECTED 並斷線
    check("握手前送 PING", (msg["code"], msg["fatal"]), ("UNEXPECTED", True))
    w.close()


async def order_checks(host, port):
    """§13 第 1–5 條的檢查順序，三人局。"""
    secrets = {"甲": "0275", "乙": "1836", "丙": "4901"}
    conns = {n: await hello(host, port, n) for n in secrets}
    by_pid = {pid: (n, r, w) for n, (r, w, pid) in conns.items()}

    one = conns["甲"]
    # COMMIT：階段對、值不合法 -> INVALID_VALUE
    await until(one[0], "GAME_START")
    for n in ("乙", "丙"):
        await until(conns[n][0], "GAME_START")
    await send(one[1], {"type": "COMMIT", "commit": "xyz"})
    check("COMMIT 值不合法", (await until(one[0], "ERROR"))["code"], "INVALID_VALUE")

    # 還在 COMMIT 階段就送 GUESS，而且 turn_id 也錯 -> 階段優先
    await send(one[1], {"type": "GUESS", "turn_id": 99, "guess": "0123"})
    check("COMMIT 階段送 GUESS+turn_id錯",
          (await until(one[0], "ERROR"))["code"], "UNEXPECTED")

    for n, (r, w, _) in conns.items():
        await send(w, {"type": "COMMIT", "commit": commit_of(secrets[n], "a" * 32)})
    turn = await until(one[0], "TURN")
    for n in ("乙", "丙"):
        await until(conns[n][0], "TURN")
    tid = turn["turn_id"]
    gname, gr, gw = by_pid[turn["guesser"]]
    oname, orr, ow = next(v for k, v in by_pid.items() if k != turn["guesser"])

    # GUESS：turn_id 錯 + 非喊數者 -> STALE_TURN 先
    await send(ow, {"type": "GUESS", "turn_id": 99, "guess": "0123"})
    check("GUESS turn_id錯+非喊數者", (await until(orr, "ERROR"))["code"], "STALE_TURN")

    # GUESS：非喊數者 + 值不合法 -> NOT_YOUR_TURN 先
    await send(ow, {"type": "GUESS", "turn_id": tid, "guess": "1111"})
    check("GUESS 非喊數者+值不合法", (await until(orr, "ERROR"))["code"], "NOT_YOUR_TURN")

    # GUESS：是喊數者但數字重複 -> INVALID_VALUE
    await send(gw, {"type": "GUESS", "turn_id": tid, "guess": "1123"})
    check("GUESS 數字重複", (await until(gr, "ERROR"))["code"], "INVALID_VALUE")

    await send(gw, {"type": "GUESS", "turn_id": tid, "guess": "0123"})
    gm = await until(gr, "GUESS_MADE")
    for n, (r, w, _) in conns.items():
        if r is not gr:
            await until(r, "GUESS_MADE")

    # GUESS：窗已關 + 值不合法 -> UNEXPECTED 先
    await send(gw, {"type": "GUESS", "turn_id": tid, "guess": "1111"})
    check("GUESS 已喊過+值不合法", (await until(gr, "ERROR"))["code"], "UNEXPECTED")

    # FEEDBACK：喊數者不是回報者 + 3A1B -> UNEXPECTED 先
    await send(gw, {"type": "FEEDBACK", "turn_id": tid, "a": 3, "b": 1})
    check("FEEDBACK 非回報者+3A1B", (await until(gr, "ERROR"))["code"], "UNEXPECTED")

    rname, rr, rw = by_pid[gm["responders"][0]]
    # FEEDBACK：是回報者但 3A1B -> INVALID_VALUE
    await send(rw, {"type": "FEEDBACK", "turn_id": tid, "a": 3, "b": 1})
    check("FEEDBACK 3A1B", (await until(rr, "ERROR"))["code"], "INVALID_VALUE")

    # FEEDBACK：合法回報後重送 + 3A1B -> DUPLICATE 先
    # 另一位回報者還沒回報，回合仍停在 tid，才測得到 DUPLICATE 而不是 STALE_TURN
    a, b = score(secrets[rname], "0123")
    await send(rw, {"type": "FEEDBACK", "turn_id": tid, "a": a, "b": b})
    await asyncio.sleep(0.4)
    await send(rw, {"type": "FEEDBACK", "turn_id": tid, "a": 3, "b": 1})
    check("FEEDBACK 重送+3A1B", (await until(rr, "ERROR"))["code"], "DUPLICATE")

    # REVEAL：不需要揭示 + 值不合法 -> UNEXPECTED 先
    await send(rw, {"type": "REVEAL", "secret": "1111", "salt": "zz"})
    check("REVEAL 不需揭示+值不合法", (await until(rr, "ERROR"))["code"], "UNEXPECTED")

    # 握手後的未知類型 -> 非致命 UNKNOWN_TYPE
    await send(rw, {"type": "NOPE"})
    msg = await until(rr, "ERROR")
    check("握手後未知類型", (msg["code"], msg["fatal"]), ("UNKNOWN_TYPE", False))

    for _, w, _ in conns.values():
        w.close()


async def error_count_checks(host, port):
    """§13 末段：第 21 次錯誤先送本次，再送致命 TOO_MANY_ERRORS 並斷線。"""
    r, w, _ = await hello(host, port, "錯誤計數")
    codes = []
    for _ in range(21):
        await send(w, {"type": "NOPE"})
        codes.append((await until(r, "ERROR"))["code"])
    check("第 1–20 次只回本次錯誤", set(codes[:20]), {"UNKNOWN_TYPE"})
    check("第 21 次先回本次錯誤", codes[20], "UNKNOWN_TYPE")
    extra = await until(r, "ERROR")
    check("隨即補送 TOO_MANY_ERRORS",
          (extra["code"], extra["fatal"]), ("TOO_MANY_ERRORS", True))
    check("送完即斷線", await r.read(), b"")
    w.close()


async def main():
    ap = argparse.ArgumentParser(description="§13 錯誤碼與檢查順序的黑箱檢查器")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5930)
    ap.add_argument("--no-spawn", action="store_true",
                    help="不自己起伺服器，直接連現成的（測別組時用）")
    args = ap.parse_args()

    if args.no_spawn:
        print("連線至 %s:%d（三人局，請先讓對方以 --players 3 開一局）"
              % (args.host, args.port))
        await handshake_checks(args.host, args.port)
        await order_checks(args.host, args.port)
        await error_count_checks(args.host, args.port)
    else:
        proc = await spawn(args.port, 3)
        try:
            await handshake_checks(args.host, args.port)
            await order_checks(args.host, args.port)
        finally:
            proc.terminate()
            await proc.wait()
        proc = await spawn(args.port + 1, 4)
        try:
            await error_count_checks(args.host, args.port + 1)
        finally:
            proc.terminate()
            await proc.wait()

    print("\n通過 %d 項，失敗 %d 項（共 %d 項）。" % (PASS, FAIL, PASS + FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
