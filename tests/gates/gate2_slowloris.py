"""Gate 2: slow clients that send one byte per second.

64, 128 and 256 sockets, 15 seconds each. A socket the server closes is
reopened one second later. /health and /plain on new connections must be
served, and no attacking socket may stay open for more than 7 seconds.
"""
from common import attacker, probe, finish, stream_checks, Check

TITLE = "slowloris"
WINDOW_S = 15.0
MAX_LIFETIME_S = 7.0


def make_case(n):
    def run(srv):
        atk = attacker(srv, "slowloris", n=n)
        srv.sleep(0.5)
        pr = probe(srv, [
            {"name": "health", "path": "/health", "conn": "new", "rate": 20},
            {"name": "plain", "path": "/plain", "conn": "new", "rate": 20},
        ])
        srv.sleep(WINDOW_S)
        res = finish(pr)
        a = atk.stop_result()
        checks = stream_checks("/health", res["health"], 200)
        checks += stream_checks("/plain", res["plain"], 200)
        worst = a["max_lifetime_s"]
        checks.append(Check("longest an attacking socket stayed open", worst < MAX_LIFETIME_S,
                            worst, MAX_LIFETIME_S, "s", op="<",
                            detail="%d sockets were closed by the server" % a["closed"]))
        return checks
    return run


CASES = [("%d sockets" % n, make_case(n)) for n in (64, 128, 256)]
