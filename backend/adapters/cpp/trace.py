import json
import os
import signal
import sys
import traceback

# gdb -x doesn't put the script's directory on sys.path
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gdb

from calls import arm, at_row, called, disarm, joined, returned, returning
from failures import check_functions, crashed, failed, signalled
from frames import global_symbols
from gcov import line_hits
from lines import function_block, line_stops
from loads import loads_at
from protocol import send
from sparse import send_step
from values import capture

LANGUAGE = "cpp17-gcc"
ADAPTER = "cpp-gdb/0.5.0"
STDIN = "/work/stdin"
stops = []


def run(cmd):
    return gdb.execute(cmd, to_string=True)


def trace():
    max_steps = int(os.environ.get("VIZ_MAX_STEPS", "1000"))
    start_lines = {int(line) for line in os.environ.get("VIZ_START_AT_LINES", "").split(",") if line}
    for name, ranges in json.loads(os.environ.get("VIZ_CAPTURE_RANGES", "{}")).items():
        first = min(start for start, _ in ranges)
        capture[name] = (first, max(end for _, end in ranges) - first + 1)
    for cmd in ("set pagination off", "set confirm off", "set suppress-cli-notifications on",
                "set print inferior-events off", "set print thread-events off", "set startup-with-shell off",
                "set disable-randomization on", "set backtrace past-main on",
                # breakpoints stay in memory between stops: 700 of them, 1.8 s => 0.5 s per 1,000 steps
                "set breakpoint always-inserted on"):
        run(cmd)

    main = gdb.lookup_global_symbol("main")
    producer = (main.symtab.producer or "").split()
    runtime = "GCC " + producer[2] if len(producer) > 2 and producer[0] == "GNU" else "unknown"
    send({"type": "hello", "protocol": 1, "language": LANGUAGE, "runtime": runtime, "adapter": ADAPTER})

    globals_ = global_symbols(main.symtab)
    loads_at[:] = [int(gdb.parse_and_eval("(long)&%s" % name)) for name in ("viz_reads_count", "viz_reads")]
    lines = line_stops(gdb.current_progspace().filename)
    body = function_block(int(main.value().address))
    entry = min(pc for pc in lines if body.start <= pc < body.end)
    # breakpoints only once main runs, or a start line: until then the program runs untraced and fast
    starts = [pc for pc, (line, _) in lines.items() if line in start_lines] if start_lines else [entry]
    breaks = [gdb.Breakpoint("*%#x" % pc, internal=True) for pc in starts]
    open_stdin()
    run("run")
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    os.close(null)

    calls, last, sent, checks = [], None, 0, {}
    while True:
        stop = stops[-1]
        stops.clear()
        if isinstance(stop, gdb.ExitedEvent):
            return finished(stop, lines)
        if isinstance(stop, gdb.SignalEvent):
            if calls:
                send_step(crashed(signalled(stop.stop_signal, calls), calls, globals_, last))
            return finished(stop, lines)
        frame = gdb.newest_frame()
        pc = frame.pc()
        if pc in checks:
            send_step(crashed(failed(checks[pc], frame, calls, globals_), calls, globals_, last))
            return untraced(breaks, calls, lines)
        if last is None:
            # loads before the first step (global constructors, or the run up to a start line) aren't any step's
            gdb.selected_inferior().write_memory(loads_at[0], bytes(8))
            for bp in breaks:
                bp.delete()
            checks = check_functions()
            breaks = [gdb.Breakpoint("*%#x" % at, internal=True) for at in list(lines) + list(checks)]
            if start_lines:
                msgs = joined(frame, pc, lines[pc][0], lines, calls, globals_)
            else:
                msgs = called(frame, pc, lines[pc][0], calls, globals_)
        else:
            msgs = []
            if returning:
                returning.clear()
                msgs = returned(calls.pop(), calls, globals_)
                if calls:
                    arm(calls[-1])
            if calls and pc in lines:
                msgs += at_row(frame, pc, lines[pc], calls, globals_)
        for msg in msgs:
            send_step(msg)
            last, sent = msg, sent + 1
            if sent > max_steps:
                return untraced(breaks, calls, lines)
        if not calls:
            return untraced(breaks, calls, lines)
        run("continue")


def finished(stop, lines):
    if isinstance(stop, gdb.SignalEvent):
        return {"type": "exit", "kind": "signal", "code": None, "signal": stop.stop_signal, "message": None}
    if hasattr(stop, "exit_code"):
        msg = {"type": "exit", "kind": "normal", "code": stop.exit_code, "signal": None, "message": None}
        return msg | line_hits(gdb.current_progspace().filename, lines)
    killed = signal.Signals(int(gdb.convenience_variable("_exitsignal")))
    # SIGKILL comes from outside (oom killer): die the same way so the core applies its limits (§11)
    if killed == signal.SIGKILL:
        os.kill(os.getpid(), signal.SIGKILL)
    return {"type": "exit", "kind": "signal", "code": None, "signal": killed.name, "message": None}


def untraced(breaks, calls, lines):
    for bp in breaks:
        bp.delete()
    for call in calls:
        disarm(call)
    run("continue")
    return finished(stops[-1], lines)


def open_stdin():
    try:
        fd = os.open(STDIN, os.O_RDONLY)
    except FileNotFoundError:
        fd = os.open(os.devnull, os.O_RDONLY)
    os.dup2(fd, 0)
    os.close(fd)


gdb.events.stop.connect(stops.append)
gdb.events.exited.connect(stops.append)
try:
    send(trace())
except Exception as e:
    where = " < ".join("%s:%d" % (os.path.basename(f.filename), f.lineno)
                       for f in reversed(traceback.extract_tb(e.__traceback__)) if os.path.dirname(f.filename) == HERE)
    send({"type": "log", "level": "error", "message": "%s at %s" % (type(e).__name__, where)})
    send({"type": "exit", "kind": "internal_error", "code": None, "signal": None, "message": None})
