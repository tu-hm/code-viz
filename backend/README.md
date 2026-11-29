# Backend

The Go service `vizd` (API and worker), the CLI `vizctl`, and the tracers. Run every command from this `backend/` directory.

## Prerequisites

- **Go.** The version comes from `go.mod`, and any recent Go downloads it. If your Go package sets `GOTOOLCHAIN=local` (Fedora does), run `go env -w GOTOOLCHAIN=auto`.
- **Docker with Compose v2.** macOS: Docker Desktop or OrbStack. Linux: Docker Engine and `docker-compose-plugin`, and add yourself to the `docker` group (`sudo usermod -aG docker $USER`, then log in again).
- **make and git.** gcc too, but only for `go test -race`.
- **Node 24 and pnpm**, only for `make gen` and `make typecheck`.

`scripts/setup.sh` checks all of these.

## Run it

```sh
make dev
```

This builds the runner images, starts MySQL and SeaweedFS in Docker, runs the migrations, loads the sample traces, and starts `vizd --role=all` with hot reload. The first run takes 10 minutes or more, because the C++ runner image compiles GDB. Later runs use Docker's cache.

Check it from another terminal:

```sh
curl -i http://127.0.0.1:8080/healthz   # 200: the process is up
curl -i http://127.0.0.1:8080/readyz    # 200: MySQL is reachable
```

Ctrl-C stops vizd. `make down` stops the containers and keeps the data; `make reset` deletes it too.

Visualize a program:

```sh
curl -si -X POST http://127.0.0.1:8080/api/v1/visualizations -H 'Content-Type: application/json' \
  -d '{"language":"python3","source":"x = [1, 2]\nprint(x)\n","stdin":"","options":{"maxSteps":1000,"startAtLines":[]},"context":{"problemCode":null,"client":"curl"}}'
curl -s 'http://127.0.0.1:8080/api/v1/visualizations/<id>?wait=20&since=0'   # repeat until completed
```

### Sample traces

`make seed` (part of `make dev`) loads every golden trace in `fixtures/` as a completed visualization, without running anything. To list their IDs:

```sh
make seed 2>&1 | jq -r 'select(.msg == "fixture seeded") | "\(.fixture) \(.visualization_id)"'
```

Run it with vizd stopped, or the worker may grab a fixture's job first.

## Trace one program

`vizctl trace` runs a program in the Docker sandbox, the same way the worker does, and prints the trace. It needs the runner images (`make images`).

```sh
go run ./cmd/vizctl trace --lang python3 fixtures/python/aliasing/main.py < fixtures/python/aliasing/stdin > trace.json
go run ./cmd/vizctl trace --lang cpp17-gcc fixtures/cpp/stl/main.cpp < /dev/null > trace.json
go run ./cmd/vizctl validate trace.json   # silent when the trace is valid
```

`--lang` is the `id` in `adapters/*/manifest.yaml`.

## The dev sandbox

On a laptop, jobs run in Docker containers instead of nsjail, which doesn't run on macOS. **It is not a security boundary**, so vizd refuses it outside `VIZ_ENV=dev` or `test`. Runner images must match your CPU architecture, because GDB doesn't work under emulation; `make images` builds them for your machine. More in the [sandbox doc](../docs/backend/architecture/sandbox.md).

## Commands

| Command | What it does |
|---|---|
| `make dev` | Build runner images, start the stack, seed, run vizd with hot reload |
| `make down` / `make reset` | Stop the containers; `reset` also deletes the data |
| `make seed` | Create the bucket and load the sample traces |
| `make test` | Build the runner images, then `go test ./...`. Needs Docker |
| `make test-nsjail` | nsjail sandbox tests, in a privileged container |
| `make images` | Build the vizd and runner images for this machine |
| `make golden-update` | Rewrite the golden traces from real runs. Read the diff before committing |
| `make gen` | Regenerate Go, TypeScript and Python types from `api/` and `schema/`, and the sqlc code |
| `make lint` / `make fmt` | golangci-lint / goimports and gofmt |
| `make vuln` | govulncheck |
| `make typecheck` | pyright strict on the Python tracer |
| `make check` | Everything above plus `go mod tidy` and codegen drift. Run before pushing |
| `go run ./cmd/vizd migrate up\|down\|status` | Database migrations. Needs `MYSQL_DSN` |

Settings come from `.env.example`, then `.env` if it exists. To change one, copy `.env.example` to `.env` and edit the copy.

## Ports

All on 127.0.0.1.

| Port | Service |
|---|---|
| 8080 | vizd |
| 13306 | MySQL: user `viz`, password `viz`, database `viz` |
| 8333 | SeaweedFS S3 API, no auth |
| 4318, 16686 | Jaeger, only with `docker compose --profile tracing up -d jaeger` |

## Look at the data

MySQL:

```sh
docker compose exec mysql mysql -uviz -pviz viz
mysql -h 127.0.0.1 -P 13306 -uviz -pviz viz   # with a local client; -h 127.0.0.1, not localhost
```

Object storage (any keys work, but the CLI needs some):

```sh
export AWS_ACCESS_KEY_ID=viz AWS_SECRET_ACCESS_KEY=viz AWS_REGION=us-east-1
aws --endpoint-url http://127.0.0.1:8333 s3 ls s3://viz-traces --recursive
aws --endpoint-url http://127.0.0.1:8333 s3 cp s3://viz-traces/<key> - | gunzip
```

Metrics and tracing are off by default. `VIZ_METRICS=true` serves Prometheus metrics at `/metrics`. Setting `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` sends spans to Jaeger, at http://127.0.0.1:16686.

## Common problems

- **`Cannot connect to the Docker daemon`:** start Docker. On Linux, `permission denied … docker.sock` means you aren't in the `docker` group yet.
- **`address already in use`:** find the process with `lsof -nP -iTCP:13306 -sTCP:LISTEN` (Linux: `ss -ltnp`) and stop it, or change the port in `compose.yaml` and `.env`.
- **Tests can't find Docker** (`rootless Docker not found`, or no `/var/run/docker.sock`): OrbStack, Colima and some Docker Desktop setups use a context. Run `export DOCKER_HOST=$(docker context inspect --format '{{.Endpoints.docker.Host}}')`.
- **Wrong architecture:** `docker image inspect --format '{{.Architecture}}' vizd-worker:dev` must match `uname -m`. Rebuild with `make images`, and don't pass `--platform linux/amd64` on an Apple silicon Mac.
- **`Access denied for user 'viz'`:** check you're on port 13306, not 3306. If 13306 refuses too, the data predates a change in `compose.yaml`: `make reset`.
- **MySQL won't become healthy:** `make reset`.
