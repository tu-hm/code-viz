# Code Visualizer

Paste a Python or C++ program, run it once, and step through it in the browser: the call stack, the heap, pointers and big arrays at every line. Built for competitive-programming students.

![Demo: a C++ binary search, then Python list aliasing, traced and stepped through](docs/assets/demo/demo.gif)

The demo is a real run against `make dev`: the C++ and Python starter programs, each traced once in the sandbox and replayed in the browser. [MP4 version](docs/assets/demo/demo.mp4).

| C++: the vector with `l`, `mid` and `r` marked on it | Python: `a` and `b` point at the same list, `c` is a copy |
|---|---|
| ![C++ binary search at step 23](docs/assets/demo/cpp-binary-search.png) | ![Python heap with aliasing at step 9](docs/assets/demo/python-heap.png) |

### Graphs

An adjacency list can be drawn as a graph. Below, a BFS over 9 nodes and 11 edges: the edges arrive as the input is read, then each node gets its `dist` as the queue reaches it. The layout stays fixed from step to step, and the current node `u` and the edge being checked are marked. Played at 2.4× speed. [MP4 version](docs/assets/demo/demo-graph.mp4).

![Demo: BFS on a 9-node graph, with adj drawn as a graph and dist shown on each node](docs/assets/demo/demo-graph.gif)

![BFS at step 130: node 6 is current, edge 6–8 is being checked](docs/assets/demo/cpp-bfs-graph.png)

## How it works

1. The browser sends the program to the API.
2. A worker runs it in a sandbox under a tracer, which records a snapshot at every step.
3. The trace core checks the snapshots and stores them as a compact trace in object storage.
4. The browser downloads the trace and replays it.

## Layout

```text
backend/    Go service (API and worker), the tracers, the HTTP and trace contracts
web/        TypeScript browser app: the IDE and the trace player
docs/       architecture, guides and conventions
memory/     decisions made while building that the code doesn't show
```

## Getting started

You need macOS or Linux, Go, Docker with Compose v2, make and git. For the web app, also Node 24 and pnpm 12. Each half has a setup script that checks what's missing and prints how to install it.

Backend, at http://127.0.0.1:8080:

```bash
cd backend
scripts/setup.sh
make dev
```

Web app, at http://localhost:5173, with the API mocked:

```bash
cd web
scripts/setup.sh
pnpm install
pnpm dev
```

The first `make dev` builds the runner images, which compiles GDB, so expect 10 minutes or more. Details are in [backend/README.md](backend/README.md) and [web/README.md](web/README.md).

## Where to read

| Read | For |
|---|---|
| [docs/](docs/README.md) | How the backend is built, how to add a language, run tests, write migrations; the design system |
| [AGENTS.md](AGENTS.md) | Rules for backend code, tests and commits |
| [web/AGENTS.md](web/AGENTS.md) | Rules for frontend code |
| [memory/](memory/README.md) | Why things are the way they are |

## Rules in one breath

- The contracts in `backend/api/openapi.yaml` and `backend/schema/` come first. Change them, run `make gen`, and commit the contract, the generated code and the callers together.
- Commit messages are one line in Conventional Commits form: `fix(mysql): stop job writes after the lease is lost`.
