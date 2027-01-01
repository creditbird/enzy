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
JSON_TAPE = str(pathlib.Path(os.environ.get("RUL_STDLIB") or (ROOT / "build/deps/rul/stdlib")) / "json_tape.rul")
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
    outs, schemas = [], []
    for name in ("a", "b"):
        out = work / name
        out.mkdir()
        run(str(ENZY), "gen", "--listen", f"127.0.0.1:{port}", "--out", str(out), *APP)
        outs.append((out / "enzy_entry.gen.rul").read_bytes())
        schemas.append((out / "enzy_schema.gen.rul").read_bytes())
    check(outs[0] == outs[1], "two runs of enzy gen differ (entry)")
    check(schemas[0] == schemas[1], "two runs of enzy gen differ (schema)")
    check(str(ROOT).encode() not in outs[0], "the entry output holds an absolute path")
    check(str(ROOT).encode() not in schemas[0], "the schema output holds an absolute path")
    entry = str(work / "a" / "enzy_entry.gen.rul")
    schema = str(work / "a" / "enzy_schema.gen.rul")
    binaries = {}
    for mode, flags in (("plain", []), ("optimize", ["--optimize"])):
        rl, exe = str(work / f"{mode}.rl"), str(work / mode)
        run("rul", "link", *flags, *RUNTIME, JSON_TAPE, schema, *APP, entry, "-o", rl, "--entry", "app::main")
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
    ct = [("Content-Type", "application/json")]
    idem = lambda value: key(WRITER) + ct + [("Idempotency-Key", value)]
    valid_body = b'{"customer":"Ada","quantity":2}'
    expect(s.ask("POST", "/orders", key(WRITER) + ct, valid_body), 400)
    expect(s.ask("POST", "/orders", idem("first"), valid_body), 201,
           b'{"created":1,"customer":"Ada","quantity":2,"urgent":false,"items":0}')
    expect(s.ask("POST", "/orders", idem("replay"), valid_body), 200, b'{"replayed":true}')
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


def test_body_validation(s):
    before = counters(s)
    ct = lambda v="application/json": key(WRITER) + [("Content-Type", v), ("Idempotency-Key", "order-ok")]
    valid = b'{"customer":"Ada","quantity":3}'

    # 415: missing, wrong, or duplicate Content-Type (before idempotency_begin)
    expect(s.ask("POST", "/orders", key(WRITER), valid), 415)
    expect(s.ask("POST", "/orders", key(WRITER) + [("Content-Type", "text/plain")], valid), 415)
    expect(s.ask("POST", "/orders", key(WRITER) + [("Content-Type", "application/json+ld")], valid), 415)
    expect(s.ask("POST", "/orders", key(WRITER) + [("Content-Type", "application/json"), ("Content-Type", "application/json")], valid), 415)

    # 400: malformed JSON, empty body, or non-object root (before idempotency_begin)
    for bad_json in (b"", b"{", b'{"customer":"Ada",}', b"[1,2]", b'"hi"', b"42", b"true", b"null", b'{"a":1}{}'):
        expect(s.ask("POST", "/orders", key(WRITER) + [("Content-Type", "application/json")], bad_json), 400)

    # 422: missing required field, wrong type, i64 overflow, bad nested item, lone surrogate
    for bad_val in (
        b"{}",
        b'{"customer":"Ada"}',
        b'{"quantity":1}',
        b'{"customer":123,"quantity":1}',
        b'{"customer":null,"quantity":1}',
        b'{"customer":"Ada","quantity":"1"}',
        b'{"customer":"Ada","quantity":1.5}',
        b'{"customer":"Ada","quantity":true}',
        b'{"customer":"Ada","quantity":9223372036854775808}',
        b'{"customer":"Ada","quantity":1,"urgent":"yes"}',
        b'{"customer":"Ada","quantity":1,"urgent":null}',
        b'{"customer":"Ada","quantity":1,"items":"nope"}',
        b'{"customer":"Ada","quantity":1,"items":[{"sku":"S1"}]}',
        b'{"customer":"Ada","quantity":1,"items":[{"sku":"S1","qty":1.2}]}',
        b'{"customer":"\\uD800","quantity":1}',
    ):
        expect(s.ask("POST", "/orders", key(WRITER) + [("Content-Type", "application/json")], bad_val), 422)

    # None of the 415/400/422 rejections may have called idempotency_begin, end, or audit.
    mid = counters(s)
    check({k: mid[k] - before[k] for k in ("begin", "end", "audit")} == {"begin": 0, "end": 0, "audit": 0},
          f"hooks ran on rejected body: {before} -> {mid}")

    # 201: valid minimal, case-insensitive Content-Type with charset parameter
    expect(s.ask("POST", "/orders", ct("APPLICATION/JSON ; charset=utf-8"), valid), 201,
           b'{"created":1,"customer":"Ada","quantity":3,"urgent":false,"items":0}')

    # 201: valid full with optional fields, UTF-8, escapes, negative i64, nested array, extra field
    full = '{"customer":"L\\u00ea \\"A\\"\\nB","quantity":-9223372036854775808,"urgent":true,"items":[{"sku":"S1","qty":2},{"sku":"S2","qty":5}],"extra":[1,2]}'.encode("utf-8")
    r = s.ask("POST", "/orders", ct("application/json;charset=UTF-8"), full)
    expect(r, 201)
    data = json.loads(r.body)
    check(data == {"created": 2, "customer": 'Lê "A"\nB', "quantity": -9223372036854775808, "urgent": True, "items": 2},
          f"unexpected decoded response: {data}")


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


TESTS = [test_statuses, test_routing_and_auth, test_rate_limit, test_tokens, test_hooks_and_defer, test_body_validation]


def generator_errors(work):
    good = '''cap 0x0
export region enzy.buf 0
export func m::h 0
proof 1 rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain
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
        # Group 1: cap parser errors
        "cap trailing pipe": (good.replace("cap 0x0", "cap NET|"), "empty capability"),
        "cap leading pipe": (good.replace("cap 0x0", "cap |NET"), "empty capability"),
        "cap double pipe": (good.replace("cap 0x0", "cap NET||CLOCK"), "empty capability"),
        "cap negative": (good.replace("cap 0x0", "cap -1"), "unsupported capability"),
        "cap high bit": (good.replace("cap 0x0", "cap 0x800"), "unsupported capability"),
        "cap overflow": (good.replace("cap 0x0", "cap 0x10000000000000001"), "unsupported capability"),
        "cap prefix num": (good.replace("cap 0x0", "cap CAP_0x40"), "unsupported capability"),
        "cap unknown": (good.replace("cap 0x0", "cap BOGUS"), "unsupported capability"),
        # Group 4: @auth security errors
        "dup scheme": (good.replace('scheme="none"', 'scheme="none" scheme="api_key"'), "duplicate @auth attribute"),
        "dup scope": (good.replace('scheme="none"', 'scheme="api_key" scope="a" scope="b"'), "duplicate @auth attribute"),
        "dup rate_limit": (good.replace('scheme="none"', 'scheme="api_key" rate_limit="5/m" rate_limit="10/m"'), "duplicate @auth attribute"),
        "dup idempotent": (good.replace('scheme="none"', 'scheme="api_key" idempotent=false idempotent=true'), "duplicate @auth attribute"),
        "dup audit": (good.replace('scheme="none"', 'scheme="api_key" audit=false audit=true'), "duplicate @auth attribute"),
        "unclosed quote scope": (good.replace('scheme="none"', 'scheme="api_key" scope="a b'), "unclosed quote"),
        "unclosed quote scheme": (good.replace('scheme="none"', 'scheme="api_key'), "unclosed quote"),
        "empty scope": (good.replace('scheme="none"', 'scheme="api_key" scope=""'), "empty scope"),
        "blank scope": (good.replace('scheme="none"', 'scheme="api_key" scope="   "'), "empty scope"),
        "comma scope": (good.replace('scheme="none"', 'scheme="api_key" scope="a,b"'), "invalid character in scope"),
        "backslash scope": (good.replace('scheme="none"', 'scheme="api_key" scope="a\\b"'), "invalid character in scope"),
        "ctrl scope": (good.replace('scheme="none"', 'scheme="api_key" scope="a\x01b"'), "invalid character in scope"),
        "hex overflow rate": (good.replace('scheme="none"', 'scheme="api_key" rate_limit="0x10000000000000001/h"'), "rate_limit"),
        "hex rate": (good.replace('scheme="none"', 'scheme="api_key" rate_limit="0x10/m"'), "rate_limit"),
        "neg rate": (good.replace('scheme="none"', 'scheme="api_key" rate_limit="-5/m"'), "rate_limit"),
        "huge dec rate": (good.replace('scheme="none"', 'scheme="api_key" rate_limit="9999999999999999999999/h"'), "rate_limit"),
        "over max rate": (good.replace('scheme="none"', 'scheme="api_key" rate_limit="1000001/h"'), "rate_limit"),
        # Group 5: @route, unknown annotations, BOM
        "dup param": (good.replace("/a", "/a/:id/b/:id"), "duplicate route parameter"),
        "digit param": (good.replace("/a", "/:1x"), "bad parameter name"),
        "brace open": (good.replace("/a", "/a/{id}"), "character not allowed"),
        "brace close": (good.replace("/a", "/a/x}y"), "character not allowed"),
        "star segment": (good.replace("/a", "/a/*"), "character not allowed"),
        "unknown hook typo": (good.replace("# @route", "# @initt\n# @route"), "unknown annotation"),
        "unknown auth typo": (good.replace("# @auth", "# @auht"), "unknown annotation"),
        "utf8 bom": ("\ufeff" + good, "UTF-8 BOM"),
        # @schema and @body build errors
        "dup schema": (good.replace("# @route", "# @schema A { x: string }\n# @schema A { y: integer }\n# @route"), "duplicate @schema"),
        "dup schema field": (good.replace("# @route", "# @schema A { x: string, x: integer }\n# @route"), "duplicate field"),
        "sanitized field collision": (good.replace("# @route", "# @schema A { a-b: string, a_b: integer }\n# @route"), "collides"),
        "unknown body schema": (good.replace("# @route GET /a", "# @route POST /a\n# @body Missing"), "unknown schema"),
        "unknown ref schema": (good.replace("# @route", "# @schema A { b: Missing }\n# @route"), "unknown schema"),
        "unknown array ref schema": (good.replace("# @route", "# @schema A { b: array<Missing> }\n# @route"), "unknown schema"),
        "dup body": (good.replace("# @route GET /a", "# @schema A { x: string }\n# @route POST /a\n# @body A\n# @body A"), "two @body"),
        "body on GET": (good.replace("# @route GET /a", "# @schema A { x: string }\n# @route GET /a\n# @body A"), "not allowed on GET"),
        "body on HEAD": (good.replace("# @route GET /a", "# @schema A { x: string }\n# @route HEAD /a\n# @body A"), "not allowed on GET"),
        "body on OPTIONS": (good.replace("# @route GET /a", "# @schema A { x: string }\n# @route OPTIONS /a\n# @body A"), "not allowed on GET"),
        "body without route": (good.replace('# @route GET /a\n# @auth scheme="none"', "# @schema A { x: string }\n# @body A"), "@body without @route"),
        "unclosed schema blank": (good.replace("# @route", "# @schema A {\n#   x: string\n\n# @route"), "unclosed @schema"),
        "unclosed schema code": (good.replace("# @route", "# @schema A {\n#   x: string\nconst X = 1\n# @route"), "unclosed @schema"),
        "unclosed schema eof": (good + "\n# @schema A {\n#   x: string\n", "unclosed @schema"),
        "nested array type": (good.replace("# @route", "# @schema A { x: array<array<string>> }\n# @route"), "invalid field type"),
        "nested bare array type": (good.replace("# @route", "# @schema A { x: array<array> }\n# @route"), "invalid field type"),
        "bare array type": (good.replace("# @route", "# @schema A { x: array }\n# @route"), "invalid field type"),
        "schema name over 106 bytes": (good.replace("# @route", f"# @schema {'S' * 107} {{ x: string }}\n# @route"), "schema name too long"),
        "schema+field over 110 bytes": (good.replace("# @route", f"# @schema {'S' * 60} {{ {'f' * 51}: string }}\n# @route"), "schema and field name too long"),
        "schema 106 + field 5 over 110": (good.replace("# @route", f"# @schema {'S' * 106} {{ f1234: string }}\n# @route"), "schema and field name too long"),
        "self cyclic schema": (good.replace("# @route", "# @schema A { a: A }\n# @route"), "cyclic schema"),
        "mutual cyclic schema": (good.replace("# @route", "# @schema A { b: B }\n# @schema B { a: array<A> }\n# @route"), "cyclic schema"),
        "reserved schema name": (good.replace("# @route", "# @schema string { x: integer }\n# @route"), "invalid schema name"),
    }
    for name, (text, word) in cases.items():
        path = work / "m.rul"
        path.write_bytes(text.encode("utf-8"))
        out = work / "err"
        out.mkdir(exist_ok=True)
        done = subprocess.run([str(ENZY), "gen", "--out", str(out), str(path)], capture_output=True, text=True)
        check(done.returncode == 1, f"{name}: exit {done.returncode} {done.stderr}")
        head, _, rest = done.stderr.partition(": ")
        file, _, line = head.rpartition(":")
        check(file == str(path) and line.isdigit(), f"{name}: not file:line: message: {done.stderr!r}")
        if name == "utf8 bom":
            check(line == "1", f"{name}: expected line 1, got {done.stderr!r}")
        check(word in rest, f"{name}: {done.stderr!r}")
        check(not list(out.iterdir()), f"{name}: a file was written")
    done = subprocess.run([str(ENZY), "gen", "--nope"], capture_output=True, text=True)
    check(done.returncode == 2, f"usage: exit {done.returncode}")
    return len(cases) + 1


def generator_regressions(work):
    """Regressions for capabilities, 1 MiB files, limits, multi-file checks, and CLI flags."""
    good = '''cap 0x0
export region enzy.buf 0
export func m::h 0
proof 1 rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain
proof auto rule=func_sig target=0 lo=1 hi=i64 witness=i64
func_region_effect func=0 slot=0 pre=owned post=owned
# contact dev@example.com
# dev@example.com
# @route GET /a
# @auth scheme="none"
Func m::h
local %ctx = 0
Return 0
End 0
'''
    count = 0

    # Group 1: valid Rul 1.3.3 capabilities (all 11 flags, case-insensitive, CAP_ prefix, NONE, hex)
    cap_cases = [
        ("cap NET|CLOCK|DIVERGE|FFI", "cap 1224"),
        ("cap 0x4C8", "cap 1224"),
        ("cap NET_RING|STORAGE_DMA|GPU_DISPATCH|DIVERGE|FS_READ|FS_WRITE|NET|CLOCK|STDIO|TASK|FFI", "cap 2047"),
        ("cap cap_none|net_ring|storage_dma|gpu_dispatch|cap_task|cap_ffi", "cap 1743"),
        ("cap CAP_NONE", "cap 200"),
    ]
    for idx, (cap_line, want_cap) in enumerate(cap_cases):
        p = work / f"cap_{idx}.rul"
        p.write_text(good.replace("cap 0x0", cap_line))
        out = work / f"cap_out_{idx}"
        out.mkdir()
        done = run(str(ENZY), "gen", "--out", str(out), str(p))
        gen_text = (out / "enzy_entry.gen.rul").read_text()
        check(f"\n{want_cap}\n" in gen_text, f"{cap_line}: want {want_cap}, got header {gen_text[:200]!r}")
        count += 1

    # Group 2: valid <= 1 MiB files must never hit Loop proof=1 trap (exit 70)
    # 2a: 1,048,575 bytes with one huge comment line
    p_long = work / "long_comment.rul"
    pad_len = 1048575 - len(good.encode()) - 3  # "# " + pad + "\n"
    p_long.write_text("# " + ("a" * pad_len) + "\n" + good)
    check(p_long.stat().st_size == 1048575, f"unexpected size {p_long.stat().st_size}")
    out_long = work / "out_long"
    out_long.mkdir()
    done = subprocess.run([str(ENZY), "gen", "--out", str(out_long), str(p_long)], capture_output=True, text=True)
    check(done.returncode == 0, f"1 MiB comment line: exit {done.returncode} {done.stderr}")
    count += 1

    # 2b: 1,048,576 bytes filled with blank lines ('\n')
    p_nl = work / "many_newlines.rul"
    nl_pad = 1048576 - len(good.encode())
    p_nl.write_text(("\n" * nl_pad) + good)
    check(p_nl.stat().st_size == 1048576, f"unexpected size {p_nl.stat().st_size}")
    out_nl = work / "out_nl"
    out_nl.mkdir()
    done = subprocess.run([str(ENZY), "gen", "--out", str(out_nl), str(p_nl)], capture_output=True, text=True)
    check(done.returncode == 0, f"1 MiB blank lines: exit {done.returncode} {done.stderr}")
    count += 1

    # Group 3: single file > 1 MiB vs total input too large vs LIMIT_OUT vs >64 files
    # 3a: single file > 1 MiB
    p_over = work / "over_1mib.rul"
    p_over.write_bytes(b"\n" * (1048576 - len(good.encode()) + 1) + good.encode())
    out_over = work / "out_over"
    out_over.mkdir()
    done = subprocess.run([str(ENZY), "gen", "--out", str(out_over), str(p_over)], capture_output=True, text=True)
    check(done.returncode == 1 and "file too large" in done.stderr and "total" not in done.stderr,
          f"over 1 MiB: exit {done.returncode} {done.stderr!r}")
    count += 1

    # 3b: total input approaching 16 MiB (15 x 1 MiB + 900 KiB ~= 16.64 MiB) must exit 1 cleanly, never trap
    filler = b"# " + (b"x" * (1048576 - 3)) + b"\n"
    f_1mib = work / "filler_1m.rul"
    f_1mib.write_bytes(filler)
    f_900k = work / "filler_900k.rul"
    f_900k.write_bytes(b"# " + (b"y" * (900 * 1024 - 3)) + b"\n")
    out_tot = work / "out_tot"
    out_tot.mkdir()
    args_tot = [str(ENZY), "gen", "--out", str(out_tot), str(p_nl)] + [str(f_1mib)] * 14 + [str(f_900k)]
    done = subprocess.run(args_tot, capture_output=True, text=True)
    check(done.returncode == 1 and "total input too large" in done.stderr,
          f"total input ~16.64 MiB: exit {done.returncode} {done.stderr!r}")
    count += 1

    # 3c: output exceeding 4 MiB must print an error message to stderr (not exit silently)
    lines = ["cap 0x0"]
    for r in range(58):
        lines.append(f"export region r.x{r} {r}")
    for f in range(256):
        lines.append(f"export func m::f{f} {f}")
    for r in range(58):
        lines.append(f"proof auto rule=region_decl target={r} lo=0 hi=64 witness=i64:plain")
    for f in range(256):
        lines.append(f"proof auto rule=func_sig target={f} lo=1 hi=i64 witness=i64")
    for f in range(256):
        lines.append(f"func_region_effect func={f} slots=0..=57 pre=owned post=owned")
    seg_base = "/".join(f"s{i}" for i in range(15))
    pad = "a" * 500
    for f in range(256):
        lines.append(f"# @route GET /{seg_base}/{pad}_{f}")
        lines.append('# @auth scheme="hmac" scope="s1" rate_limit="10/m"')
        lines.append(f"Func m::f{f}")
        lines.append("local %ctx = 0")
        lines.append("Return 0")
        lines.append("End 0")
    p_bigout = work / "big_out.rul"
    p_bigout.write_text("\n".join(lines) + "\n")
    out_big = work / "out_big"
    out_big.mkdir()
    done = subprocess.run([str(ENZY), "gen", "--out", str(out_big), str(p_bigout)], capture_output=True, text=True)
    check(done.returncode == 1 and "4 MiB" in done.stderr and not list(out_big.iterdir()),
          f"LIMIT_OUT: exit {done.returncode} {done.stderr!r}")
    count += 1

    # 3d: > 64 input files must exit 1 with a clear message (not usage exit 2)
    p_one = work / "one.rul"
    p_one.write_text(good)
    done = subprocess.run([str(ENZY), "gen"] + [str(p_one)] * 65, capture_output=True, text=True)
    check(done.returncode == 1 and "too many input files (max 64)" in done.stderr,
          f">64 files: exit {done.returncode} {done.stderr!r}")
    count += 1

    # Group 5: duplicate handler/hook function name across multiple files
    p_a = work / "dup_a.rul"
    p_b = work / "dup_b.rul"
    p_a.write_text(good)
    p_b.write_text(good.replace("/a", "/b"))
    out_dup = work / "out_dup"
    out_dup.mkdir()
    done = subprocess.run([str(ENZY), "gen", "--out", str(out_dup), str(p_a), str(p_b)], capture_output=True, text=True)
    check(done.returncode == 1 and "duplicate function name" in done.stderr and str(p_b) in done.stderr,
          f"dup func across files: exit {done.returncode} {done.stderr!r}")
    count += 1

    # Group 6: CLI --listen and --out validation
    bad_cli = [
        ["--listen", "0x7f.0.0.1:80", str(p_one)],
        ["--listen", "010.0.0.1:80", str(p_one)],
        ["--listen", "127.0.0.1:080", str(p_one)],
        ["--listen", "127.0.0.1:0", str(p_one)],
        ["--listen", "127.0.0.1:65536", str(p_one)],
        ["--listen", "127.0.0.1:8080", "--listen", "127.0.0.1:8081", str(p_one)],
        ["--out", str(out_dup), "--out", str(out_dup), str(p_one)],
        ["--out", "", str(p_one)],
        ["--reuseport", "--reuseport", str(p_one)],
    ]
    for cli_args in bad_cli:
        done = subprocess.run([str(ENZY), "gen", *cli_args], capture_output=True, text=True)
        check(done.returncode == 2, f"CLI {cli_args}: want exit 2, got {done.returncode} {done.stderr!r}")
        count += 1

    # Valid --listen 0.0.0.0:8080 (exact "0" octets allowed); app without @body has no json.* regions
    out_zero = work / "out_zero"
    out_zero.mkdir()
    run(str(ENZY), "gen", "--listen", "0.0.0.0:8080", "--out", str(out_zero), str(p_one))
    zero_text = (out_zero / "enzy_entry.gen.rul").read_text()
    check("enzy_reactor::listen(0, 8080)" in zero_text, "0.0.0.0:8080 did not emit listen(0, 8080)")
    check("enzy_reactor::config" not in zero_text, "default gen without --reuseport must not emit config")
    check("json.src" not in zero_text and "enzy_schema::" not in zero_text,
          "app without @body must not add json_tape regions or enzy_schema imports")
    check(not (out_zero / "enzy_schema.gen.rul").exists(),
          "app without @schema must not emit enzy_schema.gen.rul")
    count += 1

    # Help mentions --reuseport
    help_gen = run(str(ENZY), "gen", "--help")
    check("[--reuseport]" in help_gen.stdout, f"gen --help missing --reuseport: {help_gen.stdout!r}")
    count += 1

    # App with @schema but NO @body must still keep the exact 5 runtime regions in enzy_entry.gen.rul
    p_schonly = work / "schema_only.rul"
    p_schonly.write_text(good.replace("# @route", "# @schema Unused { x: string }\n# @route"))
    out_schonly = work / "out_schonly"
    out_schonly.mkdir()
    run(str(ENZY), "gen", "--out", str(out_schonly), str(p_schonly))
    schonly_entry = (out_schonly / "enzy_entry.gen.rul").read_text()
    check("json.src" not in schonly_entry and "enzy_schema::" not in schonly_entry,
          "app with @schema but no @body must not add json_tape regions to entry")
    count += 1

    # Multi-file forward schema references + empty schema: link plain and --optimize
    p_mf1 = work / "mf1.rul"
    p_mf2 = work / "mf2.rul"
    p_mf1.write_text('''cap 0x0
export func mf::post 0
proof auto rule=func_sig target=0 lo=1 hi=i64 witness=i64
proof auto rule=func_region_effect func=0 slot=none pre=owned post=owned
# @schema Outer { inner: Inner, empty: Empty? }
# @route POST /mf
# @auth scheme="none"
# @body Outer
Func mf::post
local %ctx = 0
Return 0
End 0
''')
    p_mf2.write_text('''cap 0x0
export func mf2::noop 0
proof auto rule=func_sig target=0 lo=0 hi=0 witness=i64
proof auto rule=func_region_effect func=0 slot=none pre=owned post=owned
# @schema Empty { }
# @schema Inner { val: integer }
Func mf2::noop
Return 0
End 0
''')
    out_mf = work / "out_mf"
    out_mf.mkdir()
    run(str(ENZY), "gen", "--out", str(out_mf), str(p_mf1), str(p_mf2))
    run("rul", "check", "--module", str(out_mf / "enzy_schema.gen.rul"))
    run("rul", "check", "--module", str(out_mf / "enzy_entry.gen.rul"))
    for flags in ([], ["--optimize"]):
        run("rul", "link", *flags, *RUNTIME, JSON_TAPE,
            str(out_mf / "enzy_schema.gen.rul"), str(p_mf1), str(p_mf2), str(out_mf / "enzy_entry.gen.rul"),
            "-o", str(out_mf / "mf.rl"), "--entry", "app::main")
    count += 1

    # Boundary exact-fit 128-byte export names (schema len 106 + field len 4; schema len 60 + field len 50)
    # and schema name starting with 'array' inside array<...> (array<arrayItem>)
    p_lim = work / "schema_limits.rul"
    s106 = "S" * 106
    s60 = "T" * 60
    f50 = "f" * 50
    p_lim.write_text(f'''cap 0x0
export func lim::post 0
proof auto rule=func_sig target=0 lo=1 hi=i64 witness=i64
proof auto rule=func_region_effect func=0 slot=none pre=owned post=owned
# @schema arrayItem {{ sku: string }}
# @schema {s106} {{ f123: string, arr: array<arrayItem>? }}
# @schema {s60} {{ {f50}: integer }}
# @route POST /lim
# @auth scheme="none"
# @body {s106}
Func lim::post
local %ctx = 0
Return 0
End 0
''')
    out_lim = work / "out_lim"
    out_lim.mkdir()
    run(str(ENZY), "gen", "--out", str(out_lim), str(p_lim))
    run("rul", "check", "--module", str(out_lim / "enzy_schema.gen.rul"))
    run("rul", "check", "--module", str(out_lim / "enzy_entry.gen.rul"))
    for flags in ([], ["--optimize"]):
        run("rul", "link", *flags, *RUNTIME, JSON_TAPE,
            str(out_lim / "enzy_schema.gen.rul"), str(p_lim), str(out_lim / "enzy_entry.gen.rul"),
            "-o", str(out_lim / "lim.rl"), "--entry", "app::main")
    count += 1

    return count


def test_init_negative(work):
    """@init returning < 0 must abort startup before listening."""
    app = work / "init_fail.rul"
    app.write_text('''cap 0x0
export func bad::boot 0
export func bad::ok 1
proof auto rule=func_sig target=0 lo=0 hi=0 witness=i64
proof auto rule=func_sig target=1 lo=1 hi=i64 witness=i64
proof auto rule=func_region_effect func=0 slot=none pre=owned post=owned
proof auto rule=func_region_effect func=1 slot=none pre=owned post=owned
# @init
Func bad::boot
Return -1
End 0
# @route GET /ok
# @auth scheme="none"
Func bad::ok
local %ctx = 0
Return 0
End 0
''')
    out = work / "init_fail_out"
    out.mkdir()
    port = free_port()
    run(str(ENZY), "gen", "--listen", f"127.0.0.1:{port}", "--out", str(out), str(app))
    entry = str(out / "enzy_entry.gen.rul")
    for mode, flags in (("plain", []), ("optimize", ["--optimize"])):
        rl, exe = str(out / f"{mode}.rl"), str(out / mode)
        run("rul", "link", *flags, *RUNTIME, str(app), entry, "-o", rl, "--entry", "app::main")
        run("rul", "build", rl, "-o", exe)
        done = subprocess.run([exe], capture_output=True, timeout=5)
        check(done.returncode != 0, f"@init < 0 ({mode}): expected non-zero exit, got 0")


def test_reuseport_gen(work):
    """enzy gen --reuseport emits config(7, 1) before listen, rejects post-listen config(7, 1), and runs 2 workers."""
    app = work / "rp_app.rul"
    app.write_text('''cap NET|CLOCK|DIVERGE
default fg=1 pol=simd
import region enzy.buf 0
import region enzy.meta 1
import region enzy.slots 2
import region enzy.events 3
import func enzy_wire::begin 0
import func enzy_reactor::config 1
export func rp::ok 2
export func rp::post_cfg 3
proof auto rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain
proof auto rule=region_decl target=1 lo=65536 hi=65536 witness=i64:plain
proof auto rule=region_decl target=2 lo=4096 hi=4096 witness=i64:plain
proof auto rule=region_decl target=3 lo=1024 hi=1024 witness=i64:plain
proof auto rule=func_sig target=0 lo=3 hi=i64,i64,i64 witness=i64
proof auto rule=func_sig target=1 lo=2 hi=i64,i64 witness=i64
proof auto rule=func_sig target=2 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=3 lo=1 hi=i64 witness=i64
func_region_effect func=0 slots=0,1 pre=owned post=owned
func_region_effect func=1 slots=0,1,2,3 pre=owned post=owned
func_region_effect func=2 slots=0,1 pre=owned post=owned
func_region_effect func=3 slots=0,1,2,3 pre=owned post=owned
# @route GET /ok
# @auth scheme="none"
Func rp::ok
local %ctx = 0
$b = Call enzy_wire::begin(%ctx, 200, 0)
Return 0
End 0
# @route GET /after-listen
# @auth scheme="none"
Func rp::post_cfg
local %ctx = 0
$r = Call enzy_reactor::config(7, 1)
$bad = CmpEq $r -1
If $bad
  $b = Call enzy_wire::begin(%ctx, 200, 0)
  Return 0
End
Return 500
End 0
''')
    port = free_port()
    out = work / "rp_out"
    out.mkdir()
    run(str(ENZY), "gen", "--listen", f"127.0.0.1:{port}", "--reuseport", "--out", str(out), str(app))
    entry_path = out / "enzy_entry.gen.rul"
    entry_text = entry_path.read_text("utf-8")
    check("import func enzy_reactor::config " in entry_text, "missing enzy_reactor::config import")
    cfg_pos = entry_text.find("Call enzy_reactor::config(7, 1)")
    lst_pos = entry_text.find(f"Call enzy_reactor::listen(2130706433, {port})")
    check(cfg_pos >= 0 and lst_pos > cfg_pos, "config(7, 1) not emitted before listen()")
    run("rul", "check", "--module", str(entry_path))
    for mode, flags in (("plain", []), ("optimize", ["--optimize"])):
        rl, exe = str(out / f"rp_{mode}.rl"), str(out / f"rp_{mode}")
        run("rul", "link", *flags, *RUNTIME, str(app), str(entry_path), "-o", rl, "--entry", "app::main")
        run("rul", "build", rl, "-o", exe)
        p1 = subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p2 = None
        try:
            deadline = time.time() + 5
            while True:
                try:
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                    break
                except OSError:
                    check(p1.poll() is None, f"rp worker 1 ({mode}) exited at start")
                    check(time.time() < deadline, f"rp worker 1 ({mode}) did not listen")
                    time.sleep(0.02)
            p2 = subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.15)
            check(p1.poll() is None and p2.poll() is None, f"rp worker 2 ({mode}) failed to share port")
            for _ in range(32):
                c = Client(port)
                c.send(message("GET", "/ok"))
                expect(c.read(), 200, b"")
                c.sock.close()
            c = Client(port)
            c.send(message("GET", "/after-listen"))
            expect(c.read(), 200, b"")
            c.sock.close()
            check(p1.poll() is None and p2.poll() is None, f"rp workers ({mode}) exited during requests")
        finally:
            for p in (p1, p2):
                if p is not None:
                    p.kill()
                    p.wait()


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
        try:
            print(f"PASS generator regressions ({generator_regressions(work)} cases)")
        except AssertionError:
            failed += 1
            print("FAIL generator regressions")
            traceback.print_exc()
        try:
            test_init_negative(work)
            print("PASS @init < 0 aborts startup (plain + --optimize)")
        except (AssertionError, subprocess.TimeoutExpired):
            failed += 1
            print("FAIL @init < 0 aborts startup")
            traceback.print_exc()
        try:
            test_reuseport_gen(work)
            print("PASS enzy gen --reuseport 2 workers on one port (plain + --optimize)")
        except (AssertionError, OSError, subprocess.TimeoutExpired):
            failed += 1
            print("FAIL enzy gen --reuseport")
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
