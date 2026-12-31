# Enzy HTTP Benchmarks

Reproducible, interleaved 5-way HTTP benchmark suite for **Enzy v0.1.0** (`enzy gen` + `enzy sql --engine sqlite` + `enzy_wire` + `enzy_auth` + `enzy_reactor`, 100% pure Rul, zero Rust/C/C++/Go/TS server code in this repository).

For the full published 5-way comparison report (Enzy v0.1.0 vs C++ `uWebSockets`, Rust Axum, Go `net/http`, and Hono on Bun), see [`docs/BENCHMARKS.md`](../docs/BENCHMARKS.md).

## Repository Hygiene Boundary

This repository stays strictly **pure Rul** (plus the Python stdlib test/benchmark harness). Only the pure-Rul Enzy benchmark application (`benchmarks/enzy_orders/`) and the pure-Python runner (`benchmarks/run.py`) live here. Reference implementations for non-Rul stacks (C++, Rust Axum, Go, Hono+Bun) and any optional native load generator live outside this repository and are passed to `benchmarks/run.py` via CLI flags.

## Workload Contract (`benchmarks/enzy_orders/`)

Every target implements the exact same HTTP/1.1 contract, SQLite schema (`benchmarks/enzy_orders/schema.sql`), PRAGMAs (`journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`), prepared statements (`benchmarks/enzy_orders/queries.sql`), and freshly seeded 1,000-row dataset per round:

| Endpoint | Auth | Work | Success / Error Contract |
|---|---|---|---|
| `GET /health` | `scheme="none"` | Baseline HTTP/1.1 framing + routing, no DB | `200 {"ok":true}` |
| `GET /v1/orders/:id` | `X-API-Key` + `orders.read` | Constant-time SHA-256 key verification + RBAC scope check + prepared SQLite `SELECT` + JSON serialization | `200` order JSON (`400` invalid id, `401`/`403` auth, `404` missing) |
| `POST /v1/orders` | `X-API-Key` + `orders.write` | Constant-time SHA-256 key verification + RBAC scope check + `application/json` media-type check + JSON `@body` schema & bounds validation + prepared SQLite `INSERT ... RETURNING id` + JSON serialization | `201` created order JSON (`401`/`403` auth, `415` media type, `400` malformed/empty JSON, `422` schema/bounds) |

## Building the Enzy Target

```bash
./scripts/build.sh deps
./scripts/build.sh cli
./benchmarks/enzy_orders/build.sh --optimize --listen 127.0.0.1:18080
```

Region footprint: `14/64` total (`5/5` Enzy runtime + `4` `json_tape` + `4` `sqlite_stmt` + `1` `dbrt.st`, `0` custom application regions).

## Running Interleaved Benchmarks

`benchmarks/run.py` uses pure Python stdlib and supports `--targets enzy,cpp,axum,go,hono-bun`:

- Pins the server under test to a single logical CPU (`--server-cpu 0`, plus `GOMAXPROCS=1` for Go) for apples-to-apples single-reactor / 1-worker parity.
- Automatically excludes the server CPU and its SMT/HT sibling when pinning the load generator (`--loadgen-cpus auto`).
- Rotates target execution order across rounds (Latin-square rotation) against freshly seeded SQLite WAL databases.
- Runs a 14-assertion HTTP contract smoke test on Round 1 for every target.
- Measures cold start to `GET /health` `200`, idle `VmRSS`, peak `VmHWM`, `server_cpu_pct`, `loadgen_cpu_pct`, throughput (RPS), latency percentiles (`p50`/`p95`/`p99`), and verifies `0%` HTTP errors and 100% valid JSON on every response.
- On a machine that also runs other programs, add `--max-outside-load 40`: a measurement during which processes outside the benchmark used more than `40%` of one CPU is repeated, at most `--max-repeats` times (default `3`), after waiting up to `60` s for quiet. The attempt with the least outside load counts, whatever its result was, and `results.json` keeps every attempt.
- Note: `enzy_orders` embeds its listen address at build time (`benchmarks/enzy_orders/build.sh --listen 127.0.0.1:<port>`), so passing a custom `--port` to `benchmarks/run.py` requires rebuilding `enzy_orders` with the matching `--listen`.

### Pure-Python Multi-Process Driver (Zero Dependencies)

```bash
python3 benchmarks/run.py \
  --targets enzy \
  --enzy-bin build/bench-orders/enzy_orders \
  --driver python \
  --rounds 5 \
  --concurrency 1,16,64 \
  --duration 2.5 \
  --warmup 0.8 \
  --out build/bench-results
```

### External Native Load Generator Mode (High-RPS 5-Way Comparison)

At high concurrency (`c=16`/`c=64`), even multi-process Python can become CPU-bound before C++/Enzy/Axum saturate a single core. Pass `--driver external --loadgen /path/to/loadgen` to drive all targets with an identical native keep-alive HTTP/1.1 load generator that emits one JSON line (`scenario`, `concurrency`, `elapsed_s`, `ok`, `errors`, `rps`, `p50_ms`, `p95_ms`, `p99_ms`, `loadgen_cpu_pct`) to stdout:

```bash
python3 benchmarks/run.py \
  --targets enzy,cpp,axum,go,hono-bun \
  --enzy-bin build/bench-orders/enzy_orders \
  --cpp-bin /path/to/cpp_orders \
  --axum-bin /path/to/axum_orders \
  --go-bin /path/to/go_orders \
  --hono-bun-script /path/to/hono-bun/server.ts \
  --driver external \
  --loadgen /path/to/loadgen \
  --loadgen-threads 6 \
  --server-cpu 0 \
  --loadgen-cpus auto \
  --rounds 5 \
  --concurrency 1,16,64 \
  --duration 2.5 \
  --warmup 0.8 \
  --out build/bench-results
```

Outputs `results.json` (raw per-round data + aggregated medians + environment metadata) and `summary.md` inside `--out`.
