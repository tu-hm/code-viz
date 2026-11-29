from __future__ import annotations

import bisect
import io
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from wire import StdinPos

PATH = "/work/stdin"

stream: io.StringIO
text = ""
size = 0
consumed = 0
token_ends: list[int] = []


def load() -> io.StringIO:
    global stream, text, size, token_ends
    try:
        with open(PATH, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        raw = b""
    text = raw.decode("utf-8", "surrogateescape")
    size = len(raw)
    token_ends = [m.end() for m in re.finditer(rb"\S+", raw)]
    stream = io.StringIO(text)
    return stream


def pos() -> StdinPos:
    global consumed
    # exit() and quit() close sys.stdin before raising SystemExit
    if not stream.closed:
        consumed = stream.tell()
    n = consumed if len(text) == size else len(text[:consumed].encode("utf-8", "surrogateescape"))
    return {"bytes": n, "token": bisect.bisect_right(token_ends, n), "inferred": False}
