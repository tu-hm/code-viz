from __future__ import annotations

import ast
import types
from typing import TYPE_CHECKING, cast

from exprs import INDEXABLE, evaluate, node_at

if TYPE_CHECKING:
    from collections.abc import Sequence

    from wire import ErrorValues, StepError

def explain(error: StepError, frame: types.FrameType, exc: BaseException) -> None:
    node = node_at(frame.f_code, frame.f_lasti)
    if isinstance(exc, ZeroDivisionError):
        error["kind"] = "division_by_zero"
        if isinstance(node, ast.BinOp):
            error["values"] = {"expr": ast.unparse(node), "divisor": ast.unparse(node.right)}
        elif isinstance(node, ast.AugAssign):
            error["values"] = {"expr": ast.unparse(node), "divisor": ast.unparse(node.value)}
        return
    # pop() on an empty list raises IndexError too: only a subscript is out of range
    if not isinstance(exc, IndexError) or not isinstance(node, ast.Subscript):
        return
    values: ErrorValues = {"name": ast.unparse(node.value)}
    container = value_of(node.value, frame)
    if type(container) in INDEXABLE:
        values["type"], values["size"] = type(container).__name__, len(cast("Sequence[object]", container))
    index = value_of(node.slice, frame)
    # a bigger one is no index at all, and str() raises past 4,300 digits
    if type(index) is int and abs(index) < 1 << 63:
        values["index"] = str(index)
    error["kind"], error["values"] = "index_out_of_range", values


def value_of(node: ast.AST, frame: types.FrameType) -> object:
    try:
        return evaluate(node, frame)
    except (LookupError, TypeError, ArithmeticError):
        return None
