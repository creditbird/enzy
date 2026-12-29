# Enzy HTTP Benchmarks (5-Way Single-Core Comparison — Gen v2)

This report presents a reproducible, apples-to-apples, single-core HTTP/1.1 benchmark comparing **Enzy Gen v2 (`3210bfb5`)** (100% pure Rul) compiled with **`rul` `main` (`908eaa29`)** (`io_uring` + `--target-cpu=native` + adaptive zero-wait batching + `wipe_sha`) against four established backend stacks on an identical realistic API workload (routing, constant-time SHA-256 `X-API-Key` + RBAC scope auth, JSON body schema validation, prepared SQLite WAL queries, and JSON serialization):

1. **Enzy (`enzy`)** — Pure Rul (`3210bfb5`: `enzy gen` + `enzy sql --engine sqlite` + `enzy_wire` + `enzy_auth` + `enzy_reactor` + `stdlib/sqlite_stmt` + `stdlib/json_tape`), compiled with `rul` `main` (`908eaa29`) using `rul link --optimize` + `rul build -O --target-cpu native` (`io_uring` active with automatic `epoll` fallback via `RUL_IO_URING=0`).
2. **C/C++ (`cpp`)** — `uWebSockets` + `uSockets` (pure Linux `epoll`) + system `libsqlite3.so` + `yyjson` + OpenSSL `SHA256` / `CRYPTO_memcmp`.
3. **Rust Axum (`axum`)** — `axum 0.8.9` + `tokio 1.55.0` (`current_thread`) + `rusqlite 0.39.0` (system `libsqlite3.so`, prepared statement cache) + `serde_json` + `sha2` / `subtle`.
4. **Go `net/http` (`go`)** — Go standard library `net/http` (`GOMAXPROCS=1`) + `github.com/mattn/go-sqlite3` (`-tags libsqlite3`, system `libsqlite3.so`, `MaxOpenConns=1`) + `crypto/sha256` / `crypto/subtle`.
5. **Hono on Bun (`hono-bun`)** — `Hono 4.13.28` on `Bun 1.4.0` (`Bun.serve`) + `bun:sqlite` (prepared queries) + `Bun.CryptoHasher("sha256")` / `node:crypto` `timingSafeEqual`.

---

## Executive Summary

Across **47,725,731** validated HTTP requests (`5` targets × `5` rotated rounds × `3` scenarios × `3` concurrency levels = `225` measured sub-runs, **`0` HTTP/JSON errors across all 5 targets**):

- **Throughput (1 pinned CPU core, Gen v2 5-round medians)**:
  - **Enzy Gen v2** delivers **`162.4k` / `168.3k` RPS** on `GET /health` (peak `254.7k` RPS at `c=64`, surpassing C++'s peak `248.3k`), **`101.7k` / `107.6k` RPS** on authenticated `GET /v1/orders/:id` (peak `148.5k` RPS), and **`64.3k` / `67.6k` RPS** on authenticated schema-validated `POST /v1/orders` (peak `92.5k` RPS) at `c=16` / `c=64`.
  - **Beats Rust Axum (`current_thread`) on all `6/6` concurrent cells (`c=16`, `c=64`) and `7/9` cells overall** (`+14.2%` / `+18.3%` on `GET /health`, `+12.2%` / `+18.3%` on `GET /v1/orders/:id`, and `+5.6%` / `+22.2%` / `+23.9%` on `POST /v1/orders`), while remaining within `-1.6%` (`health:c1`) and `-0.4%` (`get_order:c1`) at single-connection ping-pong (`c=1`, where `io_uring` cannot batch SQEs/CQEs).
  - **Beats Go `net/http` by `1.45×–2.83×`** across all `9/9` cells (`2.25×–2.83×` at `c=64`).
  - **Beats Hono on Bun by `1.13×–1.86×`** across all `9/9` cells (`1.41×–1.86×` at `c=64`).
  - **Reaches `78.7%–89.6%` of C++ `uWebSockets` (`-O3 -flto`) across all `9/9` cells** — and **`85.4%–89.6%` at `c=64`** (`89.6%` on `POST /v1/orders`, `88.9%` on `GET /v1/orders/:id`, `85.4%` on `GET /health`).
- **Kernel Efficiency (`io_uring` + vDSO)**:
  - **`0.0175` total syscalls/req** on `GET /health` at `c=64` (`0.0159` `io_uring_enter/req`, `0` `read`, `0.0000` `clock_gettime/req`) — a **`115.6×` syscall reduction** versus `epoll` fallback (`2.0234` syscalls/req).
  - **`3.0246`** total syscalls/req on `GET /v1/orders/:id` (`c=64`) and **`8.1383`** on `POST /v1/orders` (`c=64`), with `0` `read`/`sendto` syscalls on DB endpoints (the remaining syscalls are `libsqlite3.so` WAL file operations).
- **Startup, Memory, Compile & Auth Footprint**:
  - **`#1` Memory Footprint**: Idle `VmRSS` is **`4.37 MiB`** (`4,472 KiB`) and Peak `VmHWM` is **`7.96 MiB`** max (`8,152 KiB`; **`7.93 MiB`** / `8,124 KiB` median across 5 rounds) with **`0 KiB` `AnonHugePages`** under both host Linux `THP=always` and `THP=off` — **`-92.6%`** lower than `v0.1.0` (`108.0 MiB`), and well below Rust Axum (`13.29 MiB` max), C++ (`19.20 MiB` max), Go (`24.33 MiB` max), and Hono+Bun (`70.69 MiB` max).
  - **Fast Cold Start**: **`1.10 ms`** median on dedicated CPU `0` (10-run probe, `1.06..9.16 ms`), and **`3.42 ms`** median across 5 interleaved benchmark rounds (`1.62..12.96 ms`), ahead of C++ (`4.03 ms`) and Hono+Bun (`22.29 ms`).
  - **Fast Compile & Tiny Native ELF**: **`36.99 ms`** median (`rul link --optimize` + `rul build -O --target-cpu native`; **`39.50 ms`** median full end-to-end including `enzy sql` + `enzy gen`), producing a **`184.3 KiB`** (`188,768 B`, `14/64` static regions, `5/64` core) standalone native ELF64 binary with static `SHA-NI` (`32` `sha256rnds2`, `0` `cpuid`, `0` `<unknown>`/`(bad)` in the code segment).
  - **Constant-Time `enzy_auth::check_api_key`**: **`92.55 ns/call`** median (`86.45 ns/call` min, 5×1M calls, 34 B key, CPU 0) with post-hash `wipe_sha` secret scrubbing — matching Tier 3 (`92.58 ns/call`) and **`1.64×` faster than OpenSSL `libcrypto`** (`151.7 ns/call`).

---

## Optimization Progression (`v0.1.0` → Tier 1+2 → Tier 3 → Gen v2)

All four generations were measured on the same machine, same kernel (`Linux 7.3.8-1-cachyos`), same `SQLite 3.54.1` WAL schema, same C `epoll` + `yyjson` load generator, and same 5-round interleaved Latin-square harness with **`0` errors across all 5 targets**:

| Metric | `v0.1.0` Baseline (`e60eae4` + `rul 1.3.3`) | Tier 1+2 (`0c0e3338` + `rul b38d711e`) | Tier 3 (`24d5ad13` + `rul 67cda51e`) | **Gen v2 (`3210bfb5` + `rul 908eaa29`)** | Delta (`v0.1.0` → Gen v2) |
|---|---:|---:|---:|---:|---:|
| **Validated Requests (5-way total)** | 33,088,646 (`0` err) | 42,440,159 (`0` err) | 43,815,978 (`0` err) | **47,725,731 (`0` err)** | — |
| **ELF64 Binary Size (`14/64` regions)** | 136.3 KiB (139,616 B) | 192.3 KiB (196,960 B) | 172.3 KiB (176,480 B) | **184.3 KiB (188,768 B)** | +48.0 KiB |
| **Compile Time (`link+build` / full)** | — | 38.23 ms / 40.98 ms | 34.31 ms / 40.79 ms | **36.99 ms / 39.50 ms** | — |
| **Cold Start (5-way med / dedicated med)** | 2.63 ms | 1.64 ms | 4.25 ms / 1.54 ms best | **3.42 ms / 1.10 ms** | — |
| **Idle `VmRSS` (median, `THP=always`)** | 7.74 MiB (7,928 KiB) | 3.84 MiB (3,932 KiB) | 3.77 MiB (3,856 KiB) | **4.37 MiB (4,472 KiB)** (`#1/5`) | **-43.6%** |
| **Peak `VmHWM` (`THP=always`, max / med)** | 108.0 MiB (110,580 KiB) | 7.12 MiB / 7.07 MiB | 7.10 MiB / 7.05 MiB | **7.96 MiB / 7.93 MiB** (`#1/5`) | **-92.6%** |
| **Peak `VmHWM` (`THP=off` probe)** | — | 7.09 MiB (7,256 KiB) | 7.01 MiB (7,180 KiB) | **7.93 MiB (8,120 KiB)** (`0 KiB` huge) | — |
| **`GET /health` (`c=64` median)** | 117,116 rps | 159,480 rps | 162,209 rps | **168,278 rps** (peak **254,684**) | **+43.7%** |
| **`GET /v1/orders/:id` (`c=64` median)** | 66,333 rps | 92,821 rps | 103,159 rps | **107,610 rps** (peak **148,544**) | **+62.2%** |
| **`POST /v1/orders` (`c=64` median)** | 44,608 rps | 61,592 rps | 64,671 rps | **67,620 rps** (peak **92,505**) | **+51.6%** |
| **Syscalls/req (`c=64`: health / get / post)** | — | 4 / 7 / 12 | 2.02 / 5.04 / 10.16 | **0.0175 / 3.02 / 8.14** (`io_uring`) | **115.6× less** (vs `epoll`) |
| **Share of C++ `uWebSockets` (`c=64`)** | 64.2%–74.9% | 78.3%–89.7% | 82.0%–90.5% | **85.4%–89.6%** | **+14.7–21.2 pp** |

- **Tier 1 (`enzy 0c0e3338`)**: Tiered static slab (`128 × 16 KiB` fast slots + pooled large cells, keeping `14/64` regions), zero-copy SQLite arena reads, unrolled constant-time Form R SHA-256.
- **Tier 2 (`rul main b38d711e`)**: Backend `ror` idiom recognition, SSE2 SIMD lowering (`memchr`/`memcmp`/`memcpy`), leaf-function inlining under `--optimize`, `MADV_NOHUGEPAGE` (`0 KiB` huge pages under `THP=always`).
- **Tier 3 (`enzy 24d5ad13` + `rul main 67cda51e`)**: Reactor clock amortization, 128-bit free-slot bitmap + `O(1)` intrusive FIFO links, Linux vDSO `clock_gettime` (`0.000` syscalls/req), `O(N)` hot-loop register caching, and runtime-dispatched hardware `SHA-NI` / `ARMv8 Crypto`.
- **Gen v2 (`enzy 3210bfb5` + `rul main 908eaa29`)**:
  - **Linux `io_uring` reactor backend**: Batched `IORING_OP_READ_FIXED`/`IORING_OP_SEND`/`IORING_OP_POLL_ADD` over registered fixed buffers inside the Rul runtime (with passive listening sockets routed via an auxiliary epoll fd for instant `SIGKILL` port release, zero new `.rl` opcodes, and automatic fallback to `epoll` via `RUL_IO_URING=0` or unsupported kernels), cutting `GET /health` (`c=64`) to **`0.0175` syscalls/req** (`115.6×` fewer kernel transitions than `epoll`) and lifting all three `c=64` medians to new highs (`168.3k` / `107.6k` / `67.6k` RPS).
  - **Adaptive zero-wait batching in `enzy_reactor`**: Raises `maxevents` to `128`, issues a single `SysEpollWait(ep, 128, wait)` per turn (eliminating double `io_uring_enter` probes), inlines `CS_IDLE -> _start()` dispatch and raises the burst drain cap to `128` when `n >= 4` (while keeping `n < 4` / `c=1` on the zero-wait direct path and preserving the `<= 16` per-connection fairness cap), plus inline FIFO head pop and `ST_FREE -> ST_QUEUED` / keep-alive fast paths.
  - **`--target-cpu=native` static codegen**: Opt-in target CPU profiling (`avx2,bmi2,sha_ni,...`) eliminates runtime `cpuid` dispatch branches (`0` `cpuid`, `32` `sha256rnds2` in the code segment) while keeping baseline binaries portable by default.
  - **`wipe_sha` cryptographic hygiene in `enzy_auth`**: Scrubs SHA-256 state and message schedule buffers immediately after digest comparison while maintaining **`92.55 ns/call`** (`1.64×` faster than OpenSSL `151.7 ns/call`).
- **Preserved Invariants**:
  - `100%` pure Rul application and HTTP/SQL runtime (`0` non-Rul source files in Enzy).
  - `5/64` core HTTP runtime regions (`enzy_wire`: 2, `enzy_auth`: 1, `enzy_reactor`: 2; `14/64` total for `enzy_orders`), `enzy_wire` and `enzy_auth` remain strictly `cap 0x0`.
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

Because `enzy_auth` accounts for `<1%` of end-to-end DB request time (`92.55 ns/call` vs `~9–15 µs` per SQLite WAL request), multi-buffer batching yields at most `+0.58%` end-to-end RPS at `c=64` while hurting `c=1` latency by `1.75×–5.95×` and risking register spills. Retaining **`1-way SHA-NI` + `--target-cpu=native` + `wipe_sha`** delivers optimal latency and throughput across all concurrency levels (`c=1`, `c=16`, `c=64`).

---

## Environment, Toolchains & Build Configuration

| Component | Version / Specification |
|---|---|
| **CPU** | 11th Gen Intel(R) Core(TM) i7-1195G7 @ 2.90GHz (4 physical cores, 8 logical CPUs: SMT pairs `0/4`, `1/5`, `2/6`, `3/7`, hardware `avx2`, `bmi2`, `sha_ni` present) |
| **RAM** | 23,725.6 MiB |
| **OS / Kernel** | Linux `7.3.8-1-cachyos` x86_64 (glibc `2.44`), host THP setting: `[always] madvise never` |
| **SQLite** | `3.54.1` (system `libsqlite3.so` shared by Enzy, C++, Rust Axum, and Go; `bun:sqlite` built-in for Hono+Bun) |
| **Enzy (`enzy`)** | Enzy `main` (`3210bfb5`), `rul` `main` (`908eaa29`, `.rl v1.0` frozen `105` opcodes, `0` new opcodes, `0` LLVM, `0` FFI crypto, `io_uring` + static `--target-cpu=native` `SHA-NI` + Linux vDSO `clock_gettime`), `rul link --optimize` + `rul build -O --target-cpu native` (`14/64` regions, `5/64` core, `100%` pure Rul) |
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
   - Every single response across all **`47,725,731`** requests in Gen v2 (`enzy`: `11,359,111`, `cpp`: `13,430,257`, `axum`: `10,091,147`, `go`: `5,184,681`, `hono-bun`: `7,660,535`) is parsed with `yyjson` and verified for expected HTTP status and required JSON fields (**`0` errors** across all 5 targets).
6. **Load Generator Non-Bottleneck Proof**:
   - Across all 45 Gen v2 cells, median `loadgen_cpu_pct` peaked at **`117.2%`** (on `cpp` `health:c16`, out of `600%` available across CPUs `1-3,5-7`), while `server_cpu_pct` reached `35.2%–93.6%` on single pinned CPU `0`. The load generator never saturated.

---

## Process Footprint, Startup, Auth & Syscall Verification (Gen v2)

Medians across 5 rounds (`Peak VmHWM` reports both the 5-round median and the maximum observed across all 5 rounds):

| Target | Artifact Size | Cold Start (ms) | Idle `VmRSS` (KiB) | Peak `VmHWM` Median (KiB) | Peak `VmHWM` Max (KiB) |
|---|---:|---:|---:|---:|---:|
| **`enzy`** | **188,768 B (184.3 KiB)** | **3.42** (`1.62..12.96`; `1.10` dedicated) | **4,472 (4.37 MiB)** | **8,124 (7.93 MiB)** | **8,152 (7.96 MiB)** |
| `cpp` | 113,760 B (111.1 KiB) | 4.03 (`3.42..15.24`) | 10,288 (10.05 MiB) | 17,644 (17.23 MiB) | 19,660 (19.20 MiB) |
| `axum` | 1,354,720 B (1.29 MiB) | 2.23 (`1.53..14.69`) | 5,352 (5.23 MiB) | 12,688 (12.39 MiB) | 13,608 (13.29 MiB) |
| `go` | 7,135,512 B (6.80 MiB) | 2.89 (`2.69..19.28`) | 11,936 (11.66 MiB) | 24,300 (23.73 MiB) | 24,912 (24.33 MiB) |
| `hono-bun` | 77.0 MiB runtime + 6,588 B script | 22.29 (`19.95..107.79`) | 32,240 (31.48 MiB) | 69,180 (67.56 MiB) | 72,384 (70.69 MiB) |

**Linux `/proc/<pid>/smaps_rollup` & Transparent Huge Pages (`THP=always` vs `THP=off`, `c=64`)**:
- Host kernel setting: `transparent_hugepage/enabled = [always] madvise never`.
- Direct `/proc/<pid>/smaps_rollup` probes on `enzy_orders` confirm **`AnonHugePages = 0 kB`** and **`Peak VmHWM < 8 MiB`** under both:
  - Host `THP=always`: Idle `VmRSS` = `4,416 KiB` (`4.31 MiB`), Peak `VmHWM` (`c=64`) = `8,104 KiB` (`7.91 MiB`), `Pss` = `4,943 KiB`, `AnonHugePages = 0 kB`.
  - Forced `THP=off` (`prctl(PR_SET_THP_DISABLE, 1)`): Idle `VmRSS` = `4,496 KiB` (`4.39 MiB`), Peak `VmHWM` (`c=64`) = `8,120 KiB` (`7.93 MiB`), `Pss` = `4,893 KiB`, `AnonHugePages = 0 kB`.

**Single-Target Verification (`taskset -c 0`)**:
- **Compile time (median 5 runs)**: **`36.99 ms`** (`rul link --optimize` + `rul build -O --target-cpu native`: `[37.61, 36.99, 40.29, 35.37, 36.36] ms`) and **`39.50 ms`** full (`enzy sql` + `enzy gen` + `rul link` + `rul build`: `[41.02, 39.50, 42.53, 37.67, 38.73] ms`).
- **Native ELF64 disassembly (`0x400830..`)**: `188,768 B` (`184.34 KiB`), `sha256rnds2 = 32`, `cpuid = 0`, `<unknown> = 0`, `(bad) = 0`.
- **Cold start (10 runs, CPU 0)**: **`1.10 ms`** median (`min 1.06 ms`, `max 9.16 ms` on initial DB file creation).
- **`enzy_auth::check_api_key` (5×1M calls, 34 B key, CPU 0, `--target-cpu=native` + `wipe_sha`)**: **`92.55 ns/call`** median (`86.45 ns/call` min) vs Tier 3 `92.58 ns/call` and OpenSSL `libcrypto` `151.7 ns/call` (**`1.64×` faster** than OpenSSL).

**Syscalls per Request (`PTRACE_SYSCALL` on `enzy_orders`: `io_uring` Active vs `RUL_IO_URING=0` `epoll` Fallback, `0` errors across all 12 cells)**:

| Scenario | Concurrency | Mode | Total Syscalls/req | `io_uring_enter`/req | `epoll_wait`/req | `read` | `sendto` | `clock_gettime`/req |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `GET /health` | 1 | **`io_uring`** | **1.9947** | **1.9946** | 0.0000 | **0** | **0** | **0.0000** |
| `GET /health` | 1 | `epoll` (`RUL_IO_URING=0`) | 3.0002 | 0.0000 | 1.0001 | 46,173 | 46,172 | 0.0000 |
| `GET /health` | 64 | **`io_uring`** | **0.0175** | **0.0159** | 0.0000 | **0** | 49 (`0.0003/req`) | **0.0000** |
| `GET /health` | 64 | `epoll` (`RUL_IO_URING=0`) | 2.0234 | 0.0000 | 0.0158 | 58,879 | 58,826 | 0.0000 |
| `GET /v1/orders/:id` | 1 | **`io_uring`** | **4.9997** | **1.9994** | 0.0000 | **0** | **0** | **0.0000** |
| `GET /v1/orders/:id` | 1 | `epoll` (`RUL_IO_URING=0`) | 6.0003 | 0.0000 | 1.0001 | 23,577 | 23,576 | 0.0000 |
| `GET /v1/orders/:id` | 64 | **`io_uring`** | **3.0246** | **0.0158** | 0.0000 | **0** | **0** | **0.0000** |
| `GET /v1/orders/:id` | 64 | `epoll` (`RUL_IO_URING=0`) | 5.0437 | 0.0000 | 0.0158 | 27,445 | 27,380 | 0.0000 |
| `POST /v1/orders` | 1 | **`io_uring`** | **10.0840** | **1.9977** | 0.0001 | **0** | **0** | **0.0000** |
| `POST /v1/orders` | 1 | `epoll` (`RUL_IO_URING=0`) | 11.0886 | 0.0000 | 1.0002 | 13,000 | 12,999 | 0.0000 |
| `POST /v1/orders` | 64 | **`io_uring`** | **8.1383** | **0.0158** | 0.0001 | **0** | **0** | **0.0000** |
| `POST /v1/orders` | 64 | `epoll` (`RUL_IO_URING=0`) | 10.1719 | 0.0000 | 0.0158 | 14,071 | 14,009 | 0.0000 |

---

## Throughput & Latency Results — Gen v2 (5-Round Medians, 0 Errors)

### 1. `GET /health` (Baseline HTTP/1.1 + Routing, No DB)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **78,414.9** | 76,814.3..103,220.4 | 0.011 | 0.016 | 0.018 | 44.8% | 34.2% | 0 |
| 1 | `cpp` | 96,272.8 | 94,836.7..127,379.1 | 0.009 | 0.012 | 0.015 | 35.2% | 40.0% | 0 |
| 1 | `axum` | 79,691.2 | 79,452.9..92,421.3 | 0.011 | 0.015 | 0.018 | 48.0% | 33.2% | 0 |
| 1 | `go` | 54,246.2 | 48,688.7..71,022.0 | 0.017 | 0.023 | 0.027 | 74.4% | 24.3% | 0 |
| 1 | `hono-bun` | 69,232.8 | 68,295.8..93,072.5 | 0.013 | 0.018 | 0.022 | 73.6% | 31.9% | 0 |
| 16 | **`enzy`** | **162,419.2** | 145,843.6..221,223.1 | 0.095 | 0.113 | 0.181 | 67.2% | 96.0% | 0 |
| 16 | `cpp` | 184,251.7 | 178,794.4..242,491.1 | 0.078 | 0.152 | 0.171 | 62.0% | 117.2% | 0 |
| 16 | `axum` | 142,258.8 | 139,463.0..186,969.3 | 0.111 | 0.124 | 0.157 | 73.2% | 81.7% | 0 |
| 16 | `go` | 76,673.8 | 75,866.9..93,554.2 | 0.203 | 0.378 | 0.507 | 85.6% | 39.9% | 0 |
| 16 | `hono-bun` | 120,062.7 | 118,452.4..151,875.5 | 0.126 | 0.171 | 0.231 | 76.4% | 66.1% | 0 |
| 64 | **`enzy`** | **168,278.2** | 160,466.6..254,684.4 | 0.374 | 0.427 | 0.568 | 68.0% | 86.8% | 0 |
| 64 | `cpp` | 196,997.1 | 164,787.4..248,256.1 | 0.320 | 0.355 | 0.502 | 62.0% | 112.1% | 0 |
| 64 | `axum` | 142,273.7 | 135,120.5..186,107.1 | 0.445 | 0.487 | 0.570 | 72.0% | 78.8% | 0 |
| 64 | `go` | 74,891.1 | 54,106.4..103,434.3 | 0.852 | 1.586 | 1.881 | 86.0% | 39.2% | 0 |
| 64 | `hono-bun` | 119,644.4 | 118,446.9..159,054.6 | 0.516 | 0.645 | 0.861 | 75.2% | 67.9% | 0 |

### 2. `GET /v1/orders/:id` (SHA-256 API Key + RBAC + SQLite Prepared `SELECT` + JSON)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **58,465.0** | 47,110.1..81,980.9 | 0.015 | 0.021 | 0.024 | 58.0% | 26.3% | 0 |
| 1 | `cpp` | 74,263.3 | 42,480.1..88,365.9 | 0.012 | 0.016 | 0.018 | 48.0% | 32.1% | 0 |
| 1 | `axum` | 58,709.9 | 51,334.5..76,035.1 | 0.016 | 0.020 | 0.023 | 60.8% | 25.8% | 0 |
| 1 | `go` | 31,243.6 | 12,768.8..42,095.7 | 0.030 | 0.037 | 0.049 | 87.6% | 14.4% | 0 |
| 1 | `hono-bun` | 44,984.0 | 44,649.9..60,215.0 | 0.020 | 0.027 | 0.040 | 83.2% | 21.2% | 0 |
| 16 | **`enzy`** | **101,689.7** | 100,659.6..147,750.0 | 0.148 | 0.234 | 0.292 | 80.0% | 64.3% | 0 |
| 16 | `cpp` | 122,475.9 | 117,588.9..158,907.5 | 0.118 | 0.232 | 0.253 | 76.0% | 74.2% | 0 |
| 16 | `axum` | 90,654.7 | 85,846.4..118,156.5 | 0.172 | 0.188 | 0.236 | 82.8% | 49.2% | 0 |
| 16 | `go` | 40,297.2 | 34,144.2..55,994.1 | 0.387 | 0.421 | 0.719 | 92.0% | 22.0% | 0 |
| 16 | `hono-bun` | 65,101.3 | 64,177.6..83,609.5 | 0.231 | 0.307 | 0.523 | 86.8% | 35.6% | 0 |
| 64 | **`enzy`** | **107,610.1** | 105,556.3..148,544.0 | 0.585 | 0.642 | 0.960 | 79.6% | 64.2% | 0 |
| 64 | `cpp` | 121,027.3 | 117,625.9..166,419.2 | 0.516 | 0.570 | 0.801 | 76.0% | 76.3% | 0 |
| 64 | `axum` | 90,974.6 | 88,375.6..119,139.8 | 0.697 | 0.743 | 0.817 | 82.8% | 50.0% | 0 |
| 64 | `go` | 38,017.1 | 36,769.3..53,651.9 | 1.612 | 2.177 | 2.386 | 92.0% | 21.3% | 0 |
| 64 | `hono-bun` | 66,214.2 | 60,855.6..77,261.4 | 0.943 | 1.167 | 1.592 | 86.0% | 37.0% | 0 |

### 3. `POST /v1/orders` (SHA-256 API Key + RBAC + JSON Schema Validation + SQLite WAL `INSERT RETURNING`)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **42,864.7** | 40,679.6..48,542.3 | 0.022 | 0.027 | 0.036 | 68.8% | 19.3% | 0 |
| 1 | `cpp` | 51,889.2 | 45,344.9..67,299.5 | 0.018 | 0.023 | 0.028 | 62.8% | 22.9% | 0 |
| 1 | `axum` | 40,575.0 | 35,668.4..53,031.7 | 0.023 | 0.029 | 0.036 | 73.6% | 18.0% | 0 |
| 1 | `go` | 22,834.6 | 22,660.3..29,424.0 | 0.042 | 0.051 | 0.072 | 90.4% | 10.5% | 0 |
| 1 | `hono-bun` | 30,774.8 | 24,819.7..38,984.5 | 0.029 | 0.040 | 0.067 | 92.0% | 14.4% | 0 |
| 16 | **`enzy`** | **64,303.7** | 61,856.8..89,892.9 | 0.234 | 0.327 | 0.471 | 87.6% | 39.4% | 0 |
| 16 | `cpp` | 75,788.6 | 51,271.3..98,911.1 | 0.195 | 0.385 | 0.406 | 85.6% | 40.8% | 0 |
| 16 | `axum` | 52,620.3 | 51,918.9..58,230.0 | 0.296 | 0.365 | 0.471 | 89.2% | 28.6% | 0 |
| 16 | `go` | 27,649.3 | 26,962.2..35,585.0 | 0.566 | 0.612 | 0.986 | 93.6% | 15.7% | 0 |
| 16 | `hono-bun` | 36,557.0 | 21,607.1..46,473.9 | 0.411 | 0.533 | 0.912 | 91.6% | 20.3% | 0 |
| 64 | **`enzy`** | **67,620.1** | 65,551.9..92,504.6 | 0.934 | 1.012 | 1.341 | 86.8% | 43.3% | 0 |
| 64 | `cpp` | 75,479.2 | 64,833.1..101,211.9 | 0.840 | 0.908 | 0.977 | 85.2% | 41.3% | 0 |
| 64 | `axum` | 54,569.7 | 53,708.2..67,863.1 | 1.159 | 1.238 | 1.372 | 89.2% | 29.1% | 0 |
| 64 | `go` | 26,180.6 | 25,813.2..35,998.8 | 2.309 | 3.005 | 3.658 | 93.6% | 15.5% | 0 |
| 64 | `hono-bun` | 36,412.5 | 15,598.7..46,218.3 | 1.676 | 2.154 | 2.745 | 90.4% | 20.6% | 0 |

---

## Relative Throughput Summary (Enzy Gen v2 vs Peers — 5-Round Medians)

| Scenario : `c` | `enzy` (RPS) | vs C++ `uWebSockets` | vs Rust Axum | vs Go `net/http` | vs Hono+Bun |
|---|---:|---:|---:|---:|---:|
| `health:c1` | **78,414.9** | 81.5% | -1.6% | 1.45× | 1.13× |
| `health:c16` | **162,419.2** | **88.2%** | **+14.2%** | 2.12× | 1.35× |
| `health:c64` | **168,278.2** | **85.4%** | **+18.3%** | 2.25× | 1.41× |
| `get_order:c1` | **58,465.0** | 78.7% | -0.4% | 1.87× | 1.30× |
| `get_order:c16` | **101,689.7** | 83.0% | **+12.2%** | 2.52× | 1.56× |
| `get_order:c64` | **107,610.1** | **88.9%** | **+18.3%** | 2.83× | 1.63× |
| `create_order:c1` | **42,864.7** | 82.6% | **+5.6%** | 1.88× | 1.39× |
| `create_order:c16` | **64,303.7** | 84.8% | **+22.2%** | 2.33× | 1.76× |
| `create_order:c64` | **67,620.1** | **89.6%** | **+23.9%** | 2.58× | 1.86× |

---

## Engineering Observations & Caveats

1. **`io_uring` + adaptive zero-wait batching pays off under real concurrency**:
   - At `c=64`, Gen v2 amortizes network I/O to **`0.0158–0.0159` `io_uring_enter`/req** (`0` `read`/`sendto` on DB endpoints, `0.0000` `clock_gettime`/req), pushing all three `c=64` medians to all-time highs (`168.3k` / `107.6k` / `67.6k` RPS) and lifting peak `health:c64` throughput to **`254.7k` RPS** (above C++'s peak `248.3k` RPS).
   - At `c=1` (strict single-connection ping-pong), `io_uring` cannot amortize SQE/CQE submissions across connections, so `health:c1` (`-1.6%` vs Axum) and `get_order:c1` (`-0.4%` vs Axum) sit within measurement noise while `p50` latency matches or beats Axum (`0.011 ms` vs `0.011 ms`; `0.015 ms` vs `0.016 ms`). Users running on kernels without `io_uring` automatically fall back to `epoll` (or can force it with `RUL_IO_URING=0`).
2. **Enzy vs Rust Axum (`+12.2%` to `+23.9%` at `c=16`/`c=64`)**:
   - Across all 6 concurrent cells, Enzy outperforms Tokio `current_thread` + Axum by `+12.2%–23.9%` while using **`40.1%` less peak RAM** (`7.96 MiB` vs `13.29 MiB` max `VmHWM`) and producing a **`7.2×` smaller binary** (`184.3 KiB` vs `1.29 MiB`).
3. **Near C++ `uWebSockets` (`-O3 -flto`) in 100% Pure Verified Rul**:
   - At `c=64`, Enzy reaches **`89.6%`** of C++ on `POST /v1/orders`, **`88.9%`** on `GET /v1/orders/:id`, and **`85.4%`** on `GET /health`, while consuming **`2.41×` less peak RAM** (`7.96 MiB` vs `19.20 MiB`), starting faster (`3.42 ms` vs `4.03 ms`), and compiling end-to-end in **`39.50 ms`**.
4. **Enzy vs Go & Hono+Bun**:
   - Enzy outperforms Go `net/http` by **`1.45×–2.83×`** (`3.06×` lower peak `VmHWM`) and Hono+Bun by **`1.13×–1.86×`** (`8.88×` lower peak `VmHWM`, `6.5×` faster cold start).

---

## Reproducing Locally

Build the Enzy Gen v2 benchmark binary with native CPU codegen (`--target-cpu=native`):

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
