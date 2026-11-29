import collections
import re

import gdb

from dwarf import statement_rows
from values import ours

declarations = {}


def line_stops(path):
    blocks, rows = {}, collections.defaultdict(dict)
    for pc, line, col in statement_rows(path):
        block = function_block(pc)
        if block is not None and ours(block.function.symtab):
            blocks[block.start] = block
            rows[block.start][pc] = (line, col)
    stops_at = {}
    for start, block in blocks.items():
        if not generated(block):
            stops_at.update(body_stops(block, rows[start]))
    return stops_at


def body_stops(block, rows):
    pcs = sorted(rows)
    end = return_row(block, pcs)
    # gcc -O0 returns from the closing brace's row; VLA saves, temporaries and cleanups share its position
    closing = None if end is None else rows[end]
    body = pcs[1:]
    start = next((i for i, pc in enumerate(body) if rows[pc] != closing), 0)
    return {pc: (rows[pc][0], rows[pc] == closing) for pc in body[start:]}


def return_row(block, pcs):
    arch = gdb.selected_inferior().architecture()
    for pc, end in reversed(list(zip(pcs, pcs[1:] + [block.end]))):
        if any(insn["asm"].startswith("ret") for insn in arch.disassemble(pc, end - 1)):
            return pc
    return None


def generated(block):
    fn = block.function
    # reserved names: gcc's __tcf_0, _GLOBAL__sub_I_main, a lambda's _FUN
    if re.match(r"_[_A-Z]", fn.name):
        return True
    params = fn.type.fields()
    if not params or not params[0].artificial or any(s.is_argument and s.name == "__closure" for s in block):
        return False
    cls = params[0].type.target().unqualified()
    prefix = str(cls) + "::"
    # gdb names a lambda's other members without their class: ~<lambda>(void)
    rest = fn.name[len(prefix):] if fn.name.startswith(prefix) else fn.name
    name = "operator()" if rest.startswith("operator()") else rest.split("(")[0]
    signature = " %s(%s)" % (name, ", ".join(str(p.type) for p in params[1:]) or "void")
    # gdb 14 has no Symbol.is_artificial; ptype leaves out methods marked DW_AT_artificial (implicit ones)
    return signature not in declaration(cls)


def declaration(cls):
    name = str(cls)
    if name not in declarations:
        gdb.set_convenience_variable("viz", gdb.Value(0).cast(cls.pointer()))
        declarations[name] = gdb.execute("ptype/r *$viz", to_string=True)
    return declarations[name]


def function_block(pc):
    block = gdb.block_for_pc(pc)
    while block is not None and block.function is None:
        block = block.superblock
    return block
