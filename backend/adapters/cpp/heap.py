import collections
import itertools
import struct

import gdb

from values import (MAX_DEPTH, TEMPLATE, UNREADABLE, add, address, encode, item, number, row, type_name,
                    unpack_format, user_type)

MAX_ITEMS = 100  # per container read item by item; at 1,000 a map through the printers took 13.5 s per 1,000 steps
SPARSE_MIN = 64  # longer arrays of scalars go sparse (§19.9.1)
WINDOW = 1000  # cells a window-only sequence keeps (§11 items per container)
MAX_ARRAY_BYTES = 4 << 20  # whole reads per array, else window only (§19.9.1)
MAX_READ_BYTES = 16 << 20  # whole reads per step (§19.9.1)
MAX_SUMMARY = 200  # opaque text, as python cuts repr (§10.3)


def new_snap():
    return {"heap": {}, "todo": collections.deque(), "arrays": [], "ptrs": [], "read": 0, "spans": {}}


def fill(snap):
    heap, todo = snap["heap"], snap["todo"]
    while todo:
        key, value, depth = todo.popleft()
        try:
            heap[key] = heap_object(key, value, snap, depth)
        except UNREADABLE:
            heap[key] = {"kind": "opaque", "type": type_name(value.type.unqualified()), "summary": "unreadable"}
    for out, addr, pointee in snap["ptrs"]:
        name = str(pointee.strip_typedefs().unqualified())
        for start, length, size, elem, key in snap["arrays"]:
            if elem == name and start <= addr < start + length * size and (addr - start) % size == 0:
                out["target"], out["index"] = key, (addr - start) // size
                break
    return heap


def heap_object(key, value, snap, depth):
    name = type_name(value.type.unqualified())
    t = value.type.strip_typedefs()
    if t.code == gdb.TYPE_CODE_ARRAY:
        return dict(c_array(key, value, snap, depth), type=name)
    r = row(t)
    if r:
        return dict(READERS[r.get("read", "printer")](key, value, r, snap, depth), type=name)
    if t.code not in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION) or not (t.name is None or user_type(t)):
        return {"kind": "opaque", "type": name, "summary": str(value)[:MAX_SUMMARY]}
    found = fields(value, t, snap, depth)
    count = collections.Counter(field for _, field, _ in found)
    return {"kind": "record", "type": name,
            "fields": [{"name": field if owner is None or count[field] == 1 else "%s::%s" % (owner, field), "value": v}
                       for owner, field, v in found]}


def fields(value, t, snap, depth):
    out = []
    for f in t.fields():
        # static members have no bitpos
        if f.artificial or not hasattr(f, "bitpos"):
            continue
        if f.is_base_class and user_type(f.type) or f.name is None:
            inner = value.cast(f.type) if f.is_base_class else value[f]
            out += [(owner or f.type.name, field, v) for owner, field, v in fields(inner, f.type.strip_typedefs(), snap, depth)]
        elif f.is_base_class:
            out.append((None, type_name(f.type), encode(value.cast(f.type), snap, depth)))
        else:
            out.append((None, f.name, encode(value[f], snap, depth)))
    return out


def checked_length(n):
    # a dangling or uninitialised container reads garbage
    if not 0 <= n < 1 << 32:
        raise ValueError("length %d" % n)
    return n


def sequence(items, length, start=0):
    obj = {"kind": "sequence", "length": length, "items": items, "truncated": len(items) < length}
    if len(items) < length:
        obj["window"] = {"start": start, "count": len(items)}
    return obj


def window(span, length, most):
    start, count = span or (0, most)
    start = min(start, length)
    return start, min(count, most, length - start)


def contiguous(base, addr, elem, length, head, span, snap, depth):
    t = elem.strip_typedefs()
    if addr is not None:
        head = dict(head, buffer=(addr, t.sizeof))
    if addr is not None and length > SPARSE_MIN and unpack_format(t):
        size = t.sizeof
        whole = length * size <= MAX_ARRAY_BYTES and snap["read"] + length * size <= MAX_READ_BYTES
        start, n = (0, length) if whole else window(span, length, WINDOW)
        snap["read"] += n * size
        # one read per array per step, diffed when the step is sent: 200k ints 0.1 ms (S6)
        raw = gdb.selected_inferior().read_memory(addr + start * size, n * size).tobytes()
        return dict(head, kind="sequence", length=length, read=(t, raw, start, span))
    start, n = (0, length) if length <= MAX_ITEMS else window(span, length, MAX_ITEMS)
    items = scalars(None if addr is None else addr + start * t.sizeof, elem, n) if n else []
    if items is None:
        items = [item(base[i], snap, depth) for i in range(start, start + n)]
    return dict(sequence(items, length, start), **head)


def c_array(key, value, snap, depth):
    t = value.type.strip_typedefs()
    lo, hi = t.range()
    length = hi - lo + 1
    elem = t.target()
    addr = address(value)
    if addr is not None:
        e = elem.strip_typedefs()
        snap["arrays"].append((addr, length, e.sizeof, str(e.unqualified()), key))
    return contiguous(value, addr, elem, length, {"fixed": True}, snap["spans"].get(key), snap, depth)


def scalars(addr, elem, n):
    t = elem.strip_typedefs()
    fmt = unpack_format(t)
    if fmt is None or addr is None:
        return None
    # one read per array, not one gdb.Value per item: 100 ints 0.13 ms => 0.02 ms
    raw = gdb.selected_inferior().read_memory(addr, n * t.sizeof)
    return [number(t, x) for x in struct.unpack("=%d%s" % (n, fmt), raw)]


def bits(addr, n):
    raw = gdb.selected_inferior().read_memory(addr, (n + 7) // 8).tobytes() if n else b""
    # little-endian words: bit i is in byte i // 8
    return [{"t": "bool", "v": "true" if raw[i // 8] >> i % 8 & 1 else "false"} for i in range(n)]


def printer(key, value, r, snap, depth):
    length = value
    for field in r["length"].split("."):
        length = length[field]
    return children(value, r, checked_length(int(length)), snap, depth)


def children(value, r, length, snap, depth):
    n = min(length, MAX_ITEMS)
    kids = gdb.default_visualizer(value).children()
    if r["kind"] == "mapping":
        got = [c for _, c in itertools.islice(kids, 2 * n)]
        entries = [{"key": item(k, snap, depth), "value": item(v, snap, depth)} for k, v in zip(got[::2], got[1::2])]
        return {"kind": "mapping", "length": length, "entries": entries, "ordered": r["ordered"],
                "truncated": len(entries) < length}
    items = [item(c, snap, depth) for _, c in itertools.islice(kids, n)]
    if r["kind"] == "set":
        return {"kind": "set", "length": length, "items": items, "ordered": r["ordered"], "truncated": len(items) < length}
    return sequence(items, length)


def std_deque(key, value, r, snap, depth):
    start, finish = value["_M_impl"]["_M_start"], value["_M_impl"]["_M_finish"]
    per = max(512 // value.type.strip_typedefs().template_argument(0).sizeof, 1)
    length = (per * int(finish["_M_node"] - start["_M_node"] - 1) + int(start["_M_last"] - start["_M_cur"])
              + int(finish["_M_cur"] - finish["_M_first"]))
    return children(value, r, checked_length(length), snap, depth)


def std_vector(key, value, r, snap, depth):
    impl = value["_M_impl"]
    elem = value.type.strip_typedefs().template_argument(0)
    if elem.strip_typedefs().code == gdb.TYPE_CODE_BOOL:
        start, finish = impl["_M_start"]["_M_p"], impl["_M_finish"]["_M_p"]
        word = 8 * start.dereference().type.sizeof
        length = checked_length(word * int(finish - start) + int(impl["_M_finish"]["_M_offset"]))
        obj = sequence(bits(int(start), min(length, MAX_ITEMS)), length)
        obj["meta"] = {"capacity": word * int(impl["_M_end_of_storage"] - start)}
        return obj
    start = impl["_M_start"]
    head = {"meta": {"capacity": int(impl["_M_end_of_storage"] - start)}}
    length = checked_length(int(impl["_M_finish"] - start))
    return contiguous(start, int(start), elem, length, head, snap["spans"].get(key), snap, depth)


def std_array(key, value, r, snap, depth):
    # array<T, 0> holds an empty struct, not a T[0]
    if int(value.type.strip_typedefs().template_argument(1)) == 0:
        return dict(sequence([], 0), fixed=True)
    return c_array(key, value["_M_elems"], snap, depth)


def std_bitset(key, value, r, snap, depth):
    length = int(value.type.strip_typedefs().template_argument(0))
    # bitset<0> has no _M_w
    items = bits(int(value["_M_w"].address), min(length, MAX_ITEMS)) if length else []
    return dict(sequence(items, length), fixed=True)


def std_adapter(key, value, r, snap, depth):
    obj = heap_object(key, value["c"], snap, depth)
    obj["meta"] = {"adapter": TEMPLATE.match(value.type.strip_typedefs().tag).group(1)}
    return obj


def std_pair(key, value, r, snap, depth):
    return {"kind": "record", "fields": [{"name": f, "value": encode(value[f], snap, depth)} for f in ("first", "second")]}


def std_tuple(key, value, r, snap, depth):
    kids = gdb.default_visualizer(value).children()
    return {"kind": "record", "fields": [{"name": str(i), "value": encode(c, snap, depth)} for i, (_, c) in enumerate(kids)]}

READERS = {"printer": printer, "deque": std_deque, "vector": std_vector, "array": std_array, "bitset": std_bitset,
           "adapter": std_adapter, "pair": std_pair, "tuple": std_tuple}
