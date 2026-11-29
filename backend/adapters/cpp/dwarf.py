import os
import struct

from values import SOURCE

DW_LNS_COPY = 1
DW_LNS_ADVANCE_PC = 2
DW_LNS_ADVANCE_LINE = 3
DW_LNS_SET_FILE = 4
DW_LNS_SET_COLUMN = 5
DW_LNS_NEGATE_STMT = 6
DW_LNS_CONST_ADD_PC = 8
DW_LNS_FIXED_ADVANCE_PC = 9
DW_LNE_END_SEQUENCE = 1
DW_LNE_SET_ADDRESS = 2
DW_LNCT_PATH = 1
DW_FORM_STRING = 0x08
DW_FORM_UDATA = 0x0F
DW_FORM_LINE_STRP = 0x1F
DW_FORM_SIZES = {0x05: 2, 0x06: 4, 0x07: 8, 0x0B: 1, 0x0E: 4, 0x1E: 16}


def statement_rows(path):
    # gdb's own line table drops rows whose line repeats with a new discriminator: a one-line loop's back edge
    secs = sections(path)
    data, strings = secs[".debug_line"], secs[".debug_line_str"]
    rows = []
    unit = 0
    while unit < len(data):
        length, version = struct.unpack_from("<IH", data, unit)
        if version == 5:
            rows += unit_rows(data, unit, unit + 4 + length, strings)
        unit += 4 + length
    return rows


def sections(path):
    with open(path, "rb") as f:
        elf = f.read()
    table, = struct.unpack_from("<Q", elf, 0x28)
    size, count, names = struct.unpack_from("<HHH", elf, 0x3A)
    headers = [struct.unpack_from("<IIQQQQ", elf, table + i * size) for i in range(count)]
    strtab = headers[names][4]
    return {elf[strtab + name:elf.index(b"\0", strtab + name)].decode(): elf[offset:offset + length]
            for name, _, _, _, offset, length in headers}


def unit_rows(data, unit, end, strings):
    addr_size = data[unit + 6]
    header_length, min_length, _, default_stmt, line_base, line_range, opcode_base = struct.unpack_from(
        "<IBBBbBB", data, unit + 8)
    operands = data[unit + 18:unit + 17 + opcode_base]
    _, pos = paths(data, unit + 17 + opcode_base, strings)
    files, _ = paths(data, pos, strings)
    source = {i for i, path in enumerate(files) if os.path.basename(path) == SOURCE}

    rows = []
    pos = unit + 12 + header_length
    addr, file, line, col, stmt = 0, 1, 1, 0, default_stmt
    while pos < end:
        op = data[pos]
        pos += 1
        if op >= opcode_base:
            addr += (op - opcode_base) // line_range * min_length
            line += line_base + (op - opcode_base) % line_range
        elif op == DW_LNS_ADVANCE_PC:
            n, pos = uleb(data, pos)
            addr += n * min_length
        elif op == DW_LNS_ADVANCE_LINE:
            n, pos = sleb(data, pos)
            line += n
        elif op == DW_LNS_SET_FILE:
            file, pos = uleb(data, pos)
        elif op == DW_LNS_SET_COLUMN:
            col, pos = uleb(data, pos)
        elif op == DW_LNS_NEGATE_STMT:
            stmt = not stmt
        elif op == DW_LNS_CONST_ADD_PC:
            addr += (255 - opcode_base) // line_range * min_length
        elif op == DW_LNS_FIXED_ADVANCE_PC:
            addr += struct.unpack_from("<H", data, pos)[0]
            pos += 2
        elif op == 0:
            n, pos = uleb(data, pos)
            if data[pos] == DW_LNE_END_SEQUENCE:
                addr, file, line, col, stmt = 0, 1, 1, 0, default_stmt
            elif data[pos] == DW_LNE_SET_ADDRESS:
                addr = int.from_bytes(data[pos + 1:pos + 1 + addr_size], "little")
            pos += n
        elif op != DW_LNS_COPY:
            for _ in range(operands[op - 1]):
                _, pos = uleb(data, pos)
        if (op >= opcode_base or op == DW_LNS_COPY) and stmt and file in source:
            rows.append((addr, line, col))
    return rows


def paths(data, pos, strings):
    count, pos = data[pos], pos + 1
    formats = []
    for _ in range(count):
        kind, pos = uleb(data, pos)
        form, pos = uleb(data, pos)
        formats.append((kind, form))
    count, pos = uleb(data, pos)
    out = []
    for _ in range(count):
        for kind, form in formats:
            if form == DW_FORM_LINE_STRP:
                at, = struct.unpack_from("<I", data, pos)
                value, pos = strings[at:strings.index(b"\0", at)], pos + 4
            elif form == DW_FORM_STRING:
                end = data.index(b"\0", pos)
                value, pos = data[pos:end], end + 1
            elif form == DW_FORM_UDATA:
                value, pos = uleb(data, pos)
            else:
                value, pos = None, pos + DW_FORM_SIZES[form]
            if kind == DW_LNCT_PATH:
                out.append(value.decode())
    return out, pos


def uleb(data, pos):
    value = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, pos


def sleb(data, pos):
    value, end = uleb(data, pos)
    if data[end - 1] & 0x40:
        value -= 1 << (7 * (end - pos))
    return value, end
