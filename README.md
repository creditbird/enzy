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
   - `enzy_auth` (`cap 0x0`, 1 region): Constant-time API-key / Bearer / HS256 JWT verification with hardware `SHA-NI` + post-hash `wipe_sha` secret scrubbing (`79.65 ns/call`), RBAC scope checks, secret rotation, and sliding-window key/tenant rate limiting.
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

## Benchmarks (5-Way Single-Core, Gen v3)

Reproducible interleaved comparison on 1 pinned CPU core (`Intel Core i7-1195G7`, Linux, SQLite 3.54.1 WAL, constant-time SHA-256 `X-API-Key` + RBAC + JSON schema validation, 5 rotated rounds, `48.53M` requests, `0` errors across all 5 targets; `enzy 450dc50c` + `rul main a611144` with compile-time schema DFAs, direct SQLite-to-wire JSON, `io_uring` multishot receive, and `--target-cpu=native`; full report in [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md)):

| Target | Artifact Size | Cold Start | Peak `VmHWM` | `GET /health` (`c=64`) | `GET /v1/orders/:id` (`c=64`) | `POST /v1/orders` (`c=64`) |
|---|---:|---:|---:|---:|---:|---:|
| **Enzy Gen v3** | **168.3 KiB** | **1.63 ms** (`1.43 ms` dedicated) | **6.55 MiB** | **209,947 rps** (`p99 0.43 ms`) | **138,677 rps** (`p99 0.61 ms`) | **87,125 rps** (`p99 1.04 ms`) |
| C++ (`uWebSockets` + `libsqlite3`, `-O3`) | 111.1 KiB | 4.01 ms | 19.09 MiB | 201,504 rps (`p99 0.51 ms`) | 122,128 rps (`p99 0.74 ms`) | 73,049 rps (`p99 1.29 ms`) |
| Rust Axum (`tokio current_thread` + `rusqlite`) | 1.29 MiB | 2.26 ms | 13.50 MiB | 142,904 rps (`p99 0.66 ms`) | 89,010 rps (`p99 0.92 ms`) | 53,179 rps (`p99 1.40 ms`) |
| Hono + Bun (`bun:sqlite`) | 77.0 MiB + 6.4 KiB | 22.15 ms | 73.06 MiB | 121,123 rps (`p99 0.80 ms`) | 64,521 rps (`p99 1.49 ms`) | 37,150 rps (`p99 2.67 ms`) |
| Go `net/http` (`mattn/go-sqlite3`, `GOMAXPROCS=1`) | 6.80 MiB | 2.90 ms | 24.20 MiB | 72,671 rps (`p99 2.03 ms`) | 38,253 rps (`p99 2.28 ms`) | 26,688 rps (`p99 3.12 ms`) |

**6-Generation Progression (`c=64` medians, 1 pinned CPU core, `0` errors):**

| Milestone | Peak `VmHWM` (max) | `GET /health` (`c=64`) | `GET /v1/orders/:id` (`c=64`) | `POST /v1/orders` (`c=64`) | Syscalls/req (`health:c64`) |
|---|---:|---:|---:|---:|---:|
| `v0.1.0` Baseline | 108.0 MiB | 117,116 rps | 66,333 rps | 44,608 rps | — |
| Tier 1+2 | 7.12 MiB | 159,480 rps | 92,821 rps | 61,592 rps | 4.00 |
| Tier 3 | 7.10 MiB | 162,209 rps | 103,159 rps | 64,671 rps | 2.02 (`0.000` clock) |
| Gen v2 (`io_uring` + `native`) | 7.96 MiB (`0 KiB` huge) | 168,278 rps (peak 254.7k) | 107,610 rps (peak 148.5k) | 67,620 rps (peak 92.5k) | 0.0175 (`115.6×` less) |
| Gen v2.1 (Pure-Rul) | 7.70 MiB (`0 KiB` huge) | 183,197 rps (peak 281.4k) | 116,362 rps (peak 175.7k) | 73,051 rps (peak 100.9k) | 0.0165 (`122.6×` less) |
| **Gen v3** | **6.55 MiB** (`0 KiB` huge) | **209,947 rps** (peak **304.8k**) | **138,677 rps** (peak **155.9k**) | **87,125 rps** (peak **94.6k**) | **0.0198** (`102.6×` less) |

*(Reaches `104.2%–119.3%` of C++ `uWebSockets` and is ahead on `9/9` cells, beats Rust Axum by `+34.3%–63.8%` on all `9/9` cells, compiles in `37.39 ms` link+build / `40.10 ms` full, `0 KiB` `AnonHugePages` under `THP=always`, `enzy_auth::check_api_key` `79.65 ns/call`, and `0.0000` `clock_gettime` syscalls/req. The `GET /health` load repeats one request, which Gen v3 does not parse again: with `256` different requests it reaches `109.6%` / `102.2%` / `100.5%` of C++ at `c=1` / `c=16` / `c=64`, the last two practically a tie. `70` of the `225` measurements were repeated because other programs were using the machine; a first run without such repeats reached `90.9%–129.4%` of C++ and was ahead on `5/9` cells. Enzy's peaks are from round 1, in which it runs first; without that round it is ahead of C++ on `9/9` cells. See [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md) for the complete 6-generation report, the caveats, and the `io_uring` vs `epoll` syscall breakdown.)*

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
