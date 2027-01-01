# `enzy` CLI Reference

`enzy` is a 100% pure-Rul command-line tool (`11/64` regions, `cap 0x138`: `FS_READ|FS_WRITE|STDIO|DIVERGE`, zero FFI) that generates the application entry point, JSON request-body validator, OpenAPI 3.1.0 specification, Scalar documentation page, deterministic build script, and offline schema-checked typed SQL query modules.

Because Rul libraries cannot call back into application functions that touch regions unknown to the library (`RUL-E078`), `enzy gen` inspects your application modules as text and generates `enzy_entry.gen.rul`, which owns the pull event loop and declares the exact region set of every handler and hook.

## Building the CLI

```bash
./scripts/build.sh deps   # fetch pinned rul stdlib and rul-ext (skipped if RUL_STDLIB / RUL_EXT are set)
./scripts/build.sh cli    # links rul-ext/openapi + src/cli/*.rul into build/enzy
```

## Subcommands

```text
enzy <gen|build|sql> [options] ...
enzy -h | --help
```

`enzy gen` and `enzy build` take an explicit list of `.rul` files as positional arguments (Rul does not enumerate directories or spawn child processes). `enzy sql` takes `--engine`, `--schema`, `--queries`, and `--out`.

### `enzy gen`

```text
enzy gen [--listen IPV4:PORT] [--out DIR] [--reuseport] [--title TEXT] [--version TEXT] [--spec-url URL] FILE.rul...
```

Reads the listed application modules, validates all annotations and module declarations, and writes:

| File | When written | Contents |
|---|---|---|
| `enzy_entry.gen.rul` | Always | Generated `app::main` entry module: startup, pull event loop, router, auth/scope/rate-limit enforcement, body validation calls, hooks, and handler region effects. |
| `enzy_schema.gen.rul` | When any `# @schema` is declared | `cap 0x0` request-body validator and typed field accessors over `stdlib/json_tape`. |
| `openapi.json` | Always | OpenAPI 3.1.0 specification produced via `rul-ext/openapi`. |
| `docs.html` | Always | Self-contained HTML5 Scalar API Reference page produced via `rul-ext/openapi`. |

### `enzy build`

```text
enzy build [--listen IPV4:PORT] [--out DIR] [--bin NAME] [--optimize] [--reuseport] [--title TEXT] [--version TEXT] [--spec-url URL] FILE.rul...
```

Runs all `enzy gen` analysis, performs additional link-time checks across the application modules, writes the same generated outputs as `enzy gen`, and writes an executable `build.sh` (mode `0755`) containing the exact `rul link` and `rul build` commands in topological dependency order.

### `enzy sql`

```text
enzy sql --engine sqlite|postgres --schema schema.sql --queries queries.sql --out db_queries.gen.rul [--buf REGION[:LEN]]
```

Verifies every statement in `queries.sql` offline against `schema.sql` without opening a database and emits a pure-Rul module exporting typed `db::*` query functions (`:one`, `:many`, `:exec`) for SQLite (`stdlib/sqlite_stmt`) or PostgreSQL (`rul-ext/pg`). Generated query modules allocate `0` regions and share `1` runtime region (`dbrt.st`). See [`docs/SQL.md`](./SQL.md) for SQL grammar, type mapping, generated API, error codes, and reactor deadline guidance.

### Flags (`gen` and `build`)

| Flag | Commands | Default | Meaning |
|---|---|---|---|
| `--listen IPV4:PORT` | `gen`, `build` | `127.0.0.1:8080` | Bind address baked directly into `enzy_entry.gen.rul` (so the server needs no `STDIO` capability). Strictly unsigned decimal octets (`0..255`, no leading zeros except `0`) and port (`1..65535`). |
| `--out DIR` | `gen`, `build` | current directory | Destination directory for generated files. Must already exist. |
| `--title TEXT` | `gen`, `build` | `Enzy API` | Sets `info.title` in `openapi.json` and `<title>` in `docs.html`. Must be non-empty and contain no line breaks. |
| `--version TEXT` | `gen`, `build` | `0.1.0` | Sets `info.version` in `openapi.json`. Must be non-empty and contain no line breaks. |
| `--spec-url URL` | `gen`, `build` | `/openapi.json` | URL embedded in `docs.html` (`data-url`) for Scalar to fetch the spec. Accepted prefixes: `/`, `./`, `../`, `http://`, `https://`. Unsafe schemes (`javascript:`, `data:`, `vbscript:`, `//`, `\`, empty or space-led values) are rejected with exit code `2`. |
| `--bin NAME` | `build` | `app` | Default output binary name in `build.sh`. `1..128` bytes of `[A-Za-z0-9._-]`; must not start with `-` and must not be `.` or `..`. |
| `--optimize` | `build` | off (plain) | Makes `--optimize` the default mode in `build.sh`. |
| `--reuseport` | `gen`, `build` | off | Emits `enzy_reactor::config(7, 1)` before `enzy_reactor::listen` in `enzy_entry.gen.rul` so multiple worker processes can share one listening port via `SO_REUSEPORT`. |
| `-h`, `--help` | all | — | Prints usage to stdout and exits `0`. |

Each flag may appear at most once. Passing `--bin` or `--optimize` to `enzy gen` is a usage error (exit `2`).

## Annotations

Annotations live in `#` comment lines immediately preceding the target `Func module::name` (except `# @schema`, which is top-level). Plain `#` comments are ignored. Unknown `# @...` directives are build errors.

### `# @route`

```text
# @route <METHOD> <PATH>
```

- **Methods**: `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`.
- **Path**: must start with `/`, at most 16 segments, no empty segments (`//` or trailing `/` other than `/`).
  - Static segments reject control characters, non-ASCII bytes, spaces, and `" # % * : ? \ { }`.
  - Parameter segments start with `:` followed by `[A-Za-z_][A-Za-z0-9_]*`. Parameter names must be unique within a route.
- **Matching & status codes**:
  - Static segments take precedence over `:param` from left to right, backtracking correctly when a deeper static branch does not match.
  - Duplicate `(method, path-shape)` declarations are a build error.
  - No path match returns `404`.
  - Path matches but method does not returns `405` with an `Allow` header.
  - `HEAD` automatically uses the `GET` handler if no explicit `HEAD` route is declared.
  - `OPTIONS` automatically returns `204` with an `Allow` header if no explicit `OPTIONS` route is declared.

### `# @auth`

```text
# @auth scheme="none"
# @auth scheme="api_key" scope="orders.read orders.write" rate_limit="60/m" idempotent=true audit=true
# @auth scheme="bearer"
# @auth scheme="hmac" rate_limit="600/m tenant"
```

Every `# @route` **must** carry an `# @auth` line; omitting it is a build error so routes cannot become public by accident. Public routes must explicitly specify `scheme="none"`.

| Attribute | Values | Rules |
|---|---|---|
| `scheme` (required) | `"none"`, `"api_key"`, `"bearer"`, `"hmac"` | `api_key` checks `X-API-Key`; `bearer` checks `Authorization` as a static key; `hmac` checks `Authorization` as an HS256 JWT. |
| `scope` | space-separated names (`1..128` bytes each) | All listed scopes must be present (`403` otherwise). Forbidden when `scheme="none"`. Up to 63 distinct scopes per app. |
| `rate_limit` | `"N/s"`, `"N/m"`, `"N/h"` or `"N/s\|m\|h tenant"` | `N` in `1..1000000`. Counts per credential by default, or per tenant with `tenant`. Exceeding returns `429` with `Retry-After`. Forbidden when `scheme="none"`. |
| `idempotent` | `true` or `false` | Requires both `# @idempotency_begin` and `# @idempotency_end` hooks; missing either is a build error. |
| `audit` | `true` or `false` | Requires an `# @audit` hook; missing it is a build error. |

Duplicate or unknown attributes and unclosed quotes are build errors.

### `# @schema`

Uses the exact schema grammar of `rul-ext/openapi`. May be single-line or multi-line inside `#` comments, with fields separated by commas or newlines:

```text
# @schema OrderItem {
#   sku: string "Product SKU"
#   qty: integer
# }
# @schema CreateOrder {
#   customer: string "Customer display name"
#   quantity: integer
#   urgent: boolean?
#   items: array<OrderItem>?
# }
```

- **Supported types**: `string`, `integer`, `number`, `boolean`, `uuid`, `date`, `date-time`, `decimal`, `object`, `array<T>` (primitive or named schema; nested `array<array<...>>` is rejected), or another named schema `Name` (resolved across files in topological order; cyclic references are rejected).
- **Optional fields**: append `?` to the type (`urgent: boolean?`). Fields without `?` are required.
- **Descriptions**: optional double-quoted string after the type (`\"` and `\\` escapes supported); preserved in `openapi.json`.
- **Field names**: `[A-Za-z_][A-Za-z0-9_.-]*`. Characters `-` and `.` are normalized to `_` in generated `enzy_schema` function names; collisions within or across schemas are build errors.
- **Name lengths**: schema names are capped at 106 bytes (`enzy_schema::validate_<Name>`) and combined `len(Schema) + len(Field)` is capped at 110 bytes (`enzy_schema::get_<Schema>_<Field>` / `has_<Schema>_<Field>`) so all generated exports fit within Rul's 128-byte export symbol limit.

### `# @body`

```text
# @route POST /orders
# @auth scheme="api_key" scope="orders.write"
# @body CreateOrder
```

Attaches JSON request-body validation for `SchemaName` to a route. Disallowed on `GET`, `HEAD`, and `OPTIONS`.

- In v0.1, validation runs on `stdlib/json_tape` and checks required field presence and JSON value types (`string`/`uuid`/`date`/`date-time`/`decimal` as JSON string with valid UTF-8/surrogate unescaping, `integer` as exact signed 64-bit integer, `number` as JSON number, `boolean` as `true`/`false`, `object` as JSON object, `array<T>` recursively, and nested schema references).
- Rejection statuses:
  - `415`: missing, duplicate, or non-`application/json` `Content-Type` (matched case-insensitively before any `;` parameter).
  - `400`: empty body, body > 512 KiB, malformed JSON, or non-object JSON root.
  - `422`: missing required field or invalid field type.
- Generated `enzy_schema.gen.rul` exports:
  - `enzy_schema::init()`
  - `enzy_schema::validate_<Schema>(obj_idx)` and `enzy_schema::check_<Schema>(ctx)`
  - `enzy_schema::has_<Schema>_<field>(obj_idx)` -> `1` or `0`
  - `enzy_schema::get_<Schema>_<field>(obj_idx)` -> typed value (`i64` for `integer`, `0`/`1`/`-1` for `boolean`, span in `json.out` for string types, raw span in `json.src` for `number`, tape node index for `object`/schema/`array`)
  - Helpers: `arr_len`, `arr_get`, `int_val`, `bool_val`, `raw_span`, `str_at`, `write_str`, `write_num`.
- **String buffer and `defer` lifetime**: string getters (`enzy_schema::get_<Schema>_<field>`) share a single scratch buffer starting at `G_UNESC_BASE` inside `json.out` (right after the static schema field-key table, which occupies at most 64 KiB). Calling a second string getter overwrites the bytes returned by the first. In addition, the `json.*` regions (`json.src`, `json.tape`, `json.stack`, `json.out`) are only valid for the current request and are **not** preserved across `enzy_reactor::defer(ctx)`. When a handler needs multiple strings simultaneously or across `defer`, read and consume each string sequentially, unescape into separate offsets via `enzy_schema::str_at(idx, dst)` (with `dst >= 65536`), or copy the bytes into an application-owned region.
- **Region footprint**: when no route uses `# @body` and no module imports `enzy_schema::*`, `enzy_entry.gen.rul` does not import `enzy_schema::*` or the 4 `json_tape` regions (`json.src`, `json.tape`, `json.stack`, `json.out`), keeping the runtime at 5 regions.

## Handlers and Hooks

Every handler and hook must be listed in `export func module::name <id>`, defined as `Func module::name`, carry a matching `func_sig` proof, and keep all declared regions owned (`pre=owned post=owned`). Module names starting with `enzy_` and the entry name `app::main` are reserved.

### Handler Contract

- Signature: `(ctx: i64) -> i64`
- Return value:
  - `0`: handler wrote the response; `enzy_entry` calls `enzy_reactor::queue_response(ctx)`.
  - `1`: handler deferred the request via `enzy_reactor::defer(ctx)`; `enzy_entry` does not queue a response.
  - `400..=599`: `enzy_entry` calls `enzy_wire::fail(ctx, code)` and queues the error envelope.
  - Any other value: treated as `500`.

### Lifecycle Hooks

At most one function per hook kind may be declared across the entire application:

| Hook | Signature | When called & contract |
|---|---|---|
| `# @init` | `() -> i64` | Called once at startup after `enzy_wire::init`, `enzy_auth::init`, `enzy_reactor::init` (and `enzy_schema::init` when `@body` or `enzy_schema::*` is used), static string copy, and `enzy_auth::add_scope` for every scope in `@auth`, and **before** `enzy_reactor::listen`. Return `< 0` to abort startup before listening (traps); return `0` for normal startup with no wakeup descriptor; return `> 0` with an eventfd descriptor and `enzy_entry` will call `enzy_reactor::register_wakeup_fd(fd)` **after** `enzy_reactor::listen` succeeds (registering before `listen` returns `-EBADF` / `-9`). |
| `# @idle` | `() -> i64` | Called when `enzy_reactor::next_event()` returns `0`. |
| `# @wakeup` | `() -> i64` | Called when `enzy_reactor::next_event()` returns `-1` (wakeup eventfd fired). |
| `# @idempotency_begin` | `(ctx: i64) -> i64` | Called on `idempotent=true` routes after auth, scope, rate limit, and `@body` checks, before the handler. Return `0` to run the handler, `1` if a replayed response was already written (queues response and skips handler/`@idempotency_end`/`@audit`), or `400..=599` (other values become `500`) to fail. |
| `# @idempotency_end` | `(ctx: i64, result: i64) -> i64` | Called on `idempotent=true` routes after the handler returns, with the handler's return value. |
| `# @audit` | `(ctx: i64, result: i64) -> i64` | Called on `audit=true` routes after the handler (and `@idempotency_end`, if enabled) returns, with the handler's return value. |

## Request Processing Order

For each request `ctx` returned by `enzy_reactor::next_event()`:

1. `enzy_auth::clear()`
2. Route lookup (`404`, `204` + `Allow` for default `OPTIONS`, `405` + `Allow`, or `HEAD` -> `GET`)
3. Authentication (`401`)
4. Scope authorization (`403`)
5. Sliding-window rate limit (`429` + `Retry-After`)
6. `@body` validation (`415` -> `400` -> `422`)
7. `@idempotency_begin` (if `idempotent=true`)
8. Route handler
9. `@idempotency_end` (if `idempotent=true`)
10. `@audit` (if `audit=true`)
11. `enzy_reactor::queue_response(ctx)` (unless the handler returned `1` for `defer`)

The generated main event loop uses an unbounded `Loop` (without `proof=1`) under `CAP_DIVERGE`, so long-running servers can serve more than 1,000,000 turns without tripping the loop-bound trap (exit code 70).

## OpenAPI 3.1.0 & Scalar Output

`enzy gen` and `enzy build` reuse the `rul-ext/openapi` core library (`openapi.rul`, `cap 0x0`) to emit:

- `openapi.json`:
  - `openapi`: `"3.1.0"`
  - `info`: `title` (`--title` or `"Enzy API"`), `version` (`--version` or `"0.1.0"`)
  - `paths`: routes in deterministic canonical order; `:param` segments are normalized to `{param}` and auto-documented as required path parameters. Multiple methods sharing the same path shape merge under one canonical path item.
  - Each operation includes `operationId` (`module::func` -> `module.func`), `summary` (`METHOD /path`), `tags` (module prefix), `description` (scopes, rate limit, idempotent, audited when present), optional `Idempotency-Key` header parameter when `idempotent=true`, `requestBody` referencing `#/components/schemas/<Schema>` when `# @body` is present, standard status responses (`200`, plus `400`/`415`/`422`/`401`/`403`/`429` as applicable), and `security` (`[]` for `scheme="none"`, or `ApiKeyAuth` / `BearerAuth` / `HmacAuth`).
  - `components.schemas`: every `# @schema` in deterministic topological order with field descriptions preserved.
  - `components.securitySchemes`: only the schemes actually used by routes (`ApiKeyAuth` header `X-API-Key`, `BearerAuth` HTTP bearer, `HmacAuth` HTTP bearer `JWT`).
- `docs.html`: HTML5 Scalar API Reference page with pinned `@scalar/api-reference` SRI hash loading `--spec-url` (default `/openapi.json`).

Both files are byte-for-byte deterministic and contain no timestamps or host paths.

## Link Order and `build.sh`

Rul links modules in dependency order (libraries and exporters before importers, entry module last):

1. `src/wire/enzy_wire.rul`
2. `src/auth/enzy_auth.rul`
3. `src/reactor/enzy_reactor.rul`
4. `${RUL_STDLIB}/json_tape.rul` *(only when `@body` or `enzy_schema::*` / `json::*` is used)*
5. `enzy_schema.gen.rul` *(only when `@body` or `enzy_schema::*` is used)*
6. Application `.rul` modules in topological dependency order (exporters of regions and functions before importers)
7. `enzy_entry.gen.rul` (`--entry app::main`)

`enzy build` additionally verifies before writing any file that:

- No input file path is duplicated (ignoring leading `./` prefixes).
- No application module exports a reserved runtime (`enzy.*`) or `json_tape` (`json.*`) region.
- No custom region or exported function is exported by more than one module.
- Every imported non-runtime region is exported by an input module.
- No module imports `enzy_schema::*` without a declared `# @schema`.
- Inter-module region/function dependencies are acyclic (modules are topologically sorted automatically, so shell globs like `examples/orders/*.rul` link in valid order).
- Total linked regions do not exceed Rul's 64-region limit.

The generated `build.sh` uses clean environment overrides (`ENZY_ROOT`, `RUL_STDLIB`, `RUL`) with no hardcoded host paths and supports:

```bash
./out/build.sh                          # build with default mode and --bin name
./out/build.sh --optimize               # link and build with --optimize
./out/build.sh --plain -o build/orders  # override mode and output binary path
./out/build.sh --help                   # print usage
```

## Limits and Exit Codes

### Limits

| Item | Limit |
|---|---|
| Input `.rul` files | 64 (regular files only, UTF-8 without BOM) |
| Size per input file | 1 MiB (1,048,576 bytes) |
| Total input size | ~15.75 MiB (16 MiB buffer minus 256 KiB reserve) |
| Generated output per file | 4 MiB (`enzy_entry.gen.rul`, `enzy_schema.gen.rul`, `build.sh`) |
| Generated static literals in `enzy.buf` | 128 KiB (`GEN_BASE = 851968`), max 1,200 literals |
| Routes | 256 (max 16 segments per path) |
| Annotated handlers + hooks | 256 |
| Distinct auth scopes | 63 (`1..128` bytes each) |
| Schemas / schema fields | 128 schemas / 1,024 fields total |
| OpenAPI source / output | 1 MiB (`rul-ext/openapi` limit) |
| Declared regions in `enzy_gen` | 63 (`0..62` due to the 63-bit non-negative bitmask: 5 runtime regions + up to 58 application regions) |
| Total linked regions in `enzy_build` | 64 (Rul binary ceiling, including the 4 implicit `json.*` regions when `# @body` or `enzy_schema::*` is used) |

### Exit Codes

| Code | Meaning | Output guarantee |
|---:|---|---|
| `0` | Success (or `-h`/`--help`). | All requested files written cleanly. |
| `1` | Input, syntax, validation, build-check, limit, or I/O error. Diagnostics on stderr use `<file>:<line>: <message>` when tied to a source line. | All checks and dry-runs finish before opening output files; no partial files are left behind on input or validation errors. |
| `2` | CLI usage error (missing/unknown subcommand or flag, duplicate/missing/invalid flag value, unsafe `--spec-url`, no input files). | Usage or error on stderr; no files written. |
