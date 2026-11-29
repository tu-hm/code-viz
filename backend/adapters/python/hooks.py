from __future__ import annotations

import collections
import opcode
import sys
import threading
import types
from typing import TYPE_CHECKING, Any

import reads
import stdin
from explain import explain
from protocol import crash, send
from values import SOURCE, snapshot

if TYPE_CHECKING:
    from _typeshed import TraceFunction

    from wire import Event, Step, StepError

MAX_FRAMES = 100  # innermost, besides the module frame; the core keeps the same (§11)
HEADROOM = 50  # frames kept free above the user's recursion limit for the hook and the writers
RETURNS = {opcode.opmap["RETURN_VALUE"], opcode.opmap["RETURN_CONST"], opcode.opmap["YIELD_VALUE"]}
THREAD_START = threading.Thread.start.__code__
max_steps = 1000
start_lines: set[int] = set()
call_hook: TraceFunction
sent = 0
tail = False
next_call = 0
call_ids: dict[types.FrameType, int] = {}
pending: set[types.FrameType] = set()
last_lines: dict[types.FrameType, int | None] = {}
raised: dict[types.FrameType, BaseException] = {}
depths: dict[types.FrameType, int] = {}
starters: dict[threading.Thread, list[types.FrameType]] = {}
last_error: BaseException | None = None
hits: collections.Counter[int] = collections.Counter()
recursion_limit = sys.getrecursionlimit()
set_recursion_limit = sys.setrecursionlimit


def start(steps: int, lines: set[int]) -> None:
    global max_steps, start_lines, call_hook
    max_steps, start_lines = steps, lines
    call_hook = wait_call if start_lines else on_call
    reads.register()
    threading.settrace(call_hook)
    sys.settrace(call_hook)


def step(frame: types.FrameType, event: Event, error: StepError | None = None, returned: object = None) -> None:
    global sent, tail, call_hook
    frames = stack_of(frame)
    kept = frames if len(frames) <= MAX_FRAMES + 1 else frames[:1] + frames[-MAX_FRAMES:]
    stack, heap = snapshot(kept, call_ids, event, returned)

    line = frame.f_lineno
    if event == "call":
        prev = frames[-2].f_lineno if len(frames) > 1 else None
    else:
        prev = last_lines[frame]
    msg: Step = {"type": "step", "event": event, "line": line, "prevLine": prev, "stack": stack, "heap": heap,
                 "error": error, "stdinPos": stdin.pos()}
    if event in ("call", "return"):
        msg["callId"] = call_ids[frame]
    if event == "call" and len(frames) > 1:
        msg["parentCallId"] = call_ids[frames[-2]]
    cells = reads.take(heap)
    if cells is not None:
        msg["reads"] = cells
    send(msg)
    pending.discard(frame)
    last_lines[frame] = line
    sent += 1
    if sent > max_steps:
        tail, call_hook = True, count_call
        sys.settrace(count_call)
        threading.settrace(count_call)
        reads.stop()


def stack_of(frame: types.FrameType | None) -> list[types.FrameType]:
    frames: list[types.FrameType] = []
    while frame is not None:
        if frame.f_code.co_filename == SOURCE:
            frames.append(frame)
        frame = frame.f_back
    frames.reverse()
    return starters.get(threading.current_thread(), []) + frames


def on_call(frame: types.FrameType, event: str, arg: Any) -> TraceFunction | None:
    global next_call
    if tail:
        return count_call(frame, event, arg)
    # a thread started from main.py runs to the end before start() returns: one stack, one call tree
    if frame.f_code is THREAD_START and frame.f_back is not None and frame.f_back.f_code.co_filename == SOURCE:
        starters[frame.f_locals["self"]] = stack_of(frame.f_back)
        return join_thread
    if frame.f_code.co_filename != SOURCE:
        return None
    check_depth(frame)
    call_ids[frame] = next_call
    next_call += 1
    # settrace reports the call at the def line; the call step waits for the first body line
    pending.add(frame)
    reads.watch(frame.f_code)
    return on_event


def on_event(frame: types.FrameType, event: str, arg: Any) -> TraceFunction:
    if tail:
        return count_line(frame, event, arg)
    try:
        if event == "line":
            hits[frame.f_lineno] += 1
            step(frame, "call" if frame in pending else "line")
        elif event == "exception":
            on_exception(frame, arg[1])
        elif event == "return":
            on_return(frame, arg)
    except Exception as e:
        crash(e)
    return count_line if tail else on_event


def on_exception(frame: types.FrameType, exc: BaseException) -> None:
    global last_error
    raised[frame] = exc
    # closing a suspended generator throws GeneratorExit into it; not the user's error
    if isinstance(exc, (GeneratorExit, SystemExit)) or exc is last_error:
        return
    if frame in pending:
        step(frame, "call")
    if tail:
        return
    last_error = exc
    error: StepError = {"type": type(exc).__name__, "message": str(exc), "line": frame.f_lineno}
    if isinstance(exc, RecursionError):
        error["kind"] = "recursion_too_deep"
        error["values"] = {"depth": len(stack_of(frame)), "limit": recursion_limit}
    else:
        explain(error, frame, exc)
    step(frame, "exception", error=error)


def on_return(frame: types.FrameType, value: object) -> None:
    exc = raised.pop(frame, None)
    # 3.12 sends no exception event on RERAISE (finally, with); an unwinding frame stops on a non-return opcode
    returned = frame.f_code.co_code[frame.f_lasti] in RETURNS
    if returned or (isinstance(exc, SystemExit) and frame.f_code.co_name == "<module>"):
        if frame in pending:
            step(frame, "call")
        if not tail:
            step(frame, "return", returned=value)
    call_ids.pop(frame, None)
    depths.pop(frame, None)
    pending.discard(frame)
    last_lines.pop(frame, None)


def count_call(frame: types.FrameType, event: str, arg: Any) -> TraceFunction | None:
    if frame.f_code.co_filename != SOURCE:
        return None
    check_depth(frame)
    return count_line


def count_line(frame: types.FrameType, event: str, arg: Any) -> TraceFunction:
    if event == "line":
        hits[frame.f_lineno] += 1
    elif event == "return":
        depths.pop(frame, None)
    return count_line


def wait_call(frame: types.FrameType, event: str, arg: Any) -> TraceFunction | None:
    if frame.f_code.co_filename != SOURCE:
        return None
    check_depth(frame)
    return wait_line


def wait_line(frame: types.FrameType, event: str, arg: Any) -> TraceFunction:
    if event == "line" and frame.f_lineno in start_lines:
        begin(frame)
        return on_event(frame, event, arg)
    count_line(frame, event, arg)
    return wait_line


def begin(frame: types.FrameType) -> None:
    global next_call, call_hook
    call_hook = on_call
    sys.settrace(on_call)
    threading.settrace(on_call)
    # frames already running get call ids as if traced from their call; their next line follows their call site
    for f in stack_of(frame):
        call_ids[f] = next_call
        next_call += 1
        last_lines[f] = f.f_lineno
        f.f_trace = on_event
        reads.watch(f.f_code)
    last_lines[frame] = None


def join_thread(frame: types.FrameType, event: str, arg: Any) -> TraceFunction:
    thread: threading.Thread = frame.f_locals["self"]
    if event == "return" and thread.is_alive():
        thread.join()
    return join_thread


def check_depth(frame: types.FrameType) -> None:
    outer = depths.get(frame.f_back) if frame.f_back is not None else None
    n = depth(frame) if outer is None else outer + 1
    # hook can't start past the real limit and CPython drops a hook that raises: raise here, rearm on unwind
    if n > recursion_limit:
        sys.setprofile(rearm)
        raise RecursionError("maximum recursion depth exceeded")
    depths[frame] = n


def rearm(frame: types.FrameType, event: str, arg: Any) -> None:
    sys.setprofile(None)
    sys.settrace(call_hook)


def depth(frame: types.FrameType | None) -> int:
    n = 0
    while frame is not None:
        n += 1
        frame = frame.f_back
    return n


def setrecursionlimit(limit: int) -> None:
    global recursion_limit
    set_recursion_limit(limit + HEADROOM)
    recursion_limit = limit


def getrecursionlimit() -> int:
    return recursion_limit
