from __future__ import annotations

import io
import json
import os
from typing import TYPE_CHECKING, Literal, NoReturn

if TYPE_CHECKING:
    from wire import Message

OUT_CHUNK = 1 << 14  # chars; at most 64 KiB as utf-8

wire: io.TextIOWrapper


def connect() -> None:
    global wire
    wire = open(int(os.environ["VIZ_PROTOCOL_FD"]), "w", encoding="utf-8", buffering=1)


def send(msg: Message) -> None:
    wire.write(json.dumps(msg, separators=(",", ":")) + "\n")


class Writer(io.TextIOBase):
    def __init__(self, stream: Literal["stdout", "stderr"]) -> None:
        self.stream: Literal["stdout", "stderr"] = stream

    def write(self, s: object) -> int:
        if not isinstance(s, str):
            raise TypeError("write() argument must be str, not %s" % type(s).__name__)
        for i in range(0, len(s), OUT_CHUNK):
            send({"type": "out", "stream": self.stream, "data": s[i:i + OUT_CHUNK]})
        return len(s)


def crash(e: BaseException) -> NoReturn:
    send({"type": "log", "level": "error", "message": "%s: %s" % (type(e).__name__, str(e)[:200])})
    send({"type": "exit", "kind": "internal_error", "code": None, "signal": None, "message": None})
    os._exit(0)
