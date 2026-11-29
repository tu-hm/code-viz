from __future__ import annotations

import ast
import collections
import opcode
import sys
import types
from typing import TYPE_CHECKING, cast

from exprs import evaluate, node_at
from protocol import crash

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from wire import StepReads

MONITOR = sys.monitoring.DEBUGGER_ID
SUBSCRIPT = opcode.opmap["BINARY_SUBSCR"]
SEQUENCES = (list, tuple, collections.deque)
MAX_READS = 1000  # distinct cells per step; the core keeps the same (§11)
cells: dict[tuple[int, int], object] = {}  # (id, index) => the sequence, kept alive so its id isn't reused before the step
lost = False
watched: set[types.CodeType] = set()


def register() -> None:
    sys.monitoring.use_tool_id(MONITOR, "viz")
    sys.monitoring.register_callback(MONITOR, sys.monitoring.events.INSTRUCTION, on_instruction)


def watch(code: types.CodeType) -> None:
    if code not in watched:
        watched.add(code)
        sys.monitoring.set_local_events(MONITOR, code, sys.monitoring.events.INSTRUCTION)


def stop() -> None:
    for code in watched:
        sys.monitoring.set_local_events(MONITOR, code, 0)


def take(heap: Mapping[str, object]) -> list[StepReads] | None:
    global lost
    out: list[StepReads] | None = None
    if not lost:
        out = [{"obj": str(oid), "index": index} for oid, index in cells if str(oid) in heap]
    cells.clear()
    lost = False
    return out


def on_instruction(code: types.CodeType, offset: int) -> object:
    if code.co_code[offset] != SUBSCRIPT:
        return sys.monitoring.DISABLE
    try:
        on_subscript(sys._getframe(1), node_at(code, offset))  # pyright: ignore[reportPrivateUsage]
    except Exception as e:
        crash(e)
    return None


def on_subscript(frame: types.FrameType, node: ast.AST | None) -> None:
    global lost
    # BINARY_SUBSCR's position is its Subscript's span; container and index are on the stack, evaluated again here
    if not isinstance(node, ast.Subscript):
        return
    try:
        container, index = evaluate(node.value, frame), evaluate(node.slice, frame)
    except (LookupError, TypeError, ArithmeticError):
        return
    if type(container) not in SEQUENCES or type(index) is not int:
        return
    n = len(cast("Sequence[object]", container))
    if index < 0:
        index += n
    if not 0 <= index < n:
        return
    key = (id(container), index)
    if key not in cells and len(cells) == MAX_READS:
        lost = True
        return
    cells[key] = container
