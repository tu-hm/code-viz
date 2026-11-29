import bisect
import itertools
import struct

import gdb

MAX_LOADS = 4096  # = viz_reads' size in reads.cpp; more loads since the last step => no reads
loads_at = []  # addresses of reads.o's viz_reads_count and viz_reads


def recorded_loads():
    inferior = gdb.selected_inferior()
    n = struct.unpack("=Q", inferior.read_memory(loads_at[0], 8))[0]
    inferior.write_memory(loads_at[0], bytes(8))
    if n > MAX_LOADS:
        return None
    return struct.unpack("=%dQ" % n, inferior.read_memory(loads_at[1], 8 * n)) if n else ()


def reads(loads, heap):
    buffers = sorted((obj["buffer"][0], obj["buffer"][0] + obj["length"] * obj["buffer"][1], obj["buffer"][1], key)
                     for key, obj in heap.items() if "buffer" in obj)
    starts = [b[0] for b in buffers]
    reach = list(itertools.accumulate((b[1] for b in buffers), max))
    out = {}
    for addr in loads:
        inner = None
        # buffers nest (a struct's array inside a vector's): the innermost one names the cell
        i = bisect.bisect_right(starts, addr) - 1
        while i >= 0 and reach[i] > addr:
            lo, hi, _, _ = buffers[i]
            if addr < hi and (inner is None or hi - lo < inner[1] - inner[0]):
                inner = buffers[i]
            i -= 1
        if inner is not None:
            out[inner[3], (addr - inner[0]) // inner[2]] = None
    return [{"obj": key, "index": index} for key, index in out]
