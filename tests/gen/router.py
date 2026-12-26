#!/usr/bin/env python3
"""The generated router against a reference written here (standard library only).

Usage: router.py --enzy build/enzy [--seed N]

Makes random route sets, generates a program for each, links it with and without
--optimize and sends random requests. Handler i returns status 500+i, so the
status tells which route ran. Run from the repository root.
"""

import argparse
import pathlib
import random
import sys
import tempfile
import urllib.parse

from run import ROOT, RUNTIME, Client, Server, check, free_port, message, run

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
ORDER = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def pattern(rng):
    return tuple(rng.choice(["a", "b", "ab", "v1", ":", ":"]) for _ in range(rng.choice([0, 1, 2, 2, 3, 3, 3, 4, 16])))


def route_set(rng, size):
    routes, seen = [], set()
    while len(routes) < size:
        shape = pattern(rng)
        # Reuse shapes so that one path carries several methods.
        if routes and rng.random() < 0.3:
            shape = rng.choice(routes)[1]
        method = rng.choice(METHODS)
        if (method, shape) not in seen:
            seen.add((method, shape))
            routes.append((method, shape))
    return routes


def source(routes):
    n = len(routes)
    lines = ["cap 0x0"] + [f"export func r::h{i} {i}" for i in range(n)]
    lines += [f"proof auto rule=func_sig target={i} lo=1 hi=i64 witness=i64" for i in range(n)]
    lines += [f"proof auto rule=func_region_effect func={i} slot=none pre=owned post=owned" for i in range(n)]
    for i, (method, shape) in enumerate(routes):
        path = "/" + "/".join(f":p{i}_{j}" if s == ":" else s for j, s in enumerate(shape))
        lines += [f"# @route {method} {path}", '# @auth scheme="none"', f"Func r::h{i}",
                  "local %ctx = 0", f"Return {500 + i}", "End 0"]
    return "\n".join(lines) + "\n"


def reference(routes, method, path):
    """Status and Allow header. The path is chosen first, then the method."""
    parts = [] if path == "/" else path[1:].split("/")
    decoded = [urllib.parse.unquote(p) for p in parts]
    found = [
        shape for _, shape in routes
        if len(shape) == len(parts)
        and all(d != "" if s == ":" else d == s for s, d in zip(shape, decoded))
    ]
    if not found:
        return 404, None, False
    # A static segment beats ":" at the first position where two patterns differ.
    best = min(found, key=lambda shape: [s == ":" for s in shape])
    methods = {m: i for i, (m, shape) in enumerate(routes) if shape == best}
    allowed = set(methods) | {"OPTIONS"} | ({"HEAD"} if "GET" in methods else set())
    allow = ", ".join(m for m in ORDER if m in allowed)
    wanted = "GET" if method == "HEAD" else method
    backtracked = len(found) > 1
    if wanted in methods:
        return 500 + methods[wanted], None, backtracked
    if method == "OPTIONS":
        return 204, allow, backtracked
    return 405, allow, backtracked


def request_path(rng, routes):
    if rng.random() < 0.7:
        shape = rng.choice(routes)[1]
        parts = [rng.choice(["a", "b", "ab", "v1", "x", "%61", ""]) if s == ":" or rng.random() < 0.12 else s for s in shape]
    else:
        parts = [rng.choice(["a", "b", "ab", "v1", "x", "%61", "%2F", "A", ""]) for _ in range(rng.choice([0, 1, 2, 3, 4, 5, 16, 17]))]
    return "/" + "/".join(parts)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--enzy", default="build/enzy")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    enzy = str(pathlib.Path(args.enzy).resolve())
    rng = random.Random(args.seed)
    failed = 0
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
        work = pathlib.Path(tmp)
        for number in range(3):
            routes = route_set(rng, 40)
            app = work / "r.rul"
            app.write_text(source(routes))
            port = free_port()
            run(enzy, "gen", "--listen", f"127.0.0.1:{port}", "--out", str(work), str(app))
            requests = [(rng.choice(METHODS + ["HEAD", "OPTIONS"]), request_path(rng, routes)) for _ in range(1000)]
            for mode, flags in (("plain", []), ("optimize", ["--optimize"])):
                run("rul", "link", *flags, *RUNTIME, str(app), str(work / "enzy_entry.gen.rul"),
                    "-o", str(work / "r.rl"), "--entry", "app::main")
                run("rul", "build", str(work / "r.rl"), "-o", str(work / "r"))
                server = Server(str(work / "r"), port)
                wrong, kinds = [], {}
                try:
                    client = Client(port)
                    for method, path in requests:
                        client.send(message(method, path))
                        reply = client.read(head=method == "HEAD")
                        status, allow, several = reference(routes, method, path)
                        kind = "handler" if status >= 500 else str(status)
                        kinds[kind] = kinds.get(kind, 0) + 1
                        kinds["several patterns"] = kinds.get("several patterns", 0) + several
                        if reply.status != status or (allow and reply.headers.get("allow") != allow):
                            wrong.append((method, path, status, allow, reply.status, reply.headers.get("allow")))
                    check(server.proc.poll() is None, "server exited")
                finally:
                    server.stop()
                failed += bool(wrong)
                print(f"{'FAIL' if wrong else 'PASS'} set {number} {mode}: {len(requests)} requests, "
                      f"{len(wrong)} differ, {dict(sorted(kinds.items()))}")
                for row in wrong[:8]:
                    print("    ", row)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
