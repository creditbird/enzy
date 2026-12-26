#!/usr/bin/env python3
"""Tests of `enzy gen` on the sample application (standard library only).

Usage: run.py --enzy build/enzy [--long] [name ...]

Generates examples/orders twice and compares the bytes, links the program with
and without --optimize and drives each build over real sockets. Also checks the
error messages of the generator. Run from the repository root. --long adds more
than a million requests to one server, past the bound of a `Loop proof=1`.
"""

import argparse
import base64
import hashlib
import hmac
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = [f"examples/orders/{n}.rul" for n in ("health", "orders", "account", "jobs", "hooks")]
RUNTIME = ["src/wire/enzy_wire.rul", "src/auth/enzy_auth.rul", "src/reactor/enzy_reactor.rul"]
READER = "demo-key-reader-not-a-secret"
WRITER = "demo-key-writer-not-a-secret"
SECRET = b"demo-hmac-secret-not-for-production-use"
ENZY = None


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def run(*cmd):
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    check(done.returncode == 0, f"{' '.join(cmd)}\n{done.stdout}{done.stderr}")
    return done


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def build(work):
    """Returns the port written into the program and the two binaries."""
    port = free_port()
    outs = []
    for name in ("a", "b"):
        out = work / name
        out.mkdir()
        run(str(ENZY), "gen", "--listen", f"127.0.0.1:{port}", "--out", str(out), *APP)
        outs.append((out / "enzy_entry.gen.rul").read_bytes())
    check(outs[0] == outs[1], "two runs of enzy gen differ")
    check(str(ROOT).encode() not in outs[0], "the output holds an absolute path")
    entry = str(work / "a" / "enzy_entry.gen.rul")
    binaries = {}
    for mode, flags in (("plain", []), ("optimize", ["--optimize"])):
        rl, exe = str(work / f"{mode}.rl"), str(work / mode)
        run("rul", "link", *flags, *RUNTIME, *APP, entry, "-o", rl, "--entry", "app::main")
        run("rul", "build", rl, "-o", exe)
        binaries[mode] = exe
    return port, binaries


class Reply:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def __repr__(self):
        return f"{self.status} {self.headers} {self.body!r}"


class Client:
    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), 5)
        self.sock.settimeout(20)
        self.buf = b""

    def send(self, data):
        self.sock.sendall(data)

    def more(self):
        data = self.sock.recv(65536)
        check(data, "connection closed")
        self.buf += data

    def read(self, head=False):
        while b"\r\n\r\n" not in self.buf:
            self.more()
        top, self.buf = self.buf.split(b"\r\n\r\n", 1)
        lines = top.decode("latin-1").split("\r\n")
        headers = {}
        for line in lines[1:]:
            key, value = line.split(":", 1)
            headers[key.lower()] = value.strip()
        status = int(lines[0].split()[1])
        length = 0 if head or status == 204 else int(headers.get("content-length", 0))
        while len(self.buf) < length:
            self.more()
        body, self.buf = self.buf[:length], self.buf[length:]
        return Reply(status, headers, body)


def message(method, path, headers=(), body=b""):
    lines = [f"{method} {path} HTTP/1.1", "Host: t"]
    lines += [f"{k}: {v}" for k, v in headers]
    if body or method in ("POST", "PUT", "PATCH"):
        lines.append(f"Content-Length: {len(body)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


class Server:
    def __init__(self, exe, port):
        self.port = port
        self.proc = subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 5
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                return
            except OSError:
                check(self.proc.poll() is None, "server exited at start")
                check(time.time() < deadline, "server does not listen")
                time.sleep(0.02)

    def ask(self, method, path, headers=(), body=b""):
        c = Client(self.port)
        c.send(message(method, path, headers, body))
        reply = c.read(head=method == "HEAD")
        c.sock.close()
        return reply

    def stop(self):
        self.proc.kill()
        self.proc.wait()


def key(value):
    return [("X-API-Key", value)]


def bearer(value):
    return [("Authorization", f"Bearer {value}")]


def token(secret=SECRET, **claims):
    def part(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    signed = part(b'{"alg":"HS256","typ":"JWT"}') + b"." + part(json.dumps(claims).encode())
    return (signed + b"." + part(hmac.new(secret, signed, hashlib.sha256).digest())).decode()


def expect(reply, status, body=None, **headers):
    check(reply.status == status, f"want {status}, got {reply}")
    if body is not None:
        check(reply.body == body, f"want body {body!r}, got {reply}")
    for name, value in headers.items():
        name = name.replace("_", "-")
        check(reply.headers.get(name) == value, f"want {name}: {value}, got {reply}")


def test_statuses(s):
    expect(s.ask("GET", "/plain"), 200, b'{"ok":true}', content_type="application/json; charset=utf-8")
    head = s.ask("HEAD", "/plain")
    expect(head, 200, b"", content_length="11")
    expect(s.ask("OPTIONS", "/orders/1"), 204, b"", allow="GET, HEAD, DELETE, OPTIONS")
    expect(s.ask("OPTIONS", "/orders"), 204, b"", allow="POST, OPTIONS")
    expect(s.ask("OPTIONS", "/nothing"), 404)
    expect(s.ask("GET", "/nothing"), 404)
    expect(s.ask("GET", "/"), 404)
    expect(s.ask("GET", "/orders/1/items/2"), 404)
    expect(s.ask("PUT", "/orders"), 405, allow="POST, OPTIONS")
    expect(s.ask("POST", "/plain"), 405, allow="GET, HEAD, OPTIONS")
    expect(s.ask("BREW", "/plain"), 405, allow="GET, HEAD, OPTIONS")


def test_routing_and_auth(s):
    expect(s.ask("GET", "/orders/7"), 401)
    expect(s.ask("GET", "/orders/7", key("no-such-key-000000000")), 401)
    expect(s.ask("GET", "/orders/a%20b", key(WRITER)), 200, b'{"id":"a b"}')
    # A static segment wins; with a longer path the router falls back to ":id".
    expect(s.ask("GET", "/orders/stats", key(READER)), 200, b'{"created":0}')
    expect(s.ask("GET", "/orders/stats/items", key(READER)), 200, b'{"items_of":"stats"}')
    expect(s.ask("GET", "/orders/9/items", key(READER)), 200, b'{"items_of":"9"}')
    expect(s.ask("POST", "/orders", key(READER), b"{}"), 403)
    expect(s.ask("DELETE", "/orders/1", key(READER)), 403)
    expect(s.ask("DELETE", "/orders/1", key(WRITER)), 409)


def test_rate_limit(s):
    for _ in range(5):
        expect(s.ask("GET", "/orders/1", key(READER)), 200, b'{"id":"1"}')
    reply = s.ask("GET", "/orders/1", key(READER))
    expect(reply, 429)
    check(1 <= int(reply.headers.get("retry-after", "0")) <= 120, f"Retry-After: {reply}")
    # The limit is per key, so the other key still passes.
    expect(s.ask("GET", "/orders/1", key(WRITER)), 200)


def test_tokens(s):
    good = token(exp=int(time.time()) + 600, tenant_id="acme", sub="u1")
    expect(s.ask("GET", "/whoami", bearer(READER)), 200, b'{"tenant":"demo-tenant"}')
    expect(s.ask("GET", "/whoami", bearer("no-such-key-000000000")), 401)
    expect(s.ask("GET", "/me", bearer(READER)), 401)
    expired = token(exp=int(time.time()) - 600, tenant_id="acme")
    expect(s.ask("GET", "/me", bearer(expired)), 401)
    forged = token(b"another-secret-of-enough-length-000", exp=int(time.time()) + 600, tenant_id="acme")
    expect(s.ask("GET", "/me", bearer(forged)), 401)
    for _ in range(3):
        expect(s.ask("GET", "/me", bearer(good)), 200, b'{"tenant":"acme"}')
    # 3/h per tenant: another subject of the same tenant shares the window.
    other = token(exp=int(time.time()) + 600, tenant_id="acme", sub="u2")
    reply = s.ask("GET", "/me", bearer(other))
    expect(reply, 429)
    check(int(reply.headers.get("retry-after", "0")) > 60, f"Retry-After: {reply}")


def counters(s):
    reply = s.ask("GET", "/hooks")
    expect(reply, 200)
    return json.loads(reply.body)


def test_hooks_and_defer(s):
    before = counters(s)
    idem = lambda value: key(WRITER) + [("Idempotency-Key", value)]
    expect(s.ask("POST", "/orders", key(WRITER), b"{}"), 400)
    expect(s.ask("POST", "/orders", idem("first"), b"{}"), 201, b'{"created":1}')
    expect(s.ask("POST", "/orders", idem("replay"), b"{}"), 200, b'{"replayed":true}')
    expect(s.ask("GET", "/orders/stats", key(READER)), 200, b'{"created":1}')
    after = counters(s)
    step = {k: after[k] - before[k] for k in ("begin", "end", "audit")}
    check(step == {"begin": 3, "end": 1, "audit": 1}, f"hooks ran {step}")
    check(after["last"] == 0, f"audited result {after}")

    expect(s.ask("POST", "/jobs", key(READER)), 403)
    # A deferred request, and one pipelined behind it on the same connection.
    c = Client(s.port)
    c.send(message("POST", "/jobs", key(WRITER)) + message("GET", "/plain"))
    expect(c.read(), 200, b'{"done":true}')
    expect(c.read(), 200, b'{"ok":true}')
    many = [Client(s.port) for _ in range(20)]
    for c in many:
        c.send(message("POST", "/jobs", key(WRITER)))
    for c in many:
        expect(c.read(), 200, b'{"done":true}')
        c.sock.close()
    time.sleep(2.5)
    last = counters(s)
    check(last["wakeup"] >= 1, f"no wakeup {last}")
    check(last["idle"] > after["idle"], f"no idle turn {after} {last}")


def test_many_turns(s):
    """More requests than the bound of a `Loop proof=1`, pipelined."""
    batch, rounds = 500, 2200
    one = message("GET", "/plain")
    c = Client(s.port)
    seen = 0
    for _ in range(rounds):
        c.send(one * batch)
        for _ in range(batch):
            reply = c.read()
            check(reply.status == 200, f"after {seen}: {reply}")
            seen += 1
    check(s.proc.poll() is None, "server exited")
    expect(s.ask("GET", "/plain"), 200)
    print(f"      {seen} requests answered by one server")


TESTS = [test_statuses, test_routing_and_auth, test_rate_limit, test_tokens, test_hooks_and_defer]


def generator_errors(work):
    good = '''cap 0x0
export region enzy.buf 0
export func m::h 0
proof 1 rule=region_decl target=0 lo=0 hi=204472320 witness=u8:plain
proof auto rule=func_sig target=0 lo=1 hi=i64 witness=i64
func_region_effect func=0 slot=0 pre=owned post=owned
# @route GET /a
# @auth scheme="none"
Func m::h
local %ctx = 0
Return 0
End 0
'''
    second = good[good.index("# @route"):].replace("m::h", "m::h2")
    twice = good.replace("export func m::h 0\n", "export func m::h 0\nexport func m::h2 1\n") + second
    twice = twice.replace("witness=i64\n", "witness=i64\nproof auto rule=func_sig target=1 lo=1 hi=i64 witness=i64\n", 1)
    twice = twice.replace("pre=owned post=owned\n", "pre=owned post=owned\nfunc_region_effect func=1 slot=0 pre=owned post=owned\n", 1)
    cases = {
        "missing auth": (good.replace('# @auth scheme="none"\n', ""), "no '# @auth'"),
        "bad scheme": (good.replace('"none"', '"basic"'), "scheme"),
        "scope on none": (good.replace('"none"', '"none" scope="x"'), "scope"),
        "duplicate route": (twice, "route"),
        "bad rate": (good.replace('"none"', '"api_key" rate_limit="5/d"'), "rate"),
        "no hook": (good.replace('"none"', '"api_key" idempotent=true'), "idempotency"),
    }
    for name, (text, word) in cases.items():
        path = work / "m.rul"
        path.write_text(text)
        out = work / "err"
        out.mkdir(exist_ok=True)
        done = subprocess.run([str(ENZY), "gen", "--out", str(out), str(path)], capture_output=True, text=True)
        check(done.returncode == 1, f"{name}: exit {done.returncode} {done.stderr}")
        head, _, rest = done.stderr.partition(": ")
        file, _, line = head.rpartition(":")
        check(file == str(path) and line.isdigit(), f"{name}: not file:line: message: {done.stderr!r}")
        check(word in rest, f"{name}: {done.stderr!r}")
        check(not list(out.iterdir()), f"{name}: a file was written")
    done = subprocess.run([str(ENZY), "gen", "--nope"], capture_output=True, text=True)
    check(done.returncode == 2, f"usage: exit {done.returncode}")
    return len(cases) + 1


def main():
    global ENZY
    parser = argparse.ArgumentParser()
    parser.add_argument("--enzy", default="build/enzy")
    parser.add_argument("--long", action="store_true")
    parser.add_argument("names", nargs="*")
    args = parser.parse_args()
    ENZY = pathlib.Path(args.enzy).resolve()
    tests = TESTS + ([test_many_turns] if args.long else [])
    if args.names:
        tests = [t for t in tests if t.__name__ in args.names]
    failed = 0
    (ROOT / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
        work = pathlib.Path(tmp)
        try:
            print(f"PASS generator errors ({generator_errors(work)} cases)")
        except AssertionError:
            failed += 1
            print("FAIL generator errors")
            traceback.print_exc()
        port, binaries = build(work)
        print("PASS two runs identical; plain and --optimize link")
        for mode, exe in binaries.items():
            for test in tests:
                # A fresh server each time: counters and rate windows start empty.
                server = Server(exe, port)
                try:
                    test(server)
                    check(server.proc.poll() is None, "server exited during the test")
                    print(f"PASS {mode} {test.__name__}")
                except (AssertionError, OSError):
                    failed += 1
                    print(f"FAIL {mode} {test.__name__}")
                    traceback.print_exc()
                finally:
                    server.stop()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
