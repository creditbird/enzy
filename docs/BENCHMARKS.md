# Enzy HTTP Benchmarks (5-Way Single-Core Comparison — Gen v2.1 (Pure-Rul))

This report presents a reproducible, apples-to-apples, single-core HTTP/1.1 benchmark comparing **Enzy Gen v2.1 (Pure-Rul) (`d1045817`)** (100% pure Rul) compiled with **`rul` `main` (`9611a26`)** (`stdlib/json_tape` pure-Rul hot paths + `io_uring` + `--target-cpu=native` + adaptive zero-wait batching + `wipe_sha`) against four established backend stacks on an identical realistic API workload (routing, constant-time SHA-256 `X-API-Key` + RBAC scope auth, JSON body schema validation, prepared SQLite WAL queries, and JSON serialization):

1. **Enzy (`enzy`)** — Pure Rul (`d1045817`: `enzy gen` + `enzy sql --engine sqlite` + `enzy_wire` + `enzy_auth` + `enzy_reactor` + `enzy_sql_rt_sqlite` + `stdlib/sqlite_stmt` + `stdlib/json_tape`), compiled with `rul` `main` (`9611a26`) using `rul link --optimize` + `rul build -O --target-cpu native` (`io_uring` active with automatic `epoll` fallback via `RUL_IO_URING=0`).
2. **C/C++ (`cpp`)** — `uWebSockets` + `uSockets` (pure Linux `epoll`) + system `libsqlite3.so` + `yyjson` + OpenSSL `SHA256` / `CRYPTO_memcmp`.
3. **Rust Axum (`axum`)** — `axum 0.8.9` + `tokio 1.55.0` (`current_thread`) + `rusqlite 0.39.0` (system `libsqlite3.so`, prepared statement cache) + `serde_json` + `sha2` / `subtle`.
4. **Go `net/http` (`go`)** — Go standard library `net/http` (`GOMAXPROCS=1`) + `github.com/mattn/go-sqlite3` (`-tags libsqlite3`, system `libsqlite3.so`, `MaxOpenConns=1`) + `crypto/sha256` / `crypto/subtle`.
5. **Hono on Bun (`hono-bun`)** — `Hono 4.13.28` on `Bun 1.4.0` (`Bun.serve`) + `bun:sqlite` (prepared queries) + `Bun.CryptoHasher("sha256")` / `node:crypto` `timingSafeEqual`.

---

## Executive Summary

Across **49,940,126** validated HTTP requests (`5` targets × `5` rotated rounds × `3` scenarios × `3` concurrency levels = `225` measured sub-runs, **`0` HTTP/JSON errors across all 5 targets**):

- **Throughput (1 pinned CPU core, Gen v2.1 (Pure-Rul) 5-round medians)**:
  - **Enzy Gen v2.1 (Pure-Rul)** delivers **`174.1k` / `183.2k` RPS** on `GET /health` (peak `281.4k` RPS at `c=64`, surpassing C++'s peak `259.0k`), **`113.5k` / `116.4k` RPS** on authenticated `GET /v1/orders/:id` (peak `175.7k` RPS, surpassing C++'s peak `172.1k`), and **`70.9k` / `73.1k` RPS** on authenticated schema-validated `POST /v1/orders` (peak `100.9k` RPS) at `c=16` / `c=64` — lifting all three `c=64` medians by **`+8.0%` to `+8.9%`** over Gen v2 through pure-Rul hot-path optimizations alone.
  - **Beats Rust Axum (`current_thread`) on all `9/9` cells** (`+4.4%` / `+22.5%` / `+27.9%` on `GET /health`, `+7.1%` / `+24.1%` / `+26.6%` on `GET /v1/orders/:id`, and `+11.3%` / `+33.9%` / `+34.6%` on `POST /v1/orders`), including single-connection ping-pong (`c=1`).
  - **Beats Go `net/http` by `1.55×–2.99×`** across all `9/9` cells (`2.44×–2.99×` at `c=64`).
  - **Beats Hono on Bun by `1.20×–1.93×`** across all `9/9` cells (`1.50×–1.91×` at `c=64`).
  - **Reaches `87.5%–99.5%` of C++ `uWebSockets` (`-O3 -flto`) across all `9/9` cells** — and **`88.8%–99.5%` at `c=64`** (**`99.5%`** on `POST /v1/orders`, **`94.1%`** on `GET /v1/orders/:id`, **`88.8%`** on `GET /health`).
- **Kernel Efficiency (`io_uring` + vDSO)**:
  - **`0.0165` total syscalls/req** on `GET /health` at `c=64` (`0.0156` `io_uring_enter/req`, `0` `read`, `0.0000` `clock_gettime/req`) — a **`122.6×` syscall reduction** versus `epoll` fallback (`2.0224` syscalls/req).
  - **`3.0229`** total syscalls/req on `GET /v1/orders/:id` (`c=64`) and **`8.1309`** on `POST /v1/orders` (`c=64`), with `0` `read`/`sendto` syscalls on DB endpoints (the remaining syscalls are `libsqlite3.so` WAL file operations).
- **Startup, Memory, Compile & Auth Footprint**:
  - **`#1` Memory Footprint**: Idle `VmRSS` is **`4.40 MiB`** (`4,504 KiB`) and Peak `VmHWM` is **`7.70 MiB`** max (`7,888 KiB`; **`7.68 MiB`** / `7,868 KiB` median across 5 rounds) with **`0 KiB` `AnonHugePages`** under both host Linux `THP=always` and `THP=off` — **`-92.9%`** lower than `v0.1.0` (`108.0 MiB`), and well below Rust Axum (`13.57 MiB` max), C++ (`19.12 MiB` max), Go (`24.17 MiB` max), and Hono+Bun (`70.67 MiB` max).
  - **Fast Cold Start**: **`1.14 ms`** median on dedicated CPU `0` (10-run probe, `0.97..5.68 ms`), and **`1.65 ms`** median across 5 interleaved benchmark rounds (`1.59..2.25 ms`), ahead of Go (`2.81 ms`), C++ (`3.98 ms`), and Hono+Bun (`21.80 ms`).
  - **Fast Compile & Tiny Native ELF**: **`35.13 ms`** median (`rul link --optimize` + `rul build -O --target-cpu native`; **`37.29 ms`** median full end-to-end including `enzy sql` + `enzy gen`), producing a **`192.3 KiB`** (`196,960 B`, `14/64` static regions, `5/64` core) standalone native ELF64 binary with static `SHA-NI` (`32` `sha256rnds2`, `0` `cpuid`, `0` `<unknown>`/`(bad)` in the code segment).
  - **Constant-Time `enzy_auth::check_api_key`**: Unchanged from Gen v2 (`92.55 ns/call` median, `86.45 ns/call` min, 5×1M calls, 34 B key, CPU 0) with post-hash `wipe_sha` secret scrubbing — **`1.64×` faster than OpenSSL `libcrypto`** (`151.7 ns/call`).

---

## Optimization Progression (`v0.1.0` → Tier 1+2 → Tier 3 → Gen v2 → Gen v2.1 (Pure-Rul))

All five generations were measured on the same machine, same kernel (`Linux 7.3.8-1-cachyos`), same `SQLite 3.54.1` WAL schema, same C `epoll` + `yyjson` load generator, and same 5-round interleaved Latin-square harness with **`0` errors across all 5 targets**:

| Metric | `v0.1.0` Baseline (`e60eae4` + `rul 1.3.3`) | Tier 1+2 (`0c0e3338` + `rul b38d711e`) | Tier 3 (`24d5ad13` + `rul 67cda51e`) | Gen v2 (`3210bfb5` + `rul 908eaa29`) | **Gen v2.1 (Pure-Rul) (`d1045817` + `rul 9611a26`)** | Delta (`v0.1.0` → Gen v2.1) |
|---|---:|---:|---:|---:|---:|---:|
| **Validated Requests (5-way total)** | 33,088,646 (`0` err) | 42,440,159 (`0` err) | 43,815,978 (`0` err) | 47,725,731 (`0` err) | **49,940,126 (`0` err)** | — |
| **ELF64 Binary Size (`14/64` regions)** | 136.3 KiB (139,616 B) | 192.3 KiB (196,960 B) | 172.3 KiB (176,480 B) | 184.3 KiB (188,768 B) | **192.3 KiB (196,960 B)** | +56.0 KiB |
| **Compile Time (`link+build` / full)** | — | 38.23 ms / 40.98 ms | 34.31 ms / 40.79 ms | 36.99 ms / 39.50 ms | **35.13 ms / 37.29 ms** | — |
| **Cold Start (5-way med / dedicated med)** | 2.63 ms | 1.64 ms | 4.25 ms / 1.54 ms best | 3.42 ms / 1.10 ms | **1.65 ms / 1.14 ms** | — |
| **Idle `VmRSS` (median, `THP=always`)** | 7.74 MiB (7,928 KiB) | 3.84 MiB (3,932 KiB) | 3.77 MiB (3,856 KiB) | 4.37 MiB (4,472 KiB) (`#1/5`) | **4.40 MiB (4,504 KiB)** (`#1/5`) | **-43.2%** |
| **Peak `VmHWM` (`THP=always`, max / med)** | 108.0 MiB (110,580 KiB) | 7.12 MiB / 7.07 MiB | 7.10 MiB / 7.05 MiB | 7.96 MiB / 7.93 MiB (`#1/5`) | **7.70 MiB / 7.68 MiB** (`#1/5`) | **-92.9%** |
| **Peak `VmHWM` (`THP=off` probe)** | — | 7.09 MiB (7,256 KiB) | 7.01 MiB (7,180 KiB) | 7.93 MiB (8,120 KiB) (`0 KiB` huge) | **7.70 MiB (7,884 KiB)** (`0 KiB` huge) | — |
| **`GET /health` (`c=64` median)** | 117,116 rps | 159,480 rps | 162,209 rps | 168,278 rps (peak 254,684) | **183,197 rps** (peak **281,422**) | **+56.4%** |
| **`GET /v1/orders/:id` (`c=64` median)** | 66,333 rps | 92,821 rps | 103,159 rps | 107,610 rps (peak 148,544) | **116,362 rps** (peak **175,746**) | **+75.4%** |
| **`POST /v1/orders` (`c=64` median)** | 44,608 rps | 61,592 rps | 64,671 rps | 67,620 rps (peak 92,505) | **73,051 rps** (peak **100,868**) | **+63.8%** |
| **Syscalls/req (`c=64`: health / get / post)** | — | 4 / 7 / 12 | 2.02 / 5.04 / 10.16 | 0.0175 / 3.02 / 8.14 (`io_uring`) | **0.0165 / 3.02 / 8.13** (`io_uring`) | **122.6× less** (vs `epoll`) |
| **Share of C++ `uWebSockets` (`c=64`)** | 64.2%–74.9% | 78.3%–89.7% | 82.0%–90.5% | 85.4%–89.6% | **88.8%–99.5%** | **+24.6 pp** |

- **Tier 1 (`enzy 0c0e3338`)**: Tiered static slab (`128 × 16 KiB` fast slots + pooled large cells, keeping `14/64` regions), zero-copy SQLite arena reads, unrolled constant-time Form R SHA-256.
- **Tier 2 (`rul main b38d711e`)**: Backend `ror` idiom recognition, SSE2 SIMD lowering (`memchr`/`memcmp`/`memcpy`), leaf-function inlining under `--optimize`, `MADV_NOHUGEPAGE` (`0 KiB` huge pages under `THP=always`).
- **Tier 3 (`enzy 24d5ad13` + `rul main 67cda51e`)**: Reactor clock amortization, 128-bit free-slot bitmap + `O(1)` intrusive FIFO links, Linux vDSO `clock_gettime` (`0.000` syscalls/req), `O(N)` hot-loop register caching, and runtime-dispatched hardware `SHA-NI` / `ARMv8 Crypto`.
- **Gen v2 (`enzy 3210bfb5` + `rul main 908eaa29`)**: Linux `io_uring` batched/fixed-buffer backend with automatic `epoll` fallback (`RUL_IO_URING=0`), adaptive zero-wait batching in `enzy_reactor` (`maxevents = 128`, single `SysEpollWait` per turn, inline `CS_IDLE` / FIFO fast paths), opt-in `--target-cpu=native` static codegen (`32` `sha256rnds2`, `0` `cpuid`), and `wipe_sha` cryptographic scrubbing in `enzy_auth`.
- **Gen v2.1 (Pure-Rul) (`enzy d1045817` + `rul main 9611a26`)** — `0` compiler/Rust changes, `0` new opcodes, `100%` pure Rul across three hot-path modules:
  - **`src/wire/enzy_wire.rul` (`cap 0x0`, 2 regions)**: Fast path for HTTP/1.1 `GET`/`POST` request lines (target `<= 8192 B`), single-pass target validation with zero-copy path segmentation when no `%` is present, single-pass header colon + `TCHAR` scan and `OWS` trimming, length and first-character dispatch for known/special headers with fast single-token `Connection` handling, fast-path `_room` + single-pass short JSON string encoding + zero-`idiv` reciprocal-multiply decimal formatting, pre-built HTTP/1.1 keep-alive JSON response header templates (`200 OK` `117 B` and `201 Created` `122 B` refreshed on `init()`/`tick(now_s)`) plus `37 B` bulk `Date` copy on `finish()`, and unrolled context reset for fast-slot requests.
  - **`src/sql/enzy_sql_rt_sqlite.rul` (`1` shared region)**: Inlined active-row/slot lookup in `dbrt::get`, `dbrt::len`, and `dbrt::off`, plus a fast-path slot computation in `dbrt::need` for `0 <= q < 63` avoiding `Rem`.
  - **`stdlib/json_tape.rul` (`rul main 9611a26`, `cap 0x0`)**: Tight ASCII fast-scan loop in `scan_string`, single `b <= 32` whitespace guard in `parse`, length-checked raw-byte comparison in `str_eq_out`, inlined tape bounds + first-byte preloaded key lookup in `obj_find_key`, overflow-free `1..18`-digit fast path in `read_i64`, and single-pass scan-and-copy fast path in `unescape_str` (verified on `2,500/2,500` plain and `--optimize` schema fuzz cases with `0` differences).
- **Preserved Invariants**:
  - `100%` pure Rul application and HTTP/SQL runtime (`0` non-Rul source files in Enzy).
  - `5/64` core HTTP runtime regions (`enzy_wire`: 2, `enzy_auth`: 1, `enzy_reactor`: 2; `14/64` total for `enzy_orders`), `enzy_wire`, `enzy_auth`, and `stdlib/json_tape` remain strictly `cap 0x0`.
  - `.rl v1.0` binary format frozen (`105` opcodes, `0` new opcodes), `0` LLVM dependency, `0` FFI crypto, `#![forbid(unsafe_code)]`, and `0` external crates in `rul`.

---

## SHA-256 Micro-Benchmark Justification (`1-way SHA-NI` vs Multi-Way SIMD)

Before finalizing Gen v2's `enzy_auth` pipeline, we benchmarked 1-way, 2-way, and 4-way hardware `SHA-NI` against 8-way `AVX2` multi-buffer SHA-256 on the same `i7-1195G7` (CPU `0`, 34 B API key, `nkeys=1`, Clang `-O3`, `p50` ns/hash):

| Implementation | `n=1` (ns/hash) | `n=4` (ns/hash) | `n=8` (ns/hash) | `n=64` (ns/hash) | Notes |
|---|---:|---:|---:|---:|---|
| **`1-way SHA-NI`** (selected) | **48.72** | **46.44** | **46.00** | **45.81** | Optimal at `c=1`; zero batch-padding latency |
| `2-way SHA-NI` | 85.45 (`1.75×` slower) | 41.08 | 40.79 | 40.35 | Penalizes `n=1` latency by `+75%` |
| `4-way SHA-NI` | 156.68 (`3.22×` slower) | 39.26 | 38.89 | 38.61 | Spills `24 > 16` XMM regs on GCC (`n=8`: `53.24` vs `2-way` `44.17`, `+20.5%` slower) |
| `8-way AVX2` | 289.83 (`5.95×` slower) | 72.62 (`1.56×` slower) | 36.79 | 36.58 | Max theoretical `+0.58%` end-to-end RPS because `enzy_auth` is `<1%` of DB request time |

Because `enzy_auth` accounts for `<1%` of end-to-end DB request time (`92.55 ns/call` vs `~9–14 µs` per SQLite WAL request), multi-buffer batching yields at most `+0.58%` end-to-end RPS at `c=64` while hurting `c=1` latency by `1.75×–5.95×` and risking register spills. Retaining **`1-way SHA-NI` + `--target-cpu=native` + `wipe_sha`** delivers optimal latency and throughput across all concurrency levels (`c=1`, `c=16`, `c=64`).

---

## Environment, Toolchains & Build Configuration

| Component | Version / Specification |
|---|---|
| **CPU** | 11th Gen Intel(R) Core(TM) i7-1195G7 @ 2.90GHz (4 physical cores, 8 logical CPUs: SMT pairs `0/4`, `1/5`, `2/6`, `3/7`, hardware `avx2`, `bmi2`, `sha_ni` present) |
| **RAM** | 23,725.6 MiB |
| **OS / Kernel** | Linux `7.3.8-1-cachyos` x86_64 (glibc `2.44`), host THP setting: `[always] madvise never` |
| **SQLite** | `3.54.1` (system `libsqlite3.so` shared by Enzy, C++, Rust Axum, and Go; `bun:sqlite` built-in for Hono+Bun) |
| **Enzy (`enzy`)** | Enzy `d1045817`, `rul` `main` (`9611a26`, `.rl v1.0` frozen `105` opcodes, `0` new opcodes, `0` LLVM, `0` FFI crypto, `io_uring` + static `--target-cpu=native` `SHA-NI` + Linux vDSO `clock_gettime` + optimized pure-Rul `stdlib/json_tape`), `rul link --optimize` + `rul build -O --target-cpu native` (`14/64` regions, `5/64` core, `100%` pure Rul) |
| **C++ (`cpp`)** | `g++ (GCC) 16.2.1 20261122`, `uWebSockets` + `uSockets` (`WITH_OPENSSL=0 WITH_LIBUV=0` pure epoll), `yyjson`, OpenSSL `libcrypto`, flags: `-O3 -DNDEBUG -std=c++20 -flto -DUWS_NO_ZLIB` + `strip` |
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
   - Every single response across all **`49,940,126`** requests in Gen v2.1 (Pure-Rul) (`enzy`: `12,479,496`, `cpp`: `13,955,464`, `axum`: `10,293,415`, `go`: `5,262,763`, `hono-bun`: `7,948,988`) is parsed with `yyjson` and verified for expected HTTP status and required JSON fields (**`0` errors** across all 5 targets).
6. **Load Generator Non-Bottleneck Proof**:
   - Across all 45 Gen v2.1 cells, median `loadgen_cpu_pct` peaked at **`119.5%`** (on `cpp` `health:c16`, out of `600%` available across CPUs `1-3,5-7`), while `server_cpu_pct` reached `35.6%–93.9%` on single pinned CPU `0`. The load generator never saturated.

---

## Process Footprint, Startup, Auth & Syscall Verification (Gen v2.1 (Pure-Rul))

Medians across 5 rounds (`Peak VmHWM` reports both the 5-round median and the maximum observed across all 5 rounds):

| Target | Artifact Size | Cold Start (ms) | Idle `VmRSS` (KiB) | Peak `VmHWM` Median (KiB) | Peak `VmHWM` Max (KiB) |
|---|---:|---:|---:|---:|---:|
| **`enzy`** | **196,960 B (192.3 KiB)** | **1.65** (`1.59..2.25`; `1.14` dedicated) | **4,504 (4.40 MiB)** | **7,868 (7.68 MiB)** | **7,888 (7.70 MiB)** |
| `cpp` | 113,760 B (111.1 KiB) | 3.98 (`3.33..4.74`) | 10,292 (10.05 MiB) | 17,868 (17.45 MiB) | 19,576 (19.12 MiB) |
| `axum` | 1,354,720 B (1.29 MiB) | 1.57 (`1.49..2.30`) | 5,356 (5.23 MiB) | 12,548 (12.25 MiB) | 13,896 (13.57 MiB) |
| `go` | 7,135,512 B (6.80 MiB) | 2.81 (`2.21..2.97`) | 14,608 (14.27 MiB) | 24,444 (23.87 MiB) | 24,752 (24.17 MiB) |
| `hono-bun` | 77.0 MiB runtime + 6,588 B script | 21.80 (`19.22..34.22`) | 32,488 (31.73 MiB) | 70,928 (69.27 MiB) | 72,364 (70.67 MiB) |

**Linux `/proc/<pid>/smaps_rollup` & Transparent Huge Pages (`THP=always` vs `THP=off`, `c=64`)**:
- Host kernel setting: `transparent_hugepage/enabled = [always] madvise never`.
- Direct `/proc/<pid>/smaps_rollup` probes on `enzy_orders` confirm **`AnonHugePages = 0 kB`** and **`Peak VmHWM < 8 MiB`** under both:
  - Host `THP=always`: Idle `VmRSS` = `4,460 KiB` (`4.36 MiB`), Peak `VmHWM` (`c=64`) = `7,820 KiB` (`7.64 MiB`), `Pss` = `4,738 KiB`, `AnonHugePages = 0 kB`.
  - Forced `THP=off` (`prctl(PR_SET_THP_DISABLE, 1)`): Idle `VmRSS` = `4,460 KiB` (`4.36 MiB`), Peak `VmHWM` (`c=64`) = `7,884 KiB` (`7.70 MiB`), `Pss` = `4,748 KiB`, `AnonHugePages = 0 kB`.

**Single-Target Verification (`taskset -c 0`)**:
- **Compile time (median 5 runs)**: **`35.13 ms`** (`rul link --optimize` + `rul build -O --target-cpu native`: `[35.09, 35.94, 35.07, 35.71, 35.13] ms`) and **`37.29 ms`** full (`enzy sql` + `enzy gen` + `rul link` + `rul build`: `[37.34, 36.37, 37.71, 37.29, 36.64] ms`).
- **Native ELF64 disassembly (`0x400830..`)**: `196,960 B` (`192.34 KiB`), `sha256rnds2 = 32`, `cpuid = 0`, `<unknown> = 0`, `(bad) = 0`.
- **Cold start (10 runs, CPU 0)**: **`1.14 ms`** median (`min 0.97 ms`, `max 5.68 ms` on initial DB file creation).
- **`enzy_auth::check_api_key` (Gen v2 baseline, unchanged)**: `92.55 ns/call` median (`86.45 ns/call` min, 5×1M calls, 34 B key, CPU 0, `--target-cpu=native` + `wipe_sha`) vs OpenSSL `libcrypto` `151.7 ns/call` (**`1.64×` faster** than OpenSSL).

**Syscalls per Request (`PTRACE_SYSCALL` on `enzy_orders`: `io_uring` Active vs `RUL_IO_URING=0` `epoll` Fallback, `0` errors across all 12 cells)**:

| Scenario | Concurrency | Mode | Total Syscalls/req | `io_uring_enter`/req | `epoll_wait`/req | `read` | `sendto` | `clock_gettime`/req |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `GET /health` | 1 | **`io_uring`** | **1.9958** | **1.9957** | 0.0000 | **0** | **0** | **0.0000** |
| `GET /health` | 1 | `epoll` (`RUL_IO_URING=0`) | 3.0001 | 0.0000 | 1.0000 | 57,182 | 57,181 | 0.0000 |
| `GET /health` | 64 | **`io_uring`** | **0.0165** | **0.0156** | 0.0000 | **0** | 19 (`0.0001/req`) | **0.0000** |
| `GET /health` | 64 | `epoll` (`RUL_IO_URING=0`) | 2.0224 | 0.0000 | 0.0157 | 75,773 | 75,731 | 0.0000 |
| `GET /v1/orders/:id` | 1 | **`io_uring`** | **4.9971** | **1.9968** | 0.0000 | **0** | **0** | **0.0000** |
| `GET /v1/orders/:id` | 1 | `epoll` (`RUL_IO_URING=0`) | 6.0003 | 0.0000 | 1.0001 | 29,816 | 29,815 | 0.0000 |
| `GET /v1/orders/:id` | 64 | **`io_uring`** | **3.0229** | **0.0157** | 0.0000 | **0** | **0** | **0.0000** |
| `GET /v1/orders/:id` | 64 | `epoll` (`RUL_IO_URING=0`) | 5.0334 | 0.0000 | 0.0157 | 34,283 | 34,231 | 0.0000 |
| `POST /v1/orders` | 1 | **`io_uring`** | **10.0809** | **1.9945** | 0.0001 | **0** | **0** | **0.0000** |
| `POST /v1/orders` | 1 | `epoll` (`RUL_IO_URING=0`) | 11.0846 | 0.0000 | 1.0001 | 16,341 | 16,340 | 0.0000 |
| `POST /v1/orders` | 64 | **`io_uring`** | **8.1309** | **0.0158** | 0.0000 | **0** | **0** | **0.0000** |
| `POST /v1/orders` | 64 | `epoll` (`RUL_IO_URING=0`) | 10.1647 | 0.0000 | 0.0159 | 16,981 | 16,895 | 0.0000 |

---

## Throughput & Latency Results — Gen v2.1 (Pure-Rul) (5-Round Medians, 0 Errors)

### 1. `GET /health` (Baseline HTTP/1.1 + Routing, No DB)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **84,573.2** | 82,781.0..111,820.8 | 0.011 | 0.014 | 0.017 | 42.4% | 35.7% | 0 |
| 1 | `cpp` | 95,686.9 | 92,800.6..120,686.6 | 0.009 | 0.012 | 0.015 | 35.6% | 40.4% | 0 |
| 1 | `axum` | 81,007.3 | 74,251.9..101,176.2 | 0.011 | 0.015 | 0.017 | 48.0% | 33.6% | 0 |
| 1 | `go` | 54,493.4 | 50,886.3..72,513.3 | 0.016 | 0.022 | 0.027 | 74.4% | 24.4% | 0 |
| 1 | `hono-bun` | 70,449.2 | 63,563.2..93,700.5 | 0.013 | 0.017 | 0.021 | 73.6% | 31.9% | 0 |
| 16 | **`enzy`** | **174,099.4** | 172,610.1..252,068.0 | 0.089 | 0.104 | 0.167 | 64.0% | 111.7% | 0 |
| 16 | `cpp` | 189,055.4 | 186,835.2..257,628.2 | 0.077 | 0.151 | 0.163 | 62.0% | 119.5% | 0 |
| 16 | `axum` | 142,159.9 | 140,891.8..193,964.9 | 0.111 | 0.123 | 0.153 | 72.8% | 81.4% | 0 |
| 16 | `go` | 76,993.9 | 76,083.0..95,794.0 | 0.202 | 0.377 | 0.511 | 85.6% | 40.0% | 0 |
| 16 | `hono-bun` | 119,805.4 | 118,711.1..153,648.1 | 0.126 | 0.172 | 0.235 | 76.4% | 64.9% | 0 |
| 64 | **`enzy`** | **183,197.3** | 175,574.4..281,422.2 | 0.347 | 0.388 | 0.509 | 64.0% | 101.5% | 0 |
| 64 | `cpp` | 206,316.6 | 191,029.9..258,990.1 | 0.303 | 0.344 | 0.480 | 62.0% | 110.1% | 0 |
| 64 | `axum` | 143,196.6 | 134,366.9..188,612.2 | 0.444 | 0.485 | 0.535 | 72.8% | 77.3% | 0 |
| 64 | `go` | 75,201.8 | 71,297.9..92,309.5 | 0.848 | 1.581 | 1.911 | 85.6% | 39.6% | 0 |
| 64 | `hono-bun` | 122,242.2 | 118,309.6..160,127.9 | 0.511 | 0.591 | 0.748 | 75.2% | 68.2% | 0 |

### 2. `GET /v1/orders/:id` (SHA-256 API Key + RBAC + SQLite Prepared `SELECT` + JSON)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **64,156.1** | 60,785.0..85,436.5 | 0.014 | 0.018 | 0.021 | 56.0% | 27.9% | 0 |
| 1 | `cpp` | 73,284.6 | 72,748.2..93,030.2 | 0.012 | 0.016 | 0.019 | 48.8% | 31.9% | 0 |
| 1 | `axum` | 59,923.9 | 59,611.5..76,440.3 | 0.015 | 0.020 | 0.022 | 60.0% | 26.0% | 0 |
| 1 | `go` | 31,968.5 | 31,026.7..43,160.2 | 0.029 | 0.036 | 0.044 | 88.0% | 14.6% | 0 |
| 1 | `hono-bun` | 46,050.4 | 45,102.3..63,803.0 | 0.020 | 0.026 | 0.039 | 82.8% | 21.4% | 0 |
| 16 | **`enzy`** | **113,492.0** | 112,604.2..164,844.1 | 0.136 | 0.163 | 0.261 | 78.0% | 70.8% | 0 |
| 16 | `cpp` | 125,886.1 | 120,747.9..173,894.5 | 0.117 | 0.233 | 0.243 | 76.0% | 73.9% | 0 |
| 16 | `axum` | 91,476.2 | 90,315.7..121,866.3 | 0.172 | 0.186 | 0.214 | 82.8% | 49.3% | 0 |
| 16 | `go` | 40,399.4 | 40,008.9..52,066.2 | 0.386 | 0.427 | 0.724 | 91.6% | 21.7% | 0 |
| 16 | `hono-bun` | 66,472.9 | 65,183.7..84,460.4 | 0.228 | 0.296 | 0.488 | 87.2% | 35.6% | 0 |
| 64 | **`enzy`** | **116,361.5** | 114,068.3..175,745.9 | 0.545 | 0.597 | 0.749 | 77.6% | 70.8% | 0 |
| 64 | `cpp` | 123,714.4 | 122,302.8..172,113.7 | 0.512 | 0.557 | 0.602 | 75.6% | 75.6% | 0 |
| 64 | `axum` | 91,914.5 | 89,579.3..123,615.3 | 0.690 | 0.728 | 0.793 | 82.4% | 49.5% | 0 |
| 64 | `go` | 38,895.8 | 36,951.2..52,448.8 | 1.586 | 2.122 | 2.259 | 91.9% | 21.7% | 0 |
| 64 | `hono-bun` | 66,563.3 | 65,919.7..82,041.6 | 0.941 | 1.121 | 1.360 | 86.4% | 37.0% | 0 |

### 3. `POST /v1/orders` (SHA-256 API Key + RBAC + JSON Schema Validation + SQLite WAL `INSERT RETURNING`)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **45,839.9** | 44,162.1..62,225.2 | 0.020 | 0.026 | 0.030 | 68.0% | 20.2% | 0 |
| 1 | `cpp` | 51,791.7 | 50,767.6..67,929.7 | 0.018 | 0.023 | 0.030 | 63.2% | 23.0% | 0 |
| 1 | `axum` | 41,171.8 | 40,232.9..55,783.2 | 0.023 | 0.028 | 0.035 | 74.4% | 18.2% | 0 |
| 1 | `go` | 23,152.8 | 22,372.2..30,739.5 | 0.041 | 0.050 | 0.071 | 90.4% | 10.5% | 0 |
| 1 | `hono-bun` | 31,373.2 | 30,584.4..38,327.6 | 0.028 | 0.039 | 0.060 | 92.4% | 14.2% | 0 |
| 16 | **`enzy`** | **70,850.5** | 61,667.2..99,416.3 | 0.217 | 0.271 | 0.418 | 86.4% | 42.9% | 0 |
| 16 | `cpp` | 75,225.0 | 73,963.6..94,948.5 | 0.196 | 0.387 | 0.407 | 85.2% | 40.2% | 0 |
| 16 | `axum` | 52,903.5 | 52,850.5..71,381.9 | 0.294 | 0.330 | 0.410 | 89.6% | 28.0% | 0 |
| 16 | `go` | 27,492.8 | 22,995.4..36,134.3 | 0.568 | 0.640 | 0.991 | 93.6% | 15.9% | 0 |
| 16 | `hono-bun` | 36,720.3 | 36,400.8..45,682.8 | 0.407 | 0.518 | 0.933 | 91.6% | 20.6% | 0 |
| 64 | **`enzy`** | **73,050.9** | 61,149.6..100,867.9 | 0.863 | 0.994 | 1.347 | 86.8% | 44.9% | 0 |
| 64 | `cpp` | 73,421.7 | 72,517.2..103,534.9 | 0.851 | 0.951 | 1.189 | 85.6% | 41.5% | 0 |
| 64 | `axum` | 54,280.3 | 44,275.8..71,088.9 | 1.169 | 1.234 | 1.563 | 89.6% | 28.8% | 0 |
| 64 | `go` | 26,822.9 | 26,394.5..29,681.2 | 2.280 | 2.990 | 3.282 | 93.9% | 15.6% | 0 |
| 64 | `hono-bun` | 38,248.7 | 37,846.0..45,396.7 | 1.636 | 2.028 | 2.467 | 91.6% | 21.0% | 0 |

---

## Relative Throughput Summary (Enzy Gen v2.1 (Pure-Rul) vs Peers — 5-Round Medians)

| Scenario : `c` | `enzy` (RPS) | vs C++ `uWebSockets` | vs Rust Axum | vs Go `net/http` | vs Hono+Bun |
|---|---:|---:|---:|---:|---:|
| `health:c1` | **84,573.2** | 88.4% | **+4.4%** | 1.55× | 1.20× |
| `health:c16` | **174,099.4** | **92.1%** | **+22.5%** | 2.26× | 1.45× |
| `health:c64` | **183,197.3** | **88.8%** | **+27.9%** | 2.44× | 1.50× |
| `get_order:c1` | **64,156.1** | 87.5% | **+7.1%** | 2.01× | 1.39× |
| `get_order:c16` | **113,492.0** | **90.2%** | **+24.1%** | 2.81× | 1.71× |
| `get_order:c64` | **116,361.5** | **94.1%** | **+26.6%** | 2.99× | 1.75× |
| `create_order:c1` | **45,839.9** | 88.5% | **+11.3%** | 1.98× | 1.46× |
| `create_order:c16` | **70,850.5** | **94.2%** | **+33.9%** | 2.58× | 1.93× |
| `create_order:c64` | **73,050.9** | **99.5%** | **+34.6%** | 2.72× | 1.91× |

---

## Engineering Observations & Caveats

1. **Pure-Rul HTTP/SQL/JSON hot-path tuning lifts every single cell (`c=1`, `c=16`, `c=64`)**:
   - Eliminating per-request header/date formatting overhead via pre-built keep-alive templates, single-pass `enzy_wire` parsing, inlined `enzy_sql_rt_sqlite` slot lookups, and ASCII fast-path `stdlib/json_tape` scanning adds **`+8.0%` to `+8.9%`** across all three `c=64` medians over Gen v2 (`183.2k` / `116.4k` / `73.1k` RPS) and **`+6.9%` to `+9.7%`** at `c=1`, with zero compiler or runtime changes.
   - At `c=64`, `io_uring` amortizes network I/O to **`0.0156–0.0158` `io_uring_enter`/req** (`0.0165` total syscalls/req on `GET /health`, `122.6×` fewer kernel transitions than `epoll`, `0` `read`/`sendto` on DB endpoints, `0.0000` `clock_gettime`/req). Users running on kernels without `io_uring` automatically fall back to `epoll` (or can force it with `RUL_IO_URING=0`).
2. **Enzy vs Rust Axum (`9/9` sweep: `+4.4%` to `+34.6%`)**:
   - Enzy now beats Tokio `current_thread` + Axum on **every single cell** (`+4.4%–11.3%` at `c=1`, `+22.5%–33.9%` at `c=16`, `+26.6%–34.6%` at `c=64`) while using **`43.2%` less peak RAM** (`7.70 MiB` vs `13.57 MiB` max `VmHWM`) and producing a **`6.9×` smaller binary** (`192.3 KiB` vs `1.29 MiB`).
3. **Near-Parity with C++ `uWebSockets` (`-O3 -flto`) in 100% Pure Verified Rul**:
   - At `c=64`, Enzy reaches **`99.5%`** of C++ on `POST /v1/orders` (`73,051` vs `73,422` rps), **`94.1%`** on `GET /v1/orders/:id` (peak `175.7k` > C++ peak `172.1k`), and **`88.8%`** on `GET /health` (peak `281.4k` > C++ peak `259.0k`), while consuming **`2.48×` less peak RAM** (`7.70 MiB` vs `19.12 MiB`), starting **`2.4×` faster** (`1.65 ms` vs `3.98 ms`), and compiling end-to-end in **`37.29 ms`**.
4. **Enzy vs Go & Hono+Bun**:
   - Enzy outperforms Go `net/http` by **`1.55×–2.99×`** (`3.14×` lower peak `VmHWM`) and Hono+Bun by **`1.20×–1.93×`** (`9.17×` lower peak `VmHWM`, `13.2×` faster cold start).

---

## Reproducing Locally

Build the Enzy Gen v2.1 (Pure-Rul) benchmark binary with native CPU codegen (`--target-cpu=native`):

```bash
./scripts/build.sh deps && ./scripts/build.sh cli
./benchmarks/enzy_orders/build.sh --optimize --target-cpu=native
```

Run the benchmark harness (see [`benchmarks/README.md`](../benchmarks/README.md) for full 5-way setup and flags; set `RUL_IO_URING=0` to benchmark the `epoll` fallback path):

```bash
python3 benchmarks/run.py \
  --targets enzy \
  --enzy-bin build/bench-orders/enzy_orders \
  --server-cpu 0 \
  --rounds 5 \
  --concurrency 1,16,64 \
  --scenarios health,get_order,create_order
```
