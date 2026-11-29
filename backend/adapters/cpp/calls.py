import itertools

import gdb

from frames import MAX_FRAMES, frame_kind, frame_name, result_address, result_in_memory, snapshot, stack_of, step
from heap import fill, new_snap
from lines import function_block
from values import encode, type_name

returning = []
call_ids = itertools.count()


class Return(gdb.FinishBreakpoint):
    def stop(self):
        returning.append(self)
        return True


def called(frame, pc, line, calls, globals_):
    kind = frame_kind(frame)
    name = frame_name(frame, kind)
    msgs = []
    prev_line = None
    if calls:
        pending = calls[-1]["pending"]
        if pending is not None and not pending["stale"] and "::~" in name:
            msgs = flush(calls[-1])
        prev_line = calls[-1]["frame"].find_sal().line
        disarm(calls[-1])
    returns = frame.function().type.target()
    call = {"id": next(call_ids), "frame": frame, "name": name, "kind": kind,
            "returns": returns, "result_at": result_address(frame, returns), "result_lost": False, "line": line, "pc": pc,
            "shown": pc, "pending": None, "finish": None, "scope": {"line": None, "live": [], "ran": {}}}
    calls.append(call)
    arm(call)
    msg = snapshot("call", line, prev_line, calls, globals_)
    msg["callId"] = call["id"]
    if len(calls) > 1:
        msg["parentCallId"] = calls[-2]["id"]
    call["seen"] = msg
    return msgs + [msg]


def joined(frame, pc, line, lines, calls, globals_):
    traced = {function_block(at).start for at in lines}
    frames, older = [], frame
    while older is not None:
        block = function_block(older.pc())
        if older.type() == gdb.NORMAL_FRAME and block is not None and block.start in traced:
            frames.append(older)
        older = older.older()
    for f in reversed(frames):
        kind = frame_kind(f)
        returns = f.function().type.target()
        calls.append({"id": next(call_ids), "frame": f, "name": frame_name(f, kind), "kind": kind, "returns": returns,
                      "result_at": None, "result_lost": result_in_memory(f, returns), "line": f.find_sal().line,
                      "pc": f.pc(), "shown": f.pc(), "pending": None, "finish": None,
                      "scope": {"line": None, "live": [], "ran": {}}})
    arm(calls[-1])
    msg = snapshot("line", line, None, calls, globals_)
    calls[-1]["line"], calls[-1]["pc"], calls[-1]["shown"] = line, pc, pc
    shown = {entry["id"]: entry for entry in msg["stack"]}
    for call in calls:
        entry = shown.get(str(call["id"]), {"id": str(call["id"]), "name": call["name"], "kind": call["kind"],
                                             "line": call["line"], "locals": [], "returnValue": None})
        call["seen"] = {"stack": [entry], "heap": msg["heap"]}
    calls[-1]["seen"] = msg
    return [msg]


def at_row(frame, pc, row, calls, globals_):
    line, closing = row
    while calls and not calls[-1]["frame"].is_valid():
        disarm(calls.pop())
    if not calls or frame != calls[-1]["frame"]:
        return called(frame, pc, line, calls, globals_)
    call = calls[-1]
    if not armed(call):
        arm(call)
    backward = pc <= call["pc"]
    due = line != call["line"] or (backward and call["shown"] <= pc)
    pending = call["pending"]
    if closing:
        if pending is None or pending["stale"]:
            msg = snapshot("line", line, call["line"], calls, globals_, line == call["line"])
            call["pending"] = {"msg": msg, "pc": pc, "due": due, "before": call["line"], "sent": False, "stale": False}
        return []
    call["pc"] = pc
    if pending is not None and line == pending["before"] and pc > pending["pc"]:
        pending["stale"] = True
        return []
    call["pending"] = None
    if backward:
        call["shown"] = 0
    if not due:
        return []
    msg = snapshot("line", line, call["line"], calls, globals_, line == call["line"])
    call["line"], call["shown"], call["seen"] = line, pc, msg
    return [msg]


def returned(call, calls, globals_):
    msgs = flush(call) if call["pending"] is not None else []
    seen = call["seen"] if call["pending"] is None else call["pending"]["msg"]
    snap = new_snap()
    stack = stack_of(calls[-(MAX_FRAMES - 1):], globals_, snap, call["line"])
    value = call["finish"].return_value
    if call["result_at"] is not None:
        value = gdb.Value(gdb.selected_inferior().read_memory(call["result_at"], call["returns"].sizeof),
                          call["returns"])
    if call["returns"].code == gdb.TYPE_CODE_VOID:
        result = None
    elif value is None or call["result_lost"]:
        result = {"t": "unavailable", "reason": "unknown_return", "type": type_name(call["returns"])}
    else:
        result = encode(value, snap, 0)
    heap = fill(snap)
    stack.append(dict(seen["stack"][-1], line=call["line"], returnValue=result))
    msg = step("return", call["line"], call["line"], stack, dict(seen["heap"], **heap))
    msg["callId"] = call["id"]
    return msgs + [msg]


def flush(call):
    pending = call["pending"]
    if pending["sent"] or not pending["due"]:
        return []
    pending["sent"] = True
    msg = pending["msg"]
    call["line"], call["pc"], call["shown"], call["seen"] = msg["line"], pending["pc"], pending["pc"], msg
    return [msg]


def armed(call):
    return call["finish"] is not None and call["finish"].is_valid()


def arm(call):
    call["finish"] = None
    frame, caller = call["frame"], call["frame"].older()
    while caller is not None and caller.type() == gdb.INLINE_FRAME:
        frame, caller = caller, caller.older()
    if caller is None:
        return
    try:
        gdb.selected_inferior().read_memory(caller.pc(), 1)
    except gdb.MemoryError:
        return
    call["finish"] = Return(frame, internal=True)


def disarm(call):
    if armed(call):
        call["finish"].delete()
    call["finish"] = None
