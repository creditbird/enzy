# Enzy v0.1.0 HTTP Benchmarks (5-Way Comparison)

This report presents a reproducible, apples-to-apples, single-core HTTP/1.1 benchmark comparing **Enzy v0.1.0** (100% pure Rul) against four established backend stacks on an identical realistic API workload (routing, constant-time SHA-256 `X-API-Key` + RBAC scope auth, JSON body schema validation, prepared SQLite WAL queries, and JSON serialization):

1. **Enzy v0.1.0 (`enzy`)** — Pure Rul (`enzy gen` + `enzy sql --engine sqlite` + `enzy_wire` + `enzy_auth` + `enzy_reactor` + `stdlib/sqlite_stmt` + `stdlib/json_tape`).
2. **C/C++ (`cpp`)** — `uWebSockets` + `uSockets` (pure Linux `epoll`) + system `libsqlite3.so` + `yyjson` + OpenSSL `SHA256` / `CRYPTO_memcmp`.
3. **Rust Axum (`axum`)** — `axum 0.8.9` + `tokio 1.55.0` (`current_thread`) + `rusqlite 0.39.0` (system `libsqlite3.so`, prepared statement cache) + `serde_json` + `sha2` / `subtle`.
4. **Go `net/http` (`go`)** — Go standard library `net/http` (`GOMAXPROCS=1`) + `github.com/mattn/go-sqlite3` (`-tags libsqlite3`, system `libsqlite3.so`, `MaxOpenConns=1`) + `crypto/sha256` / `crypto/subtle`.
5. **Hono on Bun (`hono-bun`)** — `Hono 4.13.28` on `Bun 1.4.0` (`Bun.serve`) + `bun:sqlite` (prepared queries) + `Bun.CryptoHasher("sha256")` / `node:crypto` `timingSafeEqual`.

---

## Executive Summary

Across **33,088,646** validated HTTP requests (`5` targets × `5` rotated rounds × `3` scenarios × `3` concurrency levels = `225` measured sub-runs, **`0` HTTP/JSON errors**):

- **Throughput (1 pinned CPU core, `c=16` / `c=64` medians)**:
  - **Enzy v0.1.0** delivers **`122.0k` / `117.1k` RPS** on `GET /health`, **`60.2k` / `66.3k` RPS** on authenticated `GET /v1/orders/:id`, and **`46.6k` / `44.6k` RPS** on authenticated schema-validated `POST /v1/orders`.
  - Compared to **Go `net/http`**, Enzy is **`1.45×–2.22×` faster** across every scenario and concurrency level.
  - Compared to **Hono on Bun**, Enzy is **`1.09×–1.51×` faster** at `c=16` and `c=64` (and `1.25×` faster on `POST /v1/orders` at `c=1`; parity at `0.99×` on `GET /v1/orders/:id` at `c=1`).
  - Compared to **Rust Axum (`current_thread`)**, Enzy matches or edges Axum on `GET /health` (`1.24×` at `c=16`, `1.05×` at `c=64`) and `POST /v1/orders` (`1.04×` at `c=16`, `0.97×` at `c=64`), while Axum leads Enzy on `GET /v1/orders/:id` (`1.14×–1.32×` faster than Enzy).
  - **C++ `uWebSockets` (`-O3 -flto`)** sets the raw native ceiling across all scenarios (`1.31×–1.76×` faster than Enzy at `c=16`/`c=64`).
- **Startup & Footprint**:
  - **Fastest cold start**: Enzy reaches ready `GET /health` `200` in **`2.63 ms`** median (`1.67×` faster than Axum `4.39 ms`, `6.3×` faster than Go `16.58 ms` and C++ `16.75 ms`, `64×` faster than Hono+Bun `167.92 ms`).
  - **Minimal native binary**: **`136.3 KiB`** (`139,616 B`) ELF64 executable (`14/64` static regions) — right beside stripped LTO C++ (`111.1 KiB`), `9.7×` smaller than Rust Axum (`1.29 MiB`), `51×` smaller than Go (`6.80 MiB`), and avoiding Bun's `77.0 MiB` runtime binary.
  - **Memory trade-off**: Enzy's idle `VmRSS` is **`7.7 MiB`** (`7,928 KiB`), while peak `VmHWM` reaches **`108.0 MiB`** (`110,580 KiB`) at `c=64` because `enzy.buf` pre-reserves a fixed static slab (`195 MiB` virtual across `128` request slots of `~1.5 MiB` each) that Linux demand-pages as concurrent slots activate (zero heap allocation, zero GC pauses, hard static upper bound).

---

## Environment, Toolchains & Build Configuration

| Component | Version / Specification |
|---|---|
| **CPU** | 11th Gen Intel(R) Core(TM) i7-1195G7 @ 2.90GHz (4 physical cores, 8 logical CPUs: SMT pairs `0/4`, `1/5`, `2/6`, `3/7`) |
| **RAM** | 23,725.6 MiB |
| **OS / Kernel** | Linux 7.3.8-1-cachyos x86_64 (glibc 2.44) |
| **SQLite** | `3.54.1` (system `libsqlite3.so` shared by Enzy, C++, Rust Axum, and Go; `bun:sqlite` built-in for Hono+Bun) |
| **Enzy (`enzy`)** | Enzy `v0.1.0` (`e60eae4`), `rul 1.3.3`, `rul link --optimize` + `rul build -O` (`14/64` regions, pure Rul) |
| **C++ (`cpp`)** | `g++ (GCC) 16.2.1 20261122`, `uWebSockets` (`28bbcf9`), `uSockets` (`86097c4`, `WITH_OPENSSL=0 WITH_LIBUV=0` pure epoll), `yyjson`, OpenSSL `libcrypto`, flags: `-O3 -DNDEBUG -std=c++20 -flto -DUWS_NO_ZLIB` + `strip` |
| **Rust Axum (`axum`)** | `rustc 1.98.1`, `axum 0.8.9`, `tokio 1.55.0` (`current_thread`), `hyper 1.13.1`, `rusqlite 0.39.0`, `serde 1.0.230`, `serde_json 1.0.157`, `sha2 0.10.9`, `subtle 2.6.1`, flags: `cargo build --release` (`opt-level = 3`, `strip = true`) |
| **Go (`go`)** | `go1.27.4-X:nodwarf5 linux/amd64`, `github.com/mattn/go-sqlite3 v1.14.55`, flags: `CGO_ENABLED=1 go build -tags "libsqlite3" -trimpath -ldflags="-s -w"`, runtime `GOMAXPROCS=1` |
| **Hono+Bun (`hono-bun`)** | `bun 1.4.0`, `hono 4.13.28`, `bun:sqlite`, single process |
| **Runner / Loadgen** | `benchmarks/run.py` (Python `3.14.10`) driving an external C `epoll` + `yyjson` keep-alive load generator (`gcc -O3`, 6 threads) |

---

## Methodology & Fairness Controls

1. **Identical HTTP/1.1 Contract**: All 5 targets expose the exact same three routes (`GET /health`, `GET /v1/orders/:id`, `POST /v1/orders`), status codes (`200`, `201`, `400`, `401`, `403`, `404`, `415`, `422`, `500`), and JSON response shapes. Every target passes a 14-assertion functional smoke suite on Round 1 before measurement begins.
2. **Identical Auth & Validation Work on Every Request**:
   - `GET /v1/orders/:id` and `POST /v1/orders` extract `X-API-Key`, compute a full SHA-256 digest on every request, compare in constant time across registered keys without early exit, and enforce RBAC scope bits (`orders.read` / `orders.write`).
   - `POST /v1/orders` verifies `Content-Type: application/json`, parses strict JSON, checks required fields (`customer`, `sku`, `quantity`, `total_cents`) and types/bounds (`1..=4096` byte strings, `quantity > 0`, `total_cents >= 0`), executes a prepared `INSERT ... RETURNING id`, and serializes the created order JSON.
3. **Identical SQLite WAL Configuration**: Every target opens a freshly seeded 1,000-row SQLite database per round using `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=5000`, a single SQLite connection (`MaxOpenConns=1` in Go to avoid cross-connection writer lock contention), and pre-prepared statements. Temporary DB/WAL/SHM files are deleted immediately after each target stops.
4. **Strict Single-Core / Single-Worker Isolation**:
   - Every server runs pinned strictly to logical CPU `0` (`taskset -c 0`) with 1 reactor / 1 worker (`enzy_reactor`, single-threaded `uSockets` epoll, Tokio `current_thread`, `GOMAXPROCS=1`, single Bun process).
   - CPU `0`'s SMT/HT sibling (CPU `4`) is left completely unused by the load generator to avoid L1/L2 cache and execution-port interference.
   - The load generator runs pinned to the other 3 physical cores (`taskset -c 1-3,5-7`, 6 logical CPUs = `600%` CPU capacity).
5. **Interleaved Latin-Square Rotation & Error Verification**:
   - `5` interleaved rounds, rotating the target execution order by `+1` each round (`R1: enzy..hono-bun`, `R2: cpp..enzy`, ..., `R5: hono-bun..go`) to eliminate ordering and thermal bias.
   - Each `(scenario, concurrency)` cell runs `0.8 s` warmup followed by `2.5 s` measurement across `c = 1, 16, 64`.
   - Every single response across all `33,088,646` requests is parsed with `yyjson` and checked for expected HTTP status and required JSON fields (`0` errors required and achieved).
6. **Load Generator Non-Bottleneck Proof**:
   - Across all 45 cells, median `loadgen_cpu_pct` peaked at **`113.1%`** (on `cpp` `health:c16`, out of `600%` available across CPUs `1-3,5-7`), while `server_cpu_pct` reached `61%–94%` on single pinned CPU `0`. The load generator never saturated.

---

## Process Footprint & Cold Start

Medians across 5 rounds (`Peak VmHWM` is the maximum observed across all 5 rounds):

| Target | Artifact Size | Cold Start (ms) | Idle `VmRSS` (KiB) | Peak `VmHWM` (KiB) |
|---|---:|---:|---:|---:|
| **`enzy`** | **139,616 B (136.3 KiB)** | **2.63** | 7,928 (7.7 MiB) | 110,580 (108.0 MiB) |
| `cpp` | 113,760 B (111.1 KiB) | 16.75 | 10,172 (9.9 MiB) | 17,464 (17.1 MiB) |
| `axum` | 1,354,720 B (1.29 MiB) | 4.39 | **5,276 (5.2 MiB)** | **12,404 (12.1 MiB)** |
| `go` | 7,135,512 B (6.80 MiB) | 16.58 | 11,948 (11.7 MiB) | 23,984 (23.4 MiB) |
| `hono-bun` | 77.0 MiB runtime + 6,588 B script | 167.92 | 31,800 (31.1 MiB) | 72,216 (70.5 MiB) |

---

## Throughput & Latency Results (5-Round Medians, 0 Errors)

### 1. `GET /health` (Baseline HTTP/1.1 + Routing, No DB)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **67,489.0** | 8,311.4..78,367.5 | 0.014 | 0.018 | 0.021 | 47.2% | 32.9% | 0 |
| 1 | `cpp` | 75,058.9 | 11,280.0..91,304.1 | 0.012 | 0.017 | 0.021 | 34.8% | 39.3% | 0 |
| 1 | `axum` | 67,614.3 | 32,133.1..77,532.9 | 0.014 | 0.018 | 0.022 | 47.6% | 33.5% | 0 |
| 1 | `go` | 45,295.5 | 38,647.1..52,033.0 | 0.020 | 0.028 | 0.037 | 74.0% | 23.7% | 0 |
| 1 | `hono-bun` | 58,589.6 | 18,975.4..59,036.5 | 0.015 | 0.021 | 0.029 | 72.8% | 31.7% | 0 |
| 16 | **`enzy`** | **121,963.0** | 46,689.7..130,563.5 | 0.117 | 0.234 | 0.272 | 72.0% | 79.2% | 0 |
| 16 | `cpp` | 160,186.0 | 43,724.6..179,243.2 | 0.091 | 0.178 | 0.198 | 61.2% | 113.1% | 0 |
| 16 | `axum` | 97,987.5 | 29,592.4..135,799.4 | 0.136 | 0.231 | 0.257 | 72.4% | 79.1% | 0 |
| 16 | `go` | 66,369.1 | 63,908.1..75,362.1 | 0.235 | 0.438 | 0.602 | 85.6% | 40.0% | 0 |
| 16 | `hono-bun` | 96,925.3 | 73,227.9..102,259.8 | 0.151 | 0.229 | 0.357 | 74.4% | 60.6% | 0 |
| 64 | **`enzy`** | **117,116.2** | 60,876.8..140,042.3 | 0.520 | 0.749 | 1.037 | 72.8% | 73.6% | 0 |
| 64 | `cpp` | 156,422.1 | 59,570.9..198,133.4 | 0.386 | 0.585 | 0.741 | 62.0% | 102.0% | 0 |
| 64 | `axum` | 111,970.4 | 106,034.3..140,166.9 | 0.543 | 0.739 | 0.977 | 72.4% | 75.4% | 0 |
| 64 | `go` | 63,258.7 | 59,180.2..72,290.8 | 1.005 | 1.885 | 2.293 | 85.6% | 39.6% | 0 |
| 64 | `hono-bun` | 98,322.4 | 74,286.5..104,139.6 | 0.610 | 0.816 | 1.147 | 73.6% | 60.3% | 0 |

### 2. `GET /v1/orders/:id` (SHA-256 API Key + RBAC + SQLite Prepared `SELECT` + JSON)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **38,236.3** | 27,598.7..52,588.6 | 0.024 | 0.034 | 0.042 | 62.4% | 23.3% | 0 |
| 1 | `cpp` | 56,402.1 | 7,724.5..64,362.3 | 0.015 | 0.021 | 0.026 | 47.2% | 31.1% | 0 |
| 1 | `axum` | 50,549.0 | 43,990.8..51,843.9 | 0.018 | 0.023 | 0.028 | 60.4% | 25.8% | 0 |
| 1 | `go` | 26,377.4 | 18,063.4..30,130.6 | 0.035 | 0.046 | 0.066 | 86.4% | 14.7% | 0 |
| 1 | `hono-bun` | 38,549.5 | 34,558.1..39,383.5 | 0.023 | 0.031 | 0.052 | 82.4% | 21.6% | 0 |
| 16 | **`enzy`** | **60,200.4** | 40,617.2..77,169.9 | 0.232 | 0.436 | 0.579 | 84.8% | 43.1% | 0 |
| 16 | `cpp` | 106,211.4 | 22,917.9..122,153.6 | 0.137 | 0.268 | 0.290 | 75.6% | 67.9% | 0 |
| 16 | `axum` | 76,673.4 | 73,358.4..78,258.1 | 0.204 | 0.253 | 0.318 | 82.8% | 48.7% | 0 |
| 16 | `go` | 33,685.2 | 23,894.6..39,576.3 | 0.452 | 0.670 | 0.853 | 91.6% | 22.7% | 0 |
| 16 | `hono-bun` | 55,208.9 | 54,468.8..55,714.5 | 0.270 | 0.367 | 0.628 | 86.4% | 35.4% | 0 |
| 64 | **`enzy`** | **66,332.6** | 51,722.3..72,926.7 | 0.936 | 1.100 | 1.539 | 84.8% | 43.5% | 0 |
| 64 | `cpp` | 103,372.6 | 28,404.7..121,397.2 | 0.605 | 0.736 | 0.962 | 74.8% | 69.5% | 0 |
| 64 | `axum` | 75,861.2 | 74,077.6..81,302.6 | 0.815 | 1.054 | 1.271 | 82.0% | 49.0% | 0 |
| 64 | `go` | 33,193.4 | 29,648.9..35,677.7 | 1.849 | 2.589 | 2.958 | 91.6% | 22.5% | 0 |
| 64 | `hono-bun` | 56,455.9 | 48,464.9..56,980.6 | 1.093 | 1.458 | 1.773 | 86.0% | 36.8% | 0 |

### 3. `POST /v1/orders` (SHA-256 API Key + RBAC + JSON Schema Validation + SQLite WAL `INSERT RETURNING`)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **34,185.5** | 32,162.2..39,274.3 | 0.027 | 0.034 | 0.044 | 71.6% | 17.9% | 0 |
| 1 | `cpp` | 41,910.8 | 5,155.5..48,373.7 | 0.022 | 0.030 | 0.039 | 62.4% | 22.8% | 0 |
| 1 | `axum` | 33,980.7 | 31,734.3..40,076.3 | 0.027 | 0.036 | 0.046 | 73.6% | 18.4% | 0 |
| 1 | `go` | 19,600.8 | 18,228.1..19,838.0 | 0.048 | 0.059 | 0.084 | 91.2% | 10.7% | 0 |
| 1 | `hono-bun` | 27,410.1 | 1,066.0..27,975.5 | 0.032 | 0.046 | 0.074 | 91.6% | 14.6% | 0 |
| 16 | **`enzy`** | **46,565.3** | 42,307.2..53,864.4 | 0.314 | 0.621 | 0.656 | 89.2% | 30.7% | 0 |
| 16 | `cpp` | 63,454.1 | 17,909.2..73,467.3 | 0.231 | 0.452 | 0.480 | 85.2% | 40.0% | 0 |
| 16 | `axum` | 44,784.3 | 41,886.4..49,132.9 | 0.343 | 0.452 | 0.543 | 88.8% | 29.2% | 0 |
| 16 | `go` | 22,329.1 | 16,628.6..23,299.5 | 0.687 | 0.909 | 1.208 | 93.6% | 16.8% | 0 |
| 16 | `hono-bun` | 30,825.2 | 511.6..32,545.4 | 0.479 | 0.675 | 1.251 | 90.0% | 21.1% | 0 |
| 64 | **`enzy`** | **44,608.4** | 43,819.5..49,137.7 | 1.376 | 1.689 | 2.256 | 89.6% | 31.1% | 0 |
| 64 | `cpp` | 64,454.6 | 18,337.7..72,452.9 | 0.989 | 1.051 | 1.370 | 85.2% | 41.8% | 0 |
| 64 | `axum` | 45,907.2 | 44,257.3..52,423.2 | 1.374 | 1.685 | 2.035 | 89.2% | 29.7% | 0 |
| 64 | `go` | 20,056.2 | 11,768.3..23,028.5 | 2.887 | 4.512 | 5.400 | 93.5% | 15.7% | 0 |
| 64 | `hono-bun` | 31,236.8 | 2,171.8..32,402.4 | 1.968 | 2.633 | 3.344 | 90.7% | 21.6% | 0 |

---

## Engineering Observations & Caveats

1. **Why C++ (`uWebSockets`) leads on raw throughput**: `uWebSockets` + `yyjson` + OpenSSL `libcrypto` benefits from GCC `-O3 -flto` codegen, hardware SHA-NI/AVX-optimized OpenSSL SHA-256, and direct zero-copy C pointer binding to `libsqlite3`. Enzy runs its entire HTTP parser, SHA-256 auth, JSON tape parser, and typed SQL marshaling in pure verified Rul (`SIMD=false, AVX2=false` scalar AOT in `rul 1.3.3`) yet still reaches `57%–76%` of hand-tuned C++ across `c=16`/`c=64` (`64%–75%` at `c=64`).
2. **Enzy vs Rust Axum**: On `/health` and `POST /v1/orders`, Enzy's pull-loop single-slab reactor (`enzy_reactor` + `enzy_wire`, zero dynamic allocation, zero async task polling) matches or slightly edges Tokio `current_thread` + Axum. On `GET /v1/orders/:id`, Axum leads Enzy by `1.14×–1.32×` (`+14%–32%` across `c=1..64`) because the read path is short enough that Rust's compiled SHA-256 + `rusqlite` row decoding outweighs Axum's async state-machine overhead compared to Enzy's pure-Rul scalar SHA-256 and region-to-region string copies (`dbrt::word` -> `enzy.buf`).
3. **Enzy vs Go & Hono+Bun**: Enzy avoids Go's goroutine-per-connection scheduler, GC write barriers, and CGO boundary transition per SQLite call (`1.45×–2.22×` faster than Go), and avoids Bun's JS/Zig boundary overhead and JSC heap allocation on JSON parsing/response objects (`1.09×–1.51×` faster at `c=16`/`c=64`, with `64×` faster cold start and zero JIT warmup cliff).
4. **Memory (`Peak VmHWM`) trade-off**: Enzy's `108.0 MiB` peak `VmHWM` at `c=64` comes from `enzy.buf`'s static `195 MiB` slab (`128` request slots × `~1.5 MiB` slot stride for up to `507 KiB` request + `1 MiB` response payloads without dynamic allocation). Idle `VmRSS` starts at `7.7 MiB` and grows only as distinct request slots touch fresh pages, capped strictly by the static region declaration — trading higher resident peak under high concurrency for zero heap fragmentation and zero GC tail spikes.
5. **Run-to-run variance**: Rounds 1–2 experienced brief OS background activity on the test host (visible in the wider `min..max` ranges for Round 1 `enzy`/`hono-bun` and Round 2 `cpp`/`axum`), whereas Rounds 3–5 settled into tight bands. Reporting 5-round rotated medians alongside full `min..max` ranges preserves transparency and prevents single-round transient spikes from distorting rankings.

---

## Reproducing Locally

See [`benchmarks/README.md`](../benchmarks/README.md) for full build and invocation instructions using `benchmarks/enzy_orders/build.sh` and `benchmarks/run.py`.
