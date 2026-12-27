# Typed SQL (`enzy sql`, v0.1)

`enzy sql` reads a schema file and a query file, verifies every statement offline without opening a database, and writes a pure-Rul module exporting typed functions for SQLite or PostgreSQL.

## Command line

```sh
enzy sql --engine sqlite|postgres \
         --schema schema.sql \
         --queries queries.sql \
         --out db_queries.gen.rul \
         [--buf REGION[:LEN]]
```

| Option | Meaning |
|---|---|
| `--engine` | Target engine: `sqlite` or `postgres`. |
| `--schema` | Path to the SQL schema file (up to 900,000 bytes). |
| `--queries` | Path to the annotated queries file (up to 900,000 bytes). |
| `--out` | Output `.rul` module path. On any error, no partial file is left behind. |
| `--buf` | Optional application `u8` region name and length (`1..268435456` bytes, no leading zeros) for text spans. Defaults to `enzy.buf:204472320`. |

Exit codes:

- `0` — verified and generated successfully.
- `1` — I/O failure or SQL/schema error (`file:line: message` on stderr).
- `2` — invalid command-line arguments.

Output is deterministic byte-for-byte across runs and input paths: generated files contain no timestamps and no file paths.

### Embedding in the `enzy` CLI

`src/cli/enzy_sql.rul` (`cap STDIO|FS_READ|FS_WRITE|DIVERGE`, `0x138`, 3 regions) exports `enzy_sql::run(first: i64) -> i64`, where `first` is the `SysArgv` index of the first argument after `sql`, and returns the exit code (`0`, `1`, or `2`).

It is wired directly into the unified `build/enzy` binary (`./scripts/build.sh cli`, 11/64 CLI regions, zero FFI) and invoked as `enzy sql ...`. `tests/sql/enzy_sql_main.rul` remains available as a standalone wrapper for offline testing (`./scripts/build.sh test-core`) when `rul-ext` is not present.

## Query headers

Each query in `queries.sql` begins with a single-line header comment:

```sql
-- name: GetAuthor :one
SELECT id, name, bio, active FROM authors WHERE id = $1;
```

Modes:

- `:one` — expects result columns; returns `1` when a row is present (taking the first row if multiple match, like `sqlc`), `0` when no row matches, or a negative error code.
- `:many` — expects result columns; materializes all matching rows into memory and returns the row count (`>= 0`), or a negative error code.
- `:exec` — forbids result columns; returns the affected row count (`>= 0`), or a negative error code.

Query names must be unique and must not contain `_next`, `_get_`, `_set_`, `_setnull_`, or `_isnull_`.

## Supported SQL in v0.1

`enzy sql` never guesses. Any statement, type, expression, or parameter whose meaning or type cannot be proven is rejected at build time with `file:line: message`. Ambiguous parameters require an explicit `CAST($n AS type)`.

### Schema (`schema.sql`)

- `CREATE TABLE [IF NOT EXISTS] name (...)`
  - Column constraints: `NOT NULL`, `NULL`, `PRIMARY KEY`, `UNIQUE`, `DEFAULT <literal>`, `REFERENCES table [(cols)] [ON DELETE|UPDATE CASCADE|RESTRICT|SET NULL|SET DEFAULT|NO ACTION]`, `CHECK (<bool expr>)`, optional `CONSTRAINT name`.
  - Table constraints: `PRIMARY KEY (...)`, `UNIQUE (...)`, `FOREIGN KEY (...) REFERENCES ...`, `CHECK (...)`.
- `ALTER TABLE name ADD [COLUMN] ...` (supported for the last declared or altered table).
- `CREATE [UNIQUE] INDEX [IF NOT EXISTS] name ON table (col [ASC|DESC], ...)` — checks that the table and columns exist; partial indexes (`WHERE ...`) are rejected.
- All other DDL statements (such as `DROP TABLE`, `CREATE VIEW`, triggers) are rejected.

### Queries (`queries.sql`)

- `SELECT` (must include `FROM`; `DISTINCT`, `ALL`, subqueries, CTEs, window functions, and comma joins are rejected):
  - `INNER JOIN` (or `JOIN`) and `LEFT [OUTER] JOIN ... ON <bool expr>`.
  - `WHERE`, `GROUP BY`, `HAVING`.
  - `ORDER BY <pos | alias | expr> [ASC|DESC] [NULLS FIRST|LAST]` (parameters are not allowed in `ORDER BY`).
  - `LIMIT <int | $n>` and `OFFSET <int | $n>` (SQLite requires `LIMIT` before `OFFSET`).
  - Aggregate functions: `count(*)`, `count(expr)`, `sum(expr)`, `min(expr)`, `max(expr)`, `avg(expr)`.
  - `*` and `table.*` expansion (SQLite rejects `table.*` in `RETURNING`).
  - Non-column output expressions require an alias (`AS name`).
- `INSERT INTO table (col, ...) VALUES (...), ...`
  - Explicit column list required; omitting a `NOT NULL` column without a `DEFAULT` is an error.
  - Optional `ON CONFLICT [(cols)] DO NOTHING` or `ON CONFLICT (cols) DO UPDATE SET ... [WHERE ...]` (conflict columns must match a `PRIMARY KEY` or `UNIQUE` constraint; `excluded.col` is available in `DO UPDATE`).
  - Optional `RETURNING ...`.
- `UPDATE table SET col = expr, ... [WHERE ...] [RETURNING ...]`.
- `DELETE FROM table [WHERE ...] [RETURNING ...]`.
- Expressions:
  - Parameters `$1`, `$2`, ... numbered densely from `$1` without gaps. Values are always bound via driver parameters, never interpolated into SQL text.
  - Boolean logic: `AND`, `OR`, `NOT`, `IS [NOT] NULL`.
  - Comparisons: `=`, `<>`, `!=`, `<`, `<=`, `>`, `>=`, `LIKE`, `BETWEEN ... AND ...`, `IN (...)`.
  - Arithmetic & concatenation: `+`, `-`, `*`, `/`, `%`, unary `-`, `||`.
  - Casts: `CAST(expr AS type)` (both engines) and `expr::type` (PostgreSQL only; SQLite requires `CAST(expr AS type)`).

### Type mapping

| SQL types | Rul type | Notes |
|---|---|---|
| `smallint`/`int2`, `integer`/`int`/`int4`, `bigint`/`int8`, `smallserial`/`serial`/`bigserial` | `i64` | `*serial` is PostgreSQL-only (SQLite rejects it; use `INTEGER PRIMARY KEY`). |
| `boolean`, `bool` | `i64` | `0` (false) or `1` (true). |
| `real`/`float4`, `double precision`/`float8` | `f64` | IEEE-754 double. |
| `text`, `varchar`, `char`, `character [varying]` | text span | Packed `(offset << 32) \| length` in the buffer region. |
| `uuid`, `json`, `jsonb`, `date`, `time`, `timestamp [with\|without time zone]`, `timestamptz` | text span | Passed and returned as text spans. |
| `numeric`, `decimal` | text span | PostgreSQL-only; kept as text so precision is never lost. SQLite rejects them (declare `TEXT`). |

### Engine differences handled automatically

- **SQLite placeholders:** `$n` in `queries.sql` is rewritten to `?n` in the generated SQLite module so repeated or out-of-order placeholders keep their explicit index.
- **SQLite dynamic typing:** SQLite does not enforce column types. `enzy_sql_rt_sqlite.rul` inspects `sqlite3_column_type` on every cell and returns `-7` (`E_TYPE`) on a mismatch instead of silently returning `0`.
- **SQLite `PRIMARY KEY` nullability:** In SQLite, only a single-column `INTEGER PRIMARY KEY` is implicitly `NOT NULL`. A `TEXT PRIMARY KEY` (or `BIGINT PRIMARY KEY`) without `NOT NULL` can store `NULL`, so `enzy sql` marks it nullable and emits `_isnull_<col>()` for SQLite.

## Generated Rul API

All generated functions are exported under the `db::` namespace.

### Parameters

Rul functions take at most 4 arguments:

- **Direct form** (0–4 parameters, none nullable): call `db::Name(p1, ...)` directly.
- **Setter form** (>4 parameters or any nullable parameter): call `db::Name_set_<param>(value)` (or `db::Name_setnull_<param>()` for nullable parameters) for every parameter, then call `db::Name()`.
  - Every required parameter must be set before each call; omitting one returns `-2` (`E_PARAM`). Stale values from a previous call are cleared after execution and are never reused.

Text parameters are passed as a non-negative `i64` span `(offset << 32) | length` into the configured application buffer (`enzy.buf` by default).

### Reading rows and columns

- `:one`: if `db::Name(...) == 1`, the row is immediately active and ready to read.
- `:many`: if `db::Name(...) >= 0`, advance through rows with `while db::Name_next() == 1`.
- Numeric/boolean columns: `db::Name_get_<col>()` returns `i64` or `f64`.
- Text columns:
  - `db::Name_get_<col>_len()` returns the byte length (or `< 0` on error).
  - `db::Name_get_<col>_copy(pos)` copies the bytes into the application buffer at `pos` and returns the byte length (or `< 0` on error).
- Nullable columns (including columns from `LEFT JOIN`): `db::Name_isnull_<col>()` returns `1` if `NULL`, `0` if non-`NULL`, or `-8` if no row is active.

Executing any query replaces the active buffered result of any previous query; on a superseded query, `_next()`, `_get_<col>_len()`, `_get_<col>_copy(pos)`, and `_isnull_<col>()` return `-8` (`E_NO_ROW`), while numeric/boolean `_get_<col>()` getters return `0` (for `i64`) or `0.0` (for `f64`).

### Memory, locking, and limits

| Limit | Value |
|---|---|
| Queries per module | 64 (SQLite), 256 (PostgreSQL) |
| Parameters per query | 32 |
| Result columns per query | 64 |
| Tables per schema / columns per table | 128 tables, 64 columns per table (2,048 total) |
| Runtime regions | 1 (`dbrt.st`); generated query module allocates 0 regions |

`dbrt.st` defaults to 262,144 `i64` words (~2 MiB) and can be sized up to 8,388,608 words (64 MiB) by calling `dbrt::init(words)` before the first query.

Both runtimes materialize the entire result set into `dbrt.st` before returning:

- On SQLite, `sqlite3_reset` and `sqlite3_clear_bindings` always run before the query function returns, so no read lock is held even if the application abandons a `:many` result midway.
- If a result exceeds `dbrt.st`, the call fails with `-3` (`E_BIG`) rather than truncating rows or values.

## Runtime error codes

Negative return values from `db::Name(...)`, `db::Name_next()`, `_len()`, `_copy()`, and `_isnull_()` share one error table across SQLite and PostgreSQL:

| Code | Name | Meaning |
|---|---|---|
| `-1` | `E_ARG` | Invalid argument (negative or out-of-bounds span/copy position, or driver argument error). |
| `-2` | `E_PARAM` | One or more required parameters were not set before calling a setter-style query. |
| `-3` | `E_BIG` | Result set, text cell, or text parameter exceeded `dbrt.st` or driver buffer capacity (never truncated). |
| `-4` | `E_DB` | Database error (constraint violation, SQL error, PostgreSQL `ErrorResponse`, or rolled-back commit). Call `dbrt::dbcode()` for the underlying SQLite or `pg` status code. |
| `-5` | `E_NOT_SENT` | Connection not open/ready, or transport failure before any query byte left the client (safe to reconnect and retry). |
| `-6` | `E_UNKNOWN` | Outcome unknown (for example, PostgreSQL connection lost or deadline expired after sending the query). Do not blindly retry non-idempotent writes. |
| `-7` | `E_TYPE` | Runtime type or nullability mismatch (unexpected `NULL` in a non-null column, or wrong SQLite storage class). |
| `-8` | `E_NO_ROW` | No active row for this query (before first `_next()`, past the last row, or superseded by another query). |

Call `dbrt::dbcode()` to retrieve the last engine-specific status code (the SQLite `SQLITE_*` result code or the `pg` `ERR_*` code; on PostgreSQL, `pg::cause()`, `pg::sqlstate()`, and `pg::message()` provide further detail).

## Reactor blocking and query deadlines

> **Important:** In v0.1, all database calls (`enzy_sql_rt_sqlite.rul` and `enzy_sql_rt_pg.rul`) are **synchronous** and **block the Enzy reactor event loop** while waiting for disk I/O, locks, network round trips, or query execution. While a query is in flight, the reactor cannot accept connections or flush responses on other slots.

Always configure strict bounds so a slow query or lock contention cannot stall the event loop:

### PostgreSQL

1. **Client & server deadline (`pg::config`):** Call `pg::config(connect_ms, query_ms)` after `pg::init` and before `pg::connect` (defaults are 3,000 ms connect and 10,000 ms query; lower `query_ms`, e.g. 500–2,000 ms, for latency-sensitive HTTP handlers). On connect, `pg` sets PostgreSQL's `statement_timeout = query_ms` and applies a client socket deadline of `query_ms + 500` ms. Normal server-side timeouts therefore return `-4` (`E_DB`, `pg::cause() == 8`, SQLSTATE `57014`) and keep the connection open; `-6` (`E_UNKNOWN`, `pg::cause() == 3`, closing the connection) occurs when the server stays silent past the client deadline.
2. **Lock timeout:** Set `SET lock_timeout = '200ms';` (via `pg::simple` + `pg::run_simple`, or on the database role) so blocked writes fail fast with `-4` (`E_DB`) instead of waiting for the full `statement_timeout`.

### SQLite

1. **WAL mode and short busy timeout:** Call `sqlitx::wal_enable()` and `sqlitx::busy_timeout(ms)` (for example, 50–200 ms) right after `sqlitx::open`. WAL lets concurrent readers proceed without blocking on a writer, and a short busy timeout prevents lock waits from stalling the HTTP loop.
2. **Bound query work and result size:** SQLite has no per-statement network timeout in `sqlite_stmt.rul`. Index every lookup predicate, always add `LIMIT` to `:many` queries, and size `dbrt::init(words)` to the maximum result payload a single request may buffer so unexpectedly large scans fail fast with `-3` (`E_BIG`).

### Operational guidance

Keep transactions short (never hold a transaction open across network I/O or deferred responses), run multiple worker processes when handling concurrent slow queries, and move heavy reporting or batch jobs out of the HTTP reactor process.

## Linking and testing

Link the generated module after its driver and runtime:

- **SQLite:** `<app_buf_provider> ${RUL_STDLIB}/sqlite_stmt.rul src/sql/enzy_sql_rt_sqlite.rul db_queries.gen.rul <app.rul>`
- **PostgreSQL:** `<app_buf_provider> ${RUL_EXT}/pg/pg.rul ${RUL_EXT}/pg/pg_net.rul src/sql/enzy_sql_rt_pg.rul db_queries.gen.rul <app.rul>` (or `pg_tls.rul` + `${RUL_STDLIB}/tls.rul` for TLS)

Verification suites:

- **Offline analyzer tests (no database required):** run as part of `./scripts/build.sh test-core` (links and builds `enzy-sql` in both plain and `--optimize` modes and runs `tests/sql/check_cli.py`).
- **Real database round-trip, lock-release, and `:one` latency benchmark:** run `./scripts/test-sql-db.sh` (requires `ENZY_PG_CONTAINER` pointing to a disposable PostgreSQL 18 container and `RUL_EXT` containing the `pg` package).
- **Random statement cross-check against real databases:** run `python3 tests/sql/crosscheck.py <enzy-sql-bin> sqlite|postgres 300`.
