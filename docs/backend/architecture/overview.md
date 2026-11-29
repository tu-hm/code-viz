# Backend overview

The backend is one Go module in `backend/`. It runs a user's program once in a sandbox, records every step, and stores the result as a trace the browser replays. The full design is spec §7; this page is the map. The rules for changing the code are in [AGENTS.md](../../../AGENTS.md).

## Binaries

| Binary | Job |
|---|---|
| `cmd/vizd` | The service. `--role=api` serves HTTP, `--role=worker` runs jobs, `--role=all` does both |
| `cmd/vizctl` | Developer CLI. `vizctl trace` runs one program end to end in the Docker sandbox; `vizctl validate` checks a trace file |
| `cmd/viz-shim` | Lives in every runner image. Carries the program's fd 1, 2 and 3 out of the sandbox as one stream |

## Packages

```mermaid
flowchart TB
  cmd["cmd/vizd · cmd/vizctl<br/>wire everything together"]
  transport["internal/transport/http"]
  app["internal/app"]
  ports["internal/ports<br/>the only interfaces"]
  pure["internal/domain · internal/tracecore<br/>standard library only"]
  impl["internal/adapters<br/>nsjail · dockersandbox · mysql · blobstore · manifest"]
  cmd --> transport --> app
  app --> ports
  app --> pure
  impl -. implements .-> ports
  cmd --> impl
```

Dependencies point one way: `transport → app → domain`. Adapters implement ports, and only the binaries plug them in.

| Package | What it holds |
|---|---|
| `internal/domain` | Product rules and types: errors, manifests, IDs, limits, quota, retention, cache keys |
| `internal/tracecore` | Wire stream in, trace out. See [tracing](tracing.md#inside-the-trace-core) |
| `internal/app` | Use cases: `Worker` runs jobs, `Visualizations` serves the API, `Build` runs a build step |
| `internal/ports` | The six interfaces: `Sandbox`, `JobQueue`, `MetaStore`, `Events`, `BlobStore`, `Adapters` |
| `internal/adapters/nsjail` | Production sandbox. See [sandbox](sandbox.md) |
| `internal/adapters/dockersandbox` | Dev sandbox for laptops. Not a security boundary |
| `internal/adapters/mysql` | Migrations, sqlc queries, the job queue, `Store`, the change `Poller`, the retry helper `InTx` |
| `internal/adapters/blobstore` | Object storage over the S3 API (SeaweedFS in dev) |
| `internal/adapters/manifest` | Loads and checks every `adapters/*/manifest.yaml` |
| `internal/shim` | The `viz-shim` frame codec |
| `internal/transport/http` | HTTP handlers and the mapping from domain errors to the §8.7 error envelope |
| `internal/gen/` | Generated from `api/openapi.yaml`, `schema/*.json` and the SQL by `make gen`. Never edit |
| `adapters/<language>/` | One language: manifest, runner image, tracer |
| `fixtures/<language>/<case>/` | Test programs and the traces they must produce |

## One visualization, end to end

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as vizd api
  participant D as MySQL
  participant W as vizd worker
  participant S as Sandbox
  participant O as Object storage
  B->>A: POST /visualizations
  A->>D: insert trace + job
  W->>D: lease the job
  W->>S: build, then trace
  S-->>W: fd 1/2/3 through viz-shim
  W->>W: tracecore: validate, IDs, deltas, limits, chunks
  W->>O: put chunks
  W->>D: mark completed
  B->>A: GET /visualizations/{id}?wait=20
  A-->>B: signed chunk URLs
  B->>O: fetch chunks
```

## The worker

`app.Worker` runs one job at a time per process.

- A job goes `queued → building → tracing → completed`. A failed build ends it as `failed`. A language with no build skips `building`.
- The worker holds a 45 s lease on the job. Once a second it writes progress, or checks that it still holds the lease. If the lease is lost, the job stops at once and writes nothing more.
- The program's own ending (exit, crash, timeout, a limit) completes the trace and is never retried. Only `domain.ErrInfra` (sandbox, storage) requeues the job, and only once.
- On SIGTERM it stops claiming and gives the running job 25 s, then requeues it.
- An empty queue is polled every 200 ms, slowing to 1 s when it stays empty.

## The API

`app.Visualizations` serves spec §8 under `/api/v1`.

- **Callers.** A valid bearer token makes the caller `user:<sub>`. No token makes them `ip:<hash of the IP>`. A bad token is `401`.
- **Create** runs in one transaction: take quota, then reuse a trace with the same `cache_key` or insert a new one with a job. Locks are always taken in the order `usage_daily → traces → visualizations → jobs`. A repeated `Idempotency-Key` within 24 h returns the first result.
- **Get** can wait: with `wait` and `since` the request parks until the trace changes. `mysql.Poller` checks for changed traces every 250 ms while anyone is waiting.
- **Share** copies the chunks from the 7-day prefix `t7/` to the 90-day prefix `t90/`, then makes a link row for the same trace.
- **Cleanup** runs every 24 h under `api` and deletes expired rows and their chunks. It doesn't run on workers, which can't delete objects.

## Rules that shape the code

- A language is data: a manifest and a runner image. Go code never branches on a language name.
- The Go and TypeScript types are generated from `api/openapi.yaml` and `schema/*.json`. CI fails on drift.
- Everything that comes out of the sandbox is hostile. The core validates every message and enforces every limit itself.
- There are two stateful systems, MySQL and object storage. No Redis, no message broker.
