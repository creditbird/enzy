# Contributing to Enzy

Thank you for your interest in contributing to **Enzy**!

Enzy is a compile-time wired web framework and offline typed SQL engine written in **100% pure [Rul](https://github.com/rul-lang/rul)** (`.rul` / `.rl`, v1.3.3+). Every contribution must keep linked services compact, statically verified, and predictable under load.

## Where to Start

- **Questions & Ideas**: Start a thread in [GitHub Discussions](https://github.com/creditbird/enzy/discussions).
- **Bug Reports**: Use the [Bug Report](https://github.com/creditbird/enzy/issues/new?template=bug_report.yml) form with reproduction steps and `rul --version` output.
- **Feature Requests**: Use the [Feature Request](https://github.com/creditbird/enzy/issues/new?template=feature_request.yml) form.
- **Security Issues**: Do **not** open a public issue. Follow [SECURITY.md](SECURITY.md) to report privately.

## Engineering Invariants

1. **100% Pure Rul (`.rul` / `.rl`)**: Do not add Rust (`.rs` / `Cargo.toml`) or other compiled language runtime dependencies to `src/`.
2. **Strict Runtime Region Budget (`<= 5` framework regions)**: Enzy's runtime modules (`wire`, `reactor`, `auth`) must collectively consume at most `5` of Rul's `64` total program region slots so large multi-module applications keep ample headroom.
3. **Least-Privilege Capability Isolation**: Pure protocol parsers, route matchers, JSON/SQL validators, and authentication primitives must compile under `cap 0x0` (`CAP_NONE`) with explicit `LoopBound` proofs. The pull-based `epoll` reactor carries only `CAP_NET | CAP_CLOCK | CAP_DIVERGE` without forcing `CAP_TASK` on single-threaded services.
4. **Pull-Based Control Flow & Non-Blocking Backpressure**: Applications own the outer event loop (`next_event` / `queue_response`), avoiding cross-module callback region-contract violations (`RUL-E078`), while socket writes use non-blocking `EPOLLOUT` backpressure, reserved `/health` slots, and virtual-FD watermark throttling.
5. **Bit-Exact Differential Parity**: Every `CAP_NONE` module change must include assertions passing `Tier 0 == Native AOT` via `./scripts/build.sh test-core`.

## Local Development Workflow

1. Fork and clone the repository:
   ```bash
   git clone https://github.com/<your-username>/enzy.git
   cd enzy
   ```
2. Create a feature or fix branch:
   ```bash
   git checkout -b feat/your-change
   ```
3. Run the verification suite before opening a Pull Request:
   ```bash
   ./scripts/build.sh check
   ./scripts/build.sh test-core
   ```

## License

Unless you explicitly state otherwise, any contribution intentionally submitted for inclusion in Enzy (as defined in the Apache-2.0 license) shall be dual-licensed under both the [MIT License](LICENSE-MIT) and the [Apache License, Version 2.0](LICENSE-APACHE), without any additional terms or conditions.
