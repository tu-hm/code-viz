import re

import gdb

from heap import fill, new_snap
from values import local, ours, type_name, variable

MAX_FRAMES = 100  # innermost, besides the globals frame; the core keeps the same (§11)


def step(event, line, prev_line, stack, heap, error=None):
    return {"type": "step", "event": event, "line": line, "prevLine": prev_line, "stack": stack, "heap": heap,
            "error": error}


def snapshot(event, line, prev_line, calls, globals_, again=False):
    snap = new_snap()
    stack = stack_of(calls, globals_, snap, line, again)
    return step(event, line, prev_line, stack, fill(snap))


def stack_of(calls, globals_, snap, line, again=None):
    stack = []
    if globals_:
        stack.append({"id": "globals", "name": "Globals", "kind": "global", "line": line,
                      "locals": [local(s.name, variable(s, None, snap)) for s in globals_], "returnValue": None})
    shown = calls[-MAX_FRAMES:]
    for call in shown:
        frame = call["frame"]
        if again is None or call is not shown[-1]:
            frame_line, frame_again = frame.find_sal().line, False
        else:
            frame_line, frame_again = line, again
        stack.append({"id": str(call["id"]), "name": call["name"], "kind": call["kind"], "line": frame_line,
                      "locals": local_values(frame, frame_line, snap, call["scope"], frame_again),
                      "returnValue": None})
    return stack


def local_values(frame, line, snap, scope, again):
    blocks = []
    block = frame.block()
    while block is not None:
        blocks.append(block)
        if block.function is not None:
            break
        block = block.superblock

    keys = [(b.start, b.end) for b in blocks]
    if scope["line"] is not None and (scope["line"] != line or again):
        for k in scope["live"]:
            scope["ran"][k].add(scope["line"])
    for k in keys:
        if k not in scope["live"]:
            scope["ran"][k] = set()
    scope["line"], scope["live"] = line, keys

    out = []
    for block, k in reversed(list(zip(blocks, keys))):
        # gdb lists a function's own block in declaration order, nested blocks in hash order
        syms = block if block.function is not None else sorted(block, key=lambda s: (s.line, s.name))
        for sym in syms:
            if not (sym.is_variable or sym.is_argument) or (not sym.is_argument and sym.line > line):
                continue
            if not sym.is_argument and sym.line == line and line not in scope["ran"][k]:
                value = {"t": "uninit", "type": type_name(sym.type)}
            else:
                value = variable(sym, frame, snap)
            out.append(local(sym.name, value))
    return out


def global_symbols(symtab):
    syms = [s for block in (symtab.global_block(), symtab.static_block()) for s in block
            if s.is_variable and ours(s.symtab)]
    return sorted(syms, key=lambda s: (s.line, s.name))


def frame_kind(frame):
    block = frame.block()
    while block.function is None:
        block = block.superblock
    args = [s.name for s in block if s.is_argument]
    # gcc names a lambda's object parameter __closure
    if "__closure" in args:
        return "lambda"
    if "this" in args:
        return "method"
    return "function"


def frame_name(frame, kind):
    if kind == "lambda":
        return "<lambda>"
    # gdb 14 keeps the parameter list of an abi-tagged name: make_str[abi:cxx11](int)
    return frame.name().split("[abi:")[0]


def result_in_memory(frame, returns):
    arch = frame.architecture()
    if arch.name() != "aarch64" or returns.strip_typedefs().code not in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
        return False
    # aapcs64 result address in x8 isn't kept, gdb 14 reads x8 at return; gcc -O0 saves it iff result in memory
    start = int(frame.function().value().address)
    prologue = arch.disassemble(start, gdb.find_pc_line(start).last)
    return any(re.search(r"\bx8\b", insn["asm"]) for insn in prologue)


def result_address(frame, returns):
    return int(frame.read_register("x8")) if result_in_memory(frame, returns) else None
