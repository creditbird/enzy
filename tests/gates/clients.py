#!/usr/bin/env python3
"""Measuring and attacking clients for the socket gates.

run.py starts each one as its own process:

    clients.py <role> '<json config>'

The process prints `READY ...` lines, takes commands on stdin (`GO`, `READ`,
`STOP`, `INJECT <method> <path>`) and ends with one `RESULT <json>` line.
Only the standard library is used, and nothing here imports the rest of the
test code, so it also runs with `python3 -I`.
"""
import heapq
import json
import math
import queue
import resource
import selectors
import socket
import sys
import threading
import time

HOST = "127.0.0.1"
EV_R = selectors.EVENT_READ
EV_W = selectors.EVENT_WRITE
BIG_BODY = (b"abcdefghijklmnopqrstuvwxyz" * 38462)[:1000000]


def out(line):
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def raise_fd_limit():
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        target = hard if hard != resource.RLIM_INFINITY else 1 << 20
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(target, 1 << 20), hard))
    except (ValueError, OSError):
        pass


_cmds = queue.Queue()


def _stdin_reader():
    for line in sys.stdin:
        _cmds.put(line.strip())
    _cmds.put("STOP")


def start_stdin():
    threading.Thread(target=_stdin_reader, daemon=True).start()


def next_cmd(timeout=0.0):
    try:
        return _cmds.get(timeout=timeout) if timeout else _cmds.get_nowait()
    except queue.Empty:
        return None


def request(method, path, body=b"", extra=""):
    h = "%s %s HTTP/1.1\r\nHost: gate\r\n%s" % (method, path, extra)
    if method == "POST" or body:
        h += "Content-Length: %d\r\n" % len(body)
    return h.encode() + b"\r\n" + body


def connect(port, timeout=10.0):
    s = socket.create_connection((HOST, port), timeout=timeout)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return s


def split_response(buf):
    """(status, headers, total_len, header_end) once the header and the whole
    body are in `buf`, else None. Without Content-Length the body runs to EOF,
    which the callers treat as incomplete."""
    i = buf.find(b"\r\n\r\n")
    if i < 0:
        return None
    head = bytes(buf[:i]).decode("latin-1")
    lines = head.split("\r\n")
    try:
        status = int(lines[0].split(" ", 2)[1])
    except (IndexError, ValueError):
        return None
    headers = {}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        headers[k.strip().lower()] = v.strip()
    cl = headers.get("content-length")
    if cl is None:
        return None
    total = i + 4 + int(cl)
    if len(buf) < total:
        return None
    return status, headers, total, i + 4


def pct(sorted_vals, p):
    if not sorted_vals:
        return 0.0
    k = max(0, math.ceil(p / 100.0 * len(sorted_vals)) - 1)
    return sorted_vals[k]


# ---------------------------------------------------------------- probe

class Timers:
    def __init__(self):
        self.h = []
        self.n = 0

    def at(self, t, fn):
        self.n += 1
        heapq.heappush(self.h, (t, self.n, fn))

    def next_in(self, now):
        return max(0.0, self.h[0][0] - now) if self.h else None

    def run_due(self, now):
        while self.h and self.h[0][0] <= now:
            _, _, fn = heapq.heappop(self.h)
            fn()


class Stream:
    def __init__(self, cfg, port):
        self.name = cfg["name"]
        self.method = cfg.get("method", "GET")
        self.path = cfg["path"]
        self.mode = cfg.get("conn", "new")
        self.rate = cfg.get("rate")
        self.clients = cfg.get("clients", 1)
        self.gap = cfg.get("gap_ms", 10) / 1000.0
        self.timeout = cfg.get("timeout", 3.0)
        self.port = port
        self.samples = []  # [t_send, status, latency_ms, flag]
        self.skipped = 0
        self.reconnects = 0
        self.inject = []


class Probe:
    """Open-loop and closed-loop request streams, one thread, one selector."""

    def __init__(self, cfg):
        self.port = cfg["port"]
        self.streams = [Stream(s, self.port) for s in cfg["streams"]]
        self.duration = cfg.get("duration")
        self.sel = selectors.DefaultSelector()
        self.timers = Timers()
        self.t0 = 0.0
        self.stopped = False
        self.held = {}  # stream name -> list of Holder

    # -- helpers
    def record(self, st, t_send, status, lat_ms, flag=""):
        st.samples.append([round(t_send - self.t0, 4), status, round(lat_ms, 3), flag])

    def open_blocking(self):
        s = connect(self.port)
        s.setblocking(False)
        return s

    def warm(self, st):
        """Blocking connect plus one untimed request, so measuring starts on an
        established connection."""
        s = connect(self.port)
        s.sendall(request("GET", "/ready"))
        buf = bytearray()
        s.settimeout(10)
        while split_response(buf) is None:
            d = s.recv(65536)
            if not d:
                raise RuntimeError("connection closed during warm-up")
            buf += d
        s.setblocking(False)
        return s

    # -- one request on a fresh connection
    def fire_new(self, st):
        now = time.perf_counter()
        s = socket.socket()
        s.setblocking(False)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        r = {"st": st, "sock": s, "buf": bytearray(), "t_send": None, "t_conn": now,
             "done": False, "persist": False}
        err = s.connect_ex((HOST, self.port))
        if err not in (0, 115):
            s.close()
            self.record(st, now, 0, 0.0, "err:connect_%d" % err)
            return
        self.sel.register(s, EV_W, r)
        self.timers.at(now + st.timeout, lambda: self.expire(r))

    def fire_held(self, h):
        st = h.st
        if h.busy:
            st.skipped += 1
            return
        if h.sock is None:
            try:
                h.sock = self.open_blocking()
                st.reconnects += 1
            except OSError:
                self.record(st, time.perf_counter(), 0, 0.0, "err:connect")
                return
        method, path, body = st.method, st.path, b""
        inj = False
        if st.inject:
            method, path = st.inject.pop(0)
            inj = True
        now = time.perf_counter()
        r = {"st": st, "sock": h.sock, "buf": bytearray(), "t_send": now, "t_conn": now,
             "done": False, "persist": True, "holder": h, "inject": inj,
             "method": method, "path": path}
        h.busy = r
        try:
            h.sock.send(request(method, path, body))
        except OSError:
            self.fail(r, "closed")
            return
        self.sel.register(h.sock, EV_R, r)
        self.timers.at(now + st.timeout, lambda: self.expire(r))

    def expire(self, r):
        if not r["done"]:
            self.fail(r, "timeout")

    def fail(self, r, why):
        if r["done"]:
            return
        r["done"] = True
        st = r["st"]
        t = r["t_send"] if r["t_send"] is not None else r["t_conn"]
        lat = (time.perf_counter() - t) * 1000.0
        self.record(st, t, 0, lat, "err:" + why)
        self.finish_sock(r, dead=True)
        if r.get("inject"):
            out("INJECTED " + json.dumps({"status": 0, "error": why}))

    def finish_sock(self, r, dead):
        s = r["sock"]
        try:
            self.sel.unregister(s)
        except (KeyError, ValueError):
            pass
        if r["persist"]:
            h = r["holder"]
            h.busy = None
            if dead:
                try:
                    s.close()
                except OSError:
                    pass
                h.sock = None
                h.dead_at = time.perf_counter()
        else:
            try:
                s.close()
            except OSError:
                pass

    def complete(self, r, parsed):
        status, headers, total, hend = parsed
        r["done"] = True
        st = r["st"]
        now = time.perf_counter()
        lat = (now - r["t_send"]) * 1000.0
        flag = ""
        if status == 503:
            flag = "ra:" + headers.get("retry-after", "")
        self.record(st, r["t_send"], status, lat, flag)
        if r.get("inject"):
            body = bytes(r["buf"][hend:total]).decode("latin-1")
            out("INJECTED " + json.dumps({"status": status, "body": body,
                                           "lat_ms": round(lat, 3)}))
        closing = headers.get("connection", "").lower() == "close"
        self.finish_sock(r, dead=closing)
        if r["persist"] and st.clients and not st.rate:
            h = r["holder"]
            self.timers.at(time.perf_counter() + st.gap, lambda: self.fire_held(h))

    def on_event(self, r, mask):
        if r["done"]:
            return
        s = r["sock"]
        if r["t_send"] is None:  # connecting
            if mask & EV_W:
                e = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if e:
                    self.fail(r, "connect_%d" % e)
                    return
                self.sel.modify(s, EV_R, r)
                r["t_send"] = time.perf_counter()
                try:
                    s.send(request(r["st"].method, r["st"].path))
                except OSError:
                    self.fail(r, "reset")
            return
        try:
            d = s.recv(262144)
        except (BlockingIOError, InterruptedError):
            return
        except ConnectionResetError:
            self.fail(r, "reset")
            return
        except OSError:
            self.fail(r, "closed")
            return
        if not d:
            self.fail(r, "empty" if not r["buf"] else "truncated")
            return
        r["buf"] += d
        p = split_response(r["buf"])
        if p is not None:
            self.complete(r, p)

    # -- main loop
    def run(self):
        holders = []
        for st in self.streams:
            if st.mode == "held":
                n = st.clients if not st.rate else 1
                for _ in range(n):
                    h = type("Holder", (), {})()
                    h.st, h.busy, h.dead_at = st, None, 0.0
                    h.sock = self.warm(st)
                    holders.append(h)
        out("READY")
        self.t0 = time.perf_counter()
        t0 = self.t0
        for st in self.streams:
            if st.rate:
                period = 1.0 / st.rate
                if st.mode == "held":
                    h = [x for x in holders if x.st is st][0]
                    self.schedule_rate(st, period, t0, lambda h=h: self.fire_held(h))
                else:
                    self.schedule_rate(st, period, t0, lambda st=st: self.fire_new(st))
            else:
                k = 0
                for h in [x for x in holders if x.st is st]:
                    self.timers.at(t0 + 0.002 * k, lambda h=h: self.fire_held(h))
                    k += 1
        end = t0 + self.duration if self.duration else None
        while not self.stopped:
            now = time.perf_counter()
            if end and now >= end:
                break
            c = next_cmd()
            while c is not None:
                self.command(c)
                c = next_cmd()
            self.timers.run_due(now)
            wait = self.timers.next_in(time.perf_counter())
            wait = 0.01 if wait is None else min(wait, 0.01)
            for key, mask in self.sel.select(wait):
                self.on_event(key.data, mask)
        # let requests in flight finish, bounded
        until = time.perf_counter() + 1.0
        while time.perf_counter() < until and self.pending():
            for key, mask in self.sel.select(0.02):
                self.on_event(key.data, mask)
        return self.result()

    def pending(self):
        return any(k.data["t_send"] is not None and not k.data["done"]
                   for k in list(self.sel.get_map().values()))

    def schedule_rate(self, st, period, t0, fn):
        state = {"n": 0}

        def tick():
            if self.stopped:
                return
            fn()
            state["n"] += 1
            self.timers.at(t0 + state["n"] * period, tick)

        self.timers.at(t0, tick)

    def command(self, c):
        if c == "STOP":
            self.stopped = True
        elif c.startswith("INJECT "):
            _, method, path = c.split(" ", 2)
            for st in self.streams:
                if st.mode == "held":
                    st.inject.append((method, path))
                    break

    def result(self):
        res = {}
        for st in self.streams:
            ok = [s for s in st.samples if s[1] > 0]
            lats = sorted(s[2] for s in ok)
            statuses, errors = {}, {}
            for s in st.samples:
                if s[1] > 0:
                    statuses[str(s[1])] = statuses.get(str(s[1]), 0) + 1
                else:
                    errors[s[3]] = errors.get(s[3], 0) + 1
            res[st.name] = {
                "n": len(st.samples), "statuses": statuses, "errors": errors,
                "p50": pct(lats, 50), "p99": pct(lats, 99),
                "max": lats[-1] if lats else 0.0,
                "skipped": st.skipped, "reconnects": st.reconnects,
                "samples": st.samples,
            }
        return {"streams": res}


# -------------------------------------------------------------- attackers

def attack_hold(cfg):
    port = cfg["port"]
    socks = []
    for _ in range(cfg["n"]):
        s = connect(port)
        s.sendall(request("GET", "/hold"))
        socks.append(s)
    out("READY %d" % len(socks))
    while True:
        c = next_cmd(0.1)
        if c in ("GO", "STOP"):
            break
    if c == "STOP":
        return {"closed": True}
    good, bad = 0, []
    deadline = time.monotonic() + 10
    for i, s in enumerate(socks):
        buf = bytearray()
        s.settimeout(max(0.1, deadline - time.monotonic()))
        try:
            while split_response(buf) is None:
                d = s.recv(65536)
                if not d:
                    break
                buf += d
            p = split_response(buf)
            if p is None:
                bad.append("conn %d: no complete response" % i)
            elif p[0] != 200 or bytes(buf[p[3]:p[2]]) != b'{"held":true}':
                bad.append("conn %d: status %d body %r" % (i, p[0], bytes(buf[p[3]:p[2]])[:40]))
            else:
                good += 1
        except OSError as e:
            bad.append("conn %d: %s" % (i, e))
    return {"answered_ok": good, "bad": bad[:5], "bad_count": len(bad)}


def attack_partial(cfg):
    """Keeps N connections that sent part of a header and nothing more."""
    port, n = cfg["port"], cfg["n"]
    head = b"GET /plain HTTP/1.1\r\nHost: gate\r\nX-Fill: "
    sel = selectors.DefaultSelector()
    reopened = 0

    def open_one():
        s = connect(port)
        s.setblocking(False)
        s.send(head)
        sel.register(s, EV_R)

    for _ in range(n):
        open_one()
    out("READY %d" % n)
    while True:
        if next_cmd() == "STOP":
            break
        for key, _ in sel.select(0.05):
            s = key.fileobj
            try:
                d = s.recv(4096)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                d = b""
            if d == b"":
                sel.unregister(s)
                s.close()
                try:
                    open_one()
                    reopened += 1
                except OSError:
                    pass
            # a reply (408/503) is followed by the close; keep reading
    return {"reopened": reopened}


def attack_idle(cfg):
    """Keeps N keep-alive connections that each did one request and sit idle."""
    port, n = cfg["port"], cfg["n"]
    sel = selectors.DefaultSelector()
    state = {}
    reopened = 0

    def open_one():
        s = connect(port, timeout=10)
        s.setblocking(False)
        s.send(request("GET", "/plain"))
        sel.register(s, EV_R)
        state[s] = bytearray()

    for _ in range(n):
        open_one()
    due = []
    t_end = time.monotonic() + 15
    while time.monotonic() < t_end:
        if all(split_response(b) is not None for b in state.values()):
            break
        for key, _ in sel.select(0.05):
            s = key.fileobj
            try:
                d = s.recv(4096)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                d = b""
            if d:
                state[s] += d
            else:
                sel.unregister(s)
                s.close()
                del state[s]
    out("READY %d" % len(state))
    while True:
        if next_cmd() == "STOP":
            break
        for key, _ in sel.select(0.05):
            s = key.fileobj
            try:
                d = s.recv(4096)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                d = b""
            if d == b"" or s not in state:
                sel.unregister(s)
                s.close()
                state.pop(s, None)
            else:
                state[s] += d
        # Reopen what the server closed to make room, one second later (the
        # same pace as the slowloris sockets), so the server is kept full
        # without being asked to evict and accept in a tight loop.
        now = time.monotonic()
        while len(state) + len(due) < n:
            due.append(now + 1.0)
        while due and due[0] <= now:
            due.pop(0)
            try:
                open_one()
                reopened += 1
            except OSError:
                break
    return {"open": len(state), "reopened": reopened}


def attack_slowloris(cfg):
    port, n = cfg["port"], cfg["n"]
    msg = b"GET /plain HTTP/1.1\r\nHost: gate\r\nX-Slow: " + b"a" * 200
    sel = selectors.DefaultSelector()
    socks = {}
    timers = Timers()
    lifetimes = []
    max_alive = [0.0]

    def open_one():
        try:
            s = connect(port, timeout=5)
        except OSError:
            timers.at(time.monotonic() + 1.0, open_one)
            return
        s.setblocking(False)
        now = time.monotonic()
        info = {"t0": now, "i": 0, "dead": False}
        socks[s] = info
        sel.register(s, EV_R)
        send_byte(s)

    def send_byte(s):
        info = socks.get(s)
        if info is None or info["dead"]:
            return
        try:
            s.send(msg[info["i"]:info["i"] + 1])
        except OSError:
            closed(s)
            return
        info["i"] += 1
        timers.at(time.monotonic() + 1.0, lambda: send_byte(s))

    def closed(s):
        info = socks.get(s)
        if info is None or info["dead"]:
            return
        info["dead"] = True
        lifetimes.append(time.monotonic() - info["t0"])
        try:
            sel.unregister(s)
        except (KeyError, ValueError):
            pass
        s.close()
        del socks[s]
        timers.at(time.monotonic() + 1.0, open_one)

    for _ in range(n):
        open_one()
    out("READY %d" % n)
    while True:
        if next_cmd() == "STOP":
            break
        now = time.monotonic()
        timers.run_due(now)
        for info in socks.values():
            max_alive[0] = max(max_alive[0], now - info["t0"])
        for key, _ in sel.select(0.02):
            s = key.fileobj
            try:
                d = s.recv(4096)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                d = b""
            # Any reply (408 or 503) or EOF means the server has ended it.
            closed(s)
    worst = max(lifetimes + [max_alive[0]])
    return {"closed": len(lifetimes), "max_lifetime_s": round(worst, 3),
            "longest_closed_s": round(max(lifetimes), 3) if lifetimes else 0.0,
            "still_open_longest_s": round(max_alive[0], 3)}


def read_response(s, buf, deadline):
    """Reads one full response; raises on close or timeout."""
    while True:
        p = split_response(buf)
        if p is not None:
            status, headers, total, hend = p
            body = bytes(buf[hend:total])
            del buf[:total]
            return status, headers, body
        s.settimeout(max(0.05, deadline - time.monotonic()))
        d = s.recv(1 << 20)
        if not d:
            raise ConnectionError("closed by server")
        buf += d


def attack_noread(cfg):
    port, n, reqs = cfg["port"], cfg["n"], cfg.get("requests", 20)
    socks = []
    for _ in range(n):
        s = connect(port)
        s.sendall(request("GET", "/big") * reqs)
        socks.append(s)
    out("READY %d" % len(socks))
    while True:
        c = next_cmd(0.1)
        if c in ("READ", "STOP"):
            break
    if c == "STOP":
        for s in socks:
            s.close()
        return {"closed": True}
    good, bad = 0, []
    deadline = time.monotonic() + 120
    for i, s in enumerate(socks):
        buf = bytearray()
        try:
            for k in range(reqs):
                status, _, body = read_response(s, buf, deadline)
                if status != 200:
                    raise ValueError("response %d: status %d" % (k, status))
                if body != BIG_BODY:
                    j = next((x for x in range(min(len(body), len(BIG_BODY)))
                              if body[x] != BIG_BODY[x]), min(len(body), len(BIG_BODY)))
                    raise ValueError("response %d: %d bytes, first difference at byte %d"
                                     % (k, len(body), j))
            good += 1
        except (OSError, ValueError) as e:
            bad.append("client %d: %s" % (i, e))
        finally:
            s.close()
    return {"read_ok": good, "bad": bad[:5], "bad_count": len(bad)}


def attack_pipeline(cfg):
    port, per, secs = cfg["port"], cfg.get("requests", 9000), cfg.get("seconds", 5)
    s = connect(port)
    s.setblocking(False)
    sel = selectors.DefaultSelector()
    sel.register(s, EV_R | EV_W)
    out("READY")
    while True:
        c = next_cmd(0.1)
        if c == "GO":
            break
        if c == "STOP":
            sel.close()
            s.close()
            return {"closed": True}
    t_start = time.monotonic()
    batches, total, mismatch, error = 0, 0, None, None
    batch_s = []
    while time.monotonic() - t_start < secs and mismatch is None and error is None:
        tb = time.monotonic()
        base = batches * per
        payload = memoryview(b"".join(
            b"GET /num/%d HTTP/1.1\r\nHost: gate\r\n\r\n" % (base + i) for i in range(per)))
        sent, got, buf = 0, 0, bytearray()
        while got < per and mismatch is None and error is None:
            ev = EV_R | (EV_W if sent < len(payload) else 0)
            sel.modify(s, ev)
            for _, mask in sel.select(1.0):
                try:
                    if mask & EV_W and sent < len(payload):
                        sent += s.send(payload[sent:sent + 262144])
                    if mask & EV_R:
                        d = s.recv(262144)
                        if not d:
                            error = "closed by server after %d of %d responses" % (got, per)
                            break
                        buf += d
                except (BlockingIOError, InterruptedError):
                    pass
                except OSError as e:
                    error = "%s after %d of %d responses" % (e, got, per)
                    break
            while True:
                p = split_response(buf)
                if p is None:
                    break
                status, _, tot, hend = p
                body = bytes(buf[hend:tot])
                want = b'{"n":%d}' % (base + got)
                if status != 200 or body != want:
                    mismatch = "response %d: status %d body %r, wanted %r" % (
                        got, status, body[:40], want)
                    break
                del buf[:tot]
                got += 1
            if time.monotonic() - tb > 60:
                error = "batch did not finish in 60 s (%d of %d responses)" % (got, per)
        total += got
        if got == per:
            batches += 1
            batch_s.append(round(time.monotonic() - tb, 3))
    return {"batches": batches, "responses": total, "mismatch": mismatch,
            "error": error, "batch_seconds": batch_s}


def attack_fdstorm(cfg):
    port, n = cfg["port"], cfg.get("clients", 200)
    # 1. open descriptors until the server runs out
    s = connect(port)
    s.settimeout(10)
    opened = 0
    for _ in range(3):
        s.sendall(request("POST", "/fds?n=100000"))
        buf = bytearray()
        status, _, body = read_response(s, buf, time.monotonic() + 10)
        now_open = json.loads(body)["open"] if status == 200 else -1
        if now_open == opened:
            break
        opened = now_open
    s.close()
    out("FDS %d" % opened)
    # 2. N clients connect and ask for /plain
    sel = selectors.DefaultSelector()
    cl = []
    for i in range(n):
        c = socket.socket()
        c.setblocking(False)
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        c.connect_ex((HOST, port))
        info = {"i": i, "sock": c, "buf": bytearray(), "state": "connecting",
                "done_at": None, "status": None, "err": None}
        sel.register(c, EV_W, info)
        cl.append(info)
    t_go = [None]
    pump_until = time.monotonic() + 10
    announced = False

    def pump(timeout):
        for key, mask in sel.select(timeout):
            info = key.data
            c = info["sock"]
            if info["state"] == "connecting" and mask & EV_W:
                e = c.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if e:
                    info["state"], info["err"] = "failed", "connect_%d" % e
                    sel.unregister(c)
                    continue
                try:
                    c.send(request("GET", "/plain"))
                except OSError as ex:
                    info["state"], info["err"] = "failed", str(ex)
                    sel.unregister(c)
                    continue
                info["state"] = "sent"
                sel.modify(c, EV_R, info)
            elif info["state"] == "sent" and mask & EV_R:
                try:
                    d = c.recv(4096)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError as ex:
                    d = b""
                    info["err"] = str(ex)
                if not d:
                    info["state"] = "failed"
                    info["err"] = info["err"] or "closed before the reply"
                    sel.unregister(c)
                    continue
                info["buf"] += d
                p = split_response(info["buf"])
                if p:
                    info["state"], info["status"] = "done", p[0]
                    info["done_at"] = time.monotonic()
                    sel.unregister(c)

    while time.monotonic() < pump_until:
        sent = sum(1 for x in cl if x["state"] != "connecting")
        pump(0.02)
        if not announced and all(x["state"] != "connecting" for x in cl):
            announced = True
            out("READY %d %d" % (opened, n))
        if announced:
            c = next_cmd()
            if c == "GO":
                t_go[0] = time.monotonic()
                break
            if c == "STOP":
                break
    if t_go[0] is None:
        if not announced:
            out("READY %d %d" % (opened, n))
        while True:
            pump(0.02)
            c = next_cmd(0.02)
            if c == "GO":
                t_go[0] = time.monotonic()
                break
            if c == "STOP":
                t_go[0] = time.monotonic()
                break
    # 3. a brand new connection must be served within a second of GO
    new_ms = None
    try:
        t = time.monotonic()
        c = connect(port, timeout=5)
        c.sendall(request("GET", "/plain"))
        st, _, _ = read_response(c, bytearray(), time.monotonic() + 5)
        new_ms = round((time.monotonic() - t_go[0]) * 1000.0, 1) if st == 200 else None
        c.close()
    except OSError:
        new_ms = None
    # 4. all N must have their 200, bounded
    until = t_go[0] + 8
    while time.monotonic() < until and any(x["state"] in ("connecting", "sent") for x in cl):
        pump(0.02)
    ok = sum(1 for x in cl if x["status"] == 200)
    bad = ["client %d: %s" % (x["i"], x["err"] or "status %s" % x["status"] or x["state"])
           for x in cl if x["status"] != 200]
    last = max((x["done_at"] for x in cl if x["done_at"]), default=t_go[0])
    for x in cl:
        try:
            x["sock"].close()
        except OSError:
            pass
    return {"fds_open": opened, "clients": n, "ok": ok, "bad": bad[:5],
            "last_done_after_go_ms": round((last - t_go[0]) * 1000.0, 1),
            "new_connection_ms": new_ms}


ROLES = {
    "hold": attack_hold, "partial": attack_partial, "idle": attack_idle,
    "slowloris": attack_slowloris, "noread": attack_noread,
    "pipeline": attack_pipeline, "fdstorm": attack_fdstorm,
}


def main():
    role, cfg = sys.argv[1], json.loads(sys.argv[2])
    raise_fd_limit()
    start_stdin()
    if role == "probe":
        res = Probe(cfg).run()
    elif role == "attack":
        res = ROLES[cfg["kind"]](cfg)
    else:
        print("unknown role " + role, file=sys.stderr)
        return 2
    out("RESULT " + json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
