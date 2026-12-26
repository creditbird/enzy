<div align="center">

# Enzy

Compile-time wired web framework and offline typed SQL engine for [Rul](https://github.com/rul-lang/rul) — zero-allocation slab reactor, pull loop, single native binary.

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
./scripts/build.sh check
./scripts/build.sh test-core
```

## Overview

**Enzy** brings declarative HTTP routing, middleware wiring, OpenAPI 3.1 generation, and offline schema-checked SQL binding to pure **Rul (`.rul` / `.rl`)** without heap reflection, runtime callback traps, or ORM allocations:

1. **Pull-Based Non-Blocking Reactor (`<= 5` total framework regions)**:
   - `enzy_wire` (`cap 0x0`): HTTP/1.1 framing, `Transfer-Encoding: chunked`, `Expect: 100-continue`, `:param` / query decoding, and UTF-8 JSON writers.
   - `enzy_reactor` (`cap NET | CLOCK | DIVERGE`): Single-reactor `epoll` slab (`448` concurrent keep-alive connections, `128` request slots: `126` general + `2` reserved for `/health` and `/ready`), non-blocking `EPOLLOUT` backpressure, and virtual-FD watermark throttling.
   - `enzy_auth` (`cap 0x0`): Constant-time Bearer / API-key / HMAC verification, RBAC scope checks, and key/tenant rate limiting.
2. **Compile-Time Framework Wiring (`enzy` CLI)**:
   - Scans `# @route`, `# @auth`, `# @body`, and `# @ok` annotations across application `.rul` files and emits an application-owned pull entrypoint (`enzy_entry.gen.rul`), JSON tape validators, and OpenAPI 3.1 / Scalar documentation before `rul link`.
3. **Offline Typed SQL (`sqlc`-style, zero ORM)**:
   - Validates `queries.sql` offline against `schema.sql` and generates parameterized `$1..$N` bindings for SQLite (`stdlib/sqlite_stmt`) and pure-Rul PostgreSQL (`rul-ext/pg`), including direct `DB JSON -> HTTP TX` pass-through and aligned `:columnar` SIMD views.

## Usage Preview

Annotate pure business handlers in `.rul` without writing manual socket loops or offset tables:

```text
# @route POST /api/v1/orders
# @auth scope="orders:write" idempotent=true
# @body CreateOrderInput
# @ok 201 OrderCreated
export func orders::create ...
```

*(Note: Enzy `0.1.0` is under active development. Follow open milestones in [GitHub Issues](https://github.com/creditbird/enzy/issues)).*

<details>
<summary><strong>Advanced Configuration & Engineering Limits</strong></summary>

- **Static Region Budget**: Rul enforces a hard ceiling of `64` regions per linked `.rl` executable. Enzy caps its runtime footprint at `<= 5` regions so large multi-module applications keep `>= 59` regions for domain state, databases, and cryptography.
- **Virtual FD Headroom**: Rul's process-owned Virtual FD Table holds `1,024` entries (`3..=1026`). Enzy supports up to `448` concurrent keep-alive connections backed by `128` request slots (`126` general + `2` reserved for `/health` and `/ready`) per process—idle connections hold no request slot, exceeding Cloudflare Tunnel's default `100`-idle-connection pool while leaving ample headroom for database sockets and file descriptors.
- **Least-Privilege Capabilities**: `enzy_reactor` deliberately omits `CAP_TASK` so single-threaded microservices remain strictly `CAP_NET | CAP_CLOCK | CAP_DIVERGE`; multi-threaded background writers connect via an optional external `eventfd` wakeup handle.

</details>

## License

Dual-licensed under either the [MIT License](./LICENSE-MIT) or the [Apache License, Version 2.0](./LICENSE-APACHE), at your option.
