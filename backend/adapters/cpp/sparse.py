import collections
import struct

from heap import WINDOW, window
from loads import reads, recorded_loads
from protocol import send
from values import INT_FORMATS, number, unpack_format

MAX_CELLS = 10000  # non-default cells per sparse sequence; more => window only (§19.9.1)
BLOCK = 4096
CHUNK = 64
shown = {}  # key => sparse sequence as the core holds it after the last step message


def send_step(msg):
    global shown
    now = {}
    loads = recorded_loads()
    if loads is not None:
        msg["reads"] = reads(loads, msg["heap"])
    msg["heap"] = {key: wire_object(key, obj, now) for key, obj in msg["heap"].items()}
    shown = now
    send(msg)


def wire_object(key, obj, now):
    if "buffer" in obj:
        obj = {k: v for k, v in obj.items() if k != "buffer"}
    if "read" in obj:
        out, now[key] = sparse(obj, shown.get(key))
        return out
    if "sparse" not in obj and "patch" not in obj:
        return obj
    # a return step reuses its frame's objects from an earlier step
    if key in shown:
        now[key] = shown[key]
        return {"kind": "sequence", "type": obj["type"], "length": obj["length"], "patch": {}}
    if "sparse" in obj:
        return obj
    return {"kind": "opaque", "type": obj["type"], "summary": "unavailable"}


def sparse(obj, prev):
    t, raw, first, span = obj["read"]
    head = {k: v for k, v in obj.items() if k != "read"}
    size, length = t.sizeof, obj["length"]
    pattern, real = "=" + INT_FORMATS[size], "=" + unpack_format(t)
    again = prev is not None and prev["head"] == head and len(prev["raw"]) == len(raw)
    if again:
        default, count = prev["default"], prev["count"]
        dirty = changed_cells(prev["raw"], raw, size)
        for i in dirty:
            old, new = struct.unpack_from(pattern, prev["raw"], i * size)[0], struct.unpack_from(pattern, raw, i * size)[0]
            count += (new != default) - (old != default)
        # pick the default again once per crossing: Counter over 200k ints takes 5 ms
        if count > min(MAX_CELLS, length // 2) >= prev["count"]:
            default, count = most_common(raw, size)
    else:
        default, count = most_common(raw, size)
    whole = len(raw) == length * size
    if whole and count <= MAX_CELLS:
        shows = None
    else:
        shows = window(span, length, WINDOW) if whole else (first, len(raw) // size)
    state = {"head": head, "raw": raw, "default": default, "count": count, "window": shows}
    # cells numbered from the array's start; raw holds them from first
    lo, hi = (first, first + len(raw) // size) if shows is None else (shows[0], shows[0] + shows[1])

    def cell(i):
        return number(t, struct.unpack_from(real, raw, (i - first) * size)[0])

    if again and default == prev["default"] and shows == prev["window"]:
        return {"kind": "sequence", "type": obj["type"], "length": length,
                "patch": {str(first + i): cell(first + i) for i in dirty if lo <= first + i < hi}}, state
    values = struct.unpack("=%d%s" % (len(raw) // size, INT_FORMATS[size]), raw)
    out = dict(head, sparse={"default": number(t, struct.unpack(real, struct.pack(pattern, default))[0]),
                             "items": {str(i): cell(i) for i in range(lo, hi) if values[i - first] != default}})
    if shows is not None:
        out["truncated"], out["window"] = True, {"start": shows[0], "count": shows[1]}
    return out, state


def most_common(raw, size):
    if raw.count(0) == len(raw):
        return 0, 0
    values = struct.unpack("=%d%s" % (len(raw) // size, INT_FORMATS[size]), raw)
    default = collections.Counter(values).most_common(1)[0][0]
    return default, len(values) - values.count(default)


def changed_cells(old, new, size):
    if old == new:
        return []
    n = len(new)
    blocks = [b for b in range(0, n, BLOCK) if old[b:b + BLOCK] != new[b:b + BLOCK]]
    if 2 * len(blocks) * BLOCK > n:
        # most blocks dirty (sort, fill): one unpack beats slicing every chunk, 22 ms => 6 ms at 200k ints (S6)
        fmt = "=%d%s" % (n // size, INT_FORMATS[size])
        return [i for i, (x, y) in enumerate(zip(struct.unpack(fmt, old), struct.unpack(fmt, new))) if x != y]
    out = []
    for b in blocks:
        for c in range(b, min(b + BLOCK, n), CHUNK):
            if old[c:c + CHUNK] != new[c:c + CHUNK]:
                out += [i // size for i in range(c, min(c + CHUNK, n), size) if old[i:i + size] != new[i:i + size]]
    return out
