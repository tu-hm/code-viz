import collections
import os
import struct

from values import SOURCE

GCOV_FUNCTION = 0x01000000
GCOV_ARCS = 0x01430000
GCOV_LINES = 0x01450000
GCOV_ARC_COUNTS = 0x01A10000
GCOV_ON_TREE = 1


def line_hits(program, lines):
    # gcc -o main main.cpp names its coverage files main-main.gcno and main-main.gcda
    base = "%s-%s" % (program, os.path.splitext(SOURCE)[0])
    # gcda is written at exit: none after _exit(), a signal or a sanitizer's report
    if not os.path.exists(base + ".gcda"):
        return {}
    counts = gcov_counts(base + ".gcda")
    # lines that get steps, minus closing braces: gcc puts the epilogue's block there in some functions only
    stops = {line for line, closing in lines.values() if not closing}
    hits = collections.Counter()
    for ident, fn in gcov_notes(base + ".gcno").items():
        if fn["artificial"] or not fn["lines"]:
            continue
        blocks = block_counts(fn["arcs"], counts[ident])
        # a line's count is its busiest block: inlined library code splits a line into blocks that gcov adds up
        top = {}
        for block, nums in fn["lines"].items():
            for line in nums & stops:
                top[line] = max(top.get(line, 0), blocks[block])
        hits.update(top)
    return {"lineHits": {str(line): n for line, n in sorted(hits.items()) if n}, "lineHitsSource": "gcov"}


def gcov_notes(path):
    with open(path, "rb") as f:
        data = f.read()
    _, pos = gcov_string(data, 16)
    functions, current = {}, ""
    for tag, rec in gcov_records(data, pos + 4):
        if tag == GCOV_FUNCTION:
            ident, = struct.unpack_from("<I", rec)
            _, at = gcov_string(rec, 12)
            artificial, = struct.unpack_from("<I", rec, at)
            fn = functions[ident] = {"artificial": artificial, "arcs": [], "lines": collections.defaultdict(set)}
        elif tag == GCOV_ARCS:
            src, = struct.unpack_from("<I", rec)
            fn["arcs"] += [(src,) + struct.unpack_from("<II", rec, at) for at in range(4, len(rec), 8)]
        elif tag == GCOV_LINES:
            block, = struct.unpack_from("<I", rec)
            at = 4
            while at < len(rec):
                line, = struct.unpack_from("<I", rec, at)
                at += 4
                if line == 0:
                    name, at = gcov_string(rec, at)
                    current = name or current
                elif os.path.basename(current) == SOURCE:
                    fn["lines"][block].add(line)
    return functions


def gcov_counts(path):
    with open(path, "rb") as f:
        data = f.read()
    counts, ident = {}, None
    for tag, rec in gcov_records(data, 16):
        if tag == GCOV_FUNCTION:
            ident = struct.unpack_from("<I", rec)[0] if rec else None
        elif tag == GCOV_ARC_COUNTS:
            counts[ident] = struct.unpack("<%dq" % (len(rec) // 8), rec)
    return counts


def gcov_records(data, pos):
    # gcda ends with a zero tag, gcno with its last record
    while pos < len(data) and (tag := struct.unpack_from("<I", data, pos)[0]):
        length, = struct.unpack_from("<i", data, pos + 4)
        pos += 8
        # gcc 13 writes a record of zero counters as its negated length, without the counters
        if length < 0:
            yield tag, bytes(-length)
            continue
        yield tag, data[pos:pos + length]
        pos += length


def gcov_string(data, pos):
    n, = struct.unpack_from("<I", data, pos)
    return data[pos + 4:pos + 4 + n].rstrip(b"\0").decode(), pos + 4 + n


def block_counts(arcs, measured):
    known = iter(measured)
    # arcs on gcc's spanning tree have no counter: solve them by flow conservation, as gcov does
    count = [None if flags & GCOV_ON_TREE else next(known) for _, _, flags in arcs] + [None]
    blocks = max(max(src, dst) for src, dst, _ in arcs) + 1
    ins, outs = [[] for _ in range(blocks)], [[] for _ in range(blocks)]
    for i, (src, dst, _) in enumerate(arcs):
        outs[src].append(i)
        ins[dst].append(i)
    # block 0 is entry, 1 exit: an arc exit => entry makes them conserve flow like the rest
    outs[1].append(len(arcs))
    ins[0].append(len(arcs))
    solved = True
    while solved:
        solved = False
        for b in range(blocks):
            for side, other in ((ins[b], outs[b]), (outs[b], ins[b])):
                unknown = [i for i in side if count[i] is None]
                if len(unknown) == 1 and all(count[i] is not None for i in other):
                    count[unknown[0]] = sum(count[i] for i in other) - sum(count[i] for i in side if count[i] is not None)
                    solved = True
    return [sum(count[i] for i in ins[b]) for b in range(blocks)]
