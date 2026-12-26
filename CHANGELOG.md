# Changelog

All notable changes to **Enzy** will be documented in this file.

## [Unreleased] — 0.1.0-dev

### Added
- `enzy_auth`: API keys, HS256 tokens with scopes, secret rotation and sliding-window rate limits.
- Initial pure-Rul repository scaffold, `CAP_NONE` core version module (`src/core/version.rul`), `Tier 0 == Native AOT` differential test harness (`tests/version_test.rul`), and reproducible verification script (`scripts/build.sh`).
- `enzy_wire` (`src/wire/enzy_wire.rul`, `cap 0x0`): incremental HTTP/1.1 request parser and response writer with tests in `tests/wire/`, and the runtime interface in `docs/INTERFACE.md`; default connection slots changed from 256 to 128.
