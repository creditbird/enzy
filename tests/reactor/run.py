#!/usr/bin/env python3
"""Functional tests of enzy_reactor on real sockets (standard library only).

Usage: run.py --binary <gate_app> [name ...]

The binary is tests/support/gate_app.rul linked with the three runtime modules.
Each test starts its own server on a free port and stops only that process.
Exit status is 0 when every test passes.
"""

import argparse
import json
import os
import random
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback

KEY = "gate-app-test-key-0001"
MAX_BODY = 507904
BIG = bytes(97 + i % 26 for i in range(26)) * (1000000 // 26 + 1)
BIG = BIG[:1000000]
# The kernel grows a socket's send buffer by itself, up to this limit. This many
# responses of that size never fit, so a client that does not read stalls them.
with open("/proc/sys/net/ipv4/tcp_wmem") as limits:
    STALL = int(limits.read().split()[2]) // len(BIG) + 2
BINARY = None


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, *options, expect_exit=False):
        self.port = free_port()
        self.log = tempfile.TemporaryFile()
        self.clients = []
        self.expect_exit = expect_exit
        self.proc = subprocess.Popen(
            [BINARY, str(self.port), *options],
            stdout=subprocess.DEVNULL,
            stderr=self.log,
        )
        deadline = time.time() + 3
        while True:
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return
            except OSError:
                check(self.proc.poll() is None, "server exited at start")
                check(time.time() < deadline, "server does not listen")
                time.sleep(0.02)

    def __enter__(self):
        return self

    def __exit__(self, kind, value, tb):
        alive = self.proc.poll() is None
        for c in self.clients:
            c.close()
        self.proc.kill()
        self.proc.wait()
        self.log.close()
        if kind is None and not self.expect_exit:
            check(alive, "server exited during the test")

    def client(self, rcvbuf=None, mss=None):
        c = Client(self.port, rcvbuf, mss)
        self.clients.append(c)
        return c

    def stop(self):
        """Suspends the server and returns once it has stopped, so that everything sent
        before resume() reaches it in the same turn."""
        self.proc.send_signal(signal.SIGSTOP)
        _, status = os.waitpid(self.proc.pid, os.WUNTRACED)
        check(os.WIFSTOPPED(status), "server exited")

    def resume(self):
        self.proc.send_signal(signal.SIGCONT)

    def stderr(self):
        self.log.seek(0)
        return self.log.read()

    def stat(self):
        c = Client(self.port)
        try:
            status, _, body = c.request("GET", "/stat")
        finally:
            c.close()
        check(status == 200, "stat status %d" % status)
        return {int(k): v for k, v in json.loads(body).items()}


def request_bytes(method, path, headers=(), body=b"", version="1.1", length=True):
    lines = ["%s %s HTTP/%s" % (method, path, version), "Host: test"]
    lines += ["%s: %s" % h for h in headers]
    if length and (body or method == "POST"):
        lines.append("Content-Length: %d" % len(body))
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


class Client:
    def __init__(self, port, rcvbuf=None, mss=None):
        self.sock = socket.socket()
        if rcvbuf:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        if mss:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_MAXSEG, mss)
        self.sock.settimeout(10)
        self.sock.connect(("127.0.0.1", port))
        self.buf = bytearray()

    def close(self):
        self.sock.close()

    def reset(self):
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        self.sock.close()

    def send(self, data):
        self.sock.sendall(data)

    def more(self):
        data = self.sock.recv(262144)
        self.buf += data
        return len(data)

    def response(self, head=False):
        while True:
            end = self.buf.find(b"\r\n\r\n")
            if end >= 0:
                break
            check(self.more() > 0, "closed inside the headers: %r" % bytes(self.buf[:200]))
        lines = bytes(self.buf[:end]).decode("latin-1").split("\r\n")
        status = int(lines[0].split()[1])
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.lower()] = value.strip()
        n = 0 if head or status < 200 else int(headers.get("content-length", "0"))
        total = end + 4 + n
        while len(self.buf) < total:
            check(self.more() > 0, "closed inside the body: %d of %d" % (len(self.buf), total))
        body = bytes(self.buf[end + 4 : total])
        del self.buf[:total]
        return status, headers, body

    def request(self, method, path, headers=(), body=b""):
        self.send(request_bytes(method, path, headers, body))
        return self.response(head=method == "HEAD")

    def quiet(self, seconds):
        """Nothing arrives and the connection stays open for this long."""
        if self.buf:
            return False
        return not select.select([self.sock], [], [], seconds)[0]

    def eof(self, seconds=5):
        """The server closes without sending anything else."""
        check(not self.buf, "unread bytes before close: %r" % bytes(self.buf[:100]))
        self.sock.settimeout(seconds)
        try:
            data = self.sock.recv(65536)
        except ConnectionResetError:
            return
        check(data == b"", "expected a close, got %r" % data[:100])


def expect(response, status, body=None):
    got, headers, data = response
    check(got == status, "status %d, expected %d: %r" % (got, status, data[:200]))
    if body is not None:
        check(data == body, "body %r, expected %r" % (data[:100], body[:100]))
    return headers


def pieces(client, data, low, high, pause=0.0):
    at = 0
    while at < len(data):
        n = random.randint(low, high)
        client.send(data[at : at + n])
        at += n
        if pause:
            time.sleep(pause)


def chunked(body, low, high):
    out = bytearray()
    at = 0
    while at < len(body):
        n = random.randint(low, high)
        part = body[at : at + n]
        out += b"%x\r\n" % len(part) + part + b"\r\n"
        at += len(part)
    return bytes(out) + b"0\r\n\r\n"


# 1
def test_keepalive_and_pipelining():
    with Server() as srv:
        c = srv.client()
        for i in range(200):
            expect(c.request("GET", "/num/%d" % i), 200, b'{"n":%d}' % i)
        c.send(b"".join(request_bytes("GET", "/num/%d" % i) for i in range(1000)))
        for i in range(1000):
            expect(c.response(), 200, b'{"n":%d}' % i)
        expect(c.request("GET", "/nope"), 404)
        check(srv.stat()[2] >= 2, "accepted count")


# 2
def test_echo():
    with Server() as srv:
        c = srv.client()
        for size in (0, 1, 5000, 65537, MAX_BODY):
            body = random.randbytes(size)
            pieces(c, request_bytes("POST", "/echo", body=body), 1000, 40000, 0.001)
            expect(c.response(), 200, body)
        for size, low, high in ((1, 1, 1), (30000, 1, 500), (MAX_BODY, 2000, 16000)):
            body = random.randbytes(size)
            head = request_bytes("POST", "/echo", [("Transfer-Encoding", "chunked")], length=False)
            pieces(c, head + chunked(body, low, high), 1000, 40000, 0.001)
            expect(c.response(), 200, body)
        small = request_bytes("POST", "/echo", [("Transfer-Encoding", "chunked")], length=False)
        for byte in small + chunked(b"split anywhere", 1, 4):
            c.send(bytes([byte]))
            time.sleep(0.001)
        expect(c.response(), 200, b"split anywhere")
        # Partial requests that reach the end of the buffer are moved to its start.
        bodies = [random.randbytes(200000) for _ in range(6)]
        data = b"".join(request_bytes("POST", "/echo", body=b) for b in bodies)
        sender = data
        c.sock.setblocking(False)
        got = []
        while len(got) < len(bodies):
            r, w, _ = select.select([c.sock], [c.sock] if sender else [], [], 10)
            check(r or w, "pipelined echo stalled")
            if w:
                sender = sender[c.sock.send(sender[:65536]) :]
            if r:
                check(c.more() > 0, "closed during pipelined echo")
            while True:
                end = c.buf.find(b"\r\n\r\n")
                if end < 0 or len(c.buf) < end + 4 + 200000:
                    break
                got.append(c.response())
        c.sock.settimeout(10)
        for response, body in zip(got, bodies):
            expect(response, 200, body)

        head = request_bytes("POST", "/echo", [("Expect", "100-continue"), ("Content-Length", "4")], length=False)
        c.send(head)
        expect(c.response(), 100)
        c.send(b"ping")
        expect(c.response(), 200, b"ping")

        one = srv.client()
        one.send(request_bytes("GET", "/plain", version="1.0"))
        expect(one.response(), 200, b'{"ok":true}')
        one.eof()
        closing = srv.client()
        headers = expect(closing.request("GET", "/plain", [("Connection", "close")]), 200)
        check(headers.get("connection") == "close", "no Connection: close")
        closing.eof()
        large = srv.client()
        large.send(request_bytes("POST", "/echo", [("Content-Length", str(MAX_BODY + 1))], length=False))
        expect(large.response(), 413)


# 3
def test_defer_and_resume():
    with Server() as srv:
        a, b, ctl = srv.client(), srv.client(), srv.client()
        a.send(request_bytes("GET", "/hold"))
        b.send(request_bytes("GET", "/hold"))
        check(a.quiet(0.2), "held request was answered")
        check(srv.stat()[7] == 2, "deferred count")
        expect(ctl.request("GET", "/ready?release=1"), 200, b'{"released":2}')
        expect(a.response(), 200, b'{"held":true}')
        expect(b.response(), 200, b'{"held":true}')
        check(srv.stat()[7] == 0, "deferred count after release")
        expect(a.request("GET", "/plain"), 200)

        gone, stays = srv.client(), srv.client()
        gone.send(request_bytes("GET", "/hold"))
        stays.send(request_bytes("GET", "/hold"))
        check(stays.quiet(0.2), "held request was answered")
        gone.reset()
        time.sleep(0.2)
        check(srv.stat()[7] == 2, "slot given back before resume")
        check(b"resume=0" not in srv.stderr(), "resume ran early")
        expect(ctl.request("GET", "/ready?release=1"), 200, b'{"released":2}')
        expect(stays.response(), 200, b'{"held":true}')
        check(srv.stderr().count(b"resume=0") == 1, "resume of a gone client: %r" % srv.stderr())
        check(srv.stat()[7] == 0, "deferred count at the end")


# 4
def test_forgotten_request():
    with Server() as srv:
        c = srv.client()
        expect(c.request("GET", "/forget"), 500)
        expect(c.request("GET", "/plain"), 200, b'{"ok":true}')


def answered_while_sending(client, head, status):
    """The whole error response arrives although the client keeps sending."""
    client.send(head)
    client.sock.setblocking(False)
    block = b"x" * 65536
    left = 6 * 1024 * 1024
    got = bytearray()
    end = time.time() + 5
    closed = False
    while not closed and time.time() < end:
        r, w, _ = select.select([client.sock], [client.sock] if left > 0 else [], [], 1)
        if r:
            data = client.sock.recv(65536)
            closed = not data
            got += data
            if got.endswith(b"}}"):
                break
        if w:
            try:
                left -= client.sock.send(block)
            except (BrokenPipeError, ConnectionResetError):
                left = 0
    client.sock.settimeout(10)
    client.buf = got
    expect(client.response(), status)


# 5
def test_errors_reach_a_sending_client():
    with Server() as srv:
        answered_while_sending(srv.client(), b"nonsense\r\n\r\n", 400)
        head = request_bytes("POST", "/echo", [("Content-Length", "100000000")], length=False)
        answered_while_sending(srv.client(), head, 413)
        answered_while_sending(srv.client(), b"GET / HTTP/1.1\r\nHost: a\r\nX-Long: " + b"a" * 20000, 431)
        expect(srv.client().request("GET", "/plain"), 200)


# 6
def test_deadlines():
    with Server("1=700", "2=1200", "3=1500", "4=1500") as srv:
        slow_head, slow_body, idle = srv.client(), srv.client(), srv.client()
        start = time.time()
        slow_head.send(b"GET /plain HTTP/1.1\r\nHost")
        slow_body.send(request_bytes("POST", "/echo", [("Content-Length", "10")], length=False) + b"abc")
        expect(idle.request("GET", "/plain"), 200)
        expect(slow_head.response(), 408)
        took = time.time() - start
        check(0.6 < took < 1.5, "header deadline after %.2f s" % took)
        slow_head.eof()
        expect(slow_body.response(), 408)
        took = time.time() - start
        check(1.1 < took < 2.0, "body deadline after %.2f s" % took)
        idle.eof()
        took = time.time() - start
        check(1.4 < took < 2.5, "idle close after %.2f s" % took)

        deaf = srv.client(rcvbuf=4096)
        deaf.send(request_bytes("GET", "/big") * STALL)
        time.sleep(3.5)
        total = 0
        try:
            while True:
                n = deaf.sock.recv(262144)
                if not n:
                    break
                total += len(n)
        except ConnectionResetError:
            pass
        check(total < STALL * len(BIG), "a client that does not read was not closed")
        check(srv.stat()[1] == 1, "connections left open")


# 7
def test_big_and_half_close():
    with Server() as srv:
        c = srv.client(rcvbuf=8192)
        c.send(request_bytes("GET", "/big") * 3)
        for _ in range(3):
            while b"\r\n\r\n" not in c.buf or len(c.buf) < c.buf.find(b"\r\n\r\n") + 4 + 1000000:
                data = c.sock.recv(32768)
                check(data, "closed inside /big")
                c.buf += data
                time.sleep(0.001)
            expect(c.response(), 200, BIG)
        half = srv.client()
        half.send(request_bytes("GET", "/big"))
        half.sock.shutdown(socket.SHUT_WR)
        expect(half.response(), 200, BIG)
        half.eof()
        several = srv.client()
        several.send(b"".join(request_bytes("GET", "/num/%d" % i) for i in range(40)))
        several.sock.shutdown(socket.SHUT_WR)
        for i in range(40):
            expect(several.response(), 200, b'{"n":%d}' % i)
        several.eof()


def hold(srv, n):
    held = []
    for _ in range(n):
        c = srv.client()
        c.send(request_bytes("GET", "/hold"))
        held.append(c)
    # /stat is an ordinary request: with every general slot taken it is refused.
    if n < 125:
        wait_stat(srv, 7, n)
    else:
        time.sleep(0.3)
    return held


def wait_stat(srv, key, value):
    end = time.time() + 3
    while True:
        got = srv.stat()[key]
        if got == value:
            return
        check(time.time() < end, "stat %d is %d, expected %d" % (key, got, value))
        time.sleep(0.02)


def refused(client):
    headers = expect(client.response(), 503)
    check(headers.get("retry-after") == "1", "503 without Retry-After: 1")
    check(headers.get("connection") == "close", "503 without Connection: close")
    client.eof()


def release(srv, held):
    c = srv.client()
    expect(c.request("GET", "/ready?release=1"), 200, b'{"released":%d}' % len(held))
    for h in held:
        expect(h.response(), 200, b'{"held":true}')


# 8 and 9
def test_full_slots():
    with Server() as srv:
        held = hold(srv, 126)
        for method, path in (("GET", "/health"), ("HEAD", "/health"), ("GET", "/ready?x=1"), ("HEAD", "/ready")):
            c = srv.client()
            expect(c.request(method, path), 200)
            expect(c.request("GET", "/health"), 200)
        for path in ("/plain", "/hold", "/healthz"):
            c = srv.client()
            c.send(request_bytes("GET", path))
            refused(c)
        post = srv.client()
        post.send(request_bytes("POST", "/health", body=b"x"))
        refused(post)

        # A request that may still become a health check waits 250 ms.
        late = srv.client()
        late.send(b"GET /hea")
        time.sleep(0.05)
        late.send(b"lth HTTP/1.1\r\nHost: a\r\n\r\n")
        expect(late.response(), 200, b"ok")
        never = srv.client()
        start = time.time()
        never.send(b"HEAD /ready")
        refused_after = expect(never.response(), 503)
        took = time.time() - start
        check(refused_after.get("retry-after") == "1" and 0.2 < took < 0.6, "waited %.2f s" % took)
        other = srv.client()
        other.send(b"POST /ec")
        refused(other)

        # Both reserved slots hold a waiting request: the older one gives way.
        first, second = srv.client(), srv.client()
        first.send(b"GET /he")
        time.sleep(0.02)
        second.send(b"GET /he")
        time.sleep(0.02)
        expect(srv.client().request("GET", "/health"), 200)
        refused(first)
        refused(second)  # it never completes, so it is refused after 250 ms
        release(srv, held)
        expect(srv.client().request("GET", "/plain"), 200)
        stat = srv.stat()
        check(stat[3] == 8 and stat[5] == 0, "stat %r" % stat)


def test_full_slots_concurrent_health():
    with Server() as srv:
        held = hold(srv, 126)
        health_clients = [srv.client() for _ in range(24)]
        plain_clients = [srv.client() for _ in range(8)]
        hreq = request_bytes("GET", "/health")
        preq = request_bytes("GET", "/plain")
        for c in health_clients:
            c.send(hreq)
        for c in plain_clients:
            c.send(preq)
        for c in health_clients:
            expect(c.response(), 200, b"ok")
        for c in plain_clients:
            refused(c)
        release(srv, held)


def test_full_slots_evicts_partial_requests():
    with Server() as srv:
        held = hold(srv, 125)
        partial = srv.client()
        partial.send(b"POST /echo HTTP/1.1\r\nHo")
        time.sleep(0.05)
        young = srv.client()
        young.send(b"POST /ec")
        refused(young)
        check(partial.quiet(0.05), "a young partial request was evicted")
        # A complete request replaces it at any age.
        expect(srv.client().request("GET", "/plain"), 200)
        expect(partial.response(), 408)
        partial.eof()

        old = srv.client()
        old.send(b"POST /echo HTTP/1.1\r\nHo")
        time.sleep(1.15)
        newer = srv.client()
        newer.send(b"POST /ec")
        expect(old.response(), 408)
        check(newer.quiet(0.1), "the newer partial request was not admitted")
        release(srv, held)
        stat = srv.stat()
        check(stat[3] == 1 and stat[5] == 2, "stat %r" % stat)


def test_full_slots_evicts_stalled_responses():
    with Server() as srv:
        deaf = srv.client(rcvbuf=4096)
        deaf.send(request_bytes("GET", "/big") * STALL)
        time.sleep(0.5)
        held = hold(srv, 125)
        c = srv.client()
        c.send(request_bytes("GET", "/plain"))
        refused(c)
        time.sleep(5.2)
        expect(srv.client().request("GET", "/plain"), 200)
        release(srv, held)
        stat = srv.stat()
        check(stat[3] == 1 and stat[5] == 1, "stat %r" % stat)
        total = 0
        try:
            while True:
                data = deaf.sock.recv(262144)
                if not data:
                    break
                total += len(data)
        except ConnectionResetError:
            pass
        check(total < STALL * len(BIG), "stalled connection was not closed")


def stall_health(srv):
    """A health connection in a reserved slot whose responses never all fit in the socket."""
    c = srv.client(rcvbuf=4096)
    c.send(request_bytes("GET", "/ready?big=1") * STALL)
    check(select.select([c.sock], [], [], 10)[0], "no response to a health check")
    return c


def test_no_slot_at_all():
    with Server() as srv:
        held = hold(srv, 126)
        stuck = [stall_health(srv), stall_health(srv)]
        c = srv.client()
        c.send(request_bytes("GET", "/health"))
        refused(c)
        for s in stuck:
            s.close()
        time.sleep(0.2)
        expect(srv.client().request("GET", "/health"), 200)
        release(srv, held)


class Busy:
    """A connection that pipelines one request without a pause and reads every answer.

    It connects again when a response announces that the server closes it."""

    def __init__(self, srv, path):
        self.srv = srv
        one = request_bytes("GET", path)
        self.size = len(one)
        self.data = one * (262144 // self.size + 2)
        self.ended = []
        self.open()

    def open(self):
        self.c = self.srv.client()
        self.c.sock.setblocking(False)
        self.sent = 0

    def pump(self):
        c = self.c
        try:
            at = self.sent % self.size
            self.sent += c.sock.send(self.data[at : at + 262144])
        except BlockingIOError:
            pass
        try:
            check(c.more() > 0, "a busy connection was closed without notice")
        except BlockingIOError:
            return
        close = c.buf.find(b"\r\nConnection: close\r\n")
        if close < 0:
            del c.buf[:-400]  # longer than one of these responses
            return
        del c.buf[: c.buf.rfind(b"HTTP/1.1 ", 0, close)]
        c.sock.settimeout(5)
        self.ended.append(c.response()[0])
        c.sock.shutdown(socket.SHUT_WR)
        c.eof()
        c.close()
        self.open()


def pump(busy, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for b in busy:
            b.pump()


def health_among(c, busy):
    """One health check on `c` while the others keep the server busy: the answer, within 1 s."""
    c.send(request_bytes("GET", "/health"))
    end = time.monotonic() + 1
    while not select.select([c.sock], [], [], 0)[0]:
        check(time.monotonic() < end, "a health check was not answered within 1 s")
        for b in busy:
            b.pump()
    return c.response()


def test_reserved_slots_are_shared():
    """Two connections that pipeline health checks cannot keep both reserved slots."""
    # The server writes the answer to the second one in one call, with a keep-alive header.
    for path in ("/health", "/ready?plain=1"):
        with Server() as srv:
            held = hold(srv, 126)
            busy = [Busy(srv, path), Busy(srv, path)]
            kept = srv.client()
            for _ in range(8):
                for c in (kept, srv.client()):
                    pump(busy, 0.1)
                    expect(health_among(c, busy), 200, b"ok")
            ended = busy[0].ended + busy[1].ended
            check(ended and set(ended) == {200}, "last answers of the connections closed: %r" % ended)
            for b in busy:
                b.c.close()
            release(srv, held)


def test_reserved_slots_stalled_while_busy():
    """Stalled health responses and a queue that is never empty: 503, and 200 after 5 seconds."""
    with Server() as srv:
        held = hold(srv, 124)
        busy = [Busy(srv, "/plain"), Busy(srv, "/plain")]
        pump(busy, 0.3)
        # Only now: the general slots are taken, so these two get the reserved ones.
        stuck = [srv.client(rcvbuf=4096), srv.client(rcvbuf=4096)]
        for s in stuck:
            s.send(request_bytes("GET", "/ready?big=1") * STALL)
            pump(busy, 0.3)
            check(select.select([s.sock], [], [], 0)[0], "no response to a health check")
        end = time.monotonic() + 5.2
        while time.monotonic() < end:
            pump(busy, 0.2)
            status = health_among(srv.client(), busy)[0]
            check(status in (200, 503), "status %d" % status)
        for _ in range(3):
            expect(health_among(srv.client(), busy), 200, b"ok")
        for b in busy:
            b.c.close()
        release(srv, held)
        check(srv.stat()[5] >= 1, "no stalled response was closed")


def test_connection_table_full():
    with Server() as srv:
        idle = [srv.client() for _ in range(448)]
        for c in idle:
            expect(c.request("GET", "/health"), 200)
        time.sleep(0.15)
        extra = srv.client()
        expect(extra.request("GET", "/plain"), 200)
        closed = select.select([c.sock for c in idle], [], [], 0.5)[0]
        check(len(closed) == 1, "%d connections closed" % len(closed))
        index = [c.sock for c in idle].index(closed[0])
        check(index < 8, "evicted connection %d, not one of the longest idle" % index)
        idle[index].eof()
        expect(idle[-1].request("GET", "/stat"), 200)
        stat = json.loads(idle[-1].request("GET", "/stat")[2])
        check(stat["1"] == 448 and stat["4"] == 1, "stat %r" % stat)


def test_out_of_descriptors():
    with Server() as srv:
        ctl = srv.client()
        status, _, body = ctl.request("POST", "/fds?n=2000")
        check(status == 200 and json.loads(body)["open"] > 900, "fds %r" % body)
        waiting = [srv.client() for _ in range(20)]
        for c in waiting:
            c.send(request_bytes("GET", "/plain"))
        end = time.time() + 1
        while time.time() < end:
            expect(ctl.request("GET", "/health"), 200)
            time.sleep(0.02)
        stat = json.loads(ctl.request("GET", "/stat")[2])
        check(stat["6"] >= 1 and stat["1"] == 1, "stat %r" % stat)
        check(all(c.quiet(0) for c in waiting), "answered without a descriptor")
        expect(ctl.request("POST", "/fds?n=0"), 200, b'{"open":0}')
        start = time.time()
        for c in waiting:
            expect(c.response(), 200, b'{"ok":true}')
        check(time.time() - start < 1, "listener reopened too late")


# 10
def test_port_in_use():
    with Server() as srv:
        second = subprocess.run([BINARY, str(srv.port)], capture_output=True, timeout=5)
        check(second.returncode == 1, "exit status %d" % second.returncode)
        expect(srv.client().request("GET", "/plain"), 200)


# 10b
def test_reuseport_multiprocess():
    # Out-of-range value for option 7 is rejected at startup.
    bad = subprocess.run([BINARY, str(free_port()), "7=2"], capture_output=True, timeout=5)
    check(bad.returncode == 1, "7=2 exit status %d" % bad.returncode)

    # Explicit 7=0 preserves single-listener EADDRINUSE semantics.
    with Server("7=0") as srv0:
        second0 = subprocess.run([BINARY, str(srv0.port), "7=0"], capture_output=True, timeout=5)
        check(second0.returncode == 1, "7=0 second listener exit status %d" % second0.returncode)
        expect(srv0.client().request("GET", "/plain"), 200, b'{"ok":true}')

    # Two workers sharing one loopback port with 7=1 (SO_REUSEPORT).
    port = free_port()
    log1 = tempfile.TemporaryFile()
    log2 = tempfile.TemporaryFile()
    p1 = p2 = None
    clients = []
    try:
        p1 = subprocess.Popen([BINARY, str(port), "7=1"], stdout=subprocess.DEVNULL, stderr=log1)
        deadline = time.time() + 3
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                check(p1.poll() is None, "worker 1 exited at start")
                check(time.time() < deadline, "worker 1 does not listen")
                time.sleep(0.02)

        p2 = subprocess.Popen([BINARY, str(port), "7=1"], stdout=subprocess.DEVNULL, stderr=log2)
        deadline = time.time() + 3
        while True:
            check(p2.poll() is None, "worker 2 exited at start")
            try:
                if len(os.listdir("/proc/%d/fd" % p2.pid)) >= 6:
                    break
            except OSError:
                pass
            check(time.time() < deadline, "worker 2 did not finish setup")
            time.sleep(0.02)
        time.sleep(0.05)
        check(p1.poll() is None and p2.poll() is None, "worker exited before traffic")

        # 64 independent sockets let the kernel 4-tuple hash distribute across both workers.
        nreq = 64
        clients = [Client(port) for _ in range(nreq)]
        for c in clients:
            c.send(request_bytes("GET", "/plain"))
        for c in clients:
            expect(c.response(), 200, b'{"ok":true}')
            c.close()
        clients.clear()
        check(p1.poll() is None and p2.poll() is None, "worker exited during traffic")

        # Drain one worker cleanly; wait for it to exit 0.
        d1 = Client(port)
        st1, hdr1, _ = d1.request("POST", "/drain")
        check(st1 == 200 and hdr1.get("connection") == "close", "first drain failed: %d %r" % (st1, hdr1))
        d1.eof()
        d1.close()

        deadline = time.time() + 3
        first_done = survivor = None
        first_log = survivor_log = None
        while time.time() < deadline:
            r1, r2 = p1.poll(), p2.poll()
            if r1 is not None or r2 is not None:
                if r1 is not None:
                    first_done, first_log, survivor, survivor_log = p1, log1, p2, log2
                else:
                    first_done, first_log, survivor, survivor_log = p2, log2, p1, log1
                break
            time.sleep(0.02)
        check(first_done is not None, "no worker exited after first drain")
        check(first_done.returncode == 0, "first worker exited with %d" % first_done.returncode)
        first_log.seek(0)
        check(b"drained stat8=0" in first_log.read(), "first worker missing drained marker")
        check(survivor.poll() is None, "both workers exited after one drain")

        # Query /stat on the sole surviving worker: total connections across both workers
        # before /stat is 1 (startup probe) + nreq (64) + 1 (first drain) = 66, plus 1 (/stat) = 67.
        sc = Client(port)
        st_s, _, body_s = sc.request("GET", "/stat")
        sc.close()
        check(st_s == 200, "survivor stat status %d" % st_s)
        surv_acc = json.loads(body_s)["2"]
        # Both workers must have accepted real /plain requests (>= 3 and <= 64 out of 67 total).
        check(3 <= surv_acc <= nreq, "traffic did not distribute across both workers: survivor accepted=%d" % surv_acc)

        # Drain the second worker cleanly and verify exit 0.
        d2 = Client(port)
        st2, hdr2, _ = d2.request("POST", "/drain")
        check(st2 == 200 and hdr2.get("connection") == "close", "second drain failed: %d %r" % (st2, hdr2))
        d2.eof()
        d2.close()
        rc2 = survivor.wait(timeout=3)
        check(rc2 == 0, "second worker exited with %d" % rc2)
        survivor_log.seek(0)
        check(b"drained stat8=0" in survivor_log.read(), "second worker missing drained marker")
    finally:
        for c in clients:
            c.close()
        for p in (p1, p2):
            if p is not None and p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        log1.close()
        log2.close()


# 11
def test_auth_and_rate_limit():
    with Server() as srv:
        c = srv.client()
        expect(c.request("GET", "/private"), 401)
        expect(c.request("GET", "/private", [("X-API-Key", "wrong-key-000000000000")]), 401)
        expect(c.request("GET", "/private", [("X-API-Key", KEY), ("X-API-Key", KEY)]), 401)
        expect(c.request("GET", "/private", [("X-API-Key", KEY)]), 200, b'{"tenant":"acme"}')
        for _ in range(5):
            expect(c.request("GET", "/limited", [("X-API-Key", KEY)]), 200, b'{"ok":true}')
        for _ in range(2):
            headers = expect(c.request("GET", "/limited", [("X-API-Key", KEY)]), 429)
            check(1 <= int(headers["retry-after"]) <= 120, "Retry-After %r" % headers["retry-after"])
        expect(c.request("GET", "/limited"), 401)


# 12
def test_next_event_over_one_million_turns():
    """Over 1,000,000 non-completing reads inside one next_event() call must not trap."""
    # On a busy machine the writes below can take longer than the default body deadline of 30 s.
    with Server("2=600000", "6=5000") as srv:
        head = request_bytes("POST", "/echo", [("Content-Length", "500000")], length=False)
        sends = []
        for _ in range(4):
            c = srv.client()
            c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c.send(head)
            sends.append(c.sock.send)
        s0, s1, s2, s3 = sends
        one = b"a"
        rounds = 0
        start = time.monotonic()
        try:
            for rounds in range(1, 450001):
                s0(one)
                s1(one)
                s2(one)
                s3(one)
                if (rounds & 16383) == 0:
                    rc = srv.proc.poll()
                    if rc is not None:
                        raise AssertionError(
                            "server exited with code %d after %d writes (%.2f s)"
                            % (rc, rounds * 4, time.monotonic() - start)
                        )
        except OSError as exc:
            time.sleep(0.05)
            rc = srv.proc.poll()
            raise AssertionError(
                "server exited with code %s after %d writes (%.2f s): %s"
                % (rc, rounds * 4, time.monotonic() - start, exc)
            )
        rc = srv.proc.poll()
        check(rc is None, "server exited with code %s after %d writes" % (rc, rounds * 4))
        expect(srv.client().request("GET", "/health"), 200, b"ok")


# 13
def test_drain_and_stat8():
    with Server(expect_exit=True) as srv:
        # stat(8) counts active slots (held + /stat itself).
        s0 = srv.stat()
        check(s0[8] == 1, "expected 1 active slot during /stat, got %r" % s0)

        # Idle keep-alive connections that must close immediately on drain().
        idles = [srv.client() for _ in range(4)]
        for c in idles:
            expect(c.request("GET", "/health"), 200, b"ok")

        # Deferred request (ST_DEFER) plus a half-sent releaser (ST_RECV).
        held = srv.client()
        held.send(request_bytes("GET", "/hold"))
        wait_stat(srv, 7, 1)
        check(srv.stat()[8] == 2, "expected 2 active slots (held + /stat)")

        releaser = srv.client()
        releaser.send(b"GET /ready?release=1 HTTP/1.1\r\nHo")

        # Half-sent request (ST_RECV) that will finish after drain().
        partial = srv.client()
        partial.send(request_bytes("POST", "/echo", [("Content-Length", "5")], length=False) + b"he")

        # The same with a response that the server writes in one call, with a keep-alive header.
        fast = srv.client()
        fast.send(b"GET /plain HTTP/1.1\r\nHo")

        # Second drain request started before first drain() to test idempotency.
        drain2 = srv.client()
        drain2.send(b"POST /dr")

        # Large response stalled in ST_SEND before drain().
        big = srv.client(rcvbuf=4096)
        big.send(request_bytes("GET", "/big"))
        check(select.select([big.sock], [], [], 5)[0], "big response did not start")
        time.sleep(0.05)

        # Trigger drain() and inspect JSON body + Connection: close.
        ctl = srv.client()
        status, headers, body = ctl.request("POST", "/drain")
        check(status == 200, "drain status %d" % status)
        check(headers.get("connection") == "close", "drain response missing Connection: close: %r" % headers)
        info = json.loads(body)
        check(info["pre"] == -9, "drain() before listen() returned %r, expected -9" % info["pre"])
        check(info["rc"] == 0, "first drain() returned %r" % info["rc"])
        check(info["active"] >= 5, "expected >= 5 active slots during drain, got %r" % info)
        ctl.eof()

        # (b) New connections are refused immediately.
        refused_new = False
        try:
            s = socket.create_connection(("127.0.0.1", srv.port), 1)
            s.close()
        except ConnectionRefusedError:
            refused_new = True
        check(refused_new, "new connection was accepted after drain()")

        # (b) Idle connections closed immediately.
        for c in idles:
            c.eof(seconds=1)

        # Server stays alive while in-flight slots remain.
        check(srv.proc.poll() is None, "server exited while slots were still active")

        # (b) Second drain() is idempotent and returns 0 with Connection: close.
        drain2.send(b"ain HTTP/1.1\r\nHost: test\r\nContent-Length: 0\r\n\r\n")
        st2, hdr2, body2 = drain2.response()
        check(st2 == 200 and json.loads(body2)["rc"] == 0, "second drain() failed: %d %r" % (st2, body2))
        check(hdr2.get("connection") == "close", "second drain missing Connection: close")
        drain2.eof()

        # (c) Half-sent ST_RECV completes cleanly with Connection: close; pipelined request is NOT served.
        partial.send(b"llo" + request_bytes("GET", "/plain"))
        st_p, hdr_p, body_p = partial.response()
        check(st_p == 200 and body_p == b"hello", "partial echo failed: %d %r" % (st_p, body_p))
        check(hdr_p.get("connection") == "close", "partial response missing Connection: close")
        partial.eof(seconds=2)

        fast.send(b"st: test\r\n\r\n")
        headers = expect(fast.response(), 200, b'{"ok":true}')
        check(headers.get("connection") == "close", "response written in one call missing Connection: close")
        fast.eof()

        # (c) Half-sent releaser + deferred ST_DEFER both complete with Connection: close.
        releaser.send(b"st: test\r\n\r\n")
        st_r, hdr_r, body_r = releaser.response()
        check(st_r == 200 and body_r == b'{"released":1}', "releaser failed: %d %r" % (st_r, body_r))
        check(hdr_r.get("connection") == "close", "releaser missing Connection: close")
        releaser.eof()

        st_h, hdr_h, body_h = held.response()
        check(st_h == 200 and body_h == b'{"held":true}', "held failed: %d %r" % (st_h, body_h))
        check(hdr_h.get("connection") == "close", "held missing Connection: close")
        held.eof()

        # (c) Large response in ST_SEND drains 100% of bytes and closes cleanly.
        while b"\r\n\r\n" not in big.buf or len(big.buf) < big.buf.find(b"\r\n\r\n") + 4 + len(BIG):
            chunk = big.sock.recv(65536)
            check(chunk, "big response truncated at %d bytes" % len(big.buf))
            big.buf += chunk
        expect(big.response(), 200, BIG)
        big.eof()

        # Once all active slots finish, stat(8) drops to 0 and gate_app exits immediately.
        t0 = time.monotonic()
        rc = srv.proc.wait(timeout=2)
        took = time.monotonic() - t0
        check(rc == 0, "server exited with %d after drain" % rc)
        check(b"drained stat8=0" in srv.stderr(), "missing drained marker: %r" % srv.stderr())
        check(took < 1.0, "drain exit took too long: %.2f s" % took)


# 14
def test_drain_when_the_client_sent_more():
    """A request that is already waiting must not cut the answer before it."""
    with Server(expect_exit=True) as srv:
        # Segments as small as on a real network keep the server's send buffer small.
        slow = srv.client(rcvbuf=8192, mss=1460)
        slow.send(request_bytes("GET", "/big"))
        check(select.select([slow.sock], [], [], 5)[0], "big response did not start")
        slow.send(request_bytes("GET", "/plain"))
        time.sleep(0.05)
        check(srv.stat()[8] == 2, "the big response is not waiting for its client")
        expect(srv.client().request("POST", "/drain"), 200)

        # The server hands over the last part before the client has read it.
        while len(slow.buf) < len(BIG):
            check(slow.more() > 0, "big response truncated at %d bytes" % len(slow.buf))
            time.sleep(0.0005)
        expect(slow.response(), 200, BIG)
        slow.eof(seconds=3)

        # A client that never closes holds the exit for one second at most.
        rc = srv.proc.wait(timeout=2)
        check(rc == 0, "server exited with %d after drain" % rc)
        check(b"drained stat8=0" in srv.stderr(), "missing drained marker: %r" % srv.stderr())


# 15
def test_tiered_slab_lifecycle_and_isolation():
    """Fast slot -> large cell upgrade -> pool release -> reuse isolation across connections."""
    with Server() as srv:
        # 1. Single keep-alive connection: small -> large RX+TX -> small -> /big -> small.
        c = srv.client()
        expect(c.request("GET", "/plain"), 200, b'{"ok":true}')
        big_body = bytes((i * 37 + 11) % 251 for i in range(400000))
        expect(c.request("POST", "/echo", body=big_body), 200, big_body)
        expect(c.request("GET", "/plain"), 200, b'{"ok":true}')
        expect(c.request("GET", "/big"), 200, BIG)
        expect(c.request("GET", "/num/42"), 200, b'{"n":42}')

        # 2. Large Expect: 100-continue (> 6144 bytes triggers RX upgrade before body).
        payload = bytes((i * 17 + 3) % 251 for i in range(20000))
        head = request_bytes(
            "POST",
            "/echo",
            [("Expect", "100-continue"), ("Content-Length", str(len(payload)))],
            length=False,
        )
        c.send(head)
        expect(c.response(), 100)
        c.send(payload)
        expect(c.response(), 200, payload)

        # 3. Long query string (> 2048 bytes decoded, total request <= 6144 bytes).
        long_q = "/plain?pad=" + ("q" * 2600)
        expect(c.request("GET", long_q), 200, b'{"ok":true}')

        # 4. Pipelined transition across fast and large tiers on one connection.
        p_cl = bytes((i * 13 + 5) % 251 for i in range(18000))
        p_ch = bytes((i * 29 + 9) % 251 for i in range(18000))
        ch_head = request_bytes("POST", "/echo", [("Transfer-Encoding", "chunked")], length=False)
        pipe = (
            request_bytes("GET", "/plain")
            + request_bytes("POST", "/echo", body=p_cl)
            + ch_head
            + chunked(p_ch, 1500, 4000)
            + request_bytes("GET", "/num/7")
            + request_bytes("GET", "/big")
            + request_bytes("GET", "/plain")
        )
        c.send(pipe)
        expect(c.response(), 200, b'{"ok":true}')
        expect(c.response(), 200, p_cl)
        expect(c.response(), 200, p_ch)
        expect(c.response(), 200, b'{"n":7}')
        expect(c.response(), 200, BIG)
        expect(c.response(), 200, b'{"ok":true}')
        c.close()

        # 5. Cross-connection / cross-tenant reuse isolation across 64 concurrent slots + large cells.
        wave1 = [srv.client() for _ in range(64)]
        bodies1 = [bytes([(i + 1) & 255]) * 12000 for i in range(64)]
        for i, cli in enumerate(wave1):
            cli.send(request_bytes("POST", "/echo", [("X-Tenant", "t1-%d" % i)], body=bodies1[i]))
        for i, cli in enumerate(wave1):
            expect(cli.response(), 200, bodies1[i])
            cli.close()

        # Re-open 64 new connections that reuse the freed fast slots and large cells.
        wave2 = [srv.client() for _ in range(64)]
        bodies2 = [bytes([(200 - i) & 255]) * (9000 + (i % 7) * 512) for i in range(64)]
        for i, cli in enumerate(wave2):
            if i % 2 == 0:
                cli.send(request_bytes("GET", "/num/%d" % (500 + i)))
            else:
                cli.send(request_bytes("POST", "/echo", body=bodies2[i]))
        for i, cli in enumerate(wave2):
            if i % 2 == 0:
                expect(cli.response(), 200, b'{"n":%d}' % (500 + i))
            else:
                expect(cli.response(), 200, bodies2[i])
            cli.close()


# 16
def test_clock_amortization_deadlines_and_date():
    """Clock amortization under concurrent bursts keeps 1 s Date, deadlines, bitmap >64, and drain accurate."""
    # (a) Continuous c=16 keep-alive burst across a wall-clock second boundary must refresh Date:.
    with Server() as srv:
        clients = [srv.client() for _ in range(16)]
        req = request_bytes("GET", "/health")
        seen_dates = set()
        t0 = time.monotonic()
        rounds = 0
        while time.monotonic() - t0 < 1.35:
            for cli in clients:
                cli.send(req)
            for cli in clients:
                hdrs = expect(cli.response(), 200, b"ok")
                d = hdrs.get("date")
                check(d is not None and d.endswith(" GMT"), "missing/invalid Date header: %r" % d)
                seen_dates.add(d)
            rounds += 1
        check(rounds >= 20, "too few burst rounds: %d" % rounds)
        check(len(seen_dates) >= 2, "Date header did not roll over under burst: %r" % seen_dates)

    # (b) Header/body/idle deadlines stay accurate while c=16 keep-alive traffic keeps non-blocking turns hot.
    with Server("1=400", "2=600", "3=800") as srv:
        workers = [srv.client() for _ in range(16)]
        slow_head, slow_body, idle = srv.client(), srv.client(), srv.client()
        expect(idle.request("GET", "/plain"), 200)
        start = time.monotonic()
        slow_head.send(b"GET /plain HTTP/1.1\r\nHost")
        slow_body.send(request_bytes("POST", "/echo", [("Content-Length", "10")], length=False) + b"abc")

        head_at = body_at = idle_at = None
        seq = 0
        while (head_at is None or body_at is None or idle_at is None) and (time.monotonic() - start) < 3.0:
            for idx, cli in enumerate(workers):
                cli.send(request_bytes("GET", "/num/%d" % (seq + idx)))
            for idx, cli in enumerate(workers):
                expect(cli.response(), 200, b'{"n":%d}' % (seq + idx))
            seq += len(workers)

            watch = []
            if head_at is None:
                watch.append(slow_head.sock)
            if body_at is None:
                watch.append(slow_body.sock)
            if idle_at is None:
                watch.append(idle.sock)
            ready = select.select(watch, [], [], 0.005)[0]
            now = time.monotonic() - start
            if slow_head.sock in ready:
                expect(slow_head.response(), 408)
                head_at = now
            if slow_body.sock in ready:
                expect(slow_body.response(), 408)
                body_at = now
            if idle.sock in ready:
                idle.eof(seconds=1)
                idle_at = now

        check(head_at is not None and 0.35 < head_at < 0.95, "header deadline under load: %r" % head_at)
        check(body_at is not None and 0.55 < body_at < 1.20, "body deadline under load: %r" % body_at)
        check(idle_at is not None and 0.75 < idle_at < 1.50, "idle deadline under load: %r" % idle_at)
        slow_head.eof(seconds=3)

    # (c) Tight deadline (< 100 ms) disables clock skip budget and expires promptly under concurrent load.
    with Server("1=60") as srv:
        workers = [srv.client() for _ in range(8)]
        slow = srv.client()
        start = time.monotonic()
        slow.send(b"GET /plain HTTP/1.1\r\nHost")
        fired = None
        while fired is None and (time.monotonic() - start) < 1.5:
            for cli in workers:
                cli.send(request_bytes("GET", "/health"))
            for cli in workers:
                expect(cli.response(), 200, b"ok")
            if select.select([slow.sock], [], [], 0.002)[0]:
                expect(slow.response(), 408)
                fired = time.monotonic() - start
        check(fired is not None and 0.04 < fired < 0.40, "tight 60ms header deadline: %r" % fired)
        slow.eof(seconds=3)

    # (d) Slot bitmap > 64 (G_BM0 + G_BM1), FIFO queue under high concurrency, pipelining, and clean drain().
    with Server(expect_exit=True) as srv:
        held = hold(srv, 70)  # occupies slots 0..69 (spilling into G_BM1)
        extra = [srv.client() for _ in range(16)]
        for i, cli in enumerate(extra):
            cli.send(
                request_bytes("GET", "/num/%d" % (i * 2))
                + request_bytes("GET", "/num/%d" % (i * 2 + 1))
            )
        for i, cli in enumerate(extra):
            expect(cli.response(), 200, b'{"n":%d}' % (i * 2))
            expect(cli.response(), 200, b'{"n":%d}' % (i * 2 + 1))
        release(srv, held)
        check(srv.stat()[8] == 1, "expected 1 active slot after releasing 70 held slots")
        expect(srv.client().request("POST", "/drain"), 200)
        rc = srv.proc.wait(timeout=2)
        check(rc == 0, "server exited with %d after drain" % rc)
        check(b"drained stat8=0" in srv.stderr(), "missing drained marker: %r" % srv.stderr())


def answered_among(c, data, busy, seconds=1.0):
    """The answer to `data` on `c` while the others keep the server busy, and how long it took."""
    start = time.monotonic()
    c.send(data)
    while not select.select([c.sock], [], [], 0)[0]:
        check(time.monotonic() - start < seconds, "not answered within %.1f s" % seconds)
        for b in busy:
            b.pump()
    return c.response(), time.monotonic() - start


def test_repeated_requests():
    """A connection that repeats a request gets the answers that a first request gets."""
    key = [("X-API-Key", KEY)]
    wrong = [("X-API-Key", KEY[:-1] + "2")]
    cases = [
        request_bytes("GET", "/health"),
        request_bytes("GET", "/healti"),
        request_bytes("GET", "/num/7"),
        request_bytes("GET", "/num/8"),
        request_bytes("GET", "/num/7", version="1.0"),
        request_bytes("GET", "/num/7", [("Connection", "keep-alive")], version="1.0"),
        request_bytes("GET", "/num/7", [("Connection", "close")]),
        request_bytes("GET", "/num/%37"),
        request_bytes("GET", "/num/7?a=1"),
        request_bytes("GET", "/private"),
        request_bytes("GET", "/private", key),
        request_bytes("GET", "/private", wrong),
        request_bytes("POST", "/echo", body=b"abc"),
        request_bytes("POST", "/echo", body=b"abd"),
        request_bytes("POST", "/plain"),
        request_bytes("GET", "/plain", [("Cookie", "a" * 200)]),
        b"GET /health HTTP/1.1\r\n\r\n",
        b"GET /health HTTP/1.1\r\nHost: a\r\nHost: a\r\n\r\n",
    ]
    # A request with a query string is parsed in full and makes the server forget the last one.
    forget = request_bytes("GET", "/num/1?forget")

    def answer(c, data):
        c.send(data)
        status, headers, body = c.response()
        headers.pop("date")
        return status, headers, body

    with Server() as srv:
        wanted = []
        for data in cases:
            c = srv.client()
            expect(c.request("GET", "/num/1?forget"), 200)
            wanted.append(answer(c, data))
            c.close()
        check(wanted[0][0] == 200 and wanted[1][0] == 404 and wanted[9][0] == 401, "first answers")
        check(wanted[10][0] == 200 and wanted[11][0] == 401 and wanted[16][0] == 400, "first answers")
        kept = [i for i, w in enumerate(wanted) if w[1].get("connection") != "close"]
        check(len(kept) >= 11, "%d requests keep the connection open" % len(kept))
        c = srv.client()
        for i in kept:
            for j in range(len(cases)):
                # The server remembers a request again after at most 63 others.
                for _ in range(66 if j == 0 else 3):
                    check(answer(c, cases[i]) == wanted[i], "request %d after itself" % i)
                got = answer(c, cases[j])
                check(got == wanted[j], "request %d after %d: %r, expected %r" % (j, i, got, wanted[j]))
                if j not in kept:
                    c.sock.shutdown(socket.SHUT_WR)
                    c.eof()
                    c.close()
                    c = srv.client()
        # In two pieces, after the same request in one piece.
        for i in kept:
            for _ in range(66):
                check(answer(c, cases[i]) == wanted[i], "request %d after itself" % i)
            for cut in (1, len(cases[i]) // 2, len(cases[i]) - 1):
                c.send(cases[i][:cut])
                time.sleep(0.003)
                check(answer(c, cases[i][cut:]) == wanted[i], "request %d in two pieces" % i)


def test_more_requests_than_slots():
    """300 connections whose requests arrive at the same time: every one is answered."""
    with Server() as srv:
        clients = [srv.client() for _ in range(300)]
        for turn in range(20):
            srv.stop()
            for i, c in enumerate(clients):
                c.send(request_bytes("GET", "/num/%d" % (turn * 1000 + i)))
            srv.resume()
            for i, c in enumerate(clients):
                expect(c.response(), 200, b'{"n":%d}' % (turn * 1000 + i))
        stat = srv.stat()
        check(stat[3] == 0 and stat[5] == 0, "requests were refused: %r" % stat)


def test_pipelining_does_not_starve_others():
    with Server("1=700") as srv:
        busy = [Busy(srv, "/plain") for _ in range(4)]
        pump(busy, 0.2)
        c = srv.client()
        for i in range(100):
            response, _ = answered_among(c, request_bytes("GET", "/num/%d" % i), busy)
            expect(response, 200, b'{"n":%d}' % i)
        # Deadlines hold as well while the server never waits.
        slow = srv.client()
        response, took = answered_among(slow, b"GET /plain HTTP/1.1\r\nHost", busy, 3.0)
        expect(response, 408)
        check(0.6 < took < 1.5, "header deadline after %.2f s" % took)
        for b in busy:
            b.c.close()


def test_health_checks_in_two_parts():
    """With every general slot taken a split health check is completed, one that stays partial replaced."""
    whole = request_bytes("GET", "/health")
    with Server() as srv:
        held = hold(srv, 126)
        good = 0
        for _ in range(40):
            split = [srv.client(), srv.client()]
            for c in split:
                c.send(whole[:20])
            third = srv.client()
            third.send(whole)
            for c in split:
                c.send(whole[20:])
            expect(third.response(), 200, b"ok")
            got = {c.response()[0] for c in split}
            check(got <= {200, 503}, "statuses %r" % got)
            good += got == {200}
            for c in split + [third]:
                c.close()
        # The parts come within 20 ms of each other unless this computer is very busy.
        check(good >= 30, "only %d of 40 rounds were answered in full" % good)
        worst = 0.0
        for _ in range(20):
            partial = [srv.client() for _ in range(10)]
            for c in partial:
                c.send(whole[:20])
            response, took = answered_among(srv.client(), whole, [])
            expect(response, 200, b"ok")
            worst = max(worst, took)
            for c in partial:
                c.close()
        check(worst < 0.6, "a health check waited %.2f s for partial ones" % worst)
        release(srv, held)


def test_health_checks_among_partial_requests():
    """No slot is free: which of the incomplete requests gives way to a new one."""
    whole = request_bytes("GET", "/health")

    def partial():
        c = srv.client()
        c.send(b"GET /plain HTTP/1.1\r\nHo")
        return c

    with Server("1=30000") as srv:
        ordinary = [partial() for _ in range(126)]
        time.sleep(0.3)
        # The reserved slots hold requests that have waited for over 20 ms: one of these does.
        waiting = [srv.client(), srv.client()]
        for c in waiting:
            c.send(whole[:1])
        time.sleep(0.05)
        expect(srv.client().request("GET", "/health"), 200, b"ok")
        for c in waiting:
            refused(c)
        check(not select.select([c.sock for c in ordinary], [], [], 0)[0], "an ordinary request gave way")
        # Three health checks begin in the same turn: an ordinary request does, and they complete.
        for _ in range(20):
            srv.stop()
            split = [srv.client() for _ in range(3)]
            for c in split:
                c.send(whole[:20])
            srv.resume()
            ready = select.select([c.sock for c in split + ordinary], [], [], 5)[0]
            gone = [c for c in ordinary if c.sock in ready]
            check(len(gone) == len(ready) == 1, "%d gave way, %d of them ordinary" % (len(ready), len(gone)))
            expect(gone[0].response(), 408)
            for c in split:
                c.send(whole[20:])
            for c in split:
                expect(c.response(), 200, b"ok")
            ordinary.remove(gone[0])
            ordinary.append(partial())


class Drip:
    """Opens a connection every few ms and sends the first byte of a request on it."""

    def __init__(self, srv):
        self.srv = srv
        self.opened = []
        self.next = 0.0

    def pump(self):
        if time.monotonic() < self.next:
            return
        c = self.srv.client()
        c.send(b"G")
        self.opened.append(c)
        if len(self.opened) > 200:
            self.opened.pop(0).close()
        self.next = time.monotonic() + 0.003


def test_first_bytes_do_not_delay_others():
    """Connections that only send a first byte, which may start a health check, hold up no one."""
    with Server() as srv:
        # Every general slot holds a request that is not complete: one of them gives way at once.
        partial = [srv.client() for _ in range(126)]
        for c in partial:
            c.send(b"GET /plain HTTP/1.1\r\nHo")
        drip = Drip(srv)
        pump([drip], 0.2)
        for path in ("/health", "/plain"):
            took = []
            for _ in range(20):
                response, seconds = answered_among(srv.client(), request_bytes("GET", path), [drip])
                expect(response, 200)
                took.append(seconds)
                pump([drip], 0.01)
            check(sorted(took)[10] < 0.1, "%s took %r s" % (path, took))
    with Server() as srv:
        # Only the reserved slots hold such requests: they get 20 ms to become a health check.
        held = hold(srv, 126)
        drip = Drip(srv)
        pump([drip], 0.2)
        took = []
        for _ in range(20):
            response, seconds = answered_among(srv.client(), request_bytes("GET", "/health"), [drip])
            expect(response, 200, b"ok")
            took.append(seconds)
            pump([drip], 0.01)
        check(sorted(took)[10] < 0.1, "/health took %r s" % took)
        release(srv, held)


def test_drain_answers_what_arrived_with_it():
    """Requests that reach the server in the same turn as the one that calls drain()."""
    with Server(expect_exit=True) as srv:
        clients = [srv.client() for _ in range(60)]
        idle = [srv.client() for _ in range(5)]
        for c in clients + idle:
            expect(c.request("GET", "/health"), 200, b"ok")
        srv.stop()
        for i, c in enumerate(clients):
            c.send(request_bytes("POST", "/drain") if i == 20 else request_bytes("GET", "/num/%d" % i))
        srv.resume()
        for i, c in enumerate(clients):
            headers = expect(c.response(), 200, None if i == 20 else b'{"n":%d}' % i)
            if i == 20:
                check(headers.get("connection") == "close", "the answer to /drain keeps the connection")
            c.sock.shutdown(socket.SHUT_WR)
            c.eof()
        for c in idle:
            c.eof(seconds=1)
        check(srv.proc.wait(timeout=3) == 0, "exit status after drain")
        check(b"drained stat8=0" in srv.stderr(), "missing drained marker: %r" % srv.stderr())


def main():
    global BINARY
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", required=True)
    parser.add_argument("names", nargs="*")
    args = parser.parse_args()
    BINARY = args.binary
    random.seed(1)
    tests = [(n[5:], f) for n, f in globals().items() if n.startswith("test_")]
    failed = 0
    for name, run in tests:
        if args.names and name not in args.names:
            continue
        start = time.time()
        try:
            run()
            print("ok   %-36s %.1f s" % (name, time.time() - start), flush=True)
        except Exception:
            failed += 1
            print("FAIL %s" % name, flush=True)
            traceback.print_exc()
    print("%d failed" % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
