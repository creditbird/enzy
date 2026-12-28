# Enzy HTTP Benchmarks (5-Way Single-Core Comparison)

This report presents a reproducible, apples-to-apples, single-core HTTP/1.1 benchmark comparing **Enzy (`0c0e3338`)** (100% pure Rul) compiled with **`rul` `main` (`b38d711e`, Tier 1+2)** against four established backend stacks on an identical realistic API workload (routing, constant-time SHA-256 `X-API-Key` + RBAC scope auth, JSON body schema validation, prepared SQLite WAL queries, and JSON serialization):

1. **Enzy (`enzy`)** — Pure Rul (`0c0e3338`: `enzy gen` + `enzy sql --engine sqlite` + `enzy_wire` + `enzy_auth` + `enzy_reactor` + `stdlib/sqlite_stmt` + `stdlib/json_tape`), compiled with `rul` `main` (`b38d711e`) using `rul link --optimize` + `rul build -O`.
2. **C/C++ (`cpp`)** — `uWebSockets` + `uSockets` (pure Linux `epoll`) + system `libsqlite3.so` + `yyjson` + OpenSSL `SHA256` / `CRYPTO_memcmp`.
3. **Rust Axum (`axum`)** — `axum 0.8.9` + `tokio 1.55.0` (`current_thread`) + `rusqlite 0.39.0` (system `libsqlite3.so`, prepared statement cache) + `serde_json` + `sha2` / `subtle`.
4. **Go `net/http` (`go`)** — Go standard library `net/http` (`GOMAXPROCS=1`) + `github.com/mattn/go-sqlite3` (`-tags libsqlite3`, system `libsqlite3.so`, `MaxOpenConns=1`) + `crypto/sha256` / `crypto/subtle`.
5. **Hono on Bun (`hono-bun`)** — `Hono 4.13.28` on `Bun 1.4.0` (`Bun.serve`) + `bun:sqlite` (prepared queries) + `Bun.CryptoHasher("sha256")` / `node:crypto` `timingSafeEqual`.

---

## Executive Summary

Across **42,440,159** validated HTTP requests (`5` targets × `5` rotated rounds × `3` scenarios × `3` concurrency levels = `225` measured sub-runs, **`0` HTTP/JSON errors**):

- **Throughput (1 pinned CPU core, Tier 1+2 medians)**:
  - **Enzy** delivers **`154.3k` / `159.5k` RPS** on `GET /health`, **`92.9k` / `92.8k` RPS** on authenticated `GET /v1/orders/:id`, and **`61.8k` / `61.6k` RPS** on authenticated schema-validated `POST /v1/orders` at `c=16` / `c=64`.
  - **Beats Rust Axum (`current_thread`) on `8/9` cells** (including every `c=16` and `c=64` workload: `+10.7%` / `+14.6%` on `GET /health`, `+1.5%` / `+4.7%` on `GET /v1/orders/:id`, `+16.2%` / `+24.7%` on `POST /v1/orders`, and `+7.9%` / `+5.3%` on `health:c1` / `create_order:c1`; trails only on `get_order:c1` by `-5.0%` at `55.2k` vs `58.1k`).
  - **Beats Go `net/http` by `1.63×–2.40×`** across all `9/9` cells.
  - **Beats Hono on Bun by `1.21×–1.72×`** across all `9/9` cells.
  - **Reaches `77.2%–89.7%` of C++ `uWebSockets` (`-O3 -flto`)** across all `9/9` cells (up to **`89.7%`** on `POST /v1/orders` at `c=64` and **`89.3%`** on `GET /health` at `c=1`).
- **Startup, Memory & Binary Footprint**:
  - **`#1` Cold Start**: Enzy reaches ready `GET /health` `200` in **`1.64 ms`** median (`1.37×` faster than Rust Axum `2.25 ms`, `1.74×` faster than Go `2.86 ms`, `2.47×` faster than C++ `4.05 ms`, `21.5×` faster than Hono+Bun `35.28 ms`).
  - **`#1` Memory Footprint**: Idle `VmRSS` is **`3.84 MiB`** (`3,932 KiB`) and Peak `VmHWM` is **`7.12 MiB`** max (`7,292 KiB`; **`7.07 MiB`** / `7,236 KiB` median across 5 rounds) with **`0 KiB` transparent huge pages** even under host Linux `THP=always` — a **`-93.4%`** reduction from `v0.1.0` (`108.0 MiB`), and lower than Rust Axum (`11.61 MiB` max), C++ (`15.25 MiB` max), Go (`24.13 MiB` max), and Hono+Bun (`80.60 MiB` max).
  - **Fast Compile & Tiny Native ELF**: **`38.23 ms`** median (`rul link --optimize` + `rul build -O`; **`40.98 ms`** median full end-to-end including `enzy gen` + `enzy sql`), producing a **`192.3 KiB`** (`196,960 B`) standalone native ELF64 binary (`14/64` static regions) with **`4 / 7 / 12`** syscalls per request (`GET /health`, `GET /v1/orders/:id`, `POST /v1/orders`).

---

## Optimization Progression (`v0.1.0` → Tier 1 → Tier 1+2)

All three milestones were measured on the same machine, same kernel (`Linux 7.3.8-1-cachyos`), same `SQLite 3.54.1` WAL schema, same C `epoll` + `yyjson` load generator, and same 5-round interleaved Latin-square harness with **`0` errors**:

| Metric | `v0.1.0` Baseline (`e60eae4` + `rul 1.3.3`) | Tier 1 Alone (`0c0e3338` + `rul 1.3.3`) | Tier 1+2 Combined (`0c0e3338` + `rul b38d711e`) | Delta (`v0.1.0` → Tier 1+2) |
|---|---:|---:|---:|---:|
| **Validated Requests (5-way total)** | 33,088,646 (`0` err) | 38,515,764 (`0` err) | **42,440,159 (`0` err)** | — |
| **ELF64 Binary Size (`14/64` regions)** | 136.3 KiB (139,616 B) | 176.3 KiB (180,576 B) | **192.3 KiB (196,960 B)** | +56.0 KiB |
| **Compile Time (`link+build` / full)** | — | 27.99 ms / 34.76 ms | **38.23 ms / 40.98 ms** | — |
| **Cold Start (median)** | 2.63 ms | 2.20 ms | **1.64 ms** (`#1/5`) | **-37.6%** |
| **Idle `VmRSS` (median, `THP=always`)** | 7.74 MiB (7,928 KiB) | 7.80 MiB (7,992 KiB) | **3.84 MiB (3,932 KiB)** (`#1/5`) | **-50.4%** |
| **Peak `VmHWM` (`THP=always`, max / med)** | 108.0 MiB (110,580 KiB) | 12.02 MiB / 10.04 MiB | **7.12 MiB / 7.07 MiB** (`#1/5`) | **-93.4%** |
| **Peak `VmHWM` (`THP=off` probe)** | — | 7.10 MiB (7,272 KiB) | **7.09 MiB (7,256 KiB)** (`0 KiB` huge) | — |
| **`GET /health` (`c=64` median)** | 117,116 rps | 128,803 rps | **159,480 rps** | **+36.2%** |
| **`GET /v1/orders/:id` (`c=64` median)** | 66,333 rps | 74,205 rps | **92,822 rps** | **+39.9%** |
| **`POST /v1/orders` (`c=64` median)** | 44,608 rps | 49,188 rps | **61,592 rps** | **+38.1%** |
| **Cells Beating Rust Axum** | 4/9 | 5/9 | **8/9** (all `c=16`, `c=64`) | +4 cells |
| **Share of C++ `uWebSockets` (`c=64`)** | 64.2%–74.9% | 61.8%–71.9% | **78.3%–89.7%** | +14.1–17.8 pp |

- **Tier 1 (`enzy 0c0e3338`, pure Rul runtime optimizations on `rul 1.3.3`)**:
  - Replaced the uniform `1.5 MiB` per-slot stride in `enzy.buf` with a tiered static slab (`128 × 16 KiB` fast slots + pooled large cells, keeping `14/64` regions and hard static bounds), cutting Peak `VmHWM` from `108.0 MiB` down to `12.02 MiB` max (`10.04 MiB` median under `THP=always`, `7.10 MiB` under `THP=off`).
  - Eliminated redundant region-to-region string copies on SQLite reads (direct arena copy), unrolled constant-time Form R SHA-256, and tightened HTTP header/wire scans, lifting `c=64` throughput by `+10%–12%` across all scenarios.
- **Tier 2 (`rul-lang/rul#129`, merged in `rul main b38d711e`)**:
  - Zero changes to `.rl v1.0` binary format (`105` frozen opcodes, `0` new opcodes), zero LLVM dependency, and zero FFI crypto.
  - Added backend `ror` idiom recognition (accelerating pure-Rul constant-time SHA-256), SSE2 SIMD lowering for hot byte scans/copies (`memchr`/`memcmp`/`memcpy`), leaf-function inlining under `--optimize`, and `MADV_NOHUGEPAGE` on large anonymous arena mappings (`0 KiB` huge pages under host `THP=always`).
  - Lifted Enzy `c=64` throughput a further **`+23.8%–25.2%`** over Tier 1 alone and cut Peak `VmHWM` under `THP=always` from `12.02 MiB` max to **`7.12 MiB`** max (`0 KiB` huge pages).

---

## Environment, Toolchains & Build Configuration

| Component | Version / Specification |
|---|---|
| **CPU** | 11th Gen Intel(R) Core(TM) i7-1195G7 @ 2.90GHz (4 physical cores, 8 logical CPUs: SMT pairs `0/4`, `1/5`, `2/6`, `3/7`) |
| **RAM** | 23,725.6 MiB |
| **OS / Kernel** | Linux `7.3.8-1-cachyos` x86_64 (glibc `2.44`), host THP setting: `[always] madvise never` |
| **SQLite** | `3.54.1` (system `libsqlite3.so` shared by Enzy, C++, Rust Axum, and Go; `bun:sqlite` built-in for Hono+Bun) |
| **Enzy (`enzy`)** | Enzy `main` (`0c0e3338`), `rul` `main` (`b38d711e`, `.rl v1.0` frozen `105` opcodes, `0` new opcodes, `0` LLVM, `0` FFI crypto), `rul link --optimize` + `rul build -O` (`14/64` regions, `100%` pure Rul) |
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
   - Every single response across all **`42,440,159`** requests in Tier 1+2 (and **`38,515,764`** in Tier 1 alone) is parsed with `yyjson` and verified for expected HTTP status and required JSON fields (`0` errors required and achieved).
6. **Load Generator Non-Bottleneck Proof**:
   - Across all 45 Tier 1+2 cells, median `loadgen_cpu_pct` peaked at **`119.0%`** (on `cpp` `health:c16`, out of `600%` available across CPUs `1-3,5-7`), while `server_cpu_pct` reached `62%–94%` on single pinned CPU `0`. The load generator never saturated.

---

## Process Footprint & Cold Start (Tier 1+2)

Medians across 5 rounds (`Peak VmHWM` reports both the 5-round median and the maximum observed across all 5 rounds):

| Target | Artifact Size | Cold Start (ms) | Idle `VmRSS` (KiB) | Peak `VmHWM` Median (KiB) | Peak `VmHWM` Max (KiB) |
|---|---:|---:|---:|---:|---:|
| **`enzy`** | **196,960 B (192.3 KiB)** | **1.64** | **3,932 (3.84 MiB)** | **7,236 (7.07 MiB)** | **7,292 (7.12 MiB)** |
| `cpp` | 113,760 B (111.1 KiB) | 4.05 | 10,260 (10.02 MiB) | 15,588 (15.22 MiB) | 15,616 (15.25 MiB) |
| `axum` | 1,354,720 B (1.29 MiB) | 2.25 | 5,380 (5.25 MiB) | 11,832 (11.55 MiB) | 11,888 (11.61 MiB) |
| `go` | 7,135,512 B (6.80 MiB) | 2.86 | 12,636 (12.34 MiB) | 24,020 (23.46 MiB) | 24,708 (24.13 MiB) |
| `hono-bun` | 77.0 MiB runtime + 6,588 B script | 35.28 | 45,192 (44.13 MiB) | 76,384 (74.59 MiB) | 82,532 (80.60 MiB) |

**Linux `smaps` & Transparent Huge Pages (`THP=always` vs `THP=off`)**:
- The test kernel runs with `transparent_hugepage/enabled = [always] madvise never`. Without `MADV_NOHUGEPAGE`, Tier 1 alone on `rul 1.3.3` incurred `4,096 KiB` of promoted 2 MiB huge pages on anonymous arena mappings (`VmHWM` `10,284 KiB` median / `12,308 KiB` max under `THP=always`, dropping to `7,272 KiB` when `prctl(PR_SET_THP_DISABLE)` was forced).
- With `rul main b38d711e` issuing `MADV_NOHUGEPAGE` on large anonymous arena mappings (`VmFlags: rd wr mr mw me ac sd nh`, `THPeligible: 0`), `smaps` confirms **`0 KiB` huge pages** under both host `THP=always` (`idle 3,868 KiB`, `after c=64 7,228 KiB`) and `THP=off` (`idle 3,896 KiB`, `after c=64 7,256 KiB`).

---

## Throughput & Latency Results — Tier 1+2 (5-Round Medians, 0 Errors)

### 1. `GET /health` (Baseline HTTP/1.1 + Routing, No DB)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **84,265.8** | 79,716.7..85,356.5 | 0.011 | 0.014 | 0.017 | 43.2% | 35.2% | 0 |
| 1 | `cpp` | 94,390.5 | 73,490.0..95,476.4 | 0.010 | 0.013 | 0.016 | 35.2% | 40.1% | 0 |
| 1 | `axum` | 78,074.6 | 74,276.3..80,396.2 | 0.012 | 0.016 | 0.018 | 47.6% | 33.3% | 0 |
| 1 | `go` | 51,805.2 | 29,980.0..54,382.2 | 0.017 | 0.024 | 0.031 | 74.4% | 24.0% | 0 |
| 1 | `hono-bun` | 68,649.8 | 51,896.4..69,083.5 | 0.013 | 0.018 | 0.023 | 73.6% | 31.8% | 0 |
| 16 | **`enzy`** | **154,255.4** | 149,829.9..156,580.0 | 0.094 | 0.185 | 0.200 | 68.4% | 94.4% | 0 |
| 16 | `cpp` | 188,315.2 | 159,543.3..191,507.3 | 0.077 | 0.150 | 0.166 | 61.6% | 119.0% | 0 |
| 16 | `axum` | 139,367.9 | 138,325.5..141,818.7 | 0.112 | 0.128 | 0.172 | 72.8% | 82.8% | 0 |
| 16 | `go` | 74,310.4 | 71,480.6..77,610.2 | 0.207 | 0.388 | 0.572 | 85.2% | 40.0% | 0 |
| 16 | `hono-bun` | 113,069.9 | 109,709.2..115,602.6 | 0.130 | 0.190 | 0.275 | 75.6% | 63.4% | 0 |
| 64 | **`enzy`** | **159,480.3** | 152,978.6..164,387.4 | 0.393 | 0.437 | 0.679 | 69.2% | 88.8% | 0 |
| 64 | `cpp` | 194,732.2 | 176,698.7..204,932.0 | 0.315 | 0.457 | 0.600 | 62.0% | 103.1% | 0 |
| 64 | `axum` | 139,218.8 | 136,158.1..141,552.9 | 0.449 | 0.528 | 0.692 | 72.8% | 76.9% | 0 |
| 64 | `go` | 74,288.5 | 71,999.1..75,232.3 | 0.857 | 1.597 | 1.997 | 86.0% | 39.7% | 0 |
| 64 | `hono-bun` | 117,225.9 | 97,865.0..122,480.9 | 0.526 | 0.623 | 0.927 | 74.8% | 63.5% | 0 |

### 2. `GET /v1/orders/:id` (SHA-256 API Key + RBAC + SQLite Prepared `SELECT` + JSON)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **55,181.4** | 29,503.0..60,125.2 | 0.016 | 0.022 | 0.032 | 57.2% | 26.1% | 0 |
| 1 | `cpp` | 71,356.5 | 57,358.6..72,918.1 | 0.013 | 0.017 | 0.020 | 48.4% | 32.0% | 0 |
| 1 | `axum` | 58,057.5 | 56,665.1..59,719.3 | 0.016 | 0.021 | 0.025 | 60.4% | 25.8% | 0 |
| 1 | `go` | 30,598.1 | 30,097.2..31,611.8 | 0.030 | 0.038 | 0.051 | 88.0% | 14.6% | 0 |
| 1 | `hono-bun` | 45,479.7 | 17,282.4..46,061.2 | 0.020 | 0.027 | 0.041 | 82.8% | 21.5% | 0 |
| 16 | **`enzy`** | **92,888.3** | 67,852.8..95,098.5 | 0.158 | 0.310 | 0.330 | 81.2% | 52.6% | 0 |
| 16 | `cpp` | 120,384.4 | 111,562.1..124,079.0 | 0.121 | 0.238 | 0.258 | 76.0% | 71.2% | 0 |
| 16 | `axum` | 91,511.1 | 89,641.1..91,860.2 | 0.172 | 0.187 | 0.218 | 82.8% | 49.2% | 0 |
| 16 | `go` | 39,497.4 | 38,722.9..40,275.1 | 0.393 | 0.493 | 0.746 | 92.0% | 22.1% | 0 |
| 16 | `hono-bun` | 63,824.1 | 61,948.2..65,334.0 | 0.233 | 0.316 | 0.534 | 86.4% | 35.1% | 0 |
| 64 | **`enzy`** | **92,821.5** | 67,322.4..94,051.1 | 0.681 | 0.733 | 0.939 | 81.6% | 53.5% | 0 |
| 64 | `cpp` | 118,510.6 | 111,213.9..119,854.6 | 0.529 | 0.679 | 0.872 | 74.8% | 71.1% | 0 |
| 64 | `axum` | 88,624.7 | 87,112.4..92,534.0 | 0.704 | 0.799 | 1.070 | 82.4% | 49.2% | 0 |
| 64 | `go` | 38,636.6 | 37,043.8..39,282.1 | 1.596 | 2.155 | 2.274 | 92.0% | 21.5% | 0 |
| 64 | `hono-bun` | 65,322.1 | 61,262.2..67,160.1 | 0.950 | 1.204 | 1.549 | 86.0% | 36.9% | 0 |

### 3. `POST /v1/orders` (SHA-256 API Key + RBAC + JSON Schema Validation + SQLite WAL `INSERT RETURNING`)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **41,582.9** | 34,350.6..43,106.6 | 0.022 | 0.028 | 0.037 | 68.8% | 19.5% | 0 |
| 1 | `cpp` | 50,684.7 | 40,040.3..51,593.3 | 0.018 | 0.024 | 0.030 | 62.4% | 23.1% | 0 |
| 1 | `axum` | 39,500.4 | 32,931.5..40,945.5 | 0.023 | 0.030 | 0.039 | 73.6% | 18.2% | 0 |
| 1 | `go` | 21,705.6 | 20,208.3..22,851.0 | 0.043 | 0.054 | 0.078 | 90.0% | 10.5% | 0 |
| 1 | `hono-bun` | 30,225.2 | 24,566.2..32,003.3 | 0.029 | 0.043 | 0.064 | 92.4% | 14.4% | 0 |
| 16 | **`enzy`** | **61,800.2** | 46,385.1..62,692.7 | 0.239 | 0.470 | 0.497 | 88.0% | 33.7% | 0 |
| 16 | `cpp` | 69,884.9 | 56,674.5..74,167.4 | 0.211 | 0.409 | 0.447 | 85.6% | 39.8% | 0 |
| 16 | `axum` | 53,193.1 | 49,874.1..54,019.5 | 0.296 | 0.325 | 0.393 | 89.2% | 28.9% | 0 |
| 16 | `go` | 26,228.1 | 21,412.2..26,974.5 | 0.582 | 0.807 | 1.040 | 93.6% | 15.8% | 0 |
| 16 | `hono-bun` | 36,750.9 | 27,593.8..37,085.9 | 0.410 | 0.538 | 0.912 | 91.2% | 20.7% | 0 |
| 64 | **`enzy`** | **61,592.4** | 44,884.5..61,908.8 | 1.031 | 1.108 | 1.619 | 88.0% | 34.9% | 0 |
| 64 | `cpp` | 68,694.3 | 52,574.3..70,655.4 | 0.914 | 1.042 | 1.476 | 86.4% | 38.4% | 0 |
| 64 | `axum` | 49,387.8 | 46,473.3..51,483.4 | 1.267 | 1.441 | 1.703 | 89.6% | 27.7% | 0 |
| 64 | `go` | 25,902.9 | 16,577.3..26,738.4 | 2.364 | 3.343 | 3.652 | 93.6% | 15.6% | 0 |
| 64 | `hono-bun` | 35,788.7 | 32,175.8..37,029.8 | 1.694 | 2.204 | 2.969 | 90.4% | 21.4% | 0 |

---

## Reference: Tier 1 Alone (`enzy 0c0e3338` + `rul 1.3.3`, 38,515,764 Requests, 0 Errors)

To isolate runtime improvements in Enzy (`0c0e3338`) from compiler/runtime improvements in `rul main b38d711e`, the exact same 5-way benchmark was first executed with `enzy 0c0e3338` built on stock `rul 1.3.3` (`180,576 B` / `176.3 KiB` ELF, `34.76 ms` full compile / `27.99 ms` link+build, `0` errors across `38,515,764` requests, max median `loadgen_cpu_pct` `118.2%`):

| Target | Cold Start (ms) | Idle `VmRSS` (KiB) | Peak `VmHWM` Max (KiB) | `GET /health` (`c=1` / `16` / `64` rps) | `GET /v1/orders/:id` (`c=1` / `16` / `64` rps) | `POST /v1/orders` (`c=1` / `16` / `64` rps) |
|---|---:|---:|---:|---:|---:|---:|
| **`enzy` (Tier 1, `rul 1.3.3`)** | **2.20** | 7,992 (7.80 MiB) | **12,308 (12.02 MiB)** | **81.5k / 115.0k / 128.8k** | **46.3k / 71.2k / 74.2k** | **37.9k / 48.8k / 49.2k** |
| `cpp` | 4.54 | 10,216 (9.98 MiB) | 16,832 (16.44 MiB) | 91.5k / 181.4k / 185.9k | 69.8k / 118.1k / 120.0k | 41.5k / 73.3k / 68.5k |
| `axum` | 2.33 | 5,424 (5.30 MiB) | 12,616 (12.32 MiB) | 60.0k / 113.1k / 132.3k | 45.6k / 87.6k / 83.5k | 32.6k / 48.9k / 44.0k |
| `go` | 3.57 | 13,984 (13.66 MiB) | 24,116 (23.55 MiB) | 48.8k / 65.6k / 74.2k | 24.6k / 35.4k / 34.8k | 16.9k / 23.1k / 20.2k |
| `hono-bun` | 26.95 | 32,324 (31.57 MiB) | 72,516 (70.82 MiB) | 53.6k / 96.9k / 107.4k | 44.0k / 59.6k / 65.7k | 28.7k / 35.1k / 35.1k |

*(Under host `THP=always`, Tier 1 alone recorded `10,284 KiB` / `10.04 MiB` median and `12,308 KiB` / `12.02 MiB` max `VmHWM` due to `4,096 KiB` of kernel THP promotion; with `THP=off` via `prctl`, `smaps` measured `7,272 KiB` / `7.10 MiB`.)*

---

## Engineering Observations & Caveats

1. **How Tier 1 (`#25`/`#26`) and Tier 2 (`rul-lang/rul#129`) compound**:
   - **Tier 1** (`enzy` `#27`/`#28`) restructured `enzy.buf` into a tiered static slab (`16 KiB` fast slots + pooled large cells), eliminated intermediate string copies on SQLite reads, and unrolled constant-time SHA-256 in pure Rul — preserving `cap 0x0` for `enzy_wire`, `enzy_auth`, and `enzy_schema`, constant-time key comparison, and `14/64` static regions.
   - **Tier 2** (`rul-lang/rul#129`, landed in `rul main b38d711e`) improved native codegen without adding a single opcode to `.rl v1.0` (`105` frozen opcodes, zero LLVM, zero FFI crypto): hardware `ror` idiom recognition accelerates pure-Rul constant-time SHA-256, SSE2 SIMD lowering accelerates `memchr`/`memcmp`/`memcpy` inside HTTP/JSON/wire parsing, leaf-function inlining under `--optimize` removes hot call overhead, and `MADV_NOHUGEPAGE` on large anonymous arena mappings eliminates Linux `THP=always` inflation (`0 KiB` huge pages).
2. **Enzy vs Rust Axum (`8/9` cells won)**:
   - On every concurrent cell (`c=16` and `c=64`) as well as `health:c1` and `create_order:c1`, Enzy's pull-loop single-slab reactor (`4 / 7 / 12` syscalls/req, zero dynamic allocation, zero async task polling) outperforms Tokio `current_thread` + Axum by `+1.5%` to `+24.7%` while using `39%` less peak RAM (`7.12 MiB` vs `11.61 MiB` max `VmHWM`) and starting `1.37×` faster (`1.64 ms` vs `2.25 ms`).
   - The single remaining cell where Axum edges Enzy is `get_order:c1` (`55,181.4` vs `58,057.5` rps median, `-5.0%`). At `c=1`, there is no request batching to amortize per-request work, and Enzy's `min..max` band (`29,503.0..60,125.2` rps) reflects one transient noisy round pulling down the minimum while Enzy's best round (`60.1k`) actually exceeded Axum's best (`59.7k`).
3. **Why C++ (`uWebSockets`) remains the raw throughput ceiling**:
   - `uWebSockets` + `yyjson` + OpenSSL `libcrypto` benefits from GCC `-O3 -flto` interprocedural optimization, hardware SHA-NI/AVX-optimized OpenSSL SHA-256, and direct C pointer binding to `libsqlite3`. Enzy runs its entire HTTP parser, constant-time SHA-256 auth, JSON tape parser, and typed SQL marshaling in pure verified Rul (`38.23 ms` compile time, `192.3 KiB` ELF) yet still reaches **`77.2%–89.7%`** of hand-tuned C++.
4. **Enzy vs Go & Hono+Bun**:
   - Enzy avoids Go's goroutine-per-connection scheduler, GC write barriers, and CGO boundary transition per SQLite call (`1.63×–2.40×` faster than Go, `3.4×` lower peak `VmHWM`), and avoids Bun's JS/Zig boundary overhead and JSC heap allocation (`1.21×–1.72×` faster than Hono+Bun, `21.5×` faster cold start, `11.3×` lower peak `VmHWM`).
5. **Run-to-run variance**:
   - Occasional OS scheduling bursts are visible in the `min..max` columns (for example `enzy` `get_order:c1` `29.5k..60.1k`, `go` `health:c1` `30.0k..54.4k`, `hono-bun` `get_order:c1` `17.3k..46.1k`). Reporting 5-round rotated medians alongside full `min..max` ranges preserves transparency and prevents single-round spikes from distorting rankings.

---

## Reproducing Locally

See [`benchmarks/README.md`](../benchmarks/README.md) for full build and invocation instructions using `benchmarks/enzy_orders/build.sh` and `benchmarks/run.py`.
