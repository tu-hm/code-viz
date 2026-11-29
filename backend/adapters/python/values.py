from __future__ import annotations

import collections
import functools
import itertools
import sys
import types
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from collections.abc import Set as AbstractSet

    from wire import Entry, Event, Frame, HeapObject, Local, Value

SOURCE = "main.py"
MAX_ITEMS = 1000
MAX_STR = 1000
MAX_SUMMARY = 200
CO_VARARGS = 0x04
CO_VARKEYWORDS = 0x08
# functools has no public type for @cache and @lru_cache wrappers
FUNCTIONS = (types.FunctionType, types.MethodType, types.BuiltinFunctionType,
             functools._lru_cache_wrapper)  # pyright: ignore[reportPrivateUsage]
capture: dict[str, tuple[int, int]] = {}  # variable name => (first index, count) to record of a long sequence (FR-11)
windows: dict[int, tuple[int, int]] = {}  # id of a captured variable's value => its (first index, count), this step


def snapshot(frames: list[types.FrameType], call_ids: Mapping[types.FrameType, int], event: Event,
             returned: object) -> tuple[list[Frame], dict[str, HeapObject]]:
    windows.clear()
    seen: set[int] = set()
    todo: list[object] = []
    stack = [frame_object(f, call_ids[f], seen, todo) for f in frames]
    if event == "return" and stack[-1]["kind"] != "global":
        stack[-1]["returnValue"] = encode(returned, seen, todo)
    heap: dict[str, HeapObject] = {}
    while todo:
        x = todo.pop()
        heap[str(id(x))] = heap_object(x, seen, todo)
    return stack, heap


def frame_object(frame: types.FrameType, call_id: int, seen: set[int], todo: list[object]) -> Frame:
    kind = frame_kind(frame.f_code)
    locals_: list[Local] = []
    for name, value in frame.f_locals.items():
        if name in capture:
            windows[id(value)] = capture[name]
        local: Local = {"name": name, "value": encode(value, seen, todo)}
        if ((kind == "global" and name.startswith("__")) or name.startswith(".") or isinstance(value, types.ModuleType)
                or (isinstance(value, FUNCTIONS) and not defined_here(value))):
            local["internal"] = True
        locals_.append(local)
    return {"id": str(call_id), "name": frame.f_code.co_name, "kind": kind, "line": frame.f_lineno,
            "locals": locals_, "returnValue": None}


def frame_kind(code: types.CodeType) -> Literal["global", "function", "method", "lambda"]:
    if code.co_name == "<module>":
        return "global"
    if code.co_name == "<lambda>":
        return "lambda"
    parts = code.co_qualname.split(".")
    return "method" if len(parts) > 1 and parts[-2] != "<locals>" else "function"


def encode(x: object, seen: set[int], todo: list[object]) -> Value:
    if x is None:
        return {"t": "none"}
    if isinstance(x, bool):
        return {"t": "bool", "v": "True" if x else "False"}
    if isinstance(x, int):
        try:
            return {"t": "int", "v": int.__repr__(x)}
        except ValueError:
            return {"t": "unavailable", "reason": "int over %d digits" % sys.get_int_max_str_digits()}
    if isinstance(x, float):
        return {"t": "float", "v": float.__repr__(x)}
    if isinstance(x, str):
        if len(x) <= MAX_STR:
            return {"t": "str", "v": x}
        return {"t": "str", "v": x[:MAX_STR], "len": len(x), "truncated": True}
    if id(x) not in seen:
        seen.add(id(x))
        todo.append(x)
    return {"t": "ref", "id": str(id(x))}


def heap_object(x: object, seen: set[int], todo: list[object]) -> HeapObject:
    kind = type(x)
    if isinstance(x, (list, tuple, collections.deque)):
        seq = cast("Sequence[object]", x)
        start, count = (0, MAX_ITEMS) if len(seq) <= MAX_ITEMS else windows.get(id(seq), (0, MAX_ITEMS))
        start = min(start, len(seq))
        items = [encode(v, seen, todo) for v in itertools.islice(seq, start, start + min(count, MAX_ITEMS))]
        obj: HeapObject = {"kind": "sequence", "type": kind.__name__, "length": len(seq), "items": items,
                           "truncated": len(items) < len(seq)}
        if len(items) < len(seq):
            obj["window"] = {"start": start, "count": len(items)}
        if isinstance(x, tuple):
            obj["fixed"] = True
        return obj
    if isinstance(x, (set, frozenset)):
        members = cast("AbstractSet[object]", x)
        items = [encode(v, seen, todo) for v in itertools.islice(members, MAX_ITEMS)]
        return {"kind": "set", "type": kind.__name__, "length": len(members), "items": items, "ordered": False,
                "truncated": len(members) > MAX_ITEMS}
    if isinstance(x, dict):
        mapping = cast("Mapping[object, object]", x)
        entries: list[Entry] = [{"key": encode(k, seen, todo), "value": encode(v, seen, todo)}
                                for k, v in itertools.islice(mapping.items(), MAX_ITEMS)]
        return {"kind": "mapping", "type": kind.__name__, "length": len(mapping), "entries": entries, "ordered": True,
                "truncated": len(mapping) > MAX_ITEMS}
    if isinstance(x, FUNCTIONS):
        return {"kind": "function", "name": x.__name__, "signature": signature(x)}
    if isinstance(x, type):
        return {"kind": "class", "name": x.__name__}
    if kind.__module__ == "__main__":
        return {"kind": "record", "type": kind.__name__,
                "fields": [{"name": k, "value": encode(v, seen, todo)} for k, v in fields(x)]}
    return {"kind": "opaque", "type": kind.__name__, "summary": summary(x)}


def fields(x: object) -> list[tuple[str, object]]:
    out: list[tuple[str, object]] = list(getattr(x, "__dict__", {}).items())
    for cls in type(x).__mro__:
        slots = cls.__dict__.get("__slots__", ())
        if isinstance(slots, str):
            slots = [slots]
        for name in slots:
            if name not in ("__dict__", "__weakref__") and hasattr(x, name):
                out.append((name, getattr(x, name)))
    return out


def summary(x: object) -> str:
    try:
        return repr(x)[:MAX_SUMMARY]
    except Exception:
        return "<%s>" % type(x).__name__


def signature(fn: Any) -> str:
    code = code_of(fn)
    if code is None:
        return fn.__name__ + "(...)"
    n = code.co_argcount + code.co_kwonlyargcount
    names = list(code.co_varnames[:n])
    if code.co_flags & CO_VARARGS:
        names.insert(code.co_argcount, "*" + code.co_varnames[n])
        n += 1
    if code.co_flags & CO_VARKEYWORDS:
        names.append("**" + code.co_varnames[n])
    if isinstance(fn, types.MethodType):
        names = names[1:]
    return "%s(%s)" % (fn.__name__, ", ".join(names))


def code_of(fn: object) -> types.CodeType | None:
    return getattr(getattr(fn, "__wrapped__", fn), "__code__", None)


def defined_here(fn: Any) -> bool:
    code = code_of(fn)
    return code is not None and code.co_filename == SOURCE
