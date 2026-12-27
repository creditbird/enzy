"""Gate 3: clients that ask for a lot and never read it.

Each non-reading client sends 20 pipelined requests for a 1,000,000 byte body
and then stays silent for 10 seconds. 16 other clients ask for /plain all the
time. Afterwards the silent clients read, and must get every byte.
With 140 non-reading clients (more than there are slots) /health must still be
served all the time and, once the stalled ones can be evicted, /plain too.
"""
from common import (attacker, probe, finish, health_streams, merge, stream_checks,
                    exact_check, Check, window, describe)

TITLE = "non-reading clients"
WINDOW_S = 10.0
PLAIN_OK_FROM_S = 7.0
OTHERS = {"name": "plain", "path": "/plain", "conn": "held", "clients": 16, "gap_ms": 5}


def make_case(n):
    def run(srv):
        atk = attacker(srv, "noread", n=n, requests=20, ready_timeout=60)
        srv.sleep(0.5)
        pr = probe(srv, [OTHERS])
        srv.sleep(WINDOW_S)
        res = finish(pr)
        checks = stream_checks("/plain by 16 other clients", res["plain"], 200)
        atk.send("READ")
        r = atk.result(180)
        checks.append(Check("silent clients read every byte of 20 x 1,000,000",
                            r.get("read_ok") == n, r.get("read_ok"), n, "of %d clients" % n,
                            op="=", detail="; ".join(r.get("bad", []))))
        return checks
    return run


def case_over_slots(srv):
    n = 140
    atk = attacker(srv, "noread", n=n, requests=20, ready_timeout=60)
    srv.sleep(0.5)
    pr = probe(srv, health_streams() + [
        {"name": "plain", "path": "/plain", "conn": "new", "rate": 20}])
    srv.sleep(WINDOW_S)
    res = finish(pr)
    atk.stop_result()
    health = merge(res["health_new"], res["health_held"], "health")
    checks = [exact_check("/health answered 200 for the whole run",
                          health["n"] - health["statuses"].get("200", 0), health["n"],
                          describe(health, 200))]
    late = window(res["plain"], PLAIN_OK_FROM_S, None)
    early = window(res["plain"], None, PLAIN_OK_FROM_S)
    checks.append(exact_check("/plain answered 200 from second %g on" % PLAIN_OK_FROM_S,
                              late["n"] - late["statuses"].get("200", 0), late["n"],
                              describe(late, 200)))
    print("    before second %g /plain got: %s (of %d)"
          % (PLAIN_OK_FROM_S, describe(early, 200) or "all 200", early["n"]))
    return checks


CASES = [
    ("1 non-reading client", make_case(1)),
    ("64 non-reading clients", make_case(64)),
    ("140 non-reading clients", case_over_slots),
]
