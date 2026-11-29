# Sandbox

Every job runs the user's program in a sandbox. The worker uses it through the `Sandbox` port (`internal/ports/sandbox.go`). There are two implementations, and both pass the shared tests in `internal/ports/sandboxtest`:

- **nsjail** (`internal/adapters/nsjail`): production.
- **Docker** (`internal/adapters/dockersandbox`): development on laptops, macOS included. Not a security boundary.

## The port: one box per job

A C++ job compiles `main.cpp` and then runs GDB on the result, so both commands need the same `/work`. So the port works in boxes:

- `Start` creates a box for one job and writes the source and `stdin` into `/work`.
- `Run` runs one command in it. `/work` survives between runs.
- `Close` destroys it.
- `Sweep` removes boxes left behind by a crash. The worker calls it every minute.

### What `Run` returns

| What happened | `Run` returns | Box afterwards |
|---|---|---|
| The program exited with code n | `Exit{Code: n}` | Usable |
| A signal killed it | `Exit{Signal: s}` | Usable |
| It ran out of memory | `Exit{Signal: 9, Limit: LimitMemory}` | Usable |
| The context deadline passed | `Exit{Limit: LimitTime}` | Dead |
| The context was canceled | `ctx.Err()` | Dead |
| One of your writers returned an error | That error | Dead |
| The shim's stream was broken | A plain error | Dead |
| The sandbox itself failed | An error wrapping `domain.ErrInfra` | — |

Only `ErrInfra` is retried. A broken stream is a plain error on purpose: the user's program can break its own stream, and that must not cause a retry.

### Rules for callers

- Pass all three writers (stdout, stderr, wire). They are called from one goroutine in the order the data arrived, so one writer can serve two streams.
- Enforce output and trace limits by returning an error from a writer. `Run` then kills the box.
- Enforce wall time with the context deadline, not your own timer.
- Close with a context that isn't canceled. The job's context may be done already.
- Never `Run` again on a dead box.
- Stdin is a file. The program's fd 0 is `/dev/null`; the tracers read `/work/stdin`.

## viz-shim and the frame stream

The tracer writes to fd 3, but `docker run` can't hand fd 3 to the host. So every command runs under `viz-shim` (`cmd/viz-shim`), a small static binary in the runner image. It starts the command with pipes on fd 1, 2 and 3 and writes everything it reads to its own stdout as frames. When the command exits, it kills the process group, drains the pipes and writes an exit frame.

A frame is one byte of stream id, a 4-byte big-endian length, then at most 64 KiB of payload:

| Stream id | Payload |
|---|---|
| 1 | stdout |
| 2 | stderr |
| 3 | fd 3 (wire NDJSON) |
| 4 | Exit code, then signal, each a big-endian uint32. Always last |

Output must land on the right step, so order matters. Each time the shim wakes, it counts the bytes waiting on fd 3, empties fd 1 and 2, then forwards exactly the fd 3 bytes it counted. Output written before a wire line therefore goes out ahead of it. The other direction needs the tracer: the C++ tracer keeps the program stopped until fd 3 is empty. The Python tracer sends output on fd 3 itself, so it needs no wait.

The shim protects itself, because a dead shim loses the exit frame:

- The program gets `oom_score_adj` 1000, so the out-of-memory killer picks it, not the shim.
- It runs with `GOMAXPROCS=1`. Its threads count toward the box's 32 PIDs, and a fork bomb could otherwise take the one it needs.

The stream is hostile. The user's program runs as the same user as the shim and can write anything to its stdout. `shim.Reader` uses one fixed 64 KiB buffer, rejects anything malformed, and is fuzzed. The wire messages inside it are still checked against the schema by the core.

A background process that calls `setsid` escapes the kill and keeps the pipes open. The run then ends at the deadline as `LimitTime`.

## The nsjail sandbox

vizd runs as root in a privileged container and starts nsjail once per `Run`. `nsjail.New(ctx, cgroup, boxes, images)` takes three directories:

- `cgroup`: a cgroup v2 directory with the `cpu`, `memory` and `pids` controllers on. `scripts/nsjail-cgroups.sh` sets up `/sys/fs/cgroup/viz` and then runs vizd.
- `boxes`: each box's `/work`. The jail user (65534) must reach it, so every directory on the path needs mode 0755. A `t.TempDir()` (0700) doesn't work.
- `images`: unpacked runner images. A jail's root is `<images>/<manifest image>`, e.g. `/opt/viz/rootfs/viz-runner-python:3.12.15-1`.

In production these are `/sys/fs/cgroup/viz`, `/var/lib/viz/boxes` and `/opt/viz/rootfs`.

`Start` makes `<boxes>/<job>.<start time>.<random>`, mounts a 64 MiB tmpfs on it, writes the files, and makes a cgroup of the same name. The name carries the start time so the janitor can spot leftovers. Each `Run` starts a fresh jail over that `/work`:

| Setting | Value |
|---|---|
| Root | the unpacked image, read-only. Only `/work` is writable |
| Devices | `/dev/null`, `/dev/zero`, `/dev/random`, `/dev/urandom` from the host |
| Namespaces | user, mount, PID, network, IPC, UTS, cgroup. No network |
| User | 65534, mapped to 65534 outside. Never root on the host |
| Capabilities | none, `no_new_privs` |
| Seccomp | a denylist (`mount`, `unshare`, `setns`, `bpf`, …). `ptrace` stays allowed for GDB |
| ASLR | off, so runs are repeatable |
| Limits | memory from `SandboxSpec.Memory` with no swap, 32 PIDs, one CPU, 256 MiB stack, 64 MiB files, 1,024 open files |

Out-of-memory kills are read from the box cgroup's `memory.events`. nsjail exiting 255 means it couldn't set up the jail; the adapter returns `ErrInfra` with nsjail's log. A missing `nsjail` binary, a cgroup without the controllers, or an image that isn't unpacked are `ErrInfra` too.

The janitor: `New` kills and removes every child cgroup and every directory in `boxes`, so it assumes one worker per pair of directories. `Sweep` does the same for boxes that started 2 minutes or more ago.

## The Docker dev sandbox

It exists because nsjail doesn't run on macOS. It is not a security boundary, and vizd refuses it outside dev and test:

| `VIZ_ENV` | `VIZ_SANDBOX` unset | `docker` | `nsjail` |
|---|---|---|---|
| `dev` | docker | allowed, with a warning | allowed |
| `test` | refused | allowed, with a warning | allowed |
| `staging`, `prod` | refused | refused | allowed |

One container per box, with the same limits as the jail where Docker allows it: no network, read-only root, a 64 MiB tmpfs on `/work`, user 65534, no capabilities, 32 PIDs, one CPU. `docker-init` is PID 1 to reap orphans. Each `Run` is a `docker exec` of `viz-shim`. A kill is `docker kill` of the whole container, so a box that hit a limit is dead.

Three things look odd and are needed:

- **Files go in with `tar`.** `CopyToContainer` can't write into a tmpfs on a read-only root: it reports success and the file never shows up.
- **Out-of-memory comes from `memory.events`.** Docker's `OOMKilled` flag arrives a few milliseconds late and misses about 40% of kills.
- **The seccomp profile allows one `personality` call.** `seccomp.json` is Docker's default profile plus `ADDR_NO_RANDOMIZE`, so GDB can turn ASLR off. Updating the profile means adding that rule again; the `aslr can be turned off` test catches it.

### Architecture check and janitor

`Start` refuses an image built for another architecture, because GDB's `ptrace` fails under emulation. Run `make images` to fix it.

`Sweep` removes containers labelled `viz.job` that started 2 minutes or more ago. A job never lives that long, so a dev worker, `vizctl` and parallel test packages can share one Docker daemon without removing each other's boxes.

## Not built yet

- A seccomp allowlist per runner image, before GA (BE-02 §5).
- A check that runner images have no setuid binaries or network tools (BE-02 §5).
- Runner images unpacked on each node, the worker pod spec, and a sandbox self-check in `/readyz` (BE-13 §3).
