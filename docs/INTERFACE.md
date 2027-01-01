# Runtime interface (v0.1)

The three runtime modules and every app or generated entry module agree on this file. A pull request that changes a name, a signature, a region or a constant changes this file too.

## Shape

The app owns the loop and pulls events. The framework never calls app code: a Rul library cannot call back into a function that touches regions it does not know about.

```
init wire, auth, reactor  ->  config, add_key, ...  ->  listen
loop:
  e = enzy_reactor::next_event()
  e > 0   handle the request, then enzy_reactor::queue_response(e)
  e == 0  idle turn, free for housekeeping
  e == -1 the wakeup descriptor fired: resume deferred requests
  e < -1  fatal, exit
```

A request that is neither answered nor deferred before the next call to `next_event` is answered with 500 by the reactor.

## Regions

Five regions in total, all `plain` with fixed `lo=hi=length` (enabling `proof N rule=region_index_in_bounds` bounds-check elision; pages remain lazily demand-paged on first touch). An importer declares the same element type and length.

| Region | Element | Length | Owner |
|---|---|---|---|
| `enzy.buf` | u8 | 204472320 | `enzy_wire` |
| `enzy.meta` | i64 | 65536 | `enzy_wire` |
| `enzy.auth` | i64 | 65536 | `enzy_auth` |
| `enzy.slots` | i64 | 4096 | `enzy_reactor` |
| `enzy.events` | i64 | 1024 | `enzy_reactor` |

Every function declares the full region set of its module, `Owned -> Owned`, whether or not it touches all of it: `enzy_wire` {buf, meta}, `enzy_auth` {buf, auth}, `enzy_reactor` {buf, meta, slots, events}. An importer can therefore write its `func_region_effect` lines without reading the implementation.

## Conventions

- All parameters and results are `i64` unless marked `f64`. No function takes more than four parameters.
- **span**: a byte range of `enzy.buf` in one `i64`, `(offset << 32) | length`. Never negative, so negative results are free for "absent" and errors. The framework keeps the span, not a copy, of every name or tenant that is registered at start-up, so that text must stay in the static area.
- `config` returns `-1` for an unknown option or a value out of range and changes nothing.
- **ctx**: the handle of one request, returned by `next_event`. It is the index of the request's block in `enzy.meta`: `1024 + slot * 256`, with `slot` in `0..128`.

`enzy.buf` layout:

| Range | Use |
|---|---|
| `0 .. 851968` | App static area, written once after `init`: literals, tenant ids, header names |
| `851968 .. 983040` | Static area of the code that `enzy` generates |
| `983040 .. 1048064` | Framework scratch, never kept from one call to the next (low scratch starting at `983040`, disjoint from the templates and `interim()` below) |
| `1048064 .. 1048314` | Pre-built HTTP/1.1 keep-alive JSON response header templates: `1048064 .. 1048181` (117 B `200 OK`, with 37 B `Date:` at `1048081 .. 1048118`) and `1048192 .. 1048314` (122 B `201 Created`, with 37 B `Date:` at `1048214 .. 1048251`), initialized by `enzy_wire::init()` and refreshed once per second by `enzy_wire::tick(now_s)` |
| `1048320 .. 1048544` | Private to `enzy_wire`: a copy of the last request that `fresh` may recognize |
| `1048551 .. 1048576` | `enzy_wire::interim()` static buffer (25 B, `HTTP/1.1 100 Continue\r\n\r\n`), disjoint from the template range (`1048064 .. 1048314`) and low scratch (`983040 .. 1048064`) |
| `1048576 + slot * 16384`, first 6144 bytes | Fast-slot request bytes as received (`slot` in `0..128`, 2 MiB total); chunked bodies are decoded in place |
| same fast slot, next 2048 bytes | Fast-slot decoded path segments and query values |
| same fast slot, next 8192 bytes | Fast-slot response: headers up to 4096, body up to 4096 |
| `3145728 + cell * 1589248` (`cell` in `0..126`) | Pooled large cell, claimed on demand when a request exceeds its fast slot: 524288 bytes request, 16384 bytes decoded text, 1048576 bytes response (headers up to 4096, body up to 1044480) |

Everything a request owns lives in its fast slot or pooled large cell, so its spans stay valid until `queue_response`, also after `defer`. When all 126 large cells are in use, a request that tries to outgrow its fast slot is answered with 503 (`Retry-After: 1`); requests that fit in their fast slot (including `/health` and `/ready`) are unaffected.

Pages are committed on first use. The reactor hands out the lowest free slot first and keeps ordinary traffic inside the 2 MiB fast-slot tier, so peak resident memory stays small even at high concurrency.

Fields an app may read with `RegionLoad` from `enzy.meta` at `ctx + n`; everything else in the block is private:

| n | Field |
|---|---|
| 0 | Method: `1` GET, `2` HEAD, `3` POST, `4` PUT, `5` PATCH, `6` DELETE, `7` OPTIONS, `0` other |
| 1 | Raw path, span |
| 2 | Raw query without `?`, span, length 0 if none |
| 3 | Body after chunked decoding, span |
| 4 | Keep-alive, `1` or `0` |
| 5 | HTTP version, `10` or `11` |
| 6 | Response status |
| 7 | Free for the app, zeroed for every request |

## Limits

| What | Limit | Answer beyond it |
|---|---|---|
| Request line and headers together | 16384 bytes | 431 |
| Request target | 8192 bytes | 414 |
| Headers | 64 | 431 |
| Query parameters | 32 | 400 |
| Body, after decoding | 507904 bytes | 413 |
| Response body | 1044480 bytes | 500 |

A request line that never ends is answered with 414. Chunk sizes and separators count against the 524288 request bytes, so a body close to the limit that arrives in very small chunks gets 413. One empty line before the request line is skipped.

The framework does not use `Host`: it only answers 400 when the value holds a byte other than a letter, a digit or `-._~%!$&'()*+,;=:[]` (an empty value is valid). When the target has the absolute form (`GET http://a/b`), the host in the target is dropped and is not compared with `Host`.

## enzy_wire (`cap 0x0`)

| Function | Returns | Meaning |
|---|---|---|
| `init()` | 0 | Creates `enzy.buf` and `enzy.meta`, loads defaults, and initializes the `Date` header and pre-built `200 OK` / `201 Created` JSON response header templates (`1048064 .. 1048314`). Must run before any other call and before the app writes to its static area. |
| `config(opt, value)` | 0 / -1 | `1` max body bytes (default and ceiling 507904). |
| `tick(now_s)` | 0 | Reactor only. Refreshes the `Date` header and the pre-built `200 OK` / `201 Created` JSON response header templates (`1048064 .. 1048314`, with `Date:` at `1048081 .. 1048118` and `1048214 .. 1048251`), rebuilt once per second. |
| `reset(ctx, rx_off)` | 0 | Reactor only. Starts a new request at `rx_off`, counted from the start of the active receive buffer (fast slot or promoted large cell), and forgets any request remembered by `fresh` for `ctx`. Releases a large cell held only for decoded/response data when the receive buffer is still in the fast slot. |
| `feed(ctx, n)` | code | Reactor only. `n` new bytes were appended after the ones already seen. `0` need more, `1` request complete, `2` headers complete, no body byte has arrived and an HTTP/1.1 client waits for `100 Continue` (returned once), negative: `-status` to answer with before closing. When a request outgrows the 6144-byte fast receive buffer, `feed` promotes it to a pooled 524288-byte receive buffer and re-parses from offset 0 (`-503` if the pool is empty). A request that started at offset 0 of the large cell and filled its 524288 bytes without being complete gets `-413`; one that started later gets `0`, and the reactor moves it to the front before reading more. The bytes of an incomplete request are never rewritten, so after the move `reset` and `feed` can read them again. |
| `fresh(ctx, n)` | code | Reactor only. Same result as `reset(ctx, 0)` followed by `feed(ctx, n)` for the first `n` bytes of a request. When they are byte for byte the request parsed last in the same slot, the parsed fields are kept instead of parsed again; only the fields a handler may have changed are reset. Only complete requests of at most 224 bytes are remembered, without a body or pipelined bytes, whose target has no query parameters and needed no decoded buffer bytes (no multi-segment absolute URL or percent-encoding), and never one that carries `Authorization` or `X-API-Key`. |
| `release(ctx)` | 0 | Reactor only. Returns any pooled large cell held by the slot and resets its receive, decoded, and response buffer pointers to the fast slot. |
| `consumed(ctx)` | bytes | Reactor only. Raw bytes used by the completed request; the next pipelined request starts there. |
| `interim()` | span | Reactor only. The 25 bytes `HTTP/1.1 100 Continue\r\n\r\n` at `enzy.buf[1048551 .. 1048576]`. |
| `finish(ctx)` | span | Reactor only. Back-fills status line, headers and `Content-Length`; returns everything to send. |
| `closing(ctx)` | 0 | Reactor only. Marks the response as the last one on its connection, so that it carries `Connection: close`, also when `finish_fast` or `respond_json_raw` has already written its keep-alive header. |
| `path_eq(ctx, literal)` | 1 / 0 | Whole raw path equals `literal`. |
| `segments(ctx)` | count | Number of path segments. Empty ones count: `/` has 0, `/a` has 1, `/a/` has 2 and the last is empty. `17` when there are more than 16. The split happens before percent-decoding, so `%2F` never splits. |
| `segment(ctx, index)` | span / -1 | Decoded segment. This is how `:param` values are read. |
| `seg_eq(ctx, index, literal)` | 1 / 0 | Decoded segment equals `literal`. |
| `query(ctx, name)` | span / -1 / -2 | Decoded value of a query parameter (`%xx`, and `+` is a space), zero-length if it has none. `-1` absent, `-2` present more than once. Repeating a lookup gives the same answer. |
| `header(ctx, name)` | span / -1 / -2 | Case-insensitive header lookup, surrounding whitespace trimmed. Same `-1` / `-2` rule. |
| `known(ctx, id)` | span / -1 / -2 | Header recorded while parsing: `1` Authorization, `2` Content-Type, `3` X-API-Key, `4` Idempotency-Key, `5` X-Request-Id, `6` If-None-Match, `7` Origin, `8` Accept. |
| `begin(ctx, status, type)` | 0 | Starts a response, dropping anything written before. `type`: `0` none, `1` JSON, `2` plain text, `3` HTML (all UTF-8). |
| `resp_header(ctx, name, value)` | 0 / -1 | Adds a header after `begin` or `fail`. `-1` if the name is not a valid token, the value contains CR, LF or NUL, the header does not fit, or it is `Content-Length`, `Transfer-Encoding`, `Connection` or `Date`. |
| `retry_after(ctx, seconds)` | 0 | Adds `Retry-After`. |
| `w_raw(ctx, bytes)` | 0 / -1 | Appends bytes as they are. |
| `w_byte(ctx, byte)` | 0 / -1 | Appends one byte. |
| `w_str(ctx, text)` | 0 / -1 | Appends a quoted, escaped JSON string (RFC 8259). Invalid UTF-8 becomes U+FFFD. |
| `w_i64(ctx, value)` | 0 / -1 | Appends a decimal integer, including the minimum i64. |
| `w_f64(ctx, value:f64)` | 0 / -1 | Appends the shortest JSON number that reads back to the same f64, in plain or exponent form (`1000` is written `1e3`). Negative zero stays `-0.0`. NaN and infinities become `null`. |
| `w_bool(ctx, value)` | 0 / -1 | Appends `true` or `false`. |
| `w_null(ctx)` | 0 / -1 | Appends `null`. |
| `tx_reserve(ctx, n)` | off / -1 | Reserves `n` body bytes and returns their offset, so an app can copy straight from its own region. Write into the returned range before calling another response writer, as a later write that crosses the 4096-byte fast-slot body limit moves the response into a pooled large cell. |
| `tx_escape(ctx, n)` | 0 / -1 | Turns the last `n` body bytes into a quoted, escaped JSON string in place. |
| `tx_body_off(ctx)` | off | Byte offset in `enzy.buf` of the active response body zone (`txb(ctx) + 4096`). |
| `finish_fast(ctx, status, body_len)` | 0 | Finalizes a JSON response written at `tx_body_off(ctx)`, stamping HTTP/1.1 keep-alive 200/201 headers directly into `F_SENT` (headers only for `HEAD`). Any other status, a body that does not fit the fast slot (4096 bytes), `HTTP/1.0`, `Connection: close` and extra headers are left to `finish(ctx)`. |
| `respond_json_raw(ctx, status, body_span)` | 0 / -1 | One-call fast JSON response for a pre-rendered byte span in `enzy.buf` (e.g. `/health`). |
| `fail(ctx, status)` | 0 | Replaces the response with the standard error envelope for `status`. |
| `fail_with(ctx, status, code, message)` | 0 | Same envelope with an app-chosen code and message. |

If a write does not fit, it returns `-1` and the response is marked as broken: `finish` then sends a 500 envelope instead of a truncated body. `HEAD` gets the headers of the full response and no body; 1xx, 204 and 304 never carry one.

Error envelope: `{"error":{"code":"not_found","message":"Not found"}}`.

## enzy_auth (`cap 0x0`)

| Function | Returns | Meaning |
|---|---|---|
| `init()` | 0 | Creates `enzy.auth`. With nothing configured every check answers 401. |
| `config(opt, value)` | 0 / -1 | `1` allowed clock skew in seconds for signed tokens (default 30, `0..=300`). |
| `add_scope(name)` | bit / -1 | Registers a scope name of 1 to 128 bytes and returns its bit, `0..=62`. A name registered before returns the same bit. |
| `add_key(key, tenant, scopes)` | id / -1 | Stores the SHA-256 of a static key with its tenant and scope mask, then zeroes the key bytes in `enzy.buf`. `-1`: key shorter than 16 bytes or longer than 16384, key already registered, tenant empty or longer than 128 bytes, negative scope mask, or table full (256). |
| `add_secret(secret)` | id / -1 | Adds an HMAC secret for signed tokens (at most 4, for rotation), keeps only the derived hash state and zeroes the bytes. `-1` below 32 or above 16384 bytes, or when 4 are registered. |
| `clear()` | 0 | Forgets the current identity. Call it first for every request. |
| `check_api_key(credential)` | 0 / 401 | Raw key, as sent in `X-API-Key`. |
| `check_bearer(credential)` | 0 / 401 | `Authorization` value holding a static key. |
| `check_hmac(credential, now_s)` | 0 / 401 | `Authorization` value holding a JWT. Only `alg` HS256. Requires `exp` and `tenant_id`; honours `nbf`; reads `scope` as space-separated names. Refused: a token over 4096 bytes, a `crit` header, an escaped or repeated member name, more than 32 top-level members, nesting deeper than 32. The check overwrites the token text. |
| `authorize(required_scopes)` | 0 / 403 | Every required bit must be present. 403 when nobody is authenticated. |
| `rate_limit(rule, limit, window_ms, now_ms)` | 0 / seconds | Sliding window for the current identity. The low 2 bits of `rule` pick the key: `1` credential, `2` tenant; the other bits are the app's rule number. A positive result is the `Retry-After` value for a 429. `limit` is `1..=1000000`, `window_ms` is `1000..=3600000`. Answers `1` when an argument is out of range, nobody is authenticated or every bucket is in use. |
| `tenant()` | span / -1 | Tenant of the current identity. |
| `scopes()` | mask | Scopes of the current identity, `0` if none. |
| `identity()` | i64 | Stable non-reversible number for logs, `0` if none; also the key of the credential bucket in `rate_limit`. For a static key it comes from the key's hash, for a signed token from `tenant_id` and `sub`, or from the whole token when there is no `sub`. |

The module keeps one current identity because one request is handled at a time; a failed check clears it. It does not survive `defer`: copy what the rest of the work needs before deferring. A negative credential, meaning absent or repeated, is a 401, so the result of `known` can be passed straight in. Raw keys and secrets are never stored. Digests are compared in constant time against every entry, with no early exit.

## enzy_reactor (`cap NET|CLOCK|DIVERGE`)

| Function | Returns | Meaning |
|---|---|---|
| `init()` | 0 | Creates `enzy.slots` and `enzy.events` and loads defaults. Runs after `enzy_wire::init`. |
| `config(opt, value)` | 0 / -1 | `1` header deadline ms (5000, `1..=3600000`), `2` body deadline ms (30000, `1..=3600000`), `3` idle keep-alive ms (60000, `1..=3600000`), `4` write stall ms (30000, `1..=3600000`), `5` pipelined requests per connection per turn (16, `1..=16`), `6` longest wait inside `next_event` ms (1000, `1..=60000`), `7` opt-in `SO_REUSEPORT` (`0` default, `0..=1`; must be called before `listen`). |
| `listen(ipv4, port)` | 0 / -errno | `ipv4` is an integer: `0x7F000001` is 127.0.0.1. |
| `drain()` | 0 / -errno | Stops accepting new connections (removes and closes the listening socket), immediately closes the idle keep-alive connections on which nothing has arrived (a request that reached the server in the same turn is still answered), and forces `Connection: close` without pipelining on every in-flight request/response so it finishes cleanly. An answered connection stays open, its input read and discarded, until the client closes it or for 1 s at most: closing it at once would cut the answer of a client that has already sent more. Returns `-9` (`-EBADF`) before `listen`; idempotent (`0`) if already draining. |
| `next_event()` | event | `> 0` a `ctx` with a complete request, `0` idle turn (arrives at least once every `config 6` ms even under load, and immediately when draining finishes the last active slot), `-1` the wakeup descriptor fired, `< -1` fatal `-errno`. |
| `queue_response(ctx)` | 0 / -1 | Sends without blocking; the rest leaves when the socket is writable. `-1` if the client is gone or `ctx` is not a request held by the app. |
| `defer(ctx)` | ticket / -1 | Keeps the request open while other work runs. Its slot is not reused until `resume`. The ticket is always positive; `-1` if `ctx` is not a request held by the app. |
| `resume(ticket)` | ctx / 0 | `0` if the client left or the ticket is stale; then there is nothing to send. Otherwise answer with `queue_response` as usual. |
| `register_wakeup_fd(fd)` | 0 / -errno | Watches one eventfd owned by the app; must be called after `listen` (returns `-9` / `-EBADF` before `listen`). The reactor drains it before returning `-1`. |
| `now_ms()` | ms | Monotonic clock, refreshed on blocking turns and deadline/rollover boundaries, and amortized across up to 8 consecutive fast non-blocking turns (`dt < 12 ms`) while keeping at least `50 ms` of margin before every deadline and `Date:` second rollover. |
| `now_s()` | s | Wall clock in Unix seconds, derived from the cached monotonic-to-realtime offset (resynced every 1 s) and updated under the same clock amortization window as `now_ms()`, always refreshing before a 1 s `Date:` rollover. |
| `stat(id)` | i64 | `1` open connections, `2` accepted, `3` refused with 503, `4` evicted idle, `5` evicted incomplete requests and stalled responses, `6` times the listener paused, `7` deferred now, `8` active slots (non-free slots: receiving, queued, app, deferred, or sending) and, after `drain()`, the answered connections that are still closing; at `0` the process can exit without cutting an answer. `-1` for an unknown id. |

Up to 448 concurrent connections and 128 request slots: 126 general and 2 reserved for `GET` or `HEAD` `/health` and `/ready`. A connection holds a slot only from the first byte of a request until its response has been sent; idle connections hold no slot. When all 126 general slots are in use, a complete ordinary request evicts the oldest incomplete request (answering it with 408), or if none, the longest-stalled response that has made no write progress for over 5 seconds (closing it); if neither exists, it is refused with 503 (`Retry-After: 1`, `Connection: close`).

An incomplete request that may still become one of those health checks waits in a reserved slot for up to 250 ms, then gets the 503. When the reserved slots are taken as well, a new request waits for up to 250 ms while complete requests are queued for the app. When none is, it takes another's place at once if any request is incomplete, except that health checks which began less than 20 ms ago get up to 20 ms to finish when they are the only incomplete ones; if no request is incomplete but a response made write progress in the last 5 seconds, it waits for up to 250 ms. Meanwhile a connection in a reserved slot that has already sent its next request is closed after the current response (`Connection: close`). Then the new request takes the place of the oldest request that has waited in a reserved slot for 20 ms or more (answered with 503); if there is none, of the oldest other incomplete request (408), then of the oldest health check that began less than 20 ms ago (503), then of a stalled ordinary response as above, then of a response in a reserved slot stalled for over 5 seconds; otherwise it is refused with 503. A health connection that pipelines more requests than one read returns is incomplete between two reads and can lose its place there.

## Linking

```
rul link src/wire/enzy_wire.rul src/auth/enzy_auth.rul src/reactor/enzy_reactor.rul app.rul -o app.rl --entry app::main
```

An app that has no use for `enzy_auth` leaves it out and saves its region.
