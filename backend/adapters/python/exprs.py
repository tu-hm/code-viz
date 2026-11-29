from __future__ import annotations

import ast
import builtins
import collections
import operator
import types
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Callable

INDEXABLE = (list, tuple, str, range, collections.deque)
ARITHMETIC: dict[type[ast.operator], Callable[[int, int], int]] = {
    ast.Add: int.__add__, ast.Sub: int.__sub__, ast.Mult: int.__mul__, ast.FloorDiv: int.__floordiv__,
    ast.Mod: int.__mod__, ast.BitXor: int.__xor__, ast.BitAnd: int.__and__, ast.BitOr: int.__or__,
    ast.LShift: int.__lshift__, ast.RShift: int.__rshift__}
source = b""
spans: dict[tuple[int | None, int | None, int | None, int | None], ast.AST] | None = None
positions: dict[types.CodeType, list[tuple[int | None, int | None, int | None, int | None]]] = {}


def node_at(code: types.CodeType, offset: int) -> ast.AST | None:
    global spans
    if spans is None:
        spans = {(node.lineno, node.end_lineno, node.col_offset, node.end_col_offset): node
                 for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.Subscript, ast.BinOp, ast.AugAssign))}
    if code not in positions:
        positions[code] = list(code.co_positions())
    return spans.get(positions[code][offset // 2])


def evaluate(node: ast.AST, frame: types.FrameType) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        for scope in (frame.f_locals, frame.f_globals, vars(builtins)):
            if node.id in scope:
                return scope[node.id]
    if isinstance(node, ast.Subscript):
        container, key = evaluate(node.value, frame), evaluate(node.slice, frame)
        # a key of another type can run __index__, __hash__ or __eq__
        if (type(container) in INDEXABLE or type(container) is dict) and type(key) in (int, str):
            return operator.getitem(cast(Any, container), key)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        x = evaluate(node.operand, frame)
        if type(x) is int:
            return -x
    if isinstance(node, ast.BinOp) and type(node.op) in ARITHMETIC:
        a, b = evaluate(node.left, frame), evaluate(node.right, frame)
        if type(a) is int and type(b) is int:
            return ARITHMETIC[type(node.op)](a, b)
    # anything else could run the program's code: a property, a __getitem__, a call
    raise LookupError("not evaluated")
