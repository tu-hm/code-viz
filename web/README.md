# Web

The browser app: the IDE, the trace player it embeds, the design system, and the trace fixtures every view is built against. Rules for the code: [AGENTS.md](AGENTS.md). Visual rules: [design system](../docs/frontend/design-system.md).

## Layout

```text
apps/ide/          the IDE app: editor, Visualize, API client (Vite, React 19 with React Compiler, Tailwind v4)
packages/player/   @viz/player: trace types, loader, engine in a Web Worker, the player UI
packages/ui/       @viz/ui: design tokens, theme, fonts, primitives
fixtures/          @viz/fixtures: sample traces in the API's shape, and a synthetic generator
scripts/           setup check, codegen
.claude/skills/    vendored agent skills
```

Packages export their TypeScript source. Only `apps/ide` has a build step.

## Getting started

You need Node 24, pnpm 12 and git. `scripts/setup.sh` checks them.

```bash
scripts/setup.sh
pnpm install
pnpm dev        # http://localhost:5173, with the API mocked in the browser
```

To use the real backend instead, run `make dev` in `backend/`, copy `apps/ide/.env.example` to `apps/ide/.env.development.local`, then `pnpm dev`.

## Commands

```bash
pnpm dev          # dev server
pnpm test         # Vitest in every package
pnpm lint         # ESLint (warnings fail), then Prettier --check
pnpm fmt          # Prettier --write, then ESLint --fix
pnpm typecheck    # tsc in every package
pnpm build        # production build; fails if React Compiler can't compile a component
pnpm gen          # TS types from the backend's OpenAPI and trace schema
pnpm check        # everything above plus a codegen drift check; CI runs this
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `VITE_API_BASE_URL` | `http://localhost:8080/api/v1` | API base when the mocks are off |
| `VITE_USE_MSW` | `true` under `pnpm dev` | Answer API calls in the browser. Never in production builds |
| `VITE_FLAGS` | `visualize` under `pnpm dev` | Comma-separated feature flags, read with `useFlag()`. An unknown name stops the app |

`pnpm dev` loads `apps/ide/.env.development`. Put your overrides in `apps/ide/.env.development.local` (git-ignored).

## Mock API

The mocks in `apps/ide/src/mocks/` answer every endpoint from the examples in `backend/api/openapi.yaml`, so they follow the contract. Pick a case with `?scenario=`:

| Scenario | What you get |
|---|---|
| `completed` (default) | A finished visualization of the `cpp-binary-search` fixture |
| `slow-tracing` | `queued`, `building`, `tracing` with progress, then `completed` |
| `failed-build`, `unsupported-module` | A compile error, or a blocked `import numpy` |
| `build-warnings` | Completed, with two compiler warnings |
| `runtime-error` | Completed with an index-out-of-range error |
| `step-limit`, `timeout`, `output-limit` | Completed, cut by that limit |
| `nothing-traced` | Completed with no steps; the output is in the tail |
| `internal-error`, `canceled` | `failed` with `sandbox_error`, or `canceled` |
| `busy`, `rate-limited`, `server-error` | `503`, `429` or `500` |
| `expired`, `not-found` | The create works; the first poll gets `410` or `404` |

## Fixtures

Each folder in `fixtures/` is one trace, split into chunks as the API serves them, with its source and stdin. `loadFixture(name)` returns `{ header, chunks, source, stdin, tail }`, and `fixtureNames` lists them all. `synthetic-1000` and `synthetic-5000` are generated at load time, for performance work.

Open one in the player under `pnpm dev`: `http://localhost:5173/?fixture=python-aliasing&step=9`.

`python-aliasing`, `python-exception`, `cpp-binary-search`, `cpp-dp-grid` and `cpp-fib-memo` are written by hand; edit them directly. The rest are copied from real runs (the backend's goldens, `make dev` or `vizctl trace`). Don't edit those by hand: record them again. `fixtures.test.ts` checks every fixture against the trace schema, and also checks the rules the schema can't: chunks of 250 steps that start on a keyframe, and a heap that matches what the stack reaches.

## Generated code

`pnpm gen` writes `packages/player/src/gen/trace.ts` and `apps/ide/src/gen/api.ts`. `make gen` in `backend/` runs it too. Never edit them. `Value.t` and `HeapObject.kind` stay open types, so every `switch` over them needs a fallback.

## Agent skills

`.claude/skills/` holds plain copies of three skills from [vercel-labs/agent-skills](https://github.com/vercel-labs/agent-skills), so a fresh clone needs no network ([why](../memory/frontend/vendored-agent-skills.md)). [AGENTS.md](AGENTS.md#agent-skills) wins where they disagree. Don't edit the copies; to refresh one, install it fresh in a scratch directory and copy it over:

```bash
cd "$(mktemp -d)" && npx skills add vercel-labs/agent-skills --skill vercel-composition-patterns -a claude-code --copy -y
```

## Common problems

- **Mock data when you expected the backend:** run `VITE_USE_MSW=false pnpm dev`.
- **`Failed to fetch` on port 8080:** the backend isn't running. Start Docker, then `make dev` in `backend/`.
- **CORS errors:** check `CORS_ORIGINS` in `backend/.env` includes `http://localhost:5173`, then rerun `make seed`.
- **`make gen` says `pnpm: command not found`:** install pnpm and run `pnpm install` here first.
- **`ERR_PNPM_MINIMUM_RELEASE_AGE_VIOLATION`:** that version is less than 7 days old. Pin an older one, or wait. See [Dependencies](AGENTS.md#dependencies).
- **`Port 5173 is already in use`:** another `pnpm dev` is running. Vite won't move to another port, because 5173 is the origin the API allows.
