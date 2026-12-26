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
3. Run the verification suite before opening a Pull Request (CI runs the same commands):
   ```bash
   ./scripts/build.sh check       # static verification of every .rul module
   ./scripts/build.sh budget      # <= 5 `export region` in src/wire, src/auth, src/reactor; no Rust files
   ./scripts/build.sh deps        # once: pinned rul stdlib and rul-ext sources, into build/deps
   ./scripts/build.sh test-core   # every tests/**/*_test.rul, plain and --optimize
   ```

### Writing a test

`test-core` finds every `tests/**/*_test.rul` automatically; there is no list to update.

- The **first line** of the test file must be `# link: <files>`: the files to link, relative to the repository root, separated by spaces, libraries first. The test file itself is always linked last; listing it is optional.
  ```
  # link: src/core/version.rul
  ```
- A library module is written `${RUL_STDLIB}/sha256.rul` or `${RUL_EXT}/openapi/openapi.rul`. `./scripts/build.sh deps` fetches both at the pinned versions; set `RUL_STDLIB` or `RUL_EXT` to use your own copy.
- A test passes by returning `0` and fails by trapping (for example `Div 1 0`). A test passes only if `rul run` prints `Output_i64=0 `.
- Each test runs twice: linked normally, then linked with `rul link --optimize`. Both must pass.
- Up to 4 tests run at the same time. A test that uses `enzy.buf` costs about 200 MB and 0.5 s, so put several cases in one file.
- A missing `# link:` line, a link error or a wrong result fails the run. The failing test's name and log are printed.
- Logs and build files are written under `build/` (ignored by git).
- Python is allowed only for test tooling under `tests/`, never in `src/`. If tests are written by a script, name it `generate.py` and give it a `--check` flag that fails when a file is stale; `test-core` runs it.

## License

Unless you explicitly state otherwise, any contribution intentionally submitted for inclusion in Enzy (as defined in the Apache-2.0 license) shall be dual-licensed under both the [MIT License](LICENSE-MIT) and the [Apache License, Version 2.0](LICENSE-APACHE), without any additional terms or conditions.
