<div align="center">

# Enzy

Compile-time wired web framework and offline typed SQL engine for [Rul](https://github.com/rul-lang/rul) — zero-allocation slab reactor (`io_uring` + `epoll` fallback), pull loop, single native binary.

**English** · [Tiếng Việt](./README.vi.md)

[![License: MIT OR Apache-2.0](https://img.shields.io/badge/License-MIT%20OR%20Apache--2.0-blue.svg)](./LICENSE-APACHE)
[![Rul: v1.3.3+](https://img.shields.io/badge/Rul-v1.3.3%2B-success.svg)](https://github.com/rul-lang/rul)

</div>

---

## Quick Start

Requires [`rul` v1.3.3+](https://github.com/rul-lang/rul) on `PATH`:

```bash
git clone https://github.com/creditbird/enzy.git
cd enzy
./scripts/build.sh deps          # fetch pinned rul stdlib and rul-ext into build/deps
./scripts/build.sh all           # check, region budget, test-core, and unified CLI E2E
./scripts/build.sh test-sockets  # reactor socket tests (plain and --optimize)
./scripts/build.sh gates         # 5-gate load and tail-latency suite
```

For real database verification (SQLite and PostgreSQL 18 round-trip, lock-release, and `:one` latency benchmark), run:

```bash
./scripts/test-sql-db.sh sqlite
ENZY_PG_CONTAINER=<pg18-container> ./scripts/test-sql-db.sh sqlite postgres
```

## Overview

**Enzy** brings declarative HTTP routing, auth/rate-limit middleware wiring, OpenAPI 3.1.0 + Scalar documentation, and offline schema-checked SQL binding to pure **Rul (`.rul` / `.rl`)** without heap reflection, runtime callback traps, or ORM allocations:

1. **Pull-Based Non-Blocking Reactor (`5` runtime regions)**:
   - `enzy_wire` (`cap 0x0`, 2 regions): HTTP/1.1 framing, `Transfer-Encoding: chunked`, `Expect: 100-continue`, `:param` / query decoding, and UTF-8 JSON writers.
   - `enzy_auth` (`cap 0x0`, 1 region): Constant-time API-key / Bearer / HS256 JWT verification with hardware `SHA-NI` + post-hash `wipe_sha` secret scrubbing (`92.55 ns/call`), RBAC scope checks, secret rotation, and sliding-window key/tenant rate limiting.
   - `enzy_reactor` (`cap NET | CLOCK | DIVERGE`, 2 regions): Single-reactor `io_uring` (with automatic `epoll` fallback via `RUL_IO_URING=0`) slab with adaptive zero-wait batching (`448` concurrent keep-alive connections, `128` request slots: `126` general + `2` reserved for `/health` and `/ready`), non-blocking write backpressure, `defer`/`resume`, optional external `eventfd` wakeup, and virtual-FD watermark throttling.
2. **Compile-Time Framework Wiring & OpenAPI (`enzy gen`, `enzy build`)**:
   - Unified pure-Rul CLI (`build/enzy`, `11/64` regions, `cap 0x138`, zero FFI).
   - Scans `# @schema`, `# @route`, `# @auth`, `# @body`, and lifecycle hooks (`# @init`, `# @idle`, `# @wakeup`, `# @idempotency_begin`, `# @idempotency_end`, `# @audit`) across application `.rul` files.
   - Emits the application-owned pull entrypoint (`enzy_entry.gen.rul`), optional `stdlib/json_tape` request-body validator (`enzy_schema.gen.rul`), OpenAPI 3.1.0 (`openapi.json`) and Scalar API Reference HTML (`docs.html`) via `rul-ext/openapi`, and a deterministic `build.sh` in topological module order.
3. **Offline Typed SQL (`enzy sql`, zero ORM)**:
   - Verifies `queries.sql` offline against `schema.sql` without opening a database and generates parameterized `$1..$N` typed `db::*` functions (`:one`, `:many`, `:exec`) for SQLite (`stdlib/sqlite_stmt`) and pure-Rul PostgreSQL (`rul-ext/pg`).
   - Uses `1` shared runtime region (`dbrt.st`) and allocates `0` regions per generated query module.

## Usage Preview

Annotate pure business handlers and schemas in `.rul` without writing manual socket loops or offset tables (see [`examples/orders/orders.rul`](./examples/orders/orders.rul)):

```text
# @schema OrderItem {
#   sku: string "Product SKU"
#   qty: integer
# }
# @schema CreateOrder {
#   customer: string "Customer display name"
#   quantity: integer
#   urgent: boolean?
#   items: array<OrderItem>?
# }

# @route POST /orders
# @auth scheme="api_key" scope="orders.read orders.write" idempotent=true audit=true
# @body CreateOrder
Func orders::create
```

Write standard SQL queries checked offline against `schema.sql` (see [`examples/sql/queries.sql`](./examples/sql/queries.sql)):

```sql
-- name: GetAuthor :one
SELECT id, name, bio, active FROM authors WHERE id = $1;

-- name: BooksByAuthor :many
SELECT b.id, b.title, b.price, a.name AS author
FROM books AS b
JOIN authors a ON a.id = b.author_id
WHERE a.name = $1
ORDER BY b.id;

-- name: SetAuthorActive :exec
UPDATE authors SET active = $2 WHERE id = $1;
```

## Benchmarks (5-Way Single-Core, Gen v2.1 (Pure-Rul))

Reproducible interleaved comparison on 1 pinned CPU core (`Intel Core i7-1195G7`, Linux, SQLite 3.54.1 WAL, constant-time SHA-256 `X-API-Key` + RBAC + JSON schema validation, 5 rotated rounds, `49.94M` requests, `0` errors across all 5 targets; `enzy d1045817` + `rul main 9611a26` with pure-Rul `enzy_wire`/`enzy_sql_rt_sqlite`/`stdlib/json_tape` optimizations, `io_uring`, and `--target-cpu=native`; full report in [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md)):

| Target | Artifact Size | Cold Start | Peak `VmHWM` | `GET /health` (`c=64`) | `GET /v1/orders/:id` (`c=64`) | `POST /v1/orders` (`c=64`) |
|---|---:|---:|---:|---:|---:|---:|
| **Enzy Gen v2.1 (Pure-Rul)** | **192.3 KiB** | **1.65 ms** (`1.14 ms` dedicated) | **7.70 MiB** | **183,197 rps** (`p99 0.51 ms`) | **116,362 rps** (`p99 0.75 ms`) | **73,051 rps** (`p99 1.35 ms`) |
| C++ (`uWebSockets` + `libsqlite3`, `-O3`) | 111.1 KiB | 3.98 ms | 19.12 MiB | 206,317 rps (`p99 0.48 ms`) | 123,714 rps (`p99 0.60 ms`) | 73,422 rps (`p99 1.19 ms`) |
| Rust Axum (`tokio current_thread` + `rusqlite`) | 1.29 MiB | 1.57 ms | 13.57 MiB | 143,197 rps (`p99 0.54 ms`) | 91,914 rps (`p99 0.79 ms`) | 54,280 rps (`p99 1.56 ms`) |
| Hono + Bun (`bun:sqlite`) | 77.0 MiB + 6.4 KiB | 21.80 ms | 70.67 MiB | 122,242 rps (`p99 0.75 ms`) | 66,563 rps (`p99 1.36 ms`) | 38,249 rps (`p99 2.47 ms`) |
| Go `net/http` (`mattn/go-sqlite3`, `GOMAXPROCS=1`) | 6.80 MiB | 2.81 ms | 24.17 MiB | 75,202 rps (`p99 1.91 ms`) | 38,896 rps (`p99 2.26 ms`) | 26,823 rps (`p99 3.28 ms`) |

**5-Generation Progression (`c=64` medians, 1 pinned CPU core, `0` errors):**

| Milestone | Peak `VmHWM` (max) | `GET /health` (`c=64`) | `GET /v1/orders/:id` (`c=64`) | `POST /v1/orders` (`c=64`) | Syscalls/req (`health:c64`) |
|---|---:|---:|---:|---:|---:|
| `v0.1.0` Baseline | 108.0 MiB | 117,116 rps | 66,333 rps | 44,608 rps | — |
| Tier 1+2 | 7.12 MiB | 159,480 rps | 92,821 rps | 61,592 rps | 4.00 |
| Tier 3 | 7.10 MiB | 162,209 rps | 103,159 rps | 64,671 rps | 2.02 (`0.000` clock) |
| Gen v2 (`io_uring` + `native`) | 7.96 MiB (`0 KiB` huge) | 168,278 rps (peak 254.7k) | 107,610 rps (peak 148.5k) | 67,620 rps (peak 92.5k) | 0.0175 (`115.6×` less) |
| **Gen v2.1 (Pure-Rul)** | **7.70 MiB** (`0 KiB` huge) | **183,197 rps** (peak **281.4k**) | **116,362 rps** (peak **175.7k**) | **73,051 rps** (peak **100.9k**) | **0.0165** (`122.6×` less) |

*(Beats Rust Axum by `+4.4%–34.6%` on all `9/9` cells — `+26.6%–34.6%` at `c=64` — reaches `88.8%–99.5%` of C++ `uWebSockets` at `c=64`, compiles in `35.13 ms` link+build / `37.29 ms` full, `0 KiB` `AnonHugePages` under `THP=always`, `enzy_auth::check_api_key` `92.55 ns/call` vs OpenSSL `151.7 ns/call`, and `0.0000` `clock_gettime` syscalls/req; see [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md) for the complete 5-generation report and `io_uring` vs `epoll` syscall breakdown.)*

## Status (v0.1.1) & Documentation

Enzy `v0.1.1` ships the full pure-Rul HTTP runtime (`enzy_wire`, `enzy_auth`, `enzy_reactor`), the unified `enzy <gen|build|sql>` CLI with OpenAPI 3.1.0 / Scalar output, and offline typed SQL for SQLite and PostgreSQL. Database calls in v0.1 are synchronous — see `docs/SQL.md` for timeout and reactor deadline guidance.

- [Runtime Interface (`docs/INTERFACE.md`)](./docs/INTERFACE.md)
- [CLI Reference (`docs/CLI.md`)](./docs/CLI.md)
- [Typed SQL Reference (`docs/SQL.md`)](./docs/SQL.md)
- [5-Way Benchmarks (`docs/BENCHMARKS.md`)](./docs/BENCHMARKS.md) & [Harness (`benchmarks/`)](./benchmarks/)
- [Sample HTTP Application (`examples/orders/`)](./examples/orders/)
- [Sample SQL Schema & Queries (`examples/sql/`)](./examples/sql/)
- [Changelog (`CHANGELOG.md`)](./CHANGELOG.md)

<details>
<summary><strong>Advanced Configuration & Engineering Limits</strong></summary>

- **Static Region Budget**: Rul enforces a hard ceiling of `64` regions per linked `.rl` executable. Enzy's HTTP runtime uses `5` regions (`enzy_wire` 2, `enzy_auth` 1, `enzy_reactor` 2), leaving up to `59` regions for application state (or `55` when `# @body` / `enzy_schema::*` links the 4 `json.*` regions). `enzy_gen` tracks up to `63` declared regions (`0..62`) in a 63-bit bitmask, and `enzy_build` enforces the 64-region Rul ceiling. `enzy sql` uses `1` shared runtime region (`dbrt.st`) and `0` regions per generated query module.
- **Virtual FD Headroom**: Rul's process-owned Virtual FD Table holds `1,024` entries (`3..=1026`). Enzy supports up to `448` concurrent keep-alive connections backed by `128` request slots (`126` general + `2` reserved for `/health` and `/ready`) per process — idle connections hold no request slot, leaving ample headroom for database sockets and file descriptors.
- **Least-Privilege Capabilities**: `enzy_wire`, `enzy_auth`, and generated `enzy_schema.gen.rul` run at `cap 0x0`; `enzy_reactor` deliberately omits `CAP_TASK` so single-threaded microservices remain strictly `CAP_NET | CAP_CLOCK | CAP_DIVERGE`, with an optional external `eventfd` wakeup handle for background workers.

</details>

## License

Dual-licensed under either the [MIT License](./LICENSE-MIT) or the [Apache License, Version 2.0](./LICENSE-APACHE), at your option.
