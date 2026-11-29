import array
import json
import math
import os
import re

import gdb

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "typemap.json")) as f:
    TYPEMAP = json.load(f)

SOURCE = "main.cpp"
MAX_STR = 1000  # per string (§11); a std::string counts bytes
MAX_OBJECTS = 500  # heap objects per step (§11)
PAGE = 4096
MAX_DEPTH = 32  # pointer hops from a local or global (§11 maxPointerDepth)
CHARS = ("char", "signed char", "unsigned char")
INT_FORMATS = {1: "b", 2: "h", 4: "i", 8: "q"}
FLOAT_FORMATS = {4: "f", 8: "d"}
# libstdc++ printers raise these on garbage memory, such as a dangling std::string
UNREADABLE = (gdb.error, OverflowError, ValueError)
# _GLIBCXX_DEBUG containers live in std::__debug, list and string in std::__cxx11
TEMPLATE = re.compile(r"std::(?:(?:__debug|__cxx11|__cxx1998)::)*(\w+)(?:<.*>)?$")
STRING = "std::basic_string<char, std::char_traits<char>, std::allocator<char> >"
temps = itertools.count()
user_types = {}
type_names = {}
capture = {}  # variable name => (first index, count) to record of a sequence too long to record whole (FR-11)


def ours(symtab):
    return symtab is not None and os.path.basename(symtab.filename) == SOURCE


def string(s):
    # gdb 14 doesn't export gdb.LazyString
    if type(s).__name__ != "LazyString":
        return {"t": "str", "v": str(s)}
    raw = gdb.selected_inferior().read_memory(s.address, min(s.length, MAX_STR) * s.type.target().sizeof)
    out = {"t": "str", "v": raw.tobytes().decode("utf-8", "replace")}
    if s.length > MAX_STR:
        out["len"], out["truncated"] = s.length, True
    return out


def float_text(x, size):
    if size == 4 and math.isfinite(x):
        for digits in range(1, 10):
            short = float("%.*g" % (digits, x))
            if array.array("f", [short])[0] == x:
                return repr(short)
    return repr(x)


def number(t, x):
    if t.code == gdb.TYPE_CODE_BOOL:
        return {"t": "bool", "v": "true" if x else "false"}
    if t.code == gdb.TYPE_CODE_FLT:
        return {"t": "float", "v": float_text(x, t.sizeof)}
    if t.name in CHARS:
        return {"t": "char", "v": chr(x % 256), "code": x}
    return {"t": "int", "v": str(x)}


def scalar(value, t):
    if t.code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_CHAR, gdb.TYPE_CODE_BOOL) and t.sizeof > 8:
        # gdb 14 int() refuses __int128; its text is exact
        return {"t": "int", "v": str(value)}
    if t.code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_CHAR, gdb.TYPE_CODE_BOOL):
        return number(t, int(value))
    if t.code == gdb.TYPE_CODE_FLT and t.sizeof <= 8:
        return number(t, float(value))
    if t.code == gdb.TYPE_CODE_FLT:
        # float() rounds long double to double; gdb's text keeps every digit
        return {"t": "float", "v": str(value)}
    if t.code == gdb.TYPE_CODE_ENUM:
        return {"t": "int", "v": str(value)}
    return None


def unpack_format(t):
    if t.code == gdb.TYPE_CODE_FLT:
        return FLOAT_FORMATS.get(t.sizeof)
    if t.code not in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_CHAR, gdb.TYPE_CODE_BOOL) or t.sizeof not in INT_FORMATS:
        return None
    if t.is_signed:
        return INT_FORMATS[t.sizeof]
    return INT_FORMATS[t.sizeof].upper()


def type_name(t):
    key = str(t)
    # whatis on a VLA reads its bound outside the frame: int [281474976709841]
    if "std::" not in key:
        return key
    if key not in type_names:
        # gdb applies libstdc++'s type printers in whatis only: std::vector<int>, not std::vector<int, std::allocator<int> >
        gdb.set_convenience_variable("viz", gdb.Value(0).cast(t.pointer()))
        text = gdb.execute("whatis *$viz", to_string=True).removeprefix("type = ").rstrip("\n")
        # ...but not to template arguments: std::vector<std::__cxx11::basic_string<char, ...> >
        for inner, short in (("std::__debug::", "std::"), ("std::__cxx11::", "std::"), (STRING, "std::string"), (" >", ">")):
            text = text.replace(inner, short)
        type_names[key] = text
    return type_names[key]


def encode(value, snap, depth):
    out = item(value, snap, depth)
    out["type"] = type_name(value.type)
    return out


def item(value, snap, depth):
    try:
        return convert(value, snap, depth)
    except UNREADABLE:
        return {"t": "unavailable", "reason": "unreadable"}


def convert(value, snap, depth):
    if value.is_optimized_out:
        return {"t": "unavailable", "reason": "optimized_out"}
    t = value.type.strip_typedefs()
    if t.code in (gdb.TYPE_CODE_REF, gdb.TYPE_CODE_RVALUE_REF):
        return convert(value.referenced_value(), snap, depth)
    if t.code != gdb.TYPE_CODE_PTR:
        return scalar(value, t) or reference(value, snap, depth)
    pointee = t.target()
    if pointee == pointee.const() and pointee.strip_typedefs().unqualified().name == "char" and int(value) != 0:
        return c_string(int(value)) or pointer(value, pointee, snap, depth)
    return pointer(value, pointee, snap, depth)


def c_string(addr):
    raw = b""
    # reads end on page boundaries: a short literal at the end of a mapping is readable
    while b"\0" not in raw and len(raw) <= MAX_STR:
        at = addr + len(raw)
        try:
            raw += gdb.selected_inferior().read_memory(at, min(MAX_STR + 1 - len(raw), PAGE - at % PAGE)).tobytes()
        except gdb.MemoryError:
            return None
    text = raw.split(b"\0", 1)[0]
    out = {"t": "str", "v": text[:MAX_STR].decode("utf-8", "replace")}
    if len(text) > MAX_STR:
        out["truncated"] = True
    return out


def user_type(t):
    t = t.strip_typedefs()
    if t.code not in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION) or t.name is None:
        return False
    if t.name not in user_types:
        sym = gdb.lookup_symbol(t.name, domain=gdb.SYMBOL_STRUCT_DOMAIN)[0]
        user_types[t.name] = sym is not None and ours(sym.symtab)
    return user_types[t.name]


def pointer(value, pointee, snap, depth):
    addr = int(value)
    out = {"t": "ptr", "addr": hex(addr)}
    if addr == 0 or depth == MAX_DEPTH:
        return out
    if not user_type(pointee):
        snap["ptrs"].append((out, addr, pointee))
        return out
    target = value.dereference()
    try:
        target.fetch_lazy()
    except gdb.MemoryError:
        return out
    key = add(target, snap, depth + 1)
    if key is not None:
        out["target"] = key
    return out


def reference(value, snap, depth):
    if row(value.type).get("kind") == "str":
        return string(gdb.default_visualizer(value).to_string())
    key = add(value, snap, depth)
    if key is None:
        return {"t": "unavailable", "reason": "object_limit"}
    return {"t": "ref", "id": key}


def row(t):
    m = TEMPLATE.match(t.strip_typedefs().tag or "")
    return TYPEMAP.get("std::" + m.group(1), {}) if m else {}


def address(value):
    # gdb 14 mallocs in the inferior for .address of an array outside memory; an element's .address doesn't
    while value.type.strip_typedefs().code == gdb.TYPE_CODE_ARRAY:
        value = value[0]
    return None if value.address is None else int(value.address)


def add(value, snap, depth):
    addr = address(value)
    where = "tmp%d" % next(temps) if addr is None else hex(addr)
    key = "%s:%s" % (where, value.type.strip_typedefs().unqualified())
    heap = snap["heap"]
    if key not in heap:
        if len(heap) == MAX_OBJECTS:
            return None
        heap[key] = None
        snap["todo"].append((key, value, depth))
    return key


def local(name, value):
    out = {"name": name, "value": value}
    if name.startswith("__"):
        out["internal"] = True
    return out


def variable(sym, frame, snap):
    try:
        value = sym.value() if frame is None else sym.value(frame)
    except UNREADABLE:
        return {"t": "unavailable", "reason": "unreadable", "type": type_name(sym.type)}
    out = encode(value, snap, 0)
    if sym.name in capture and out["t"] == "ref":
        snap["spans"][out["id"]] = capture[sym.name]
    return out
