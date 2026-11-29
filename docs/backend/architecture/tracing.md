# Tracing

How a program becomes a trace. A tracer runs inside the sandbox and writes snapshots to fd 3. The trace core, outside, checks them and turns them into the stored trace. The spec sections are §7.11 (tracers), §9 (trace format), §10 (wire protocol) and §11 (limits). The sandbox has [its own page](sandbox.md).

## The pipeline

```mermaid
flowchart LR
  subgraph caller["vizctl trace, or the worker"]
    M["manifest.yaml"]
    R["tracecore.Recorder"]
  end
  subgraph box["sandbox box"]
    C["build"]
    T["tracer"]
    U["user program"]
    T --- U
  end
  M -->|"image, commands, env"| box
  T -->|"fd 3: NDJSON"| R
  U -->|"fd 1/2"| R
  R --> O["trace: header, chunks, tail"]
```

The split is deliberate. Tracers stay small and dumb: they send a full snapshot at every step. The core does the hard part (stable IDs, deltas, limits, chunks) once, for every language.

| Piece | Where |
|---|---|
| Manifest | `adapters/<language>/manifest.yaml`: image, build and trace commands, env, allowed modules |
| Tracer | `adapters/python/` (entry `tracer.py`), `adapters/cpp/` (entry `trace.py`) |
| Runner image | `adapters/<language>/Dockerfile` |
| Schemas | `schema/wire.v1.schema.json` (fd 3) and `schema/trace.v1.schema.json` (output) |
| Trace core | `internal/tracecore` |
| Fixtures | `fixtures/<language>/<case>/`: a program, optional `stdin`, and `expected.trace.json` |

## One run

`vizctl trace` (`cmd/vizctl/trace.go`) and the worker (`internal/app/worker.go`) do the same steps:

1. Load the language's manifest.
2. Start one box with the source and `stdin` in `/work`.
3. Build, if the manifest has a build. A failure ends the run as `compile_error` or `unsupported_module`, with the build output as diagnostics.
4. Trace under the wall-time deadline (15 s), with the recorder's three writers. A writer that hits a limit returns an error, and the sandbox kills the box.
5. `Finish` turns the outcome into the trace: the whole document, the gzipped chunks to store, the tail, and the tracer's `log` messages.

The tracer is configured through env:

| Env | Value |
|---|---|
| `VIZ_MAX_STEPS` | `options.maxSteps` (default 1,000) |
| `VIZ_START_AT_LINES` | `options.startAtLines`, comma-separated |
| `VIZ_CAPTURE_RANGES` | `options.captureRanges` as JSON |
| `VIZ_MODULES_ALLOW` | Python build only: the allowed modules from the manifest |
| `VIZ_PROTOCOL_FD` | `3`, from the manifest |
| `PYTHONHASHSEED` | `0`, from the manifest, so set order is the same every run |

Python is traced with `python3 -s -P`, not `-I`, because `-I` ignores `PYTHONHASHSEED`.

## Builds

### Python: `tracer.py --check`

Python has no compiler, so its build step compiles the source and checks every import against `VIZ_MODULES_ALLOW` (the image's standard library).

| Result | Exit | stderr |
|---|---|---|
| Fine | 0 | — |
| Syntax error | 1 | `main.py:L:C: error: <message>` |
| Blocked import | 3 | `main.py:L:C: error: numpy isn't supported in the visualizer` |

The messages use GCC's format so one parser handles both languages.

### C++: `g++`

The flags live in `adapters/cpp/manifest.yaml`. What they are for:

- `-O0 -g3 -fno-omit-frame-pointer`: GDB sees every line and every local.
- `--coverage`: line counts for the whole run, read from gcov.
- `-Wall -Wextra -Wshadow`: warnings for the warnings panel.
- `-fdiagnostics-plain-output`: one plain line per diagnostic.
- `--param ggc-min-heapsize…`: GCC sizes its heap from the host's RAM, not the box's 256 MiB, so it must collect early to fit.
- `-fsanitize=kernel-address` with every check as a call, plus `reads.o`: every load calls a hook that records its address, for the [read hints](#c-reads).
- `flush_init.cpp`: unbuffered stdout, so output lands on the right step.

Safety checks (`-D_GLIBCXX_DEBUG -fsanitize=undefined`) are added unless the request sets `safetyChecks: false`. The image has a precompiled `bits/stdc++.h` for each mode; its flags must match the manifest's.

Diagnostics always point into `main.cpp`, the only file the user can open. An error inside a library header goes to the last `main.cpp` line GCC printed before it. Notes stay in the raw output only.

## The wire contract

The tracer writes NDJSON to fd 3. Every line must pass `wire.v1.schema.json`.

```mermaid
sequenceDiagram
  participant T as tracer
  participant C as tracecore
  T->>C: hello
  T->>C: step 0 … step N-1
  Note over T,C: out messages between steps
  T->>C: step N (one past maxSteps): marker, dropped
  Note over T: stop tracing, let the program finish
  T->>C: out … (untraced tail)
  T->>C: exit {kind, code, message, lineHits}
```

| Rule | Detail |
|---|---|
| Order | `hello` first, `exit` last, `step` and `out` between. `log` can come anywhere |
| Snapshots | Every step is a full snapshot: the stack and every object reachable from it. Only exception: a sparse array already sent may come as a `patch` of changed cells |
| IDs | Frame id is the call's `callId`. Heap ids are `id(obj)` in Python and `<addr>:<type>` in C++. The core renames them to `f0…` and `o1…` |
| Calls | Call steps carry `callId` and `parentCallId`; return steps carry `callId` |
| Output | Output printed between step k−1 and step k belongs to step k. Output after the last step goes to the last step |
| Step limit | At most `maxSteps + 1` steps. The extra one only says the program went on; the core drops it and keeps reading the untraced tail |
| Line hits | `exit.lineHits` counts every line over the whole run. Without it, the core counts the recorded steps |
| Reads | `step.reads` lists the sequence cells read since the last step. Missing means the tracer couldn't record them all |
| Errors | One `exception` step where the error happened, then the program's real exit. It may carry a [friendly error](#friendly-errors) |

## Friendly errors

An error step may carry `kind` and `values`, so the UI can explain it in plain words. Without `kind`, the UI shows the runtime's message.

| `kind` | C++ | Python | `values` |
|---|---|---|---|
| `index_out_of_range` | `_GLIBCXX_DEBUG` subscript checks, `string` and `array` assertions, UBSan for C arrays | `IndexError` from a subscript | `index`, `size`, `type`, `name` |
| `signed_overflow` | UBSan | — | `op`, `operands`, `type`, `max` |
| `division_by_zero` | UBSan | `ZeroDivisionError` | Python: `expr`, `divisor` |
| `empty_container` | `front`, `back`, `top`, `pop_back`… on an empty container | — | `call`, `type`, `name` |
| `recursion_too_deep` | `SIGSEGV` within 64 KiB of the stack pointer | `RecursionError` | `depth`; Python adds `limit` |

`name` is how the program calls the container. Python takes it from the source (`grid[r]` in `grid[r][c]`). C++ finds the variable whose address and type match.

## Trace options

### Line hits

Python counts line events itself. C++ reads the gcov files written at a normal exit. It solves every block's count from the arcs, as gcov does, and gives each line its busiest block's count. gcov's own line count adds blocks up, which double-counts lines that inlined library code splits. A run that ends in a signal or a limit writes no gcov file, so the core counts the recorded steps instead.

### Start at a line

With `startAtLines`, the program runs untraced until one of the lines first runs. That stop becomes the first step, a `line` step with the whole stack. Output printed before it lands on it. A line that never runs gives a trace with no steps. The step limit counts from the first step.

### Capture ranges

A sequence too long to record whole is cut to a window. `captureRanges` maps a variable name to the index ranges to keep instead. Python lists, tuples and deques keep up to 1,000 items from the range's start; C++ arrays and vectors keep 1,000 cells of scalars, or 100 items of anything else. Containers read through GDB's pretty printers (`map`, `set`, `list`…) can't move their window. A run with ranges gives the same steps as one without.

### The tail

`tail.txt.gz` holds the output no step holds: what came after the step limit, or everything in a trace with no steps. It is stored next to the chunks.

## Inside the Python tracer

The tracer runs in the user's own Python process, under `sys.settrace`. It is standard library only and typed: `make typecheck` runs pyright strict against the TypedDicts in `adapters/wire.py`, which `make gen` writes from the schema.

| Module | Job |
|---|---|
| `tracer.py` | Entry. `--check`, then setup, `exec` and the `exit` message |
| `hooks.py` | The settrace hooks and building each step |
| `values.py` | Frames and heap objects as wire values |
| `reads.py` | Read hints through `sys.monitoring` |
| `exprs.py` | Evaluating an expression without running the user's code |
| `explain.py` | Error kinds and values |
| `stdin.py` | How much input the program has read |
| `protocol.py` | Writing to fd 3, and the stdout and stderr replacements |

`tracer.py` puts its own directory on `sys.path` only while importing these modules, because `-P` keeps it off for the user's program.

### Steps

- Only `main.py` makes steps. Frames from any other file get no local hook.
- settrace reports a call at the `def` line, so a call step waits for the first body line.
- Step 0 is the module's call step. The last step is the module's return.
- A return step carries the return value, unless the frame is unwinding from an exception. Python 3.12 sends no event when `finally` or `with` re-raises, so the tracer checks the opcode at `f_lasti`.
- The stack is cut to the module frame plus the 100 innermost frames, as the core does.
- stdout and stderr are replaced by writers that send `out` messages, so output lands between the right steps.
- After the step limit the hooks only count lines. No snapshots.

### The recursion limit

The trace hook is a Python function, so it is the first to fail at the recursion limit, and CPython then removes it for good. To keep tracing, the tracer raises `RecursionError` itself at the user's limit, restores the hook while that frame unwinds, and keeps 50 frames of headroom above the user's limit for its own work.

### Reads and error values

Both need to know what a subscript read. The tracer maps the current instruction to its `Subscript` (or `BinOp`) node in the parsed source and evaluates the parts again. It evaluates only names, constants, subscripts of built-in sequences and dicts, and integer arithmetic. Anything else could run the user's code, so it is skipped.

Reads come from a `sys.monitoring` callback on `main.py` code only. It turns itself off for every instruction except `BINARY_SUBSCR`, so the cost is within noise. Not `f_trace_opcodes`: in 3.12 it either gives no events or slows every module down.

### Threads

A thread started from `main.py` runs to the end before `start()` returns. Its frames are drawn on top of the starter's. This keeps one call stack and makes every run the same. A program whose thread waits on its starter hangs until the time limit.

### Determinism

`random.seed(0)` and `PYTHONHASHSEED=0`. The core assigns the stable IDs.

### When the tracer fails

An exception in the tracer sends a `log` (no user data) and `exit {kind: "internal_error"}`. Every run ends with `os._exit` so nothing can print after `exit`.

## Inside the C++ tracer

The tracer runs inside GDB 14 (`gdb -batch -x /opt/viz/trace.py --args ./main`) through GDB's Python API. The program is GDB's child. The tracer never single-steps: breakpoints make every stop, and `continue` resumes.

| Module | Job |
|---|---|
| `trace.py` | Entry. GDB setup, the stop loop, the exit |
| `lines.py`, `dwarf.py` | Where to put breakpoints, from the DWARF line table |
| `calls.py` | The stack of user calls, returns, finish breakpoints |
| `frames.py` | Stacks, locals and step messages |
| `values.py` | Numbers, strings, pointers, type names |
| `heap.py` | Heap objects and the STL readers |
| `sparse.py` | Sparse arrays and patches, made when a step is sent |
| `loads.py` | Read hints from `reads.o` |
| `failures.py` | Signals, sanitizer and libstdc++ checks |
| `gcov.py` | Line hits |
| `protocol.py` | Writing to fd 3 |

`typemap.json` picks how each STL type is read (pretty printer, raw memory, or as a record). It is JSON because GDB's Python has no YAML parser.

### Stepping

- Every statement row of a `main.cpp` function gets a breakpoint, except its prologue. The rows come from the tracer's own DWARF parser, because GDB's table drops the row of a one-line loop's back edge.
- Library code has no breakpoints and runs at full speed. A callback from it, like a `sort` comparator, stops at its own rows.
- Breakpoints go in once `main` starts and come out when `main` returns. Global constructors and destructors run untraced.
- `set breakpoint always-inserted on` keeps GDB from removing and reinserting 700 breakpoints at every stop.
- A stop on the same line as the last step is a new step only when the code jumped back. A one-line loop then gives one step per iteration.
- GCC puts some code on the closing `}`. A stop there is held back: if the function then returns, it was the epilogue and the step is sent; if not, it was a temporary and the step is dropped.
- Compiler-generated functions (implicit constructors, a lambda's helpers) get no breakpoints.

### Calls and returns

- The tracer keeps its own stack of user calls. A stop in a new frame is a call step. Library frames between two user calls are hidden.
- Only the innermost call has a `FinishBreakpoint`. GDB checks every finish breakpoint at every stop, which made deep recursion five times slower.
- The return step shows the frame as it was at its last stop, plus `returnValue`.
- Frames left by an exception, `exit()` or `longjmp` are dropped at the next stop and get no return step.
- On arm64 a struct returned in memory is read from the address saved at the call, because GDB 14 reads a register that no longer holds it.

### Values

- Numbers, `bool`, `char` and enums are inline. `float` uses the shortest text that reads back as the same 32-bit value.
- `std::string` and `const char*` are strings, cut at 1,000 bytes.
- A `struct` or `class` from `main.cpp` is a record. A pointer to one is followed (at most 32 hops). Any other pointer gets a `target` only when it points into an array recorded in the same step.
- Library types not in the type map are `opaque`. Memory that can't be read is `unavailable`, never a crash.
- Locals come in declaration order. A local not yet initialized on its own line shows as `uninit`.
- Globals are a frame of their own, `globals`.
- At most 500 objects per step.

### Arrays

Arrays of more than 64 scalars (C arrays, `std::array`, `vector`) are sent sparse: a default value plus the cells that differ. Each is read with one memory read per step. After the first step, only the changed cells go out, as a `patch`.

The patch is made when the step is sent, not when the snapshot is taken, because a snapshot at a `}` can be dropped and a return step reuses an older snapshot. The diff compares 4 KB blocks, then 64-byte chunks, then cells, so one changed cell in 200,000 ints costs 0.02 ms.

Other containers keep their first 100 items. At 1,000, a big `map` through the pretty printers took 13 s per 1,000 steps.

### C++ reads

The build makes every load in `main.cpp` call a hook in `reads.o`, which appends the address to a 4,096-entry buffer. At each step `loads.py` reads the buffer, clears it, and maps each address to the innermost recorded array that holds it. That gives the cell.

A load inside library code compiled into `main.cpp` counts, like `std::max(dp[c], …)`. A constant index into a named C array (`a[0]`) doesn't: GCC proves it in bounds and leaves the call out. More than 4,096 loads since the last step sends no reads. `reads.o` must be built without the sanitizer, or each hook would call itself.

### Signals and safety checks

- A signal gives one `exception` step at the current line, then `exit {kind: "signal"}`. An uncaught C++ exception shows as `SIGABRT`.
- A `SIGSEGV` close to the stack pointer is `recursion_too_deep`. Most deep recursion hits the 256 MB memory limit first and ends as `memory_limit`.
- When the program dies of `SIGKILL` (the out-of-memory killer), the tracer kills itself too, so the core reports `memory_limit` from the sandbox.
- With safety checks on, the tracer breaks on the UBSan and libstdc++ report functions. It reads their arguments from registers, makes the error step on the user's line, then lets the program finish untraced.

### Stdin and output

GDB's fd 0 is `/work/stdin` before `run`, and the program inherits it. The program writes its own fd 1 and 2. After each wire line, the tracer keeps the program stopped until viz-shim has read fd 3, or later output could overtake the line. It waits with `sched_yield`: a 10 µs sleep made 1,000 steps take 1.5 s instead of 0.2 s.

### When the tracer fails

It sends a `log` naming the exception type and the tracer's file and line for each frame, innermost first: `KeyError at heap.py:62 < frames.py:40 < trace.py:91`. Never the exception's message, which can hold user data. Then `exit {kind: "internal_error"}`.

### Known limits

- `longjmp` isn't followed.
- Every signal is fatal, even one the program handles.
- A frame unwound by an exception can show one step at a cleanup line.
- Containers read through the pretty printers keep 100 items, and their window can't move.
- A failed safety check after the step limit, or before `main`, gives no error step.

## Inside the trace core

`tracecore.Recorder` reads the three streams and builds the trace. It isn't safe for concurrent use, and doesn't need to be: the sandbox calls its writers from one goroutine.

### Reading

- fd 3 is split into lines. A line longer than the whole trace budget is the size limit. Each line is checked against the schema, then decoded into the generated wire types.
- Messages out of order (`step` before `hello`, anything but `log` after `exit`) make the run malformed.
- Output waits in a buffer and is attached to the next step. After the step limit it goes to the tail.

### Transform

| Stage | What happens |
|---|---|
| IDs | Frame ids become `f0, f1…` and object ids `o1, o2…`, in order of first appearance |
| Cuts | 100 frames, 500 objects, 1,000 characters per string, 1,000 items per container |
| Internals | Locals marked `internal` are dropped unless `showInternals` is on |
| Sparse arrays | The core keeps each array's cells and applies patches. A patch that doesn't fit the array is malformed |
| Reads | `reads` become the step's `access` list |
| Keyframes | Every 50th step carries everything |
| Deltas | Other steps carry only the frames and objects that changed, plus `removedObjects` |

Malformed input fails the run with `ErrMalformed`. The error names the line number and the failed rule, never the content.

### Limits

| Limit | Default | When hit |
|---|---|---|
| Steps | 1,000 | Not a kill. The program finishes untraced; `exit.kind = step_limit` |
| Trace size | 20 MB | Kill. `truncation size_limit` |
| Output | 64 KB | Kill. `exit.kind = output_limit` |
| Wall time | 15 s | Kill. `exit.kind = timeout` |
| Memory | 256 MB | Kill by the sandbox. `exit.kind = memory_limit` |
| Objects, frames, strings, items | 500 / 100 / 1,000 / 1,000 | Cut in place |
| Reads per step | 1,000 | That step has no `access` |

### Finishing

`Finish` picks the exit in this order: output limit, size limit, the tracer's own `exit`, time limit, memory limit, signal. Anything else is `internal_error`, so a tracer that dies silently is our bug, not the user's.

`Chunks()` cuts the steps into chunks of 250. 250 is a multiple of the keyframe interval, so every chunk starts on a keyframe and the player can open any chunk alone.

## Trust boundary

A Python program shares the tracer's process, so it can write fake messages to fd 3 or kill the tracer. That is accepted: it can only spoil its own trace. All the defenses are in the core: every line is checked against the schema, every limit is counted outside the sandbox, every read is bounded, and errors never quote tracer output.

## Not built yet

- G2: keep `settrace` or move the Python hooks to `sys.monitoring`.
- Sparse Python lists. They stay dense, cut at 1,000 items.
- `target` for a C++ pointer into a `vector`.
- The C++ tracer under `make typecheck`.
