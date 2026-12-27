"""Gate 5: the server runs out of file descriptors.

/fds opens descriptors inside the server until none are left. Then 200 clients
connect and ask for /plain. The server must not spin, /health on a connection
that is already open must keep working, and after /fds?n=0 (sent on that same
connection) a new connection is served within a second and all 200 clients get
their answer.
"""
import json
import time

from common import (attacker, probe, finish, Check, exact_check, upper_check, describe,
                    GateError, CPU_MAX_PCT)

TITLE = "fd exhaustion"
CPU_WINDOW_S = 5.0
MIN_FDS = 500  # sanity: the server really did run out, not stop early


def run(srv):
    pr = probe(srv, [{"name": "health", "path": "/health", "conn": "held", "rate": 50}])
    atk = attacker(srv, "fdstorm", clients=200, ready_timeout=60)
    fds = int(atk.ready.split()[0]) if atk.ready else 0
    srv.sleep(0.3)
    c0, t0 = srv.cpu_seconds(), time.monotonic()
    srv.sleep(CPU_WINDOW_S)
    cpu_pct = (srv.cpu_seconds() - c0) / (time.monotonic() - t0) * 100.0
    # free the descriptors on the very connection that is calling /health
    pr.send("INJECT POST /fds?n=0")
    inj = json.loads(pr.expect("INJECTED", 15))
    atk.send("GO")
    a = atk.result(60)
    res = finish(pr)
    checks = [
        Check("server ran out of descriptors", fds >= MIN_FDS, fds, MIN_FDS, "opened",
              op=">=", detail="descriptors opened by /fds"),
        upper_check("server CPU while out of descriptors", cpu_pct, CPU_MAX_PCT, "%"),
        exact_check("/health on the open connection answered 200",
                    res["health"]["n"] - res["health"]["statuses"].get("200", 0),
                    res["health"]["n"], describe(res["health"], 200)),
        Check("/fds?n=0 on that connection answered 200", inj.get("status") == 200,
              inj.get("status", inj.get("error")), 200, op="=", detail=str(inj.get("body", ""))),
    ]
    nm = a["new_connection_ms"]
    checks.append(upper_check("new connection served after /fds?n=0",
                              nm if nm is not None else 99999.0, 1000.0, "ms"))
    checks.append(Check("the 200 waiting clients got their answer", a["ok"] == 200, a["ok"], 200,
                        "of 200", op="=", detail="; ".join(a["bad"])))
    return checks


CASES = [("fill descriptors, 200 clients", run)]
