from __future__ import annotations

import ast
import builtins
import json
import os
import random
import sys
import threading
import types
from typing import TYPE_CHECKING, NoReturn, cast

sys.path.insert(0, os.path.dirname(__file__))
import exprs
import hooks
import stdin
from protocol import Writer, connect, crash, send
from values import capture

del sys.path[0]

if TYPE_CHECKING:
    from wire import Exit

LANGUAGE = "python3"
ADAPTER = "py-settrace/0.3.0"


def run(path: str) -> NoReturn:
    connect()
    send({"type": "hello", "protocol": 1, "language": LANGUAGE, "runtime": "CPython %d.%d.%d" % sys.version_info[:3],
          "adapter": ADAPTER})
    try:
        send(trace(path))
    except Exception as e:
        crash(e)
    os._exit(0)


def trace(path: str) -> Exit:
    max_steps = int(os.environ.get("VIZ_MAX_STEPS", "1000"))
    start_lines = {int(line) for line in os.environ.get("VIZ_START_AT_LINES", "").split(",") if line}
    ranges = cast("dict[str, list[list[int]]]", json.loads(os.environ.get("VIZ_CAPTURE_RANGES", "{}")))
    for name, pairs in ranges.items():
        first = min(start for start, _ in pairs)
        capture[name] = (first, max(end for _, end in pairs) - first + 1)
    with open(path, "rb") as f:
        src = f.read()
    exprs.source = src

    sys.stdin = stdin.load()
    sys.stdout = Writer("stdout")
    sys.stderr = Writer("stderr")
    sys.argv = [path]
    random.seed(0)
    hooks.setrecursionlimit(hooks.recursion_limit)
    sys.setrecursionlimit = hooks.setrecursionlimit
    sys.getrecursionlimit = hooks.getrecursionlimit
    module = types.ModuleType("__main__")
    module.__dict__["__builtins__"] = builtins
    sys.modules["__main__"] = module

    kind, code, message = "normal", 0, None
    try:
        program = compile(src, path, "exec", dont_inherit=True)
        hooks.start(max_steps, start_lines)
        exec(program, module.__dict__)
    except SystemExit as e:
        if isinstance(e.code, int):
            code = e.code
        elif e.code is not None:
            print(e.code, file=sys.stderr)
            code = 1
    except BaseException as e:
        kind, code, message = "exception", 1, describe(e)
    wait_for_threads()
    sys.settrace(None)
    sys.setprofile(None)
    line_hits = {str(line): n for line, n in sorted(hooks.hits.items())}
    return {"type": "exit", "kind": kind, "code": code, "signal": None, "message": message, "lineHits": line_hits,
            "lineHitsSource": "counter"}


def describe(exc: BaseException) -> str:
    message = str(exc)
    return "%s: %s" % (type(exc).__name__, message) if message else type(exc).__name__


def wait_for_threads() -> None:
    for thread in threading.enumerate():
        if thread is not threading.current_thread() and not thread.daemon:
            thread.join()


def check(path: str) -> int:
    with open(path, "rb") as f:
        src = f.read()
    try:
        tree = ast.parse(src, path)
        compile(tree, path, "exec", dont_inherit=True)
    except SyntaxError as e:
        print("%s:%d:%d: error: %s" % (path, e.lineno or 1, e.offset or 1, e.msg), file=sys.stderr)
        return 1

    allow = set(os.environ.get("VIZ_MODULES_ALLOW", "").split(","))
    blocked: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or node.names[0].name
            names = ["." * node.level + module] if node.level else [module.split(".")[0]]
        else:
            continue
        blocked += [(node.lineno, node.col_offset + 1, name) for name in names if name not in allow]
    for line, col, name in sorted(blocked):
        print("%s:%d:%d: error: %s isn't supported in the visualizer" % (path, line, col, name), file=sys.stderr)
    return 3 if blocked else 0


if sys.argv[1] == "--check":
    sys.exit(check(sys.argv[2]))
run(sys.argv[1])
