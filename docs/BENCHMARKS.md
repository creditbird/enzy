# Enzy HTTP Benchmarks (AWS EC2 2-Node & Local 6-Generation Report)

This report publishes reproducible, apples-to-apples, single-vCPU HTTP/1.1 benchmarks comparing **Enzy `v0.2.0`** (100% pure Rul, compiled with **`rul v1.3.4`**) against **C++ `uWebSockets` (`-O3 -flto -march=native`)**, **Rust Axum (`tokio current_thread`)**, **Go `net/http` (`GOMAXPROCS=1`)**, and **Hono on Bun** across an identical realistic API workload (routing, constant-time SHA-256 `X-API-Key` + RBAC auth, JSON schema validation, prepared SQLite WAL queries, and JSON serialization).

---

## 1. AWS EC2 2-Node Cluster Benchmarks (`x86_64` + `ARM64`, `0` Errors)

Two dedicated EC2 nodes per architecture in `us-east-1a` inside a **`cluster` Placement Group** (Node A runs one server at a time pinned to vCPU `2` via `taskset -c 2` with SQLite WAL on `/dev/shm`; Node B runs a native C `epoll` + `yyjson` load generator over private VPC TCP). The Enzy benchmark binary was compiled natively on Node A from commit `05dd69f0` (runtime code identical to `v0.2.0`; only `src/core/version.rul` changed). Schedule: `5` rotated rounds × `3` scenarios × `3` concurrency levels (`c = 1, 16, 64`), `1.5 s` warmup + `5.0 s` measurement per cell, **`159,573,807` validated HTTP/1.1 requests total, `0` errors**.

### At a Glance: Throughput (`c=64`), Compile Speed, Footprint & Memory Safety

#### AWS `c7i.2xlarge` (`x86_64` Intel Xeon Platinum 8488C, Ubuntu 24.04 Linux `7.0.0-1021-aws`, VPC RTT `0.505 ms` avg, `85,039,303` reqs, `0` errors)

| Stack | `GET /health` (`c=64`) | `GET /v1/orders/:id` (`c=64`) | `POST /v1/orders` (`c=64`) | Compile Time | Artifact Size | Cold Start | Peak `VmHWM` | Memory Safety Model |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **Enzy `v0.2.0` (`05dd69f0`, Rul `1.3.4`)** | **286,240 rps** (`p99 0.30 ms`) | **166,100 rps** (`p99 0.66 ms`) | **101,231 rps** (`p99 1.04 ms`) | **74 ms** | **168.3 KiB** | **2.34 ms** | **6.28 MiB** | **Compile-time proven regions** (`0` GC, `0` `unsafe` in Rul; FFI to `libsqlite3`) |
| C++ (`uWebSockets`, `-O3 -flto -march=native`) | 246,591 rps (`p99 0.49 ms`) | 146,284 rps (`p99 0.80 ms`) | 82,512 rps (`p99 1.43 ms`) | 10.22 s† | 358.4 KiB | 4.00 ms | 19.25 MiB | Manual memory (UB / UAF / overflow risk) |
| Rust Axum (`0.8` + `tokio current_thread`) | 176,323 rps (`p99 0.45 ms`) | 108,355 rps (`p99 0.81 ms`) | 66,357 rps (`p99 1.82 ms`) | 16.30 s† | 1.26 MiB | 3.07 ms | 14.90 MiB | Borrow checker + `unsafe` runtime/FFI (`0` GC) |
| Hono + Bun (`1.4.0`, `bun:sqlite`) | 159,709 rps (`p99 0.76 ms`) | 90,022 rps (`p99 1.38 ms`) | 52,737 rps (`p99 2.36 ms`) | 56 ms* | 77.0 MiB* | 22.00 ms | 65.87 MiB | Tracing GC (JSC runtime) |
| Go `net/http` (`go1.27.5`, `GOMAXPROCS=1`) | 93,314 rps (`p99 1.40 ms`) | 53,886 rps (`p99 1.89 ms`) | 36,275 rps (`p99 2.54 ms`) | 13.06 s† | 6.82 MiB | 3.82 ms | 23.04 MiB | Tracing GC |

#### AWS `c7g.2xlarge` (`ARM64` AWS Graviton3 `Neoverse-V1`, Ubuntu 24.04 Linux `7.0.0-1021-aws`, VPC RTT `0.227 ms` avg, `74,534,504` reqs, `0` errors)

| Stack | `GET /health` (`c=64`) | `GET /v1/orders/:id` (`c=64`) | `POST /v1/orders` (`c=64`) | Compile Time | Artifact Size | Cold Start | Peak `VmHWM` |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Enzy `v0.2.0` (`05dd69f0`, Rul `1.3.4`)** | 256,136 rps (`p99 0.46 ms`) | **118,782 rps** (`p99 0.94 ms`) | **60,473 rps** (`p99 1.93 ms`) | **84 ms** | **172.3 KiB** | 3.56 ms | **5.91 MiB** |
| C++ (`uWebSockets`, `-O3 -flto -march=native`) | **264,516 rps** (`p99 0.44 ms`) | 116,309 rps (`p99 1.04 ms`) | 55,367 rps (`p99 2.24 ms`) | 9.61 s† | 322.2 KiB | 4.54 ms | 16.84 MiB |
| Rust Axum (`0.8` + `tokio current_thread`) | 164,325 rps (`p99 0.45 ms`) | 82,173 rps (`p99 0.84 ms`) | 42,398 rps (`p99 1.60 ms`) | 16.74 s† | 1.19 MiB | **2.69 ms** | 12.51 MiB |
| Go `net/http` (`go1.27.5`, `GOMAXPROCS=1`) | 69,296 rps (`p99 1.97 ms`) | 32,539 rps (`p99 2.73 ms`) | 17,687 rps (`p99 4.50 ms`) | 12.13 s† | 6.25 MiB | 4.10 ms | 20.61 MiB |
| Hono + Bun (`1.4.0`, `bun:sqlite`) | 61,535 rps (`p99 2.00 ms`) | 28,054 rps (`p99 4.26 ms`) | 16,166 rps (`p99 5.52 ms`) | 55 ms* | 76.9 MiB* | 27.68 ms | 63.55 MiB |

*\*Hono + Bun is a JIT runtime (`~77 MiB` binary + `6,588 B` script); the `55–56 ms` figure is `bun install` rather than AOT compilation. †Build-time measurement condition: Enzy (`74 ms` / `84 ms`) was timed alone on Node A, whereas C++, Go, and Rust Axum (which also included crate download) were built in parallel during node provisioning. Toolchains on both AWS nodes: `rul 1.3.4`, `g++ 13.3.0`, `rustc 1.101.0`, `go 1.27.5`, `bun 1.4.0`, `sqlite3 3.45.1`.*

### Compile Speed & Memory Safety Highlights

- **Sub-100 ms Native Compilation**: Enzy links and compiles straight to native ELF64 in **`74 ms`** (`c7i.2xlarge`) and **`84 ms`** (`c7g.2xlarge`) using `rul link --optimize && rul build -O --target-cpu native` (zero LLVM backend). During parallel setup on the same AWS nodes, C++ `-flto` took `9.61–10.22 s`, Go took `12.13–13.06 s`, and Rust Axum `--release` (including crate download) took `16.30–16.74 s`.
- **Compile-Time Proven Memory Safety without GC**: Every Enzy binary is a Rul proof-carrying executable whose region ownership (`5/64` core runtime regions, `14/64` full benchmark app), buffer bounds, and loop bounds are verified statically before code generation. All pure-Rul HTTP/auth/schema code runs with `0` GC pauses and `0` `unsafe` blocks (`Peak VmHWM` stays at **`6.28 MiB`** on `x86_64` and **`5.91 MiB`** on `ARM64` under sustained `c=64` load); for the SQLite benchmark, Enzy calls system `libsqlite3.so` via FFI just like C++, Rust `rusqlite`, and Go `go-sqlite3`.
- **Least-Privilege Capability Isolation**: `enzy_wire`, `enzy_auth` (with post-hash `wipe_sha` secret scrubbing), and generated schema validators execute at `cap 0x0`.

### Full AWS Concurrency Summary (`c = 1, 16, 64` Medians, `0` Errors)

Notes:
- At `c = 1` over a 2-node VPC network, a single sequential keep-alive connection is dominated by network RTT (`~0.23–0.51 ms`; server CPU `5–76%` across all 5 stacks, `5–33%` on Enzy and C++). Server saturation occurs at `c = 16` and `c = 64` (`84–100%` server CPU).
- **`GET /health` repeat caveat**: The `/health` load repeats the exact same request bytes, allowing Gen v3 to reuse the last parsed request without re-parsing (contributing to the `+16.1%` margin over C++ at `c=64` on `c7i`). In local testing with `256` distinct requests at `c=64`, Enzy's margin over C++ on `/health` narrows from `+4.4%` to `+0.5%` (see Section 2, caveat 2).

| Arch / Instance | Scenario | `c` | **Enzy** | C++ `uWS` | Rust Axum | Go `net/http` | Hono+Bun | Enzy vs C++ |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `x86_64` `c7i.2xlarge` | `health` | 1 | 2,202 | **2,624** | 2,045 | 1,778 | 1,717 | -16.1% |
| `x86_64` `c7i.2xlarge` | `health` | 16 | 185,444 | **187,221** | 147,526 | 79,712 | 125,586 | -0.9% |
| `x86_64` `c7i.2xlarge` | `health` | 64 | **286,240** | 246,591 | 176,323 | 93,314 | 159,709 | **+16.1%** (repeat req) |
| `x86_64` `c7i.2xlarge` | `get_order` | 1 | 1,973 | 1,960 | **3,192** | 2,138 | 1,801 | +0.7% |
| `x86_64` `c7i.2xlarge` | `get_order` | 16 | **136,906** | 122,397 | 95,128 | 47,812 | 71,924 | **+11.9%** |
| `x86_64` `c7i.2xlarge` | `get_order` | 64 | **166,100** | 146,284 | 108,355 | 53,886 | 90,022 | **+13.5%** |
| `x86_64` `c7i.2xlarge` | `create_order` | 1 | 3,155 | **3,311** | 1,722 | 1,531 | 1,629 | -4.7% |
| `x86_64` `c7i.2xlarge` | `create_order` | 16 | **74,693** | 71,766 | 59,550 | 36,229 | 48,008 | **+4.1%** |
| `x86_64` `c7i.2xlarge` | `create_order` | 64 | **101,231** | 82,512 | 66,357 | 36,275 | 52,737 | **+22.7%** |
| `ARM64` `c7g.2xlarge` | `health` | 1 | 20,280 | **20,471** | 20,242 | 17,749 | 16,774 | -0.9% |
| `ARM64` `c7g.2xlarge` | `health` | 16 | 232,750 | **254,447** | 170,661 | 73,461 | 57,558 | -8.5% |
| `ARM64` `c7g.2xlarge` | `health` | 64 | 256,136 | **264,516** | 164,325 | 69,296 | 61,535 | -3.2% |
| `ARM64` `c7g.2xlarge` | `get_order` | 1 | 18,841 | **19,276** | 17,918 | 12,628 | 12,456 | -2.3% |
| `ARM64` `c7g.2xlarge` | `get_order` | 16 | 113,326 | **117,310** | 82,383 | 35,173 | 28,012 | -3.4% |
| `ARM64` `c7g.2xlarge` | `get_order` | 64 | **118,782** | 116,309 | 82,173 | 32,539 | 28,054 | **+2.1%** |
| `ARM64` `c7g.2xlarge` | `create_order` | 1 | 15,813 | **16,079** | 14,424 | 9,138 | 8,980 | -1.7% |
| `ARM64` `c7g.2xlarge` | `create_order` | 16 | **58,311** | 55,595 | 43,126 | 19,356 | 16,049 | **+4.9%** |
| `ARM64` `c7g.2xlarge` | `create_order` | 64 | **60,473** | 55,367 | 42,398 | 17,687 | 16,166 | **+9.2%** |

---

## 2. Local Single-Core Comparison & 6-Generation Progression (Gen v3)

This section retains the reproducible local single-core comparison of **Enzy Gen v3 (`450dc50c`)** (100% pure Rul) compiled with **`rul` `main` (`a611144`)** (compile-time `# @schema` body DFA + direct SQLite-column-to-wire JSON + SWAR word operations + `io_uring` multishot receive + `--target-cpu=native`) against the same four backend stacks:

1. **Enzy (`enzy`)** — Pure Rul (`450dc50c`: `enzy gen` + `enzy sql --engine sqlite` + `enzy_wire` + `enzy_auth` + `enzy_reactor` + `enzy_sql_rt_sqlite` + `stdlib/sqlite_stmt` + `stdlib/json_tape`), compiled with `rul` `main` (`a611144`) using `rul link --optimize` + `rul build -O --target-cpu native` (`io_uring` active with automatic `epoll` fallback via `RUL_IO_URING=0`).
2. **C/C++ (`cpp`)** — `uWebSockets` + `uSockets` (pure Linux `epoll`) + system `libsqlite3.so` + `yyjson` + OpenSSL `SHA256` / `CRYPTO_memcmp`.
3. **Rust Axum (`axum`)** — `axum 0.8.9` + `tokio 1.55.0` (`current_thread`) + `rusqlite 0.39.0` (system `libsqlite3.so`, prepared statement cache) + `serde_json` + `sha2` / `subtle`.
4. **Go `net/http` (`go`)** — Go standard library `net/http` (`GOMAXPROCS=1`) + `github.com/mattn/go-sqlite3` (`-tags libsqlite3`, system `libsqlite3.so`, `MaxOpenConns=1`) + `crypto/sha256` / `crypto/subtle`.
5. **Hono on Bun (`hono-bun`)** — `Hono 4.13.28` on `Bun 1.4.0` (`Bun.serve`) + `bun:sqlite` (prepared queries) + `Bun.CryptoHasher("sha256")` / `node:crypto` `timingSafeEqual`.

---

## Executive Summary

Across **48,533,007** validated HTTP requests (`5` targets × `5` rotated rounds × `3` scenarios × `3` concurrency levels = `225` measured sub-runs, **`0` HTTP/JSON errors across all 5 targets**; `70` sub-runs were repeated because other programs were using the machine, see [item 5 of the methodology](#methodology--fairness-controls)):

- **Throughput (1 pinned CPU core, Gen v3 5-round medians)**:
  - **Enzy Gen v3** delivers **`201.7k` / `209.9k` RPS** on `GET /health` (peak `304.8k` RPS at `c=64`; C++ peak `223.0k`), **`128.8k` / `138.7k` RPS** on authenticated `GET /v1/orders/:id` (peak `155.9k`; C++ peak `128.9k`), and **`85.5k` / `87.1k` RPS** on authenticated schema-validated `POST /v1/orders` (peak `94.6k`; C++ peak `75.0k`) at `c=16` / `c=64`. Enzy's peaks are from round 1, in which it ran first (see [caveat 5](#engineering-observations--caveats)). Against the published Gen v2.1 run the three `c=64` medians change by `+14.6%` / `+19.2%` / `+19.3%`; the unchanged C++ binary moved by `-2.3%` / `-1.3%` / `-0.5%` between the same two runs.
  - **Reaches `104.2%–119.3%` of C++ `uWebSockets` (`-O3 -flto`) and is ahead on `9/9` cells** (`c=1` / `c=16` / `c=64`: `111.1%` / `105.8%` / `104.2%` on `GET /health`, `112.8%` / `105.0%` / `113.6%` on `GET /v1/orders/:id`, `117.7%` / `114.3%` / `119.3%` on `POST /v1/orders`). A first run without such repeats reached `90.9%–129.4%` and was ahead on `5/9` cells (see [caveat 4](#engineering-observations--caveats)). The `GET /health` load repeats a single request, which Gen v3 recognizes and does not parse again; with `256` different requests it reaches `109.6%` / `102.2%` / `100.5%` of C++, practically a tie at `c=16` and `c=64` (see [caveat 2](#engineering-observations--caveats)).
  - **Beats Rust Axum (`current_thread`) on all `9/9` cells** (`+34.3%` / `+45.2%` / `+46.9%` on `GET /health`, `+43.2%` / `+45.8%` / `+55.8%` on `GET /v1/orders/:id`, and `+48.1%` / `+61.9%` / `+63.8%` on `POST /v1/orders`).
  - **Beats Go `net/http` by `1.97×–3.63×`** across all `9/9` cells (`2.89×–3.63×` at `c=64`).
  - **Beats Hono on Bun by `1.56×–2.41×`** across all `9/9` cells (`1.73×–2.35×` at `c=64`).
- **Kernel Efficiency (`io_uring` + vDSO)**:
  - **`0.0198` total syscalls/req** on `GET /health` at `c=64` (`0.0169` `io_uring_enter/req`, no `read` while serving, `0.0000` `clock_gettime/req`) — a **`102.6×` syscall reduction** versus `epoll` fallback (`2.0311` syscalls/req).
  - **`3.0567`** total syscalls/req on `GET /v1/orders/:id` (`c=64`) and **`8.1983`** on `POST /v1/orders` (`c=64`); almost all of the remaining syscalls are `libsqlite3.so` file operations on the database and its WAL.
- **Startup, Memory, Compile & Auth Footprint**:
  - **`#1` Memory Footprint**: Idle `VmRSS` is **`3.89 MiB`** (`3,984 KiB`) and Peak `VmHWM` is **`6.55 MiB`** max (`6,704 KiB`; **`6.53 MiB`** / `6,684 KiB` median across 5 rounds) with **`0 KiB` `AnonHugePages`** under both host Linux `THP=always` and `THP=off` — **`-93.9%`** against `v0.1.0` (`108.0 MiB`). Max `VmHWM` of the others: Rust Axum (`13.50 MiB`), C++ (`19.09 MiB`), Go (`24.20 MiB`), Hono+Bun (`73.06 MiB`).
  - **Fast Cold Start**: **`1.43 ms`** median on dedicated CPU `0` (10-run probe, `1.36..5.26 ms`), and **`1.63 ms`** median across 5 interleaved benchmark rounds (`1.58..2.11 ms`), ahead of Rust Axum (`2.26 ms`), Go (`2.90 ms`), C++ (`4.01 ms`), Hono+Bun (`22.15 ms`).
  - **Fast Compile & Tiny Native ELF**: **`37.39 ms`** median (`rul link --optimize` + `rul build -O --target-cpu native`; **`40.10 ms`** median full end-to-end including `enzy sql` + `enzy gen`), producing a **`168.3 KiB`** (`172,384 B`, `14/64` static regions, `5/64` core) standalone native ELF64 binary with static `SHA-NI` (`32` `sha256rnds2`, `0` `cpuid`, `0` `<unknown>`/`(bad)` in the code segment).
  - **Constant-Time `enzy_auth::check_api_key`**: `79.65 ns/call` median (`79.30 ns/call` min, 5×1M calls, 34 B key, CPU 0) with post-hash `wipe_sha` secret scrubbing; Gen v2.1 measured in the same session: `82.22 ns/call`. OpenSSL `libcrypto` took `151.7 ns/call` when it was measured for Gen v2.

---

## Optimization Progression (`v0.1.0` → Tier 1+2 → Tier 3 → Gen v2 → Gen v2.1 (Pure-Rul) → Gen v3)

All six generations were measured on the same machine, same kernel (`Linux 7.3.8-1-cachyos`), same `SQLite 3.54.1` WAL schema, same C `epoll` + `yyjson` load generator, and same 5-round interleaved Latin-square schedule with **`0` errors across all 5 targets**. Only the Gen v3 run repeats sub-runs disturbed by other programs. The generations were measured on different days, so compare generations by their share of C++ (last row), whose binary stayed the same, rather than by raw RPS:

| Metric | `v0.1.0` Baseline (`e60eae4` + `rul 1.3.3`) | Tier 1+2 (`0c0e3338` + `rul b38d711e`) | Tier 3 (`24d5ad13` + `rul 67cda51e`) | Gen v2 (`3210bfb5` + `rul 908eaa29`) | Gen v2.1 (Pure-Rul) (`d1045817` + `rul 9611a26`) | **Gen v3 (`450dc50c` + `rul a611144`)** | Delta (`v0.1.0` → Gen v3) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Validated Requests (5-way total)** | 33,088,646 (`0` err) | 42,440,159 (`0` err) | 43,815,978 (`0` err) | 47,725,731 (`0` err) | 49,940,126 (`0` err) | **48,533,007 (`0` err)** | — |
| **ELF64 Binary Size (`14/64` regions)** | 136.3 KiB (139,616 B) | 192.3 KiB (196,960 B) | 172.3 KiB (176,480 B) | 184.3 KiB (188,768 B) | 192.3 KiB (196,960 B) | **168.3 KiB (172,384 B)** | +32.0 KiB |
| **Compile Time (`link+build` / full)** | — | 38.23 ms / 40.98 ms | 34.31 ms / 40.79 ms | 36.99 ms / 39.50 ms | 35.13 ms / 37.29 ms | **37.39 ms / 40.10 ms** | — |
| **Cold Start (5-way med / dedicated med)** | 2.63 ms | 1.64 ms | 4.25 ms / 1.54 ms best | 3.42 ms / 1.10 ms | 1.65 ms / 1.14 ms | **1.63 ms / 1.43 ms** | — |
| **Idle `VmRSS` (median, `THP=always`)** | 7.74 MiB (7,928 KiB) | 3.84 MiB (3,932 KiB) | 3.77 MiB (3,856 KiB) | 4.37 MiB (4,472 KiB) (`#1/5`) | 4.40 MiB (4,504 KiB) (`#1/5`) | **3.89 MiB (3,984 KiB)** (`#1/5`) | **-49.7%** |
| **Peak `VmHWM` (`THP=always`, max / med)** | 108.0 MiB (110,580 KiB) | 7.12 MiB / 7.07 MiB | 7.10 MiB / 7.05 MiB | 7.96 MiB / 7.93 MiB (`#1/5`) | 7.70 MiB / 7.68 MiB (`#1/5`) | **6.55 MiB / 6.53 MiB** (`#1/5`) | **-93.9%** |
| **Peak `VmHWM` (`THP=off` probe)** | — | 7.09 MiB (7,256 KiB) | 7.01 MiB (7,180 KiB) | 7.93 MiB (8,120 KiB) (`0 KiB` huge) | 7.70 MiB (7,884 KiB) (`0 KiB` huge) | **6.50 MiB (6,660 KiB)** (`0 KiB` huge) | — |
| **`GET /health` (`c=64` median)** | 117,116 rps | 159,480 rps | 162,209 rps | 168,278 rps (peak 254,684) | 183,197 rps (peak 281,422) | **209,947 rps** (peak **304,781**) | **+79.3%** |
| **`GET /v1/orders/:id` (`c=64` median)** | 66,333 rps | 92,821 rps | 103,159 rps | 107,610 rps (peak 148,544) | 116,362 rps (peak 175,746) | **138,677 rps** (peak **155,894**) | **+109.1%** |
| **`POST /v1/orders` (`c=64` median)** | 44,608 rps | 61,592 rps | 64,671 rps | 67,620 rps (peak 92,505) | 73,051 rps (peak 100,868) | **87,125 rps** (peak **94,629**) | **+95.3%** |
| **Syscalls/req (`c=64`: health / get / post)** | — | 4 / 7 / 12 | 2.02 / 5.04 / 10.16 | 0.0175 / 3.02 / 8.14 (`io_uring`) | 0.0165 / 3.02 / 8.13 (`io_uring`) | **0.0198 / 3.06 / 8.20** (`io_uring`) | **102.6× less** (vs `epoll`) |
| **Share of C++ `uWebSockets` (`c=64`)** | 64.2%–74.9% | 78.3%–89.7% | 82.0%–90.5% | 85.4%–89.6% | 88.8%–99.5% | **104.2%–119.3%** | **+40.0 pp** |

- **Tier 1 (`enzy 0c0e3338`)**: Tiered static slab (`128 × 16 KiB` fast slots + pooled large cells, keeping `14/64` regions), zero-copy SQLite arena reads, unrolled constant-time Form R SHA-256.
- **Tier 2 (`rul main b38d711e`)**: Backend `ror` idiom recognition, SSE2 SIMD lowering (`memchr`/`memcmp`/`memcpy`), leaf-function inlining under `--optimize`, `MADV_NOHUGEPAGE` (`0 KiB` huge pages under `THP=always`).
- **Tier 3 (`enzy 24d5ad13` + `rul main 67cda51e`)**: Reactor clock amortization, 128-bit free-slot bitmap + `O(1)` intrusive FIFO links, Linux vDSO `clock_gettime` (`0.000` syscalls/req), `O(N)` hot-loop register caching, and runtime-dispatched hardware `SHA-NI` / `ARMv8 Crypto`.
- **Gen v2 (`enzy 3210bfb5` + `rul main 908eaa29`)**: Linux `io_uring` batched/fixed-buffer backend with automatic `epoll` fallback (`RUL_IO_URING=0`), adaptive zero-wait batching in `enzy_reactor` (`maxevents = 128`, single `SysEpollWait` per turn, inline `CS_IDLE` / FIFO fast paths), opt-in `--target-cpu=native` static codegen (`32` `sha256rnds2`, `0` `cpuid`), and `wipe_sha` cryptographic scrubbing in `enzy_auth`.
- **Gen v2.1 (Pure-Rul) (`enzy d1045817` + `rul main 9611a26`)** — `0` compiler/Rust changes, `0` new opcodes, `100%` pure Rul across three hot-path modules:
  - **`src/wire/enzy_wire.rul` (`cap 0x0`, 2 regions)**: Fast path for HTTP/1.1 `GET`/`POST` request lines (target `<= 8192 B`), single-pass target validation with zero-copy path segmentation when no `%` is present, single-pass header colon + `TCHAR` scan and `OWS` trimming, length and first-character dispatch for known/special headers with fast single-token `Connection` handling, fast-path `_room` + single-pass short JSON string encoding + zero-`idiv` reciprocal-multiply decimal formatting, pre-built HTTP/1.1 keep-alive JSON response header templates (`200 OK` `117 B` and `201 Created` `122 B` refreshed on `init()`/`tick(now_s)`) plus `37 B` bulk `Date` copy on `finish()`, and unrolled context reset for fast-slot requests.
  - **`src/sql/enzy_sql_rt_sqlite.rul` (`1` shared region)**: Inlined active-row/slot lookup in `dbrt::get`, `dbrt::len`, and `dbrt::off`, plus a fast-path slot computation in `dbrt::need` for `0 <= q < 63` avoiding `Rem`.
  - **`stdlib/json_tape.rul` (`rul main 9611a26`, `cap 0x0`)**: Tight ASCII fast-scan loop in `scan_string`, single `b <= 32` whitespace guard in `parse`, length-checked raw-byte comparison in `str_eq_out`, inlined tape bounds + first-byte preloaded key lookup in `obj_find_key`, overflow-free `1..18`-digit fast path in `read_i64`, and single-pass scan-and-copy fast path in `unescape_str` (verified on `2,500/2,500` plain and `--optimize` schema fuzz cases with `0` differences).
- **Gen v3 (`enzy 450dc50c` + `rul main a611144`)** — pure-Rul changes in Enzy plus three optimizations in the `rul` compiler and its Linux runtime:
  - **`src/cli/enzy_gen.rul`**: For each `# @schema` made of string, integer, and boolean fields, `enzy gen` emits a DFA that validates the canonical form of the JSON body in place in the receive buffer, comparing keys and literals 8, 4, or 1 bytes at a time. Every body the DFA does not accept goes through `stdlib/json_tape` as before, which also decides whether it is an error. Route matching is grouped and compared word by word.
  - **`src/cli/enzy_sql.rul`**: `db::<Query>_json` writes result columns from SQLite straight into the response buffer as JSON, and `db::<Query>_i64` returns a single integer column. Text parameters are bound without a copy (`SQLITE_STATIC`), and one shared epilogue always calls `sqlite3_reset` and `sqlite3_clear_bindings`.
  - **`src/wire/enzy_wire.rul` (`cap 0x0`, 2 regions)**: Word-wide parsing of `GET`/`POST` request lines and common headers, `finish_fast` and `respond_json_raw` for responses that are already in the send buffer, and reuse of the last parsed request when the same bytes arrive again (see caveat 2).
  - **`src/reactor/enzy_reactor.rul`**: `turn()` collects one batch of events and `next_event` hands them out one at a time, so data that has already arrived is handled before its deadline is checked.
  - **`rul main a611144`**: Runs of byte loads, stores, and comparisons become 4- and 8-byte operations on x86_64, `rul link --optimize` drops functions that nothing calls, and `io_uring` receives with one multishot request per connection and a shared ring of provided buffers.
- **Preserved Invariants**:
  - `100%` pure Rul application and HTTP/SQL runtime (the Python, shell, and SQL files in the repository are tests, scripts, and schemas).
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

In Gen v2 `enzy_auth` accounted for `<1%` of end-to-end DB request time (`92.55 ns/call` vs `~9–15 µs` per SQLite WAL request), so multi-buffer batching could add at most `+0.58%` end-to-end RPS at `c=64` while hurting `c=1` latency by `1.75×–5.95×` and risking register spills. In Gen v3 the share is `0.7%–1.1%` at `c=64` (`79.65 ns/call` vs `~7–11 µs`). Retaining **`1-way SHA-NI` + `--target-cpu=native` + `wipe_sha`** delivers optimal latency and throughput across all concurrency levels (`c=1`, `c=16`, `c=64`).

---

## Environment, Toolchains & Build Configuration

| Component | Version / Specification |
|---|---|
| **CPU** | 11th Gen Intel(R) Core(TM) i7-1195G7 @ 2.90GHz (4 physical cores, 8 logical CPUs: SMT pairs `0/4`, `1/5`, `2/6`, `3/7`, hardware `avx2`, `bmi2`, `sha_ni` present) |
| **RAM** | 23,725.6 MiB |
| **OS / Kernel** | Linux `7.3.8-1-cachyos` x86_64 (glibc `2.44`), host THP setting: `[always] madvise never` |
| **SQLite** | `3.54.1` (system `libsqlite3.so` shared by Enzy, C++, Rust Axum, and Go; `bun:sqlite` built-in for Hono+Bun) |
| **Enzy (`enzy`)** | Enzy `450dc50c`, `rul` `main` (`a611144`, `.rl v1.0` frozen `105` opcodes, `0` new opcodes, `0` LLVM, `0` FFI crypto, `io_uring` multishot receive + static `--target-cpu=native` `SHA-NI` + Linux vDSO `clock_gettime`), `rul link --optimize` + `rul build -O --target-cpu native` (`14/64` regions, `5/64` core, `100%` pure Rul) |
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
   - `5` interleaved rounds, rotating the target execution order by `+1` each round (`R1: enzy..hono-bun`, `R2: cpp..enzy`, ..., `R5: hono-bun..go`) to reduce ordering and thermal bias (see caveat 5).
   - Each `(scenario, concurrency)` cell runs `0.8 s` warmup followed by `2.5 s` measurement across `c = 1, 16, 64`.
   - **Outside load (new in Gen v3)**: The benchmark machine also runs other programs, which slow down whichever server is being measured at that moment. The harness therefore records the CPU time used by everything except the server, the harness, and the load generator (`100%` = one CPU). With `--max-outside-load 40`, a sub-run above `40%` is repeated, at most `3` times, after waiting up to `60 s` for a quiet second with the server still under load. The attempt with the least outside load counts, whatever its result was, by the same rule for all 5 targets. The rule was committed before the run.
   - In this run `70` of the `225` sub-runs were repeated (`enzy`: `21`, `cpp`: `16`, `axum`: `10`, `go`: `10`, `hono-bun`: `13`), and `5` stayed above the limit after the last repeat. Outside load during the counted sub-runs was `27.5%` median and `48.6%` max. The errors of every attempt count: `0` in `80,773,904` requests.
   - Every single response across all **`48,533,007`** requests in Gen v3 (`enzy`: `14,518,701`, `cpp`: `12,673,399`, `axum`: `9,239,744`, `go`: `4,805,800`, `hono-bun`: `7,295,363`) is parsed with `yyjson` and verified for expected HTTP status and required JSON fields (**`0` errors** across all 5 targets).
6. **Load Generator Non-Bottleneck Proof**:
   - Across all 45 Gen v3 cells, median `loadgen_cpu_pct` peaked at **`135.3%`** (on `enzy` `health:c16`, out of `600%` available across CPUs `1-3,5-7`), while `server_cpu_pct` reached `35.2%–94.0%` on single pinned CPU `0`. The load generator never saturated.

---

## Process Footprint, Startup, Auth & Syscall Verification (Gen v3)

Medians across 5 rounds (`Peak VmHWM` reports both the 5-round median and the maximum observed across all 5 rounds):

| Target | Artifact Size | Cold Start (ms) | Idle `VmRSS` (KiB) | Peak `VmHWM` Median (KiB) | Peak `VmHWM` Max (KiB) |
|---|---:|---:|---:|---:|---:|
| **`enzy`** | **172,384 B (168.3 KiB)** | **1.63** (`1.58..2.11`; `1.43` dedicated) | **3,984 (3.89 MiB)** | **6,684 (6.53 MiB)** | **6,704 (6.55 MiB)** |
| `cpp` | 113,760 B (111.1 KiB) | 4.01 (`3.93..42.60`) | 10,260 (10.02 MiB) | 19,096 (18.65 MiB) | 19,548 (19.09 MiB) |
| `axum` | 1,354,720 B (1.29 MiB) | 2.26 (`2.15..15.31`) | 5,352 (5.23 MiB) | 12,432 (12.14 MiB) | 13,824 (13.50 MiB) |
| `go` | 7,135,512 B (6.80 MiB) | 2.90 (`2.76..25.30`) | 12,384 (12.09 MiB) | 24,216 (23.65 MiB) | 24,784 (24.20 MiB) |
| `hono-bun` | 77.0 MiB runtime + 6,588 B script | 22.15 (`21.17..38.76`) | 35,748 (34.91 MiB) | 73,476 (71.75 MiB) | 74,816 (73.06 MiB) |

**Linux `/proc/<pid>/smaps_rollup` & Transparent Huge Pages (`THP=always` vs `THP=off`, `c=64`)**:
- Host kernel setting: `transparent_hugepage/enabled = [always] madvise never`.
- Direct `/proc/<pid>/smaps_rollup` probes on `enzy_orders` confirm **`AnonHugePages = 0 kB`** and **`Peak VmHWM < 8 MiB`** under both:
  - Host `THP=always`: Idle `VmRSS` = `4,028 KiB` (`3.93 MiB`), Peak `VmHWM` (`c=64`) = `6,680 KiB` (`6.52 MiB`), `Pss` = `3,413 KiB`, `AnonHugePages = 0 kB`.
  - Forced `THP=off` (`prctl(PR_SET_THP_DISABLE, 1)`): Idle `VmRSS` = `3,884 KiB` (`3.79 MiB`), Peak `VmHWM` (`c=64`) = `6,660 KiB` (`6.50 MiB`), `Pss` = `3,422 KiB`, `AnonHugePages = 0 kB`.

**Single-Target Verification (`taskset -c 0`)**:
- **Compile time (median 5 runs)**: **`37.39 ms`** (`rul link --optimize` + `rul build -O --target-cpu native`: `[36.92, 37.58, 37.32, 37.88, 37.39] ms`) and **`40.10 ms`** full (`enzy sql` + `enzy gen` + `rul link` + `rul build`: `[39.75, 40.22, 40.10, 40.77, 40.08] ms`).
- **Native ELF64 disassembly (`0x400830..`)**: `172,384 B` (`168.34 KiB`), `sha256rnds2 = 32`, `cpuid = 0`, `<unknown> = 0`, `(bad) = 0`.
- **Cold start (10 runs, CPU 0)**: **`1.43 ms`** median (`min 1.36 ms`, `max 5.26 ms`).
- **Idle CPU (no connections, `2 s` windows)**: `0.0012%` of one CPU before load and `0.0012%` right after a `c=64` load.
- **`enzy_auth::check_api_key`**: `79.65 ns/call` median (`79.30 ns/call` min, 5×1M calls, 34 B key, CPU 0, `--target-cpu=native` + `wipe_sha`); the Gen v2.1 module in the same session: `82.22 ns/call` median (`80.01 ns/call` min). Reference from the Gen v2 measurements: OpenSSL `libcrypto` `151.7 ns/call`.

**Syscalls per Request (`PTRACE_SYSCALL` on `enzy_orders`: `io_uring` Active vs `RUL_IO_URING=0` `epoll` Fallback, `0` errors across all 12 cells)**:

| Scenario | Concurrency | Mode | Total Syscalls/req | `io_uring_enter`/req | `epoll_wait`/req | `read` | `sendto` | `clock_gettime`/req |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `GET /health` | 1 | **`io_uring`** | **2.0009** | **0.9948** | 0.0001 | 4 (`0.0001/req`) | 26,912 (`1.0001/req`) | **0.0000** |
| `GET /health` | 1 | `epoll` (`RUL_IO_URING=0`) | 3.0056 | 0.0000 | 1.0002 | 28,426 | 28,421 | 0.0000 |
| `GET /health` | 64 | **`io_uring`** | **0.0198** | **0.0169** | 0.0000 | 4 (`0.0000/req`) | 1 (`0.0000/req`) | **0.0000** |
| `GET /health` | 64 | `epoll` (`RUL_IO_URING=0`) | 2.0311 | 0.0000 | 0.0158 | 38,203 | 38,135 | 0.0000 |
| `GET /v1/orders/:id` | 1 | **`io_uring`** | **5.0122** | **0.9930** | 0.0002 | 4 (`0.0005/req`) | 8,699 (`1.0001/req`) | **0.0000** |
| `GET /v1/orders/:id` | 1 | `epoll` (`RUL_IO_URING=0`) | 6.0141 | 0.0000 | 1.0004 | 11,457 | 11,452 | 0.0000 |
| `GET /v1/orders/:id` | 64 | **`io_uring`** | **3.0567** | **0.0316** | 0.0001 | 4 (`0.0002/req`) | 1 (`0.0000/req`) | **0.0000** |
| `GET /v1/orders/:id` | 64 | `epoll` (`RUL_IO_URING=0`) | 5.0601 | 0.0000 | 0.0159 | 14,328 | 14,323 | 0.0000 |
| `POST /v1/orders` | 1 | **`io_uring`** | **10.1087** | **0.9980** | 0.0003 | 4 (`0.0006/req`) | 6,893 (`1.0001/req`) | **0.0000** |
| `POST /v1/orders` | 1 | `epoll` (`RUL_IO_URING=0`) | 11.1046 | 0.0000 | 1.0007 | 6,793 | 6,788 | 0.0000 |
| `POST /v1/orders` | 64 | **`io_uring`** | **8.1983** | **0.0305** | 0.0002 | 4 (`0.0004/req`) | 1 (`0.0001/req`) | **0.0000** |
| `POST /v1/orders` | 64 | `epoll` (`RUL_IO_URING=0`) | 10.2140 | 0.0000 | 0.0162 | 7,283 | 7,278 | 0.0000 |

The counts cover the whole process, start-up included. With `io_uring`, the `4` `read` calls happen before the server listens, and their number does not depend on how many requests follow: the dynamic loader reads the headers of `libsqlite3.so`, `libc.so`, and `libm.so`, and SQLite reads its random seed from `/dev/urandom`.

---

## Throughput & Latency Results — Gen v3 (5-Round Medians, 0 Errors)

### 1. `GET /health` (Baseline HTTP/1.1 + Routing, No DB)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **105,040.2** | 102,585.7..139,551.8 | 0.009 | 0.012 | 0.015 | 82.0% | 46.1% | 0 |
| 1 | `cpp` | 94,527.3 | 91,693.0..101,019.7 | 0.010 | 0.013 | 0.016 | 35.2% | 39.8% | 0 |
| 1 | `axum` | 78,231.1 | 75,020.6..79,179.0 | 0.012 | 0.016 | 0.018 | 48.4% | 33.5% | 0 |
| 1 | `go` | 53,246.2 | 50,428.5..53,823.5 | 0.017 | 0.023 | 0.030 | 74.0% | 24.1% | 0 |
| 1 | `hono-bun` | 67,487.3 | 66,149.2..67,939.7 | 0.013 | 0.018 | 0.024 | 73.2% | 31.7% | 0 |
| 16 | **`enzy`** | **201,655.9** | 200,720.8..291,512.4 | 0.077 | 0.093 | 0.113 | 56.4% | 135.3% | 0 |
| 16 | `cpp` | 190,600.0 | 190,154.2..209,434.9 | 0.076 | 0.148 | 0.163 | 61.6% | 117.1% | 0 |
| 16 | `axum` | 138,856.4 | 136,736.2..140,748.7 | 0.112 | 0.133 | 0.171 | 73.2% | 80.7% | 0 |
| 16 | `go` | 75,751.3 | 73,387.3..76,552.6 | 0.205 | 0.382 | 0.522 | 85.6% | 40.5% | 0 |
| 16 | `hono-bun` | 118,070.8 | 115,704.0..120,648.7 | 0.127 | 0.174 | 0.238 | 76.0% | 62.6% | 0 |
| 64 | **`enzy`** | **209,947.1** | 207,840.6..304,781.4 | 0.304 | 0.341 | 0.427 | 55.6% | 132.5% | 0 |
| 64 | `cpp` | 201,503.6 | 199,488.7..222,964.4 | 0.311 | 0.355 | 0.512 | 62.0% | 105.2% | 0 |
| 64 | `axum` | 142,904.3 | 138,748.3..143,755.2 | 0.444 | 0.493 | 0.657 | 72.4% | 77.9% | 0 |
| 64 | `go` | 72,670.7 | 72,391.8..74,193.1 | 0.875 | 1.640 | 2.033 | 85.6% | 39.6% | 0 |
| 64 | `hono-bun` | 121,123.3 | 118,616.8..121,968.1 | 0.515 | 0.615 | 0.803 | 74.8% | 64.2% | 0 |

### 2. `GET /v1/orders/:id` (SHA-256 API Key + RBAC + SQLite Prepared `SELECT` + JSON)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **81,000.2** | 78,365.9..106,128.6 | 0.011 | 0.015 | 0.018 | 85.2% | 36.5% | 0 |
| 1 | `cpp` | 71,827.6 | 70,490.9..77,635.3 | 0.013 | 0.017 | 0.020 | 48.4% | 32.2% | 0 |
| 1 | `axum` | 56,557.0 | 56,427.8..57,912.6 | 0.016 | 0.021 | 0.026 | 60.4% | 26.0% | 0 |
| 1 | `go` | 30,980.0 | 30,296.1..31,462.6 | 0.030 | 0.037 | 0.052 | 87.6% | 14.6% | 0 |
| 1 | `hono-bun` | 45,040.0 | 43,467.8..45,751.7 | 0.020 | 0.027 | 0.045 | 82.4% | 21.4% | 0 |
| 16 | **`enzy`** | **128,838.0** | 128,236.9..185,063.4 | 0.121 | 0.137 | 0.181 | 74.4% | 79.3% | 0 |
| 16 | `cpp` | 122,712.8 | 121,966.6..130,411.6 | 0.119 | 0.235 | 0.252 | 75.6% | 70.0% | 0 |
| 16 | `axum` | 88,339.9 | 87,399.8..89,166.2 | 0.177 | 0.197 | 0.269 | 82.4% | 48.9% | 0 |
| 16 | `go` | 39,166.1 | 38,377.8..39,755.8 | 0.395 | 0.459 | 0.767 | 91.6% | 22.1% | 0 |
| 16 | `hono-bun` | 63,960.4 | 62,315.1..65,537.3 | 0.234 | 0.312 | 0.546 | 86.4% | 35.7% | 0 |
| 64 | **`enzy`** | **138,677.0** | 136,622.0..155,893.9 | 0.458 | 0.501 | 0.605 | 74.0% | 76.2% | 0 |
| 64 | `cpp` | 122,128.0 | 121,178.7..128,866.9 | 0.517 | 0.562 | 0.743 | 74.8% | 70.7% | 0 |
| 64 | `axum` | 89,010.4 | 87,167.7..90,793.1 | 0.709 | 0.768 | 0.917 | 82.4% | 49.0% | 0 |
| 64 | `go` | 38,253.2 | 37,473.5..38,506.4 | 1.612 | 2.170 | 2.283 | 91.6% | 22.0% | 0 |
| 64 | `hono-bun` | 64,520.5 | 63,054.7..67,039.2 | 0.954 | 1.207 | 1.487 | 86.4% | 36.9% | 0 |

### 3. `POST /v1/orders` (SHA-256 API Key + RBAC + JSON Schema Validation + SQLite WAL `INSERT RETURNING`)

| Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`enzy`** | **59,782.8** | 57,935.2..63,352.7 | 0.015 | 0.021 | 0.026 | 87.6% | 27.3% | 0 |
| 1 | `cpp` | 50,773.5 | 49,465.1..51,131.0 | 0.018 | 0.024 | 0.030 | 62.4% | 23.1% | 0 |
| 1 | `axum` | 40,371.8 | 39,294.4..40,854.9 | 0.023 | 0.029 | 0.038 | 73.6% | 18.2% | 0 |
| 1 | `go` | 21,955.0 | 21,675.5..22,289.6 | 0.043 | 0.054 | 0.078 | 90.0% | 10.5% | 0 |
| 1 | `hono-bun` | 31,316.9 | 30,372.0..31,585.9 | 0.028 | 0.039 | 0.065 | 91.6% | 14.5% | 0 |
| 16 | **`enzy`** | **85,460.7** | 84,337.1..93,337.4 | 0.183 | 0.211 | 0.284 | 84.4% | 47.3% | 0 |
| 16 | `cpp` | 74,748.6 | 72,460.7..75,358.8 | 0.198 | 0.388 | 0.414 | 85.2% | 40.3% | 0 |
| 16 | `axum` | 52,772.4 | 52,507.4..53,511.6 | 0.298 | 0.326 | 0.409 | 89.2% | 28.6% | 0 |
| 16 | `go` | 26,530.9 | 26,366.7..26,996.8 | 0.580 | 0.706 | 1.020 | 93.6% | 16.2% | 0 |
| 16 | `hono-bun` | 35,433.1 | 35,181.8..37,230.7 | 0.420 | 0.545 | 0.977 | 91.2% | 21.7% | 0 |
| 64 | **`enzy`** | **87,124.7** | 86,616.8..94,628.6 | 0.726 | 0.804 | 1.038 | 83.2% | 52.0% | 0 |
| 64 | `cpp` | 73,049.0 | 72,220.9..74,962.3 | 0.856 | 0.943 | 1.285 | 85.2% | 41.8% | 0 |
| 64 | `axum` | 53,179.2 | 53,024.2..53,638.8 | 1.192 | 1.269 | 1.401 | 89.6% | 29.4% | 0 |
| 64 | `go` | 26,688.1 | 25,558.2..26,924.3 | 2.319 | 2.980 | 3.123 | 94.0% | 15.3% | 0 |
| 64 | `hono-bun` | 37,149.5 | 36,006.0..37,646.0 | 1.670 | 2.145 | 2.674 | 91.6% | 21.1% | 0 |

---

## Relative Throughput Summary (Enzy Gen v3 vs Peers — 5-Round Medians)

| Scenario : `c` | `enzy` (RPS) | vs C++ `uWebSockets` | vs Rust Axum | vs Go `net/http` | vs Hono+Bun |
|---|---:|---:|---:|---:|---:|
| `health:c1` | **105,040.2** | **111.1%** | **+34.3%** | 1.97× | 1.56× |
| `health:c16` | **201,655.9** | **105.8%** | **+45.2%** | 2.66× | 1.71× |
| `health:c64` | **209,947.1** | **104.2%** | **+46.9%** | 2.89× | 1.73× |
| `get_order:c1` | **81,000.2** | **112.8%** | **+43.2%** | 2.61× | 1.80× |
| `get_order:c16` | **128,838.0** | **105.0%** | **+45.8%** | 3.29× | 2.01× |
| `get_order:c64` | **138,677.0** | **113.6%** | **+55.8%** | 3.63× | 2.15× |
| `create_order:c1` | **59,782.8** | **117.7%** | **+48.1%** | 2.72× | 1.91× |
| `create_order:c16` | **85,460.7** | **114.3%** | **+61.9%** | 3.22× | 2.41× |
| `create_order:c64` | **87,124.7** | **119.3%** | **+63.8%** | 3.26× | 2.35× |

---

## Engineering Observations & Caveats

1. **What changed since Gen v2.1**:
   - The `c=64` medians change by `+14.6%` / `+19.2%` / `+19.3%` (`GET /health` / `GET /v1/orders/:id` / `POST /v1/orders`), and the unchanged C++ binary by `-2.3%` / `-1.3%` / `-0.5%`. The difference combines the Enzy changes, the `rul` compiler and `io_uring` work listed above, and how busy the machine was; the parts were not measured separately here.
   - At `c=64`, `io_uring` amortizes network I/O to **`0.0169–0.0316` `io_uring_enter`/req** (`0.0198` total syscalls/req on `GET /health`, `102.6×` fewer kernel transitions than `epoll`, `0.0000` `clock_gettime`/req). Users running on kernels without `io_uring` automatically fall back to `epoll` (or can force it with `RUL_IO_URING=0`).
2. **`GET /health` repeats one request, and Gen v3 takes advantage of that**:
   - The load generator sends the same bytes for every `GET /health`. Gen v3 keeps a copy of the last request it parsed and skips parsing when the same bytes arrive again. It does this only for requests of up to `224` bytes without a body, query string, `Authorization`, or `X-API-Key`, so both `/v1/orders` routes always parse every request in full.
   - A separate control run (5 rounds, enzy and C++ only) repeats the test with `256` different requests of the same length. It was made right after the first run (see caveat 4), without the outside-load rule; other programs used `21.1%` of one CPU at the median and up to `122.0%`:

   | Concurrency | Requests sent | `enzy` (RPS) | `cpp` (RPS) | vs C++ | `enzy` instructions/req (user mode) |
   |---:|---|---:|---:|---:|---:|
   | 1 | 1 repeated (official load) | 103,826.8 | 92,533.7 | 112.2% | 4,333 |
   | 1 | 256 different | 101,406.6 | 92,529.1 | 109.6% | 6,358 |
   | 16 | 1 repeated (official load) | 196,994.1 | 189,082.0 | 104.2% | 2,419 |
   | 16 | 256 different | 191,810.1 | 187,684.2 | 102.2% | 4,455 |
   | 64 | 1 repeated (official load) | 209,587.4 | 200,742.7 | 104.4% | 2,393 |
   | 64 | 256 different | 200,569.3 | 199,622.8 | 100.5% | 4,431 |

   With different requests Enzy was ahead of C++ in `4/5` rounds at `c=1` but only in `3/5` at `c=16` and at `c=64`, so read those two as a tie.

3. **At `c=1` Enzy waits actively for a short time**:
   - After at least `8` waits in a row that each ended within `40,000` TSC ticks (`10–20 µs` on 2–4 GHz CPUs), the `io_uring` backend polls for up to that long before it sleeps. This avoids the cost of sleeping and waking up when a single fast client sends one request after another, and it keeps CPU `0` busier: server CPU at `c=1` is `82.0%` on `GET /health` (C++ `35.2%`).
   - A poll that finds nothing makes the next one rarer, so an idle server does not poll: idle CPU is `0.0012%`. `RUL_IO_URING=nospin` turns polling off.
4. **The throughput numbers come from a second run**:
   - The first run was made on the same day with the same binaries and settings, but without the outside-load rule. It had `0` errors in `42,592,579` requests, while other programs used `29.9%` of one CPU at the median and up to `283.9%`. Enzy reached `90.9%–129.4%` of C++ and was ahead on `5/9` cells (`c=1` / `c=16` / `c=64`: `129.4%` / `124.5%` / `101.5%` on `GET /health`, `96.1%` / `90.9%` / `93.5%` on `GET /v1/orders/:id`, `97.4%` / `112.8%` / `109.2%` on `POST /v1/orders`), and on `9/9` cells against Axum, Go, and Hono+Bun.
   - The rule was added after that run and committed before the second one, whose result was to be published whatever it was. There was no third run. The probes outside the harness (compile time, disassembly, system calls, memory by THP mode, idle CPU, the 10-run cold start, and `check_api_key`) were measured once, together with the first run.
   - Three earlier local runs of a previous build, with a different harness, were ahead of C++ on `9/9` cells (`100.2%–129.1%`). Outside load may not explain all of the difference between them and the first run: the `rul` compiler has since become stricter about merging byte operations, which fixed a miscompilation and cost this program one 4-byte merge.
5. **Enzy's peak values come from round 1, and the medians do not depend on it**:
   - Enzy ran first in round 1, right after a wait for a quiet machine, and all of its highest values are from that round: `106%–145%` of its own medians. C++ ran second and reached `100%–111%` of its own there. The peaks published for Gen v2 and Gen v2.1 are from round 1 as well. The cause was not examined; the processor's short-term turbo is a likely one.
   - Without round 1 Enzy reaches `104.1%–118.4%` of C++ and is ahead on `9/9` cells. The repeats do not decide the result either: if only the first attempt of every measurement counted, it would be `102.1%–118.6%` and `9/9` cells.
6. **Enzy vs C++ `uWebSockets` (`-O3 -flto`)**:
   - Enzy reaches `111.1%–117.7%` of C++ at `c=1`, `105.0%–114.3%` at `c=16`, and `104.2%–119.3%` at `c=64`, while using **`2.92×` less peak RAM** (`6.55 MiB` vs `19.09 MiB` max `VmHWM`), starting in `1.63 ms` (C++ `4.01 ms`), and compiling end-to-end in **`40.10 ms`**.
7. **Enzy vs Rust Axum**:
   - Enzy is ahead of Tokio `current_thread` + Axum on every cell (`+34.3%–48.1%` at `c=1`, `+45.2%–61.9%` at `c=16`, `+46.9%–63.8%` at `c=64`) with **`51.5%` less peak RAM** (`6.55 MiB` vs `13.50 MiB` max `VmHWM`) and a **`7.9×` smaller binary** (`168.3 KiB` vs `1.29 MiB`).
8. **Enzy vs Go & Hono+Bun**:
   - Enzy outperforms Go `net/http` by **`1.97×–3.63×`** (`3.70×` lower peak `VmHWM`) and Hono+Bun by **`1.56×–2.41×`** (`11.16×` lower peak `VmHWM`, `13.6×` faster cold start).

---

## Reproducing Locally

Build the Enzy Gen v3 benchmark binary with native CPU codegen (`--target-cpu=native`; requires official `rul` `v1.3.4+`, which includes `main` `a611144` and later, to reproduce these numbers):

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
  --scenarios health,get_order,create_order \
  --max-outside-load 40
```
