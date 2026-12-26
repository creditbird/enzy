# Changelog

All notable changes to **Enzy** will be documented in this file.

## [Unreleased] — 0.1.0-dev

### Added
- `enzy gen` (`src/cli/`, built by `./scripts/build.sh cli`): reads the application's `.rul` files and writes `enzy_entry.gen.rul` with the main loop, the router (static segments before `:param`, 404, 405 with `Allow`, `HEAD`, `OPTIONS`), authentication, scopes, rate limits and the start-up, idle, wakeup, idempotency and audit hooks. Sample application in `examples/orders/`, tests in `tests/gen/`. Request body validation (`@body`) is not implemented yet.
- `enzy_reactor` (`src/reactor/enzy_reactor.rul`, `cap NET|CLOCK|DIVERGE`): pull-based single-threaded epoll server with 448 keep-alive connections, 128 request slots (126 general + 2 reserved for `/health` and `/ready`), non-blocking write backpressure, defer/resume, eventfd wakeup, and FD-watermark pausing, with socket tests in `tests/reactor/` and `tests/support/gate_app.rul`.
- `enzy_auth`: API keys, HS256 tokens with scopes, secret rotation and sliding-window rate limits.
- Initial pure-Rul repository scaffold, `CAP_NONE` core version module (`src/core/version.rul`), `Tier 0 == Native AOT` differential test harness (`tests/version_test.rul`), and reproducible verification script (`scripts/build.sh`).
- `enzy_wire` (`src/wire/enzy_wire.rul`, `cap 0x0`): incremental HTTP/1.1 request parser and response writer with tests in `tests/wire/`, and the runtime interface in `docs/INTERFACE.md`; default connection slots changed from 256 to 128.
