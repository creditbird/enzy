#!/usr/bin/env python3
"""Stand-in for the gate test app, so the gates can be developed and checked
without a Rul build.

    fake_server.py <port> [<option>=<value> ...]

It listens on 127.0.0.1 and serves the same routes as the real test app. It
follows the same connection and slot rules: 448 connections, 128 request slots
(126 for ordinary requests, 2 kept for /health and /ready), a 1 000 000 byte
/big, a 1 021 descriptor ceiling, and the same deadlines and eviction order.

Options are the reactor config numbers: 1 header deadline ms, 2 body deadline
ms, 3 idle keep-alive ms, 4 write stall ms, 5 pipelined requests per
connection per turn, 6 longest wait ms.

Each gate has one deliberate defect, switched on with FAKE_BUG=<1..5>:

    1  a 503 is sent without Retry-After                    (gate 1)
    2  the header deadline never fires                      (gate 2)
    3  a stalled response is never evicted                  (gate 3)
    4  one connection is served until its buffer is empty   (gate 4)
    5  the listener spins instead of pausing when fds run out (gate 5)

FAKE_DIE_AFTER=<seconds> makes the server exit with code 1 after that time.
"""
import errno
import json
import os
import selectors
import socket
import sys
import time
from collections import deque

BUG = int(os.environ.get("FAKE_BUG", "0") or 0)

MAX_CONN = 448
SLOTS_TOTAL = 128
SLOTS_NORMAL = 126
VFD_CAP = 1021
IDLE_EVICT_MIN = 0.1
FULL_STALL_S = 5.0
INCOMPLETE_EVICT_MIN = 1.0
HEALTH_WAIT_S = 0.25
READ_CHUNK = 262144
BIG = (b"abcdefghijklmnopqrstuvwxyz" * 38462)[:1000000]
KEY = b"gate-app-test-key-0001"

cfg = {1: 5000, 2: 30000, 3: 60000, 4: 30000, 5: 16, 6: 1000}
sel = selectors.DefaultSelector()
conns = {}
efds = []
deferred = []
stat = {i: 0 for i in range(1, 8)}
rate = {}
state = {"lsock": None, "paused": False, "resume_at": 0.0, "listening": False}
ready_q = deque()


class Conn:
    __slots__ = ("sock", "fd", "rbuf", "st", "slot", "normal", "t_first", "t_idle",
                 "t_prog", "out", "off", "close_after", "drain_until", "closed",
                 "registered", "queued", "evt", "t_hdr_done", "peer_eof")

    def __init__(self, sock, now):
        self.sock = sock
        self.fd = sock.fileno()
        self.rbuf = bytearray()
        self.st = "idle"  # idle recv pending wait send drain
        self.slot = False
        self.normal = False
        self.t_first = 0.0
        self.t_idle = now
        self.t_prog = now
        self.out = None
        self.off = 0
        self.close_after = False
        self.drain_until = 0.0
        self.closed = False
        self.registered = False
        self.queued = False
        self.evt = 0
        self.t_hdr_done = 0.0
        self.peer_eof = False


def vfd_used():
    return 2 + len(conns) + len(efds)


def slots_used():
    return sum(1 for c in conns.values() if c.slot)


def normal_used():
    return sum(1 for c in conns.values() if c.slot and c.normal)


def set_events(c, ev):
    if c.closed:
        return
    if ev == 0:
        if c.registered:
            sel.unregister(c.sock)
            c.registered = False
        c.evt = 0
        return
    if not c.registered:
        sel.register(c.sock, ev, c)
        c.registered = True
    elif ev != c.evt:
        sel.modify(c.sock, ev, c)
    c.evt = ev


def drop(c):
    """Close at once, without sending anything more."""
    if c.closed:
        return
    c.closed = True
    if c.registered:
        try:
            sel.unregister(c.sock)
        except (KeyError, ValueError):
            pass
        c.registered = False
    try:
        c.sock.close()
    except OSError:
        pass
    conns.pop(c.fd, None)
    if c in deferred:
        deferred.remove(c)
    c.slot = False
    maybe_resume_listener()


def release_slot(c):
    c.slot = False
    c.normal = False


def finish_graceful(c):
    """The reply is out: half-close, then discard input until the peer closes
    (no RST for bytes still unread), at most one second."""
    release_slot(c)
    try:
        c.sock.shutdown(socket.SHUT_WR)
    except OSError:
        drop(c)
        return
    c.st = "drain"
    c.drain_until = time.monotonic() + 1.0
    set_events(c, selectors.EVENT_READ)


def build(status, reason, body, ctype=b"application/json", extra=b"", head=False):
    h = (b"HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n%s\r\n"
         % (status, reason, ctype, len(body), extra))
    return h if head else h + body



def resp503():
    extra = b"Connection: close\r\n"
    if BUG != 1:
        extra = b"Retry-After: 1\r\n" + extra
    return build(503, b"Service Unavailable",
                 b'{"error":"overloaded"}', extra=extra)


def resp408():
    return build(408, b"Request Timeout", b'{"error":"timeout"}',
                 extra=b"Connection: close\r\n")


def send_out(c, data, close_after=False):
    """Queue a reply and send what the socket takes right now."""
    c.out = memoryview(data)
    c.off = 0
    c.close_after = close_after
    c.st = "send"
    c.t_prog = time.monotonic()
    pump(c)


def pump(c):
    if c.closed or c.out is None:
        return
    try:
        while c.off < len(c.out):
            n = c.sock.send(c.out[c.off:])
            if n <= 0:
                break
            c.off += n
            c.t_prog = time.monotonic()
    except (BlockingIOError, InterruptedError):
        pass
    except OSError:
        drop(c)
        return
    if c.off < len(c.out):
        set_events(c, selectors.EVENT_WRITE)
        return
    c.out = None
    c.t_idle = time.monotonic()
    if c.close_after:
        finish_graceful(c)
        return
    release_slot(c)
    c.st = "idle"
    set_events(c, selectors.EVENT_READ)
    if complete_in_buffer(c):
        enqueue(c)


def enqueue(c):
    if not c.queued and not c.closed:
        c.queued = True
        ready_q.append(c)


class Bad(Exception):
    def __init__(self, status):
        self.status = status


def parse(buf):
    """None while incomplete, else (method, target, headers, total)."""
    i = buf.find(b"\r\n\r\n")
    if i < 0:
        if len(buf) > 65536:
            raise Bad(431)
        return None
    head = bytes(buf[:i]).decode("latin-1")
    lines = head.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise Bad(400)
    headers = {}
    dup = set()
    for ln in lines[1:]:
        k, sep, v = ln.partition(":")
        if not sep:
            raise Bad(400)
        k = k.strip().lower()
        if k in headers:
            dup.add(k)
        headers[k] = v.strip()
    headers["\0dup"] = dup
    try:
        cl = int(headers.get("content-length", "0"))
    except ValueError:
        raise Bad(400)
    if cl < 0 or cl > 507904:
        raise Bad(413)
    total = i + 4 + cl
    if len(buf) < total:
        return None
    return parts[0], parts[1], headers, total, i + 4


def complete_in_buffer(c):
    try:
        return parse(c.rbuf) is not None
    except Bad:
        return True


def could_be_health(buf):
    probes = (b"GET /health", b"GET /ready", b"HEAD /health", b"HEAD /ready")
    return any(p.startswith(bytes(buf)) or bytes(buf).startswith(p) for p in probes)


def is_health(method, target):
    path = target.split("?", 1)[0]
    return method in ("GET", "HEAD") and path in ("/health", "/ready")


def oldest(pred):
    best = None
    for c in conns.values():
        if pred(c) and (best is None or c.t_first < best.t_first):
            best = c
    return best


def evict_recv(c_new, min_age):
    now = time.monotonic()
    v = oldest(lambda c: c.slot and c.st == "recv" and c is not c_new
               and now - c.t_first >= min_age)
    if v is None:
        return False
    stat[5] += 1
    send_out(v, resp408(), close_after=True)
    return True


def evict_stalled(c_new):
    if BUG == 3:
        return False
    now = time.monotonic()
    best = None
    for c in conns.values():
        if c.slot and c.st == "send" and c is not c_new and now - c.t_prog > FULL_STALL_S:
            if best is None or c.t_prog < best.t_prog:
                best = c
    if best is None:
        return False
    stat[5] += 1
    drop(best)
    return True


def acquire(c, complete, method="", target=""):
    """Returns 'ok', 'wait' or 'refuse'. On 'ok' the connection holds a slot."""
    if c.slot:
        return "ok"
    total = slots_used()
    normal = normal_used()
    health = complete and is_health(method, target)
    if health:
        if total < SLOTS_TOTAL:
            c.slot, c.normal = True, False
            return "ok"
        if evict_recv(c, 0.0):
            c.slot, c.normal = True, False
            return "ok"
        return "refuse"
    if normal < SLOTS_NORMAL and total < SLOTS_TOTAL:
        c.slot, c.normal = True, True
        return "ok"
    if complete:
        if evict_recv(c, 0.0) or evict_stalled(c):
            c.slot, c.normal = True, True
            return "ok"
        return "refuse"
    if could_be_health(c.rbuf):
        return "wait"
    if evict_recv(c, INCOMPLETE_EVICT_MIN):
        c.slot, c.normal = True, True
        return "ok"
    return "refuse"


def on_readable(c):
    if c.closed:
        return
    if c.st == "drain":
        try:
            while True:
                d = c.sock.recv(65536)
                if not d:
                    drop(c)
                    return
                break
        except (BlockingIOError, InterruptedError):
            pass
        except OSError:
            drop(c)
        return
    if c.st in ("wait", "send"):
        return
    try:
        while True:
            d = c.sock.recv(READ_CHUNK)
            if not d:
                c.peer_eof = True
                if not complete_in_buffer(c):
                    drop(c)
                    return
                break
            if not c.rbuf:
                c.t_first = time.monotonic()
                c.t_hdr_done = 0.0
            c.rbuf += d
            if BUG != 4 or len(d) < READ_CHUNK:
                break
    except (BlockingIOError, InterruptedError):
        pass
    except OSError:
        drop(c)
        return
    if not c.rbuf:
        return
    try:
        p = parse(c.rbuf)
    except Bad:
        p = ("BAD", "", {}, 0, 0)
    if p is not None:
        enqueue(c)
        if BUG != 4 and len(c.rbuf) > 65536:
            set_events(c, 0)
        return
    # still incomplete
    r = acquire(c, False)
    if r == "ok":
        c.st = "recv"
    elif r == "wait":
        c.st = "pending"
    else:
        refuse(c)


def refuse(c):
    stat[3] += 1
    c.rbuf.clear()
    send_out(c, resp503(), close_after=True)


def respond(c, status, reason, body, ctype=b"application/json", extra=b"", head=False):
    send_out(c, build(status, reason, body, ctype, extra, head))


def route(c, method, target, headers):
    """Handle one complete request. Sets the reply, or defers."""
    path, _, query = target.partition("?")
    head = method == "HEAD"
    if method not in ("GET", "HEAD", "POST"):
        respond(c, 405, b"Method Not Allowed", b'{"error":"method"}')
        return
    if path in ("/health", "/ready"):
        if path == "/ready" and query == "release=1":
            n = len(deferred)
            respond(c, 200, b"OK", b'{"released":%d}' % n)
            for d in list(deferred):
                deferred.remove(d)
                if not d.closed:
                    send_out(d, build(200, b"OK", b'{"held":true}'))
            return
        respond(c, 200, b"OK", b"ok", b"text/plain", head=head)
    elif path == "/plain":
        respond(c, 200, b"OK", b'{"ok":true}', head=head)
    elif path.startswith("/num/"):
        respond(c, 200, b"OK", b'{"n":%s}' % path[5:].encode("latin-1", "replace"), head=head)
    elif path == "/big":
        respond(c, 200, b"OK", BIG, b"application/octet-stream", head=head)
    elif path == "/echo" and method == "POST":
        respond(c, 200, b"OK", headers["\0body"], b"application/octet-stream")
    elif path == "/hold":
        c.st = "wait"
        deferred.append(c)
        set_events(c, 0)
    elif path == "/fds" and method == "POST":
        n = 0
        for part in query.split("&"):
            if part.startswith("n="):
                try:
                    n = int(part[2:])
                except ValueError:
                    n = 0
        if n == 0:
            while efds:
                os.close(efds.pop())
            maybe_resume_listener()
        else:
            opened = 0
            while opened < n and vfd_used() < VFD_CAP:
                try:
                    efds.append(os.eventfd(0, os.EFD_NONBLOCK))
                except OSError:
                    break
                opened += 1
        respond(c, 200, b"OK", b'{"open":%d}' % len(efds))
    elif path == "/stat":
        stat[1] = len(conns)
        stat[7] = len(deferred)
        respond(c, 200, b"OK",
                json.dumps({str(k): v for k, v in sorted(stat.items())},
                           separators=(",", ":")).encode())
    elif path == "/forget":
        respond(c, 500, b"Internal Server Error", b'{"error":"internal"}')
    elif path in ("/private", "/limited"):
        ok = (headers.get("x-api-key") == KEY.decode()
              and "x-api-key" not in headers["\0dup"])
        if not ok:
            respond(c, 401, b"Unauthorized", b'{"error":"unauthorized"}')
        elif path == "/limited":
            now = time.monotonic()
            hits = [t for t in rate.get("k", []) if now - t < 60]
            if len(hits) >= 5:
                rate["k"] = hits
                respond(c, 429, b"Too Many Requests", b'{"error":"rate"}',
                        extra=b"Retry-After: 60\r\n")
            else:
                hits.append(now)
                rate["k"] = hits
                respond(c, 200, b"OK", b'{"ok":true}')
        else:
            respond(c, 200, b"OK", b'{"tenant":"acme"}')
    else:
        respond(c, 404, b"Not Found", b'{"error":"not found"}')


def serve_one(c):
    """Process the first complete request in the buffer. False if none."""
    try:
        p = parse(c.rbuf)
    except Bad as e:
        c.rbuf.clear()
        send_out(c, build(e.status, b"Error", b'{"error":"bad request"}',
                          extra=b"Connection: close\r\n"), close_after=True)
        return False
    if p is None:
        return False
    method, target, headers, total, end = p
    r = acquire(c, True, method, target)
    if r != "ok":
        refuse(c)
        return False
    if target.split("?", 1)[0] == "/echo":
        headers["\0body"] = bytes(c.rbuf[end:total])
    del c.rbuf[:total]
    c.t_first = time.monotonic() if c.rbuf else 0.0
    c.st = "wait"
    route(c, method, target, headers)
    return True


def process_ready():
    budget = 64
    n = len(ready_q)
    while ready_q and (BUG == 4 or budget > 0) and n > 0:
        n -= 1
        c = ready_q.popleft()
        c.queued = False
        if c.closed:
            continue
        per = 1 << 30 if BUG == 4 else cfg[5]
        done = 0
        while done < per and (BUG == 4 or budget > 0):
            if c.closed or c.st in ("wait", "send", "drain"):
                break
            if not serve_one(c):
                break
            done += 1
            budget -= 1
            if c.st == "send" and c.out is not None:
                break
        if (not c.closed and c.st == "idle" and complete_in_buffer(c)
                and len(c.rbuf) > 0):
            enqueue(c)
        elif not c.closed and c.st == "idle" and not c.registered:
            set_events(c, selectors.EVENT_READ)
        if (c.peer_eof and not c.closed and c.st == "idle"
                and not complete_in_buffer(c)):
            drop(c)


def on_writable(c):
    if c.closed:
        return
    if c.out is not None:
        pump(c)


def pause_listener():
    if not state["paused"]:
        sel.unregister(state["lsock"])
        state["paused"] = True
        stat[6] += 1
    state["resume_at"] = time.monotonic() + 0.1


def maybe_resume_listener():
    if state["paused"] and state["listening"]:
        state["paused"] = False
        sel.register(state["lsock"], selectors.EVENT_READ, None)


def idle_victim(now):
    best = None
    for c in conns.values():
        if c.st == "drain":
            return c
    for c in conns.values():
        if (c.st == "idle" and not c.slot and not c.rbuf
                and now - c.t_idle >= IDLE_EVICT_MIN):
            if best is None or c.t_idle < best.t_idle:
                best = c
    return best


def on_listener():
    for _ in range(64):
        now = time.monotonic()
        if len(conns) >= MAX_CONN:
            v = idle_victim(now)
            if v is None:
                pause_listener()
                return
            stat[4] += 1
            drop(v)
        if vfd_used() >= VFD_CAP:
            if BUG == 5:
                return  # still readable: select returns at once, forever
            v = idle_victim(now)
            if v is None:
                pause_listener()
                return
            stat[4] += 1
            drop(v)
        try:
            s, _ = state["lsock"].accept()
        except (BlockingIOError, InterruptedError):
            return
        except OSError as e:
            if e.errno in (errno.EMFILE, errno.ENFILE):
                if BUG == 5:
                    return
                pause_listener()
            return
        s.setblocking(False)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        c = Conn(s, now)
        conns[c.fd] = c
        stat[2] += 1
        set_events(c, selectors.EVENT_READ)


def housekeeping(now):
    for c in list(conns.values()):
        if c.closed:
            continue
        st = c.st
        if st == "recv" or st == "pending":
            age = now - c.t_first
            if st == "pending" and age > HEALTH_WAIT_S:
                refuse(c)
            elif st == "recv" and BUG != 2 and age > cfg[1] / 1000.0:
                send_out(c, resp408(), close_after=True)
        elif st == "send":
            if BUG != 3 and now - c.t_prog > cfg[4] / 1000.0:
                drop(c)
        elif st == "idle":
            if now - c.t_idle > cfg[3] / 1000.0:
                drop(c)
        elif st == "drain":
            if now > c.drain_until:
                drop(c)
    if state["paused"] and now >= state["resume_at"]:
        maybe_resume_listener()


def main():
    if len(sys.argv) < 2:
        print("usage: fake_server.py <port> [<option>=<value> ...]", file=sys.stderr)
        return 2
    try:
        port = int(sys.argv[1])
    except ValueError:
        print("bad port", file=sys.stderr)
        return 2
    for a in sys.argv[2:]:
        k, _, v = a.partition("=")
        try:
            cfg[int(k)] = int(v)
        except ValueError:
            print("bad option: " + a, file=sys.stderr)
            return 1
    ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        ls.bind(("127.0.0.1", port))
        ls.listen(1024)
    except OSError as e:
        print("cannot listen on port %d: %s" % (port, e), file=sys.stderr)
        return 1
    ls.setblocking(False)
    state["lsock"] = ls
    state["listening"] = True
    sel.register(ls, selectors.EVENT_READ, None)
    die = float(os.environ.get("FAKE_DIE_AFTER", "0") or 0)
    t_die = time.monotonic() + die if die > 0 else 0.0
    last_hk = 0.0
    while True:
        timeout = 0.0 if ready_q else 0.05
        for key, mask in sel.select(timeout):
            c = key.data
            if c is None:
                on_listener()
                continue
            if c.closed:
                continue
            if mask & selectors.EVENT_WRITE:
                on_writable(c)
            if mask & selectors.EVENT_READ and not c.closed:
                on_readable(c)
        process_ready()
        now = time.monotonic()
        if t_die and now >= t_die:
            print("FAKE_DIE_AFTER reached", file=sys.stderr)
            os._exit(1)
        if now - last_hk >= 0.02:
            last_hk = now
            housekeeping(now)


if __name__ == "__main__":
    sys.exit(main())
