"""人類與 AI 客戶端共用的 JSON Lines 日誌。"""

import json
import os
import time
import uuid


class ClientJSONLLogger:
    """每個連線各自寫入客戶端目錄，避免與 server 日誌混用。"""

    def __init__(self, log_dir: str = "client-logs", peer: str = "server", *, prefix: str = ""):
        self.log_dir = os.fspath(log_dir)
        if os.path.abspath(self.log_dir) == os.path.abspath("logs"):
            raise ValueError("客戶端日誌不得寫入 server 的 logs 目錄")
        self.peer = peer
        os.makedirs(self.log_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.path = os.path.join(self.log_dir, f"{prefix}{stamp}-{uuid.uuid4().hex[:12]}.jsonl")
        self.file = open(self.path, "w", encoding="utf-8")

    def log(self, direction: str, msg: dict, peer: str | None = None) -> None:
        if direction not in {"send", "recv"}:
            raise ValueError("direction 必須是 send 或 recv")
        record = {"ts": round(time.time(), 3), "dir": direction,
                  "peer": peer or self.peer, "msg": msg}
        self.file.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.file.flush()

    def log_raw(self, direction: str, text: str, peer: str | None = None) -> None:
        self.log(direction, {"raw": text}, peer)

    def close(self) -> None:
        if not self.file.closed:
            self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
