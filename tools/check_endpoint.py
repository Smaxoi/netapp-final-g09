"""S12: check TCP reachability without joining the BC/1.0 lobby.

Run this on a machine outside the server's network to collect external evidence.
A successful TCP connection alone does not verify the BC/1.0 protocol.
"""

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import socket
import time


def _port(value):
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("port must be an integer") from error
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return number


def _seconds(value):
    try:
        number = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("timeout must be a number") from error
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("timeout must be positive and finite")
    return number


def check_endpoint(host: str, port: int, timeout: float = 5.0) -> dict:
    """Connect and immediately close, without sending HELLO or other messages."""
    result = {
        "check": "tcp_connect",
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "host": host,
        "port": port,
        "ok": False,
    }
    started = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout) as conn:
            peer = conn.getpeername()
            result["peer"] = {"host": peer[0], "port": peer[1]}
            result["ok"] = True
    except OSError as error:
        result["error"] = {"type": type(error).__name__, "message": str(error)}
    result["elapsed_seconds"] = round(time.monotonic() - started, 6)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=_port, default=5040)
    parser.add_argument("--timeout", type=_seconds, default=5.0)
    parser.add_argument("--output", type=Path,
                        help="save JSON evidence to a new file (never overwrites)")
    args = parser.parse_args(argv)
    result = check_endpoint(args.host, args.port, args.timeout)
    # ASCII escapes also make redirected Windows consoles safe.
    payload = json.dumps(result, ensure_ascii=True, indent=2) + "\n"
    if args.output is not None:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf-8") as output:
                output.write(payload)
        except OSError as error:
            parser.exit(2, f"check_endpoint: cannot save evidence: {error}\n")
    print(payload, end="")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
