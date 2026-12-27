# Changelog

All notable changes to **Enzy** will be documented in this file.

## [0.1.1] — 2026-12-27

### Added
- `enzy_reactor::drain()` for graceful server shutdown: stops accepting new connections, closes idle keep-alive connections immediately, and forces `Connection: close` without further pipelining on all in-flight requests and responses. Answered connections close when the client does or after 1 s, so a client that has already sent more still gets its whole answer.
- `enzy_reactor::stat(8)` returning the total number of active request slots (`ST_RECV`, `ST_QUEUED`, `ST_APP`, `ST_DEFER`, `ST_SEND`), plus the connections that are still closing after `drain()`.

## [0.1.0] — 2026-12-27

### Added
- Wired `enzy sql` into the unified `enzy` CLI (`src/cli/enzy_cli.rul`, `enzy <gen|build|sql>`, 11/64 regions, `cap 0x138`, zero FFI) with unified E2E tests (`tests/gen/cli_sql.py`, `scripts/test-sql-db.sh`) and aligned v0.1.0 documentation (`docs/CLI.md`, `docs/SQL.md`, `README.md`, `README.vi.md`).
- `enzy gen` OpenAPI 3.1.0 + Scalar docs output (`openapi.json` and `docs.html` via `rul-ext/openapi`, optional `--title`, `--version`, `--spec-url`), `enzy build` subcommand (`src/cli/enzy_build.rul`, wired into `src/cli/enzy_cli.rul`) with link-time checks, topological module ordering, and deterministic `build.sh` generation supporting plain and `--optimize` builds, end-to-end tests in `tests/gen/openapi_build.py`, and CLI documentation in `docs/CLI.md`.
- `enzy sql` (`src/cli/enzy_sql.rul`, `src/sql/enzy_sql_rt_{sqlite,pg}.rul`, `docs/SQL.md`): offline schema-checked SQL analyzer and pure-Rul typed query generator (`:one`, `:many`, `:exec`) for SQLite and PostgreSQL, with offline tests in `test-core` and real-database verification in `scripts/test-sql-db.sh`.
- `enzy gen` `@schema` and `@body` validation (`enzy_schema.gen.rul`): parses `rul-ext/openapi`-compatible `# @schema Name { ... }` and `# @body Name` annotations, generates `stdlib/json_tape`-backed request body validation (`415` Content-Type, `400` malformed/non-object JSON, `422` missing required fields or wrong types) and typed field readers, adds the 4 `json_tape` regions only when an app uses `@body`, updates `examples/orders/` `POST /orders`, and adds a 2,500-case random JSON differential test (`tests/gen/schema.py`).
- `enzy gen` (`src/cli/`, built by `./scripts/build.sh cli`): reads the application's `.rul` files and writes `enzy_entry.gen.rul` with the main loop, the router (static segments before `:param`, 404, 405 with `Allow`, `HEAD`, `OPTIONS`), authentication, scopes, rate limits and the start-up, idle, wakeup, idempotency and audit hooks. Sample application in `examples/orders/`, tests in `tests/gen/`.
- `enzy_reactor` (`src/reactor/enzy_reactor.rul`, `cap NET|CLOCK|DIVERGE`): pull-based single-threaded epoll server with 448 keep-alive connections, 128 request slots (126 general + 2 reserved for `/health` and `/ready`), non-blocking write backpressure, defer/resume, eventfd wakeup, and FD-watermark pausing, with socket tests in `tests/reactor/` and `tests/support/gate_app.rul`.
- `enzy_auth`: API keys, HS256 tokens with scopes, secret rotation and sliding-window rate limits.
- Initial pure-Rul repository scaffold, `CAP_NONE` core version module (`src/core/version.rul`), `Tier 0 == Native AOT` differential test harness (`tests/version_test.rul`), and reproducible verification script (`scripts/build.sh`).
- `enzy_wire` (`src/wire/enzy_wire.rul`, `cap 0x0`): incremental HTTP/1.1 request parser and response writer with tests in `tests/wire/`, and the runtime interface in `docs/INTERFACE.md`; default connection slots changed from 256 to 128.

### Fixed
- `enzy sql -h` and `enzy sql --help` now print usage to stdout and exit `0`, matching `enzy`, `enzy gen`, `enzy build`, and `docs/CLI.md`.
