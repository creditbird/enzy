"""Shared pieces of the socket gates: starting and stopping processes, checks,
and the thresholds.

Every process the gates start is tracked and stopped by PID. Nothing here
looks processes up by name.
"""
import atexit
import json
import os
import queue
import resource
import signal
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENTS = os.path.join(HERE, "clients.py")
HOST = "127.0.0.1"

# p99 limit in milliseconds. The default is for a native build on an idle
# machine; CI and the Python stand-in set a looser one.
P99_MS = float(os.environ.get("GATE_P99_MS", "10"))
CPU_MAX_PCT = 2.0
FD_LIMIT = 4096
START_TIMEOUT_S = 10.0
ATTEMPTS = 3


class GateError(Exception):
    """The run cannot continue: wrong path, no port, server gone. Exit code 1."""


class ServerDied(GateError):
    pass


# ----------------------------------------------------------- process tracking

_tracked = {}
_lock = threading.RLock()


def track(p):
    with _lock:
        _tracked[p.pid] = p


def stop_proc(p, grace=2.0):
    """Stops one process we started, by PID: SIGTERM, then SIGKILL."""
    if p.poll() is None:
        try:
            p.terminate()
        except ProcessLookupError:
            pass
        end = time.monotonic() + grace
        while p.poll() is None and time.monotonic() < end:
            time.sleep(0.02)
        if p.poll() is None:
            try:
                p.kill()
            except ProcessLookupError:
                pass
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    with _lock:
        _tracked.pop(p.pid, None)


def cleanup():
    with _lock:
        procs = list(_tracked.values())
    for p in procs:
        stop_proc(p, grace=1.0)


def install_cleanup():
    atexit.register(cleanup)

    def on_signal(signum, _frame):
        cleanup()
        os._exit(128 + signum)

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, on_signal)


# --------------------------------------------------------------------- http

def http_get(port, path, timeout=5.0, method="GET"):
    """One request on a fresh connection: (status, headers, body)."""
    s = socket.create_connection((HOST, port), timeout=timeout)
    try:
        s.sendall(("%s %s HTTP/1.1\r\nHost: gate\r\n\r\n" % (method, path)).encode())
        buf = b""
        end = time.monotonic() + timeout
        while True:
            i = buf.find(b"\r\n\r\n")
            if i >= 0:
                head = buf[:i].decode("latin-1").split("\r\n")
                headers = {}
                for ln in head[1:]:
                    k, _, v = ln.partition(":")
                    headers[k.strip().lower()] = v.strip()
                cl = int(headers.get("content-length", "0"))
                if len(buf) >= i + 4 + cl:
                    return int(head[0].split(" ")[1]), headers, buf[i + 4:i + 4 + cl]
            s.settimeout(max(0.05, end - time.monotonic()))
            d = s.recv(65536)
            if not d:
                raise OSError("connection closed before a full response")
            buf += d
    finally:
        s.close()


def free_port():
    s = socket.socket()
    s.bind((HOST, 0))
    port = s.getsockname()[1]
    s.close()
    return port


def port_is_free(port):
    if not isinstance(port, int) or not (1 <= port <= 65535):
        return False
    s = socket.socket()
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((HOST, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


TAIL_MAX_BYTES = 65536


def tail(path, n=15):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - TAIL_MAX_BYTES)
            f.seek(start)
            data = f.read(TAIL_MAX_BYTES)
        lines = data.decode("utf-8", errors="replace").splitlines()
        if start > 0 and len(lines) > 1:
            lines = lines[1:]
        return "\n".join("    " + ln for ln in lines[-n:]) or "    (empty)"
    except OSError:
        return "    (no log)"


# ------------------------------------------------------------------- server

def _limit_fds():
    resource.setrlimit(resource.RLIMIT_NOFILE, (FD_LIMIT, FD_LIMIT))


class Server:
    """The server under test, started with a 4096 descriptor limit so that the
    ceiling the gates hit is the language's own, not the operating system's."""

    def __init__(self, binary, port, log_path, env_extra=None):
        self.binary = binary
        self.port = port
        self.log_path = log_path
        self.env_extra = env_extra or {}
        self.proc = None
        self.died = threading.Event()
        self.clients = []
        self._watch = None
        self.stopping = False

    def start(self):
        b = self.binary
        if not os.path.isfile(b):
            raise GateError("server binary not found: %s" % b)
        if not os.access(b, os.X_OK):
            raise GateError("server binary is not executable: %s" % b)
        if not port_is_free(self.port):
            raise GateError("port %d is already in use" % self.port)
        env = dict(os.environ)
        env.update(self.env_extra)
        log = open(self.log_path, "wb")
        try:
            self.proc = subprocess.Popen(
                [b, str(self.port)], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                env=env, preexec_fn=_limit_fds)
        except OSError as e:
            raise GateError("cannot start %s: %s" % (b, e))
        finally:
            log.close()
        track(self.proc)
        end = time.monotonic() + START_TIMEOUT_S
        while True:
            rc = self.proc.poll()
            if rc is not None:
                raise GateError("server exited with code %s before it listened\n%s"
                                % (rc, tail(self.log_path)))
            try:
                st, _, body = http_get(self.port, "/ready", timeout=1.0)
                if st == 200 and body.strip() == b"ok":
                    break
            except OSError:
                pass
            if time.monotonic() > end:
                stop_proc(self.proc)
                raise GateError("server did not answer /ready on port %d within %d s\n%s"
                                % (self.port, START_TIMEOUT_S, tail(self.log_path)))
            time.sleep(0.05)
        self._watch = threading.Thread(target=self._watchdog, daemon=True)
        self._watch.start()

    def _watchdog(self):
        while self.proc.poll() is None:
            time.sleep(0.1)
            if getattr(self, "stopping", False):
                return
        if getattr(self, "stopping", False):
            return
        self.died.set()
        for c in list(self.clients):
            c.kill()

    def check_alive(self):
        if self.died.is_set() or (self.proc.poll() is not None and not getattr(self, "stopping", False)):
            raise ServerDied("server died during the run (exit code %s)\n%s"
                             % (self.proc.poll(), tail(self.log_path)))

    def sleep(self, seconds):
        """Waits, and fails fast if the server dies meanwhile."""
        end = time.monotonic() + seconds
        while True:
            self.check_alive()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.1, left))

    def cpu_seconds(self):
        """utime + stime of the server so far, from /proc/<pid>/stat."""
        with open("/proc/%d/stat" % self.proc.pid) as f:
            rest = f.read().rpartition(")")[2].split()
        return (int(rest[11]) + int(rest[12])) / os.sysconf("SC_CLK_TCK")

    def stop(self):
        self.stopping = True
        for c in list(self.clients):
            c.kill()
        if self.proc is not None:
            stop_proc(self.proc)


class Client:
    """One client process (probe or attacker) driven over stdin and stdout."""

    def __init__(self, server, role, cfg):
        cfg = dict(cfg)
        cfg["port"] = server.port
        if role == "attack":
            cfg["kind"] = cfg.pop("kind")
        self.server = server
        self.q = queue.Queue()
        self.err_path = server.log_path + ".client%d.err" % len(server.clients)
        self.err = open(self.err_path, "wb")
        self.proc = subprocess.Popen(
            [sys.executable, "-I", CLIENTS, role, json.dumps(cfg)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err)
        track(self.proc)
        server.clients.append(self)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for raw in self.proc.stdout:
            self.q.put(raw.decode("utf-8", "replace").rstrip("\n"))
        self.q.put(None)

    def expect(self, prefix, timeout):
        end = time.monotonic() + timeout
        while True:
            try:
                line = self.q.get(timeout=max(0.01, end - time.monotonic()))
            except queue.Empty:
                self.server.check_alive()
                raise GateError("client did not print %r within %.0f s" % (prefix, timeout))
            if line is None:
                self.server.check_alive()
                raise GateError("client ended before printing %r\n%s"
                                % (prefix, tail(self.err_path)))
            if line.startswith(prefix):
                return line[len(prefix):].strip()

    def send(self, cmd):
        try:
            self.proc.stdin.write((cmd + "\n").encode())
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def result(self, timeout):
        return json.loads(self.expect("RESULT ", timeout))

    def stop_result(self, timeout=20):
        self.send("STOP")
        return self.result(timeout)

    def kill(self):
        stop_proc(self.proc, grace=0.3)

    def close(self):
        stop_proc(self.proc, grace=1.0)
        try:
            self.err.close()
        except OSError:
            pass


# ------------------------------------------------------------------- checks

class Check:
    """One measured claim. `noisy` marks a result that a busy machine can
    spoil, so the case may be run again; the rest are final on the first run."""

    def __init__(self, name, ok, measured, limit, unit="", noisy=False, op="<", detail=""):
        self.name = name
        self.ok = bool(ok)
        self.measured = measured
        self.limit = limit
        self.unit = unit
        self.noisy = noisy
        self.op = op
        self.detail = detail

    def text(self):
        def f(v):
            if isinstance(v, float):
                return ("%.2f" % v).rstrip("0").rstrip(".") if v != int(v) else str(int(v))
            return str(v)
        u = (" " + self.unit) if self.unit else ""
        s = "%s: measured %s%s, required %s %s%s" % (
            self.name, f(self.measured), u, self.op, f(self.limit), u)
        if self.detail:
            s += " (%s)" % self.detail
        return s


def upper_check(name, value, limit, unit):
    """Value must stay under `limit`. A near miss can be noise from a busy
    machine, so it may be run again; a miss by 3x or more is a real stall."""
    return Check(name, value < limit, round(value, 2), limit, unit,
                 noisy=value < 3 * limit, op="<")


def latency_check(name, p99_ms, limit=None):
    return upper_check(name, p99_ms, P99_MS if limit is None else limit, "ms")


def exact_check(name, bad, total, detail=""):
    """Every one of `total` things must be right; `bad` of them were not."""
    return Check("%s (%d checked)" % (name, total), bad == 0 and total > 0,
                 bad if total else "no requests", 0, "wrong", op="=",
                 detail=detail if bad else "")


def describe(st, want):
    parts = ["status %s x%d" % (k, v) for k, v in sorted(st["statuses"].items())
             if k != str(want)]
    parts += ["%s x%d" % (k, v) for k, v in sorted(st["errors"].items())]
    return ", ".join(parts)


def stream_checks(label, st, want_status=200, p99=True, limit=None):
    """Checks for one probe stream: every request answered with `want_status`,
    and p99 under the limit."""
    bad = st["n"] - st["statuses"].get(str(want_status), 0)
    out = [exact_check("%s answered %d" % (label, want_status), bad, st["n"],
                       describe(st, want_status))]
    if p99:
        out.append(latency_check("%s p99" % label, st["p99"], limit))
    return out


def window(st, t_from=None, t_to=None):
    """A copy of a stream result limited to requests sent in [t_from, t_to)."""
    sm = [s for s in st["samples"]
          if (t_from is None or s[0] >= t_from) and (t_to is None or s[0] < t_to)]
    statuses, errors = {}, {}
    for s in sm:
        if s[1] > 0:
            statuses[str(s[1])] = statuses.get(str(s[1]), 0) + 1
        else:
            errors[s[3]] = errors.get(s[3], 0) + 1
    lats = sorted(s[2] for s in sm if s[1] > 0)
    k = max(0, -(-99 * len(lats) // 100) - 1)
    return {"n": len(sm), "statuses": statuses, "errors": errors, "samples": sm,
            "p99": lats[k] if lats else 0.0, "max": lats[-1] if lats else 0.0}


# --------------------------------------------------------------- running cases

class Ctx:
    def __init__(self, binary, logdir, port=None):
        self.binary = binary
        self.logdir = logdir
        self.fixed_port = port
        self.counter = 0

    def server(self, label):
        self.counter += 1
        port = self.fixed_port or free_port()
        log = os.path.join(self.logdir, "server-%02d-%s.log" % (self.counter, label))
        return Server(self.binary, port, log)


def _fmt(v):
    return ("%g" % v) if isinstance(v, float) else str(v)


def run_case(ctx, label, body):
    """Runs one case on a fresh server, up to ATTEMPTS times when only noisy
    checks failed. Returns (passed, final checks, attempts printed)."""
    attempts = []
    for n in range(1, ATTEMPTS + 1):
        srv = ctx.server("%s-try%d" % (label.split()[0], n))
        try:
            srv.start()
            try:
                checks = body(srv)
                srv.check_alive()
            except GateError:
                raise
            except Exception as e:  # a client or socket error is an infra error
                srv.check_alive()
                raise GateError("case %r could not run: %s: %s" % (label, type(e).__name__, e))
        finally:
            srv.stop()
        attempts.append(checks)
        failed = [c for c in checks if not c.ok]
        if not failed:
            break
        if any(not c.noisy for c in failed):
            break  # a real failure, not a slow machine
        if n < ATTEMPTS:
            print("    attempt %d/%d missed on timing only: %s; running again"
                  % (n, ATTEMPTS, "; ".join("%s = %s %s" % (c.name, _fmt(c.measured), c.unit)
                                            for c in failed)))
    if len(attempts) > 1:
        print("    numbers of all %d attempts:" % len(attempts))
        for i, checks in enumerate(attempts, 1):
            nums = ["%s=%s" % (c.name, _fmt(c.measured)) for c in checks if c.noisy or not c.ok]
            print("      #%d  %s" % (i, "; ".join(nums) if nums else "(all checks passed)"))
    final = attempts[-1]
    passed = all(c.ok for c in final)
    return passed, final


# ------------------------------------------------------------ gate helpers

def attacker(srv, kind, ready_timeout=30, **cfg):
    c = Client(srv, "attack", dict(cfg, kind=kind))
    c.ready = c.expect("READY", ready_timeout)
    return c


def probe(srv, streams, duration=None, ready_timeout=30):
    c = Client(srv, "probe", {"streams": streams, "duration": duration})
    c.expect("READY", ready_timeout)
    c.t0 = time.monotonic()  # the probe's own clock starts about now
    return c


def finish(client, timeout=30):
    return client.stop_result(timeout)["streams"]


def health_streams(rate=50):
    """/health at `rate` per second: half on new connections, half on one held."""
    return [
        {"name": "health_new", "path": "/health", "conn": "new", "rate": rate / 2.0},
        {"name": "health_held", "path": "/health", "conn": "held", "rate": rate / 2.0},
    ]


def merge(a, b, name):
    """Two stream results seen as one (used for /health, which has two)."""
    sm = sorted(a["samples"] + b["samples"])
    statuses = dict(a["statuses"])
    for k, v in b["statuses"].items():
        statuses[k] = statuses.get(k, 0) + v
    errors = dict(a["errors"])
    for k, v in b["errors"].items():
        errors[k] = errors.get(k, 0) + v
    lats = sorted(s[2] for s in sm if s[1] > 0)
    k = max(0, -(-99 * len(lats) // 100) - 1)
    return {"n": len(sm), "statuses": statuses, "errors": errors, "samples": sm,
            "p99": lats[k] if lats else 0.0, "max": lats[-1] if lats else 0.0}
