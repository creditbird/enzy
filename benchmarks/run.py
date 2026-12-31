#!/usr/bin/env python3
"""Reproducible interleaved HTTP benchmark runner (pure Python stdlib).

Benchmarks Enzy v0.1.0 against equivalent HTTP servers (C/C++, Rust Axum,
Go net/http, Hono+Bun) over identical SQLite WAL databases, endpoints,
constant-time SHA-256 API-key + RBAC auth, JSON schema validation, pinned
single-core server execution, and keep-alive concurrency levels.

Supports two load-generation drivers:
  - python:   Built-in multi-process non-blocking selector keep-alive client
              (zero external dependencies, pure Python stdlib).
  - external: Invokes an external native keep-alive load generator binary
              (e.g. C epoll + yyjson) for high-RPS saturation verification.
"""

import argparse
import hashlib
import json
import math
import multiprocessing
import os
import platform
import selectors
import shutil
import signal
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

API_KEY = "bench-api-key-orders-rw-0123456789"
DEFAULT_SCHEMA = Path(__file__).resolve().parent / "enzy_orders" / "schema.sql"
DEFAULT_ENZY_BIN = (
    Path(__file__).resolve().parent.parent / "build" / "bench-orders" / "enzy_orders"
)
VALID_TARGETS = ("enzy", "cpp", "axum", "go", "hono-bun")
CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
QUIET_WAIT_S = 60.0


def cmd_version(args: list[str]) -> str:
    try:
        out = subprocess.check_output(args, stderr=subprocess.STDOUT, timeout=5)
        return out.decode("utf-8", errors="replace").strip().splitlines()[0]
    except Exception:
        return "unavailable"


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_cpu_list(spec: str) -> set[int]:
    cpus: set[int] = set()
    for part in spec.strip().split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            cpus.update(range(int(lo), int(hi) + 1))
        else:
            cpus.add(int(part))
    return cpus


def format_cpu_list(cpus: list[int]) -> str:
    if not cpus:
        return ""
    s = sorted(set(cpus))
    ranges = []
    start = prev = s[0]
    for c in s[1:]:
        if c == prev + 1:
            prev = c
        else:
            ranges.append(f"{start}-{prev}" if start != prev else str(start))
            start = prev = c
    ranges.append(f"{start}-{prev}" if start != prev else str(start))
    return ",".join(ranges)


def detect_default_loadgen_cpus(server_cpu: str) -> str:
    """Select logical CPUs excluding the server CPU and its SMT/HT siblings."""
    n = os.cpu_count() or 1
    if server_cpu.lower() == "none" or n <= 1:
        return "none"
    excluded: set[int] = set()
    for c in parse_cpu_list(server_cpu):
        excluded.add(c)
        sib_path = Path(f"/sys/devices/system/cpu/cpu{c}/topology/thread_siblings_list")
        if sib_path.is_file():
            try:
                excluded.update(parse_cpu_list(sib_path.read_text(encoding="utf-8")))
            except Exception:
                pass
    avail = [c for c in range(n) if c not in excluded]
    if not avail:
        avail = [c for c in range(n) if c not in parse_cpu_list(server_cpu)]
    return format_cpu_list(avail) if avail else "none"


def read_cpu_info(bun_bin: str | None) -> dict:
    model = platform.processor() or "unknown"
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("model name"):
                    model = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    mem_kb = 0
    try:
        with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    mem_kb = int(line.split()[1])
                    break
    except OSError:
        pass
    bun_ver = cmd_version([bun_bin, "--version"]) if bun_bin else "unavailable"
    return {
        "cpu_model": model,
        "logical_cpus": os.cpu_count() or 0,
        "ram_mib": round(mem_kb / 1024, 1) if mem_kb else 0,
        "kernel": platform.platform(),
        "python": platform.python_version(),
        "rul": cmd_version(["rul", "--version"]),
        "gpp": cmd_version(["g++", "--version"]),
        "rustc": cmd_version(["rustc", "--version"]),
        "go": cmd_version(["go", "version"]),
        "bun": bun_ver,
        "sqlite3_cli": cmd_version(["sqlite3", "--version"]),
        "sqlite3_py": sqlite3.sqlite_version,
    }


def read_proc_mem_kib(pid: int) -> dict:
    rss = None
    hwm = None
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1])
                elif line.startswith("VmHWM:"):
                    hwm = int(line.split()[1])
    except OSError:
        pass
    return {"vm_rss_kib": rss, "vm_hwm_kib": hwm}


def read_proc_cpu_seconds(pid: int) -> float | None:
    """Read total process CPU time (utime + stime) in seconds from /proc/<pid>/stat."""
    try:
        txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = txt.rfind(")")
        if rparen < 0:
            return None
        fields = txt[rparen + 2 :].split()
        utime = int(fields[11])
        stime = int(fields[12])
        return (utime + stime) / float(CLK_TCK)
    except Exception:
        return None


def read_outside_cpu_seconds(server_pid: int) -> float | None:
    """CPU seconds used by every process except the server, this script and its finished children.

    Only the difference between two calls around one load run is meaningful.
    """
    server = read_proc_cpu_seconds(server_pid)
    try:
        with open("/proc/stat", encoding="ascii") as fh:
            user, nice, system = (int(v) for v in fh.readline().split()[1:4])
    except (OSError, ValueError):
        return None
    if server is None:
        return None
    return (user + nice + system) / float(CLK_TCK) - server - sum(os.times()[:4])


def seed_database(db_path: Path, schema_path: Path, seed_rows: int) -> None:
    if db_path.exists():
        db_path.unlink()
    for suf in ("-wal", "-shm"):
        p = Path(str(db_path) + suf)
        if p.exists():
            p.unlink()
    schema_sql = schema_path.read_text(encoding="utf-8")
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.executescript(schema_sql)
        rows = [
            (
                i,
                f"customer-{i:04d}",
                f"SKU-{(i % 250) + 1:04d}",
                (i % 10) + 1,
                ((i % 10) + 1) * 1250,
                "confirmed",
            )
            for i in range(1, seed_rows + 1)
        ]
        conn.executemany(
            "INSERT INTO orders (id, customer, sku, quantity, total_cents, status) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


def wait_port_free(port: int, timeout_s: float = 5.0) -> None:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.1)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(0.01)


def start_target(
    target: str,
    target_cfg: dict,
    db_path: Path,
    port: int,
    server_cpu: str,
) -> tuple[subprocess.Popen, float]:
    wait_port_free(port)
    env = os.environ.copy()
    if target == "enzy":
        cmd = [str(target_cfg["bin"]), str(db_path)]
    elif target == "hono-bun":
        cmd = [
            str(target_cfg["bun_bin"]),
            "run",
            str(target_cfg["script"]),
            "--listen",
            f"127.0.0.1:{port}",
            "--db",
            str(db_path),
        ]
    else:
        cmd = [str(target_cfg["bin"]), "--listen", f"127.0.0.1:{port}", "--db", str(db_path)]
        if target == "go":
            env["GOMAXPROCS"] = "1"

    taskset = shutil.which("taskset")
    if taskset and server_cpu and server_cpu.lower() != "none":
        cmd = [taskset, "-c", server_cpu] + cmd

    health_req = (
        f"GET /health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")

    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=env,
    )
    deadline = t0 + 15.0
    while time.perf_counter() < deadline:
        if proc.poll() is not None:
            err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            raise RuntimeError(f"{target} exited early (code={proc.returncode}): {err}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5) as s:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.sendall(health_req)
                chunks = []
                while True:
                    d = s.recv(4096)
                    if not d:
                        break
                    chunks.append(d)
                raw = b"".join(chunks)
                if b"\r\n\r\n" in raw:
                    hdr, body = raw.split(b"\r\n\r\n", 1)
                    if hdr.startswith(b"HTTP/1.") and b" 200 " in hdr.split(b"\r\n", 1)[0]:
                        if json.loads(body).get("ok") is True:
                            cold_ms = (time.perf_counter() - t0) * 1000.0
                            return proc, cold_ms
        except Exception:
            time.sleep(0.0005)
    stop_target(proc)
    raise RuntimeError(f"{target} failed to become ready on 127.0.0.1:{port} within 15s")


def stop_target(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3.0)
    if proc.stderr:
        proc.stderr.close()


def http_once(port: int, method: str, path: str, headers=None, body: bytes | None = None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=body,
        headers=headers or {},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def smoke_check(target: str, port: int, seed_rows: int) -> None:
    st, raw = http_once(port, "GET", "/health")
    assert st == 200 and json.loads(raw) == {"ok": True}, f"{target} /health failed: {st} {raw}"

    st, _ = http_once(port, "GET", "/v1/orders/1")
    assert st == 401, f"{target} unauth GET expected 401, got {st}"

    st, _ = http_once(port, "GET", "/v1/orders/1", headers={"X-API-Key": "wrong-api-key-000000000000"})
    assert st == 401, f"{target} wrong-key GET expected 401, got {st}"

    st, _ = http_once(port, "GET", "/v1/orders/abc", headers={"X-API-Key": API_KEY})
    assert st == 400, f"{target} non-numeric id expected 400, got {st}"

    st, _ = http_once(port, "GET", "/v1/orders/0", headers={"X-API-Key": API_KEY})
    assert st == 400, f"{target} zero id expected 400, got {st}"

    st, raw = http_once(port, "GET", "/v1/orders/1", headers={"X-API-Key": API_KEY})
    obj = json.loads(raw)
    assert (
        st == 200
        and obj["id"] == 1
        and obj["customer"] == "customer-0001"
        and obj["sku"] == "SKU-0002"
        and obj["quantity"] == 2
        and obj["total_cents"] == 2500
        and obj["status"] == "confirmed"
    ), f"{target} GET /v1/orders/1 failed: {st} {raw}"

    st, _ = http_once(port, "GET", f"/v1/orders/{seed_rows + 50000}", headers={"X-API-Key": API_KEY})
    assert st == 404, f"{target} GET missing expected 404, got {st}"

    st, _ = http_once(
        port,
        "POST",
        "/v1/orders",
        headers={"Content-Type": "application/json"},
        body=b'{"customer":"x","sku":"S","quantity":1,"total_cents":10}',
    )
    assert st == 401, f"{target} unauth POST expected 401, got {st}"

    st, _ = http_once(
        port,
        "POST",
        "/v1/orders",
        headers={"X-API-Key": API_KEY, "Content-Type": "text/plain"},
        body=b"{}",
    )
    assert st == 415, f"{target} POST wrong content-type expected 415, got {st}"

    st, _ = http_once(
        port,
        "POST",
        "/v1/orders",
        headers={"X-API-Key": API_KEY, "Content-Type": "application/json"},
        body=b"{malformed",
    )
    assert st == 400, f"{target} POST malformed JSON expected 400, got {st}"

    st, _ = http_once(
        port,
        "POST",
        "/v1/orders",
        headers={"X-API-Key": API_KEY, "Content-Type": "application/json"},
        body=b'{"customer":"x"}',
    )
    assert st == 422, f"{target} POST missing fields expected 422, got {st}"

    st, _ = http_once(
        port,
        "POST",
        "/v1/orders",
        headers={"X-API-Key": API_KEY, "Content-Type": "application/json"},
        body=b'{"customer":"x","sku":"S","quantity":0,"total_cents":100}',
    )
    assert st == 422, f"{target} POST quantity=0 expected 422, got {st}"

    payload = json.dumps(
        {"customer": "smoke-co", "sku": "SKU-9999", "quantity": 2, "total_cents": 5000}
    ).encode("utf-8")
    st, raw = http_once(
        port,
        "POST",
        "/v1/orders",
        headers={"X-API-Key": API_KEY, "Content-Type": "application/json"},
        body=payload,
    )
    created = json.loads(raw)
    assert st == 201 and created["id"] > seed_rows and created["status"] == "created", (
        f"{target} POST /v1/orders failed: {st} {raw}"
    )

    st, raw = http_once(
        port, "GET", f"/v1/orders/{created['id']}", headers={"X-API-Key": API_KEY}
    )
    fetched = json.loads(raw)
    assert st == 200 and fetched["customer"] == "smoke-co" and fetched["total_cents"] == 5000, (
        f"{target} GET created order failed: {st} {raw}"
    )


def percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def build_requests(scenario: str, port: int, seed_rows: int) -> tuple[list[bytes], int]:
    host_hdr = f"127.0.0.1:{port}"
    if scenario == "health":
        req = (
            f"GET /health HTTP/1.1\r\n"
            f"Host: {host_hdr}\r\n"
            f"Connection: keep-alive\r\n\r\n"
        ).encode("ascii")
        return [req], 200
    if scenario == "get_order":
        reqs = []
        for i in range(1, min(seed_rows, 256) + 1):
            reqs.append(
                (
                    f"GET /v1/orders/{i} HTTP/1.1\r\n"
                    f"Host: {host_hdr}\r\n"
                    f"X-API-Key: {API_KEY}\r\n"
                    f"Connection: keep-alive\r\n\r\n"
                ).encode("ascii")
            )
        return reqs, 200
    if scenario == "create_order":
        reqs = []
        for i in range(64):
            body = (
                f'{{"customer":"bench-buyer-{i:02d}","sku":"SKU-{i + 1:04d}",'
                f'"quantity":{(i % 5) + 1},"total_cents":{((i % 5) + 1) * 1990}}}'
            ).encode("utf-8")
            reqs.append(
                (
                    f"POST /v1/orders HTTP/1.1\r\n"
                    f"Host: {host_hdr}\r\n"
                    f"X-API-Key: {API_KEY}\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"Connection: keep-alive\r\n\r\n"
                ).encode("ascii")
                + body
            )
        return reqs, 201
    raise ValueError(f"unknown scenario: {scenario}")


def validate_response(scenario: str, status: int, expected: int, body: bytes) -> bool:
    if status != expected:
        return False
    try:
        obj = json.loads(body)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    if scenario == "health":
        return obj.get("ok") is True
    if scenario == "get_order":
        return isinstance(obj.get("id"), int) and isinstance(obj.get("customer"), str)
    if scenario == "create_order":
        return isinstance(obj.get("id"), int) and obj.get("status") == "created"
    return False


def _parse_http_resp(buf: bytearray):
    """Return (consumed, status, body, close_conn) or None if incomplete, or (-1, ...) on error."""
    idx = buf.find(b"\r\n\r\n")
    if idx == -1:
        return None
    hdr_end = idx + 4
    lines = bytes(buf[:idx]).split(b"\r\n")
    parts = lines[0].split(b" ", 2)
    if len(parts) < 2 or not parts[0].startswith(b"HTTP/1."):
        return (-1, 0, b"", True)
    try:
        status = int(parts[1])
    except ValueError:
        return (-1, 0, b"", True)
    content_len = 0
    chunked = False
    close_conn = False
    for line in lines[1:]:
        low = line.lower()
        if low.startswith(b"content-length:"):
            content_len = int(line.split(b":", 1)[1].strip())
        elif low.startswith(b"transfer-encoding:") and b"chunked" in low:
            chunked = True
        elif low.startswith(b"connection:") and b"close" in low:
            close_conn = True
    if chunked:
        pos = hdr_end
        out = bytearray()
        while True:
            crlf = buf.find(b"\r\n", pos)
            if crlf == -1:
                return None
            sz = int(bytes(buf[pos:crlf]).split(b";", 1)[0].strip(), 16)
            pos = crlf + 2
            if sz == 0:
                if len(buf) < pos + 2:
                    return None
                return (pos + 2, status, bytes(out), close_conn)
            if len(buf) < pos + sz + 2:
                return None
            out.extend(buf[pos : pos + sz])
            pos += sz + 2
    total = hdr_end + content_len
    if len(buf) < total:
        return None
    return (total, status, bytes(buf[hdr_end:total]), close_conn)


def _py_worker_proc(args):
    """Single-process epoll keep-alive worker for multi-process Python loadgen."""
    wid, scenario, port, n_conns, duration_s, seed_rows, record_latencies, pin_cpus, start_at = args
    if pin_cpus and hasattr(os, "sched_setaffinity"):
        try:
            os.sched_setaffinity(0, pin_cpus)
        except OSError:
            pass

    reqs, expected_status = build_requests(scenario, port, seed_rows)
    n_reqs = len(reqs)
    sel = selectors.DefaultSelector()

    conns = []
    errors = 0

    def open_conn(cid: int):
        s = socket.create_connection(("127.0.0.1", port), timeout=5.0)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.setblocking(False)
        state = {
            "sock": s,
            "idx": (wid * 31 + cid) % n_reqs,
            "buf": bytearray(),
            "send_view": None,
            "send_off": 0,
            "t0": 0.0,
        }
        sel.register(s, selectors.EVENT_READ | selectors.EVENT_WRITE, state)
        return state

    for i in range(n_conns):
        try:
            conns.append(open_conn(i))
        except Exception:
            errors += 1

    now = time.monotonic()
    if start_at > now:
        time.sleep(start_at - now)

    t_start = time.perf_counter()
    cpu0 = time.process_time()
    deadline = t_start + duration_s

    for st in conns:
        st["send_view"] = reqs[st["idx"]]
        st["send_off"] = 0
        st["t0"] = time.perf_counter()

    ok_cnt = 0
    latencies = []

    while time.perf_counter() < deadline:
        events = sel.select(timeout=0.01)
        for key, mask in events:
            st = key.data
            sock = st["sock"]
            if mask & selectors.EVENT_WRITE and st["send_view"] is not None:
                try:
                    n = sock.send(st["send_view"][st["send_off"] :])
                    st["send_off"] += n
                    if st["send_off"] >= len(st["send_view"]):
                        st["send_view"] = None
                        sel.modify(sock, selectors.EVENT_READ, st)
                except BlockingIOError:
                    pass
                except Exception:
                    errors += 1
                    sel.unregister(sock)
                    sock.close()
                    continue
            if mask & selectors.EVENT_READ:
                broken = False
                while True:
                    try:
                        chunk = sock.recv(8192)
                        if not chunk:
                            broken = True
                            break
                        st["buf"].extend(chunk)
                    except BlockingIOError:
                        break
                    except Exception:
                        broken = True
                        break
                if broken:
                    errors += 1
                    sel.unregister(sock)
                    sock.close()
                    continue
                parsed = _parse_http_resp(st["buf"])
                if parsed is not None:
                    consumed, code, body, close_conn = parsed
                    if consumed < 0:
                        errors += 1
                        sel.unregister(sock)
                        sock.close()
                        continue
                    dt_ms = (time.perf_counter() - st["t0"]) * 1000.0
                    del st["buf"][:consumed]
                    if validate_response(scenario, code, expected_status, body):
                        ok_cnt += 1
                        if record_latencies:
                            latencies.append(dt_ms)
                    else:
                        errors += 1
                    if time.perf_counter() < deadline:
                        if close_conn:
                            sel.unregister(sock)
                            sock.close()
                            try:
                                nst = open_conn(st["idx"])
                                nst["idx"] = (st["idx"] + 1) % n_reqs
                                nst["send_view"] = reqs[nst["idx"]]
                                nst["t0"] = time.perf_counter()
                            except Exception:
                                errors += 1
                        else:
                            st["idx"] = (st["idx"] + 1) % n_reqs
                            st["send_view"] = reqs[st["idx"]]
                            st["send_off"] = 0
                            st["t0"] = time.perf_counter()
                            sel.modify(sock, selectors.EVENT_READ | selectors.EVENT_WRITE, st)

    elapsed = time.perf_counter() - t_start
    cpu_used = time.process_time() - cpu0
    for key in list(sel.get_map().values()):
        try:
            key.fileobj.close()
        except Exception:
            pass
    sel.close()
    return ok_cnt, errors, latencies, elapsed, cpu_used


def run_load_python(
    scenario: str,
    port: int,
    concurrency: int,
    duration_s: float,
    seed_rows: int,
    loadgen_cpus: str,
    record_latencies: bool = True,
) -> dict:
    pin_set = parse_cpu_list(loadgen_cpus) if loadgen_cpus and loadgen_cpus.lower() != "none" else set()
    n_procs = min(concurrency, max(1, len(pin_set) if pin_set else (os.cpu_count() or 2)))
    base = concurrency // n_procs
    rem = concurrency % n_procs
    start_at = time.monotonic() + 0.15
    worker_args = [
        (
            i,
            scenario,
            port,
            base + (1 if i < rem else 0),
            duration_s,
            seed_rows,
            record_latencies,
            pin_set,
            start_at,
        )
        for i in range(n_procs)
    ]
    ctx = multiprocessing.get_context("fork" if sys.platform == "linux" else "spawn")
    with ctx.Pool(processes=n_procs) as pool:
        outs = pool.map(_py_worker_proc, worker_args)

    total_ok = sum(x[0] for x in outs)
    total_err = sum(x[1] for x in outs)
    all_lat: list[float] = []
    if record_latencies:
        for x in outs:
            all_lat.extend(x[2])
        all_lat.sort()
    elapsed = max((x[3] for x in outs), default=duration_s)
    total_cpu = sum(x[4] for x in outs)
    return {
        "scenario": scenario,
        "concurrency": concurrency,
        "elapsed_s": round(elapsed, 4),
        "ok": total_ok,
        "errors": total_err,
        "rps": round(total_ok / elapsed, 2) if elapsed > 0 else 0.0,
        "p50_ms": round(percentile(all_lat, 50.0), 3),
        "p95_ms": round(percentile(all_lat, 95.0), 3),
        "p99_ms": round(percentile(all_lat, 99.0), 3),
        "loadgen_cpu_pct": round((total_cpu / elapsed) * 100.0, 1) if elapsed > 0 else 0.0,
    }


def run_load_external(
    loadgen_bin: Path,
    scenario: str,
    port: int,
    concurrency: int,
    duration_s: float,
    seed_rows: int,
    loadgen_cpus: str,
    threads: int,
    record_latencies: bool = True,
) -> dict:
    cmd = [
        str(loadgen_bin),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--scenario",
        scenario,
        "--concurrency",
        str(concurrency),
        "--threads",
        str(min(threads, concurrency)),
        "--duration",
        f"{duration_s:.3f}",
        "--seed-rows",
        str(seed_rows),
        "--api-key",
        API_KEY,
    ]
    if not record_latencies:
        cmd.append("--no-lat")
    taskset = shutil.which("taskset")
    if taskset and loadgen_cpus and loadgen_cpus.lower() != "none":
        cmd = [taskset, "-c", loadgen_cpus] + cmd
    out = subprocess.check_output(cmd, stderr=subprocess.PIPE, timeout=max(30.0, duration_s + 25.0))
    return json.loads(out.decode("utf-8").strip())


def run_load_measured(
    server_pid: int,
    driver: str,
    loadgen_bin: Path | None,
    scenario: str,
    port: int,
    concurrency: int,
    duration_s: float,
    seed_rows: int,
    loadgen_cpus: str,
    loadgen_threads: int,
    record_latencies: bool = True,
) -> dict:
    o_cpu0 = read_outside_cpu_seconds(server_pid)
    s_cpu0 = read_proc_cpu_seconds(server_pid)
    t0 = time.perf_counter()
    if driver == "external" and loadgen_bin is not None:
        res = run_load_external(
            loadgen_bin,
            scenario,
            port,
            concurrency,
            duration_s,
            seed_rows,
            loadgen_cpus,
            loadgen_threads,
            record_latencies=record_latencies,
        )
    else:
        res = run_load_python(
            scenario,
            port,
            concurrency,
            duration_s,
            seed_rows,
            loadgen_cpus,
            record_latencies=record_latencies,
        )
    wall_s = time.perf_counter() - t0
    s_cpu1 = read_proc_cpu_seconds(server_pid)
    o_cpu1 = read_outside_cpu_seconds(server_pid)
    denom = res.get("elapsed_s") or wall_s
    if s_cpu0 is not None and s_cpu1 is not None and denom > 0:
        res["server_cpu_pct"] = round(((s_cpu1 - s_cpu0) / denom) * 100.0, 1)
    else:
        res["server_cpu_pct"] = None
    if o_cpu0 is not None and o_cpu1 is not None:
        res["outside_cpu_pct"] = round(max(0.0, (o_cpu1 - o_cpu0) / wall_s) * 100.0, 1)
    else:
        res["outside_cpu_pct"] = None
    return res


def run_cell(
    args: argparse.Namespace,
    server_pid: int,
    loadgen_bin: Path | None,
    loadgen_cpus: str,
    scenario: str,
    concurrency: int,
) -> dict:
    """Warm up and measure one cell, again if --max-outside-load is set and other processes interfered.

    The attempt with the least outside load counts, whatever its result was. Before a repeat the server
    stays under GET /health load until one second of it was quiet, so that a repeated attempt does not
    start on a rested, cooler and therefore faster CPU.
    """

    def load(name: str, duration_s: float, record_latencies: bool) -> dict:
        return run_load_measured(
            server_pid,
            args.driver,
            loadgen_bin,
            name,
            args.port,
            concurrency,
            duration_s,
            args.seed_rows,
            loadgen_cpus,
            args.loadgen_threads,
            record_latencies=record_latencies,
        )

    def disturbed(res: dict) -> bool:
        return args.max_outside_load > 0 and res["outside_cpu_pct"] > args.max_outside_load

    attempts = []
    while True:
        if args.warmup > 0:
            load(scenario, args.warmup, False)
        attempts.append(load(scenario, args.duration, True))
        if not disturbed(attempts[-1]) or len(attempts) > args.max_repeats:
            break
        deadline = time.monotonic() + QUIET_WAIT_S
        while time.monotonic() < deadline and disturbed(load("health", 1.0, False)):
            pass
    res = min(attempts, key=lambda a: a["outside_cpu_pct"] or 0.0)
    res["attempts"] = [{k: a[k] for k in ("ok", "errors", "rps", "outside_cpu_pct")} for a in attempts]
    return res


def format_size(meta: dict) -> str:
    b = meta["binary_size_bytes"]
    if "script_size_bytes" in meta:
        return f"{b / (1024 * 1024):.1f} MiB runtime + {meta['script_size_bytes']:,} B script"
    if b >= 1024 * 1024:
        return f"{b:,} ({b / (1024 * 1024):.2f} MiB)"
    return f"{b:,} ({b / 1024:.1f} KiB)"


def summarize_results(data: dict) -> str:
    env = data["environment"]
    cfg = data["config"]
    lines = [
        "# Enzy HTTP Benchmark Summary",
        "",
        "## Environment & Methodology",
        f"- **CPU**: {env['cpu_model']} ({env['logical_cpus']} logical CPUs)",
        f"- **RAM**: {env['ram_mib']} MiB",
        f"- **Kernel**: {env['kernel']}",
        (
            f"- **Toolchains**: `{env['rul']}` | `{env['gpp']}` | `{env['rustc']}` | "
            f"`{env['go']}` | `bun {env['bun']}` | `sqlite3 {env['sqlite3_cli']}` | `Python {env['python']}`"
        ),
        (
            f"- **CPU Isolation**: server pinned to CPU `{cfg['server_cpu']}` (1 worker / single reactor); "
            f"load generator (`{cfg['driver']}`) pinned to CPUs `{cfg['loadgen_cpus']}`"
        ),
        (
            f"- **SQLite config**: WAL, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`, "
            f"seed={cfg['seed_rows']} rows (fresh DB per round/target)"
        ),
        (
            f"- **Schedule**: {cfg['rounds']} interleaved rotated rounds "
            f"(`{' -> '.join(cfg['targets'])}`), warmup={cfg['warmup_s']}s, "
            f"measure={cfg['duration_s']}s, concurrency={cfg['concurrency']}"
        ),
    ]
    limit = cfg["max_outside_load_pct"]
    if limit:
        cells = [s for r in data["rounds"] for t in r["targets"].values() for s in t["scenarios"].values()]
        lines.append(
            f"- **Outside load**: a measurement during which other processes used more than {limit:g}% of one "
            f"CPU was repeated, at most {cfg['max_repeats']} times; the attempt with the least outside load "
            f"counts, whatever its result was ({sum(len(s['attempts']) > 1 for s in cells)} of {len(cells)} "
            f"measurements repeated, {sum(s['outside_cpu_pct'] > limit for s in cells)} still above the limit)"
        )
    if data.get("notes"):
        for k, v in data["notes"].items():
            lines.append(f"- **Target ({k})**: {v}")

    lines += [
        "",
        "## Process Footprint & Startup (Median across rounds)",
        "",
        "| Target | Artifact Size | Cold Start (ms) | Idle VmRSS (KiB) | Peak VmHWM (KiB) |",
        "|---|---:|---:|---:|---:|",
    ]
    for target in cfg["targets"]:
        agg = data["summary"][target]
        lines.append(
            f"| `{target}` | {format_size(agg)} | {agg['cold_start_ms_median']:.2f} | "
            f"{agg['idle_rss_kib_median']:.0f} | {agg['peak_hwm_kib_max']:.0f} |"
        )

    lines += [
        "",
        "## Throughput & Latency (Median across rounds, 0% errors required)",
        "",
        "| Scenario | Concurrency | Target | RPS (median) | RPS (min..max) | p50 (ms) | p95 (ms) | p99 (ms) | Server CPU% | Loadgen CPU% | Errors |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for scenario in cfg["scenarios"]:
        for c in cfg["concurrency"]:
            key = f"{scenario}:c{c}"
            for target in cfg["targets"]:
                m = data["summary"][target]["scenarios"][key]
                scpu = f"{m['server_cpu_pct_median']:.1f}%" if m.get("server_cpu_pct_median") is not None else "n/a"
                lcpu = f"{m['loadgen_cpu_pct_median']:.1f}%" if m.get("loadgen_cpu_pct_median") is not None else "n/a"
                lines.append(
                    f"| `{scenario}` | {c} | `{target}` | {m['rps_median']:,.1f} | "
                    f"{m['rps_min']:,.1f}..{m['rps_max']:,.1f} | {m['p50_ms_median']:.3f} | "
                    f"{m['p95_ms_median']:.3f} | {m['p99_ms_median']:.3f} | {scpu} | {lcpu} | {m['total_errors']} |"
                )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Interleaved 5-way HTTP benchmark runner for Enzy.")
    ap.add_argument(
        "--targets",
        default="enzy,cpp,axum,go,hono-bun",
        help="Comma-separated targets from: enzy,cpp,axum,go,hono-bun",
    )
    ap.add_argument("--enzy-bin", default=os.environ.get("ENZY_BENCH_ENZY_BIN", str(DEFAULT_ENZY_BIN)))
    ap.add_argument("--cpp-bin", default=os.environ.get("ENZY_BENCH_CPP_BIN", ""))
    ap.add_argument("--axum-bin", default=os.environ.get("ENZY_BENCH_AXUM_BIN", ""))
    ap.add_argument("--go-bin", default=os.environ.get("ENZY_BENCH_GO_BIN", ""))
    ap.add_argument("--hono-bun-script", default=os.environ.get("ENZY_BENCH_HONO_SCRIPT", ""))
    ap.add_argument("--bun-bin", default=os.environ.get("ENZY_BENCH_BUN_BIN", shutil.which("bun") or ""))
    ap.add_argument("--note", action="append", default=[], help="Target note in target=text format (repeatable)")
    ap.add_argument("--schema", default=str(DEFAULT_SCHEMA))
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--concurrency", default="1,16,64")
    ap.add_argument("--scenarios", default="health,get_order,create_order")
    ap.add_argument("--duration", type=float, default=5.0)
    ap.add_argument("--warmup", type=float, default=1.0)
    ap.add_argument("--seed-rows", type=int, default=1000)
    ap.add_argument("--server-cpu", default="0", help="CPU list for taskset pinning of server (or 'none')")
    ap.add_argument("--loadgen-cpus", default="auto", help="CPU list for load generator ('auto' or 'none')")
    ap.add_argument("--driver", choices=("python", "external"), default="python")
    ap.add_argument("--loadgen", default=os.environ.get("ENZY_BENCH_LOADGEN", ""), help="External native loadgen binary")
    ap.add_argument("--loadgen-threads", type=int, default=6)
    ap.add_argument(
        "--max-outside-load",
        type=float,
        default=0.0,
        help="Repeat a measurement while other processes use more than this %% of one CPU (0 = never; Linux)",
    )
    ap.add_argument("--max-repeats", type=int, default=3, help="Repeats per measurement for --max-outside-load")
    ap.add_argument("--out", required=True, help="Output directory for results.json and summary.md")
    args = ap.parse_args()

    if args.max_outside_load > 0 and not Path("/proc/stat").is_file():
        ap.error("--max-outside-load requires /proc (Linux)")

    targets = [t.strip() for t in args.targets.split(",") if t.strip()]
    concurrencies = [int(x.strip()) for x in args.concurrency.split(",") if x.strip()]
    scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    schema_path = Path(args.schema).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    loadgen_cpus = (
        detect_default_loadgen_cpus(args.server_cpu)
        if args.loadgen_cpus == "auto"
        else args.loadgen_cpus
    )
    loadgen_bin = Path(args.loadgen).resolve() if args.loadgen else None
    if args.driver == "external" and (loadgen_bin is None or not loadgen_bin.is_file()):
        ap.error("--driver external requires --loadgen <executable>")

    target_cfgs: dict[str, dict] = {}
    for t in targets:
        if t not in VALID_TARGETS:
            ap.error(f"Unknown target '{t}' (valid: {', '.join(VALID_TARGETS)})")
        if t == "enzy":
            p = Path(args.enzy_bin).resolve() if args.enzy_bin else None
            if not p or not p.is_file():
                ap.error("Missing binary for target 'enzy': provide --enzy-bin")
            target_cfgs[t] = {"bin": p}
        elif t == "cpp":
            p = Path(args.cpp_bin).resolve() if args.cpp_bin else None
            if not p or not p.is_file():
                ap.error("Missing binary for target 'cpp': provide --cpp-bin")
            target_cfgs[t] = {"bin": p}
        elif t == "axum":
            p = Path(args.axum_bin).resolve() if args.axum_bin else None
            if not p or not p.is_file():
                ap.error("Missing binary for target 'axum': provide --axum-bin")
            target_cfgs[t] = {"bin": p}
        elif t == "go":
            p = Path(args.go_bin).resolve() if args.go_bin else None
            if not p or not p.is_file():
                ap.error("Missing binary for target 'go': provide --go-bin")
            target_cfgs[t] = {"bin": p}
        elif t == "hono-bun":
            sp = Path(args.hono_bun_script).resolve() if args.hono_bun_script else None
            bp = Path(args.bun_bin).resolve() if args.bun_bin else None
            if not sp or not sp.is_file():
                ap.error("Missing script for target 'hono-bun': provide --hono-bun-script")
            if not bp or not bp.is_file():
                ap.error("Missing bun binary for target 'hono-bun': provide --bun-bin")
            target_cfgs[t] = {"script": sp, "bun_bin": bp}

    notes = {}
    for item in args.note:
        if "=" in item:
            k, v = item.split("=", 1)
            notes[k.strip()] = v.strip()

    target_meta: dict[str, dict] = {}
    for t in targets:
        cfg = target_cfgs[t]
        if t == "hono-bun":
            target_meta[t] = {
                "binary_size_bytes": cfg["bun_bin"].stat().st_size,
                "binary_sha256": file_sha256(cfg["bun_bin"]),
                "script_size_bytes": cfg["script"].stat().st_size,
                "script_sha256": file_sha256(cfg["script"]),
            }
        else:
            target_meta[t] = {
                "binary_size_bytes": cfg["bin"].stat().st_size,
                "binary_sha256": file_sha256(cfg["bin"]),
            }

    rounds_data = []
    with tempfile.TemporaryDirectory(prefix="enzy-bench-") as tmp:
        tmp_dir = Path(tmp)
        for r_idx in range(1, args.rounds + 1):
            # Rotate execution order each round to neutralize thermal/cache ordering bias.
            shift = (r_idx - 1) % len(targets)
            round_order = targets[shift:] + targets[:shift]
            round_entry = {"round": r_idx, "order": round_order, "targets": {}}
            for t in round_order:
                db_path = tmp_dir / f"r{r_idx}_{t}.db"
                seed_database(db_path, schema_path, args.seed_rows)
                print(
                    f"[bench] Round {r_idx}/{args.rounds} | target={t} | starting...",
                    file=sys.stderr,
                    flush=True,
                )
                proc, cold_ms = start_target(t, target_cfgs[t], db_path, args.port, args.server_cpu)
                try:
                    idle_mem = read_proc_mem_kib(proc.pid)
                    if r_idx == 1:
                        smoke_check(t, args.port, args.seed_rows)
                    scen_results = {}
                    for sc in scenarios:
                        for c in concurrencies:
                            res = run_cell(args, proc.pid, loadgen_bin, loadgen_cpus, sc, c)
                            key = f"{sc}:c{c}"
                            scen_results[key] = res
                            print(
                                f"  [{t}] {key}: {res['rps']:,.1f} rps | "
                                f"p50={res['p50_ms']:.3f}ms p95={res['p95_ms']:.3f}ms "
                                f"p99={res['p99_ms']:.3f}ms | srvCPU={res.get('server_cpu_pct')}% "
                                f"lgCPU={res.get('loadgen_cpu_pct')}% | "
                                f"outside={res['outside_cpu_pct']}% (attempts: {len(res['attempts'])}) | "
                                f"err={res['errors']}",
                                file=sys.stderr,
                                flush=True,
                            )
                    peak_mem = read_proc_mem_kib(proc.pid)
                finally:
                    stop_target(proc)
                    for suf in ("", "-wal", "-shm"):
                        p = Path(str(db_path) + suf)
                        if p.exists():
                            try:
                                p.unlink()
                            except OSError:
                                pass

                round_entry["targets"][t] = {
                    "cold_start_ms": round(cold_ms, 3),
                    "idle_mem": idle_mem,
                    "peak_mem": peak_mem,
                    "scenarios": scen_results,
                }
            rounds_data.append(round_entry)

    summary = {}
    for t in targets:
        cold_vals = [r["targets"][t]["cold_start_ms"] for r in rounds_data]
        idle_vals = [r["targets"][t]["idle_mem"]["vm_rss_kib"] or 0 for r in rounds_data]
        hwm_vals = [r["targets"][t]["peak_mem"]["vm_hwm_kib"] or 0 for r in rounds_data]
        sc_agg = {}
        for sc in scenarios:
            for c in concurrencies:
                key = f"{sc}:c{c}"
                rps_vals = [r["targets"][t]["scenarios"][key]["rps"] for r in rounds_data]
                p50_vals = [r["targets"][t]["scenarios"][key]["p50_ms"] for r in rounds_data]
                p95_vals = [r["targets"][t]["scenarios"][key]["p95_ms"] for r in rounds_data]
                p99_vals = [r["targets"][t]["scenarios"][key]["p99_ms"] for r in rounds_data]
                scpu_vals = [
                    r["targets"][t]["scenarios"][key]["server_cpu_pct"]
                    for r in rounds_data
                    if r["targets"][t]["scenarios"][key].get("server_cpu_pct") is not None
                ]
                lcpu_vals = [
                    r["targets"][t]["scenarios"][key]["loadgen_cpu_pct"]
                    for r in rounds_data
                    if r["targets"][t]["scenarios"][key].get("loadgen_cpu_pct") is not None
                ]
                errs = sum(
                    a["errors"] for r in rounds_data for a in r["targets"][t]["scenarios"][key]["attempts"]
                )
                sc_agg[key] = {
                    "rps_median": round(statistics.median(rps_vals), 2),
                    "rps_min": round(min(rps_vals), 2),
                    "rps_max": round(max(rps_vals), 2),
                    "p50_ms_median": round(statistics.median(p50_vals), 3),
                    "p95_ms_median": round(statistics.median(p95_vals), 3),
                    "p99_ms_median": round(statistics.median(p99_vals), 3),
                    "server_cpu_pct_median": round(statistics.median(scpu_vals), 1) if scpu_vals else None,
                    "loadgen_cpu_pct_median": round(statistics.median(lcpu_vals), 1) if lcpu_vals else None,
                    "total_errors": errs,
                }
        entry = {
            **target_meta[t],
            "cold_start_ms_median": round(statistics.median(cold_vals), 3),
            "idle_rss_kib_median": round(statistics.median(idle_vals), 1),
            "peak_hwm_kib_max": max(hwm_vals),
            "scenarios": sc_agg,
        }
        summary[t] = entry

    bun_bin = args.bun_bin or shutil.which("bun")
    report = {
        "environment": read_cpu_info(bun_bin),
        "config": {
            "targets": targets,
            "scenarios": scenarios,
            "concurrency": concurrencies,
            "rounds": args.rounds,
            "duration_s": args.duration,
            "warmup_s": args.warmup,
            "seed_rows": args.seed_rows,
            "port": args.port,
            "server_cpu": args.server_cpu,
            "loadgen_cpus": loadgen_cpus,
            "driver": args.driver,
            "loadgen_threads": args.loadgen_threads if args.driver == "external" else None,
            "max_outside_load_pct": args.max_outside_load or None,
            "max_repeats": args.max_repeats if args.max_outside_load > 0 else 0,
        },
        "notes": notes,
        "summary": summary,
        "rounds": rounds_data,
    }

    (out_dir / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md = summarize_results(report)
    (out_dir / "summary.md").write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
