<div align="center">

# Enzy

Compile-time wired web framework and offline typed SQL engine for [Rul](https://github.com/rul-lang/rul) — zero-allocation slab reactor (`io_uring` + `epoll` fallback), pull loop, single native binary.

**English** · [Tiếng Việt](./README.vi.md)

[![License: MIT OR Apache-2.0](https://img.shields.io/badge/License-MIT%20OR%20Apache--2.0-blue.svg)](./LICENSE-APACHE)
[![Rul: v1.3.4+](https://img.shields.io/badge/Rul-v1.3.4%2B-success.svg)](https://github.com/rul-lang/rul)

</div>

---

## Quick Start

Requires [`rul` v1.3.4+](https://github.com/rul-lang/rul) on `PATH`:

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

## Benchmarks, Compile Speed & Memory Safety

### 2-Node AWS EC2 (`x86_64` & `ARM64`, 1 Pinned vCPU, `c=64`)

Isolated 2-node cluster comparison in `us-east-1a` (`Cluster Placement Group`, Node A server pinned to 1 vCPU, Node B native C epoll load generator, identical SQLite WAL DB, constant-time SHA-256 `X-API-Key` + RBAC + JSON schema validation, 5 rotated rounds, **`159.6M` validated requests, `0` errors**; full tables & methodology in [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md)).

**AWS `c7i.2xlarge` (`x86_64` Intel Xeon Platinum 8488C, `85.0M` reqs, `0` errors):**

| Stack | `GET /health` | `GET /v1/orders/:id` | `POST /v1/orders` | Compile Time | Binary | Peak RAM | Memory Safety |
|---|---:|---:|---:|---:|---:|---:|---|
| **Enzy `v0.2.0` (Rul)** | **286.2k rps** (`0.30 ms`) | **166.1k rps** (`0.66 ms`) | **101.2k rps** (`1.04 ms`) | **74 ms** | **168 KiB** | **6.28 MiB** | **Static region proofs** (`0` GC, `0` `unsafe` in Rul; FFI to `libsqlite3`) |
| C++ (`uWebSockets`, `-O3 -flto`) | 246.6k rps (`0.49 ms`) | 146.3k rps (`0.80 ms`) | 82.5k rps (`1.43 ms`) | 10.22 s† | 358 KiB | 19.25 MiB | Manual (`malloc`/`free`, UB/UAF risk) |
| Rust Axum (`tokio current_thread`) | 176.3k rps (`0.45 ms`) | 108.4k rps (`0.81 ms`) | 66.4k rps (`1.82 ms`) | 16.30 s† | 1.26 MiB | 14.90 MiB | Borrow checker + `unsafe` runtime/FFI |
| Hono + Bun (`bun:sqlite`) | 159.7k rps (`0.76 ms`) | 90.0k rps (`1.38 ms`) | 52.7k rps (`2.36 ms`) | 56 ms* | 77.0 MiB* | 65.87 MiB | Tracing GC (JSC runtime) |
| Go `net/http` (`GOMAXPROCS=1`) | 93.3k rps (`1.40 ms`) | 53.9k rps (`1.89 ms`) | 36.3k rps (`2.54 ms`) | 13.06 s† | 6.82 MiB | 23.04 MiB | Tracing GC |

**AWS `c7g.2xlarge` (`ARM64` AWS Graviton3 `Neoverse-V1`, `74.5M` reqs, `0` errors):**

| Stack | `GET /health` | `GET /v1/orders/:id` | `POST /v1/orders` | Compile Time | Binary | Peak RAM | Cold Start |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Enzy `v0.2.0` (Rul)** | 256.1k rps (`0.46 ms`) | **118.8k rps** (`0.94 ms`) | **60.5k rps** (`1.93 ms`) | **84 ms** | **172 KiB** | **5.91 MiB** | 3.56 ms |
| C++ (`uWebSockets`, `-O3 -flto`) | **264.5k rps** (`0.44 ms`) | 116.3k rps (`1.04 ms`) | 55.4k rps (`2.24 ms`) | 9.61 s† | 322 KiB | 16.84 MiB | 4.54 ms |
| Rust Axum (`tokio current_thread`) | 164.3k rps (`0.45 ms`) | 82.2k rps (`0.84 ms`) | 42.4k rps (`1.60 ms`) | 16.74 s† | 1.19 MiB | 12.51 MiB | **2.69 ms** |
| Go `net/http` (`GOMAXPROCS=1`) | 69.3k rps (`1.97 ms`) | 32.5k rps (`2.73 ms`) | 17.7k rps (`4.50 ms`) | 12.13 s† | 6.25 MiB | 20.61 MiB | 4.10 ms |
| Hono + Bun (`bun:sqlite`) | 61.5k rps (`2.00 ms`) | 28.1k rps (`4.26 ms`) | 16.2k rps (`5.52 ms`) | 55 ms* | 76.9 MiB* | 63.55 MiB | 27.68 ms |

*(Latency in parentheses is **`p99`**; measured on `05dd69f0`, runtime code identical to `v0.2.0`. \*`Hono + Bun` is JIT-interpreted with a `~77 MiB` runtime + `6.4 KiB` script and `bun install` time. †On AWS Node A, Enzy was timed alone while C++, Go, and Rust Axum (including crate download) built in parallel. Full `c=1, 16, 64` AWS tables, `/health` repeat caveat, and the 6-generation local progression are in [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md).)*

### Why It Compiles Fast and Stays Memory-Safe

- **Sub-100 ms native builds**: `rul link --optimize && rul build -O --target-cpu native` compiles the full API server directly to native machine code in **`74 ms`** on AWS `x86_64` and **`84 ms`** on AWS `ARM64` (zero LLVM dependency; on the same nodes in parallel setup, C++ `-flto` took `9.6–10.2 s`, Go `12.1–13.1 s`, and Rust Axum `--release` with crate download `16.3–16.7 s`).
- **Compile-time proven memory safety (no GC, no `unsafe` in Rul)**: Rul verifies static region ownership (`5/64` core framework regions, `14/64` full app), array bounds, and loop termination bounds before codegen — eliminating use-after-free, buffer overflows, heap fragmentation, and GC pauses across all pure-Rul HTTP/auth/schema code (`6.28 MiB` `x86_64` / `5.91 MiB` `ARM64` peak RAM under `c=64` load; the SQLite benchmark calls system `libsqlite3.so` via FFI, like C++, Rust, and Go).
- **Least-privilege capabilities**: `enzy_wire`, `enzy_auth` (with post-hash `wipe_sha` secret scrubbing), and generated schema validators execute at `cap 0x0` (no filesystem, network, or syscall access).

## Status (v0.2.0) & Documentation

Enzy `v0.2.0` ships the full Gen v3 pure-Rul HTTP runtime (`enzy_wire`, `enzy_auth`, `enzy_reactor` with `io_uring` + `epoll` fallback), unified `enzy <gen|build|sql>` CLI with compile-time schema DFAs and OpenAPI 3.1.0 / Scalar output, and offline typed SQL for SQLite and PostgreSQL. Database calls are synchronous — see `docs/SQL.md` for timeout and reactor deadline guidance.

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
