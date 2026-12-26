"""Gate 1: every request slot is taken; /health and /plain must still be served.

Three ways to fill the slots, each on its own server:
  a  126 requests the app is holding back (/hold)
  b  126 connections with half a header sent
  c  448 idle keep-alive connections (every connection the server allows)
Meanwhile /health runs at 50 per second and /plain at 20 per second.
"""
from common import (attacker, probe, finish, health_streams, merge, stream_checks,
                    exact_check, upper_check, Check, window, http_get, describe)
import json
import time

TITLE = "full slots"
WINDOW_S = 6.0
PLAIN = {"name": "plain", "path": "/plain", "conn": "new", "rate": 20}


def case_a(srv):
    atk = attacker(srv, "hold", n=126)
    srv.sleep(0.5)
    pr = probe(srv, health_streams() + [PLAIN])
    srv.sleep(WINDOW_S)
    t_release = time.monotonic() - pr.t0
    st, _, body = http_get(srv.port, "/ready?release=1")
    released = json.loads(body)["released"] if st == 200 else -1
    atk.send("GO")
    held = atk.result(60)
    # the slots are free again: /plain answers at once
    t0 = time.monotonic()
    after = []
    for _ in range(5):
        t = time.monotonic()
        s2, _, _ = http_get(srv.port, "/plain", timeout=3)
        after.append((s2, (time.monotonic() - t) * 1000.0))
    srv.sleep(0.3)
    res = finish(pr)
    health = merge(res["health_new"], res["health_held"], "health")
    # judge /plain only while every slot was taken (leave 0.3 s either side)
    full = window(res["plain"], 0.3, t_release - 0.3)
    checks = stream_checks("/health", health, 200)
    checks.append(exact_check("/plain answered 503 while slots were full",
                              full["n"] - full["statuses"].get("503", 0), full["n"],
                              describe(full, 503)))
    no_ra = sum(1 for s in full["samples"] if s[1] == 503 and s[3] != "ra:1")
    checks.append(exact_check("503 carries Retry-After: 1", no_ra, full["statuses"].get("503", 0)))
    checks.append(upper_check("/plain 503 reply time (max)", full["max"], 100.0, "ms"))
    checks.append(Check("held requests released", released == 126, released, 126, op="="))
    checks.append(Check("held requests answered correctly", held.get("answered_ok") == 126,
                        held.get("answered_ok"), 126, op="=",
                        detail="; ".join(held.get("bad", []))))
    bad = sum(1 for s2, _ in after if s2 != 200)
    checks.append(exact_check("/plain answered 200 after the release", bad, len(after)))
    checks.append(upper_check("/plain time after the release (max)",
                              max(ms for _, ms in after), 100.0, "ms"))
    return checks


def _case_filled(srv, kind, n):
    atk = attacker(srv, kind, n=n)
    srv.sleep(0.5)
    pr = probe(srv, health_streams() + [PLAIN])
    srv.sleep(WINDOW_S)
    res = finish(pr)
    atk.stop_result()
    health = merge(res["health_new"], res["health_held"], "health")
    checks = stream_checks("/health", health, 200)
    checks += stream_checks("/plain", res["plain"], 200, p99=False)
    return checks


def case_b(srv):
    return _case_filled(srv, "partial", 126)


def case_c(srv):
    return _case_filled(srv, "idle", 448)


CASES = [
    ("a: 126 held requests", case_a),
    ("b: 126 half-sent headers", case_b),
    ("c: 448 idle connections", case_c),
]
