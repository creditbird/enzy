# Socket Load Gates

Five end-to-end socket load gates that exercise an Enzy HTTP server under slot
saturation, slowloris, non-reading clients, pipelined bursts, and file
descriptor exhaustion.

## Running

Build the optimized test application (`tests/support/gate_app.rul`) and run all
five gates:

```sh
./scripts/build.sh gates
```

Run a subset of gates or point at an existing binary:

```sh
./scripts/build.sh gates --only 1,3
./scripts/build.sh gates --binary ./build/gates/gate_app.optimize
python3 tests/gates/run.py --binary <path> [--only 1,3] [--port N]
```

Exit codes: `0` when every selected gate passes, `1` when any gate fails or the
run cannot be completed (missing binary, busy port, crashed server), `2` on
invalid CLI arguments.

## Configuration

- `GATE_P99_MS`: p99 latency limit in milliseconds for healthy probe streams
  (default: `10`). Set a higher value on busy CI runners or when running against
  the Python stand-in server.
- Each server instance is started as `<binary> <port>` listening on `127.0.0.1`
  with `RLIMIT_NOFILE=4096`. All spawned processes are tracked and stopped by
  PID.

## The Five Gates

1. **Full slots (`gate1_slots.py`)**: Fills all 126 ordinary request slots via
   held `/hold` requests, incomplete headers, or 448 idle keep-alive
   connections. Verifies `/health` stays 200 within the p99 limit, `/plain`
   returns `503` with `Retry-After: 1`, and `/plain` recovers immediately once
   slots are freed.
2. **Slowloris (`gate2_slowloris.py`)**: Opens 64, 128, and 256 connections
   sending 1 byte/s. Verifies `/health` and `/plain` stay healthy and every
   slowloris socket is closed within 7 seconds.
3. **Non-reading clients (`gate3_noread.py`)**: 1, 64, and 140 clients send 20
   pipelined `GET /big` requests and stop reading for 10 seconds. Verifies
   concurrent `/plain` traffic stays healthy, silent clients receive all bytes
   once they resume reading (1 and 64), and under 140 clients `/health` stays
   200 while stalled connections are evicted so `/plain` recovers.
4. **Burst (`gate4_burst.py`)**: One client sends 9,000 pipelined requests per
   burst for 5 seconds while 16 other clients request `/plain`. Verifies exact
   in-order responses for the burst client and healthy latency for the others.
5. **FD exhaustion (`gate5_fds.py`)**: Exhausts server file descriptors via
   `POST /fds?n=100000`, then connects 200 clients requesting `/plain`. Verifies
   server CPU stays below 2%, `/health` on an already-open connection stays 200,
   and `POST /fds?n=0` restores new-connection service within 1 second.

## Test Application Routes (`gate_app`)

The target binary must accept `<port>` as its first argument, listen on
`127.0.0.1:<port>`, and serve the following routes:

| Method & Path | Behaviour |
| --- | --- |
| `GET /health` | Reserved-slot health check; responds `200 OK` (`text/plain`, body `ok`). |
| `GET /ready` | Reserved-slot readiness check; responds `200 OK` (`ok`). |
| `GET /ready?release=1` | Releases all deferred `/hold` requests (`200 OK`, `{"held":true}`) and responds `200 OK` with `{"released":N}`. |
| `GET /plain` | Lightweight normal-slot endpoint; responds `200 OK` (`{"ok":true}`). |
| `GET /num/<id>` | Echoes `<id>` in `200 OK` (`{"n":<id>}`) for pipelined ordering checks. |
| `GET /big` | Responds `200 OK` with a 1,000,000-byte body (`application/octet-stream`). |
| `GET /hold` | Defers the response while holding a request slot until `GET /ready?release=1`. |
| `POST /fds?n=<N>` | When `N > 0`, opens up to `N` non-blocking descriptors until the descriptor limit is reached; when `N = 0`, closes all opened descriptors. Responds `200 OK` with `{"open":K}`. |

## Stand-In Server Self-Test

`tests/gates/fake_server.py` implements the same routes and limits in Python so
the harness itself can be verified without a compiled binary:

```sh
GATE_P99_MS=50 ./scripts/build.sh gates --binary tests/gates/fake_server.py --only 4,5
```

Setting `FAKE_BUG=1` through `FAKE_BUG=5` injects a targeted defect for the
corresponding gate to confirm the suite catches it.
