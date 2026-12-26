"""Gate 4: one client sends 9,000 pipelined requests at once, again and again.

All replies must be right and in order, and 16 other clients must not notice.
"""
from common import attacker, probe, finish, stream_checks, Check

TITLE = "burst"
SECONDS = 5


def run(srv):
    atk = attacker(srv, "pipeline", requests=9000, seconds=SECONDS)
    pr = probe(srv, [{"name": "plain", "path": "/plain", "conn": "held",
                      "clients": 16, "gap_ms": 5}])
    atk.send("GO")
    a = atk.result(120)
    res = finish(pr)
    checks = [Check("9,000-request bursts answered correctly and in order",
                    a["mismatch"] is None and a["error"] is None and a["batches"] >= 1,
                    "%d bursts" % a["batches"], 1, op=">=",
                    detail=a["mismatch"] or a["error"] or "")]
    checks += stream_checks("/plain by 16 other clients", res["plain"], 200)
    return checks


CASES = [("9,000 pipelined requests for %d s" % SECONDS, run)]
