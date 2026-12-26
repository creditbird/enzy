#!/usr/bin/env python3
"""Latency and throughput of the generated router (standard library only).

Usage: bench.py --app <sample binary> --app-port N --gate <gate_app binary>

Closed loop over keep-alive connections from several client processes, the two
servers in turns. The client is written in Python and shares the machine with
the server, so compare rows with each other; they are not server capacity.
"""

import argparse
import multiprocessing
import os
import selectors
import socket
import subprocess
import time

from run import READER, free_port, message

PROCESSES, CONNECTIONS = 4, 16


def drive(port, request, seconds, queue):
    sel = selectors.DefaultSelector()
    for _ in range(CONNECTIONS):
        s = socket.create_connection(("127.0.0.1", port))
        state = [s, b"", time.perf_counter_ns()]
        sel.register(s, selectors.EVENT_READ, state)
        s.sendall(request)
    times, bad = [], 0
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for event, _ in sel.select(0.1):
            state = event.data
            state[1] += state[0].recv(65536)
            top = state[1].find(b"\r\n\r\n")
            if top < 0:
                continue
            at = state[1].lower().find(b"content-length:") + 15
            if len(state[1]) < top + 4 + int(state[1][at:state[1].find(b"\r\n", at)]):
                continue
            bad += not state[1].startswith(b"HTTP/1.1 200")
            times.append(time.perf_counter_ns() - state[2])
            state[1], state[2] = b"", time.perf_counter_ns()
            state[0].sendall(request)
    queue.put((times, bad))


def measure(port, request, seconds):
    queue = multiprocessing.Queue()
    workers = [multiprocessing.Process(target=drive, args=(port, request, seconds, queue)) for _ in range(PROCESSES)]
    for w in workers:
        w.start()
    results = [queue.get() for _ in workers]
    for w in workers:
        w.join()
    times = sorted(t for r in results for t in r[0])
    pick = lambda q: times[int(q * (len(times) - 1))] / 1e6
    return len(times) / seconds, pick(0.5), pick(0.99), sum(r[1] for r in results)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", required=True)
    parser.add_argument("--app-port", type=int, required=True)
    parser.add_argument("--gate", required=True)
    parser.add_argument("--seconds", type=float, default=10)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    gate_port = free_port()
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    servers = [subprocess.Popen([args.app], **quiet), subprocess.Popen([args.gate, str(gate_port)], **quiet)]
    time.sleep(0.5)
    key = [("X-API-Key", READER)]
    rows = [
        ("gate_app GET /plain (no router)", gate_port, message("GET", "/plain")),
        ("sample GET /plain (public)", args.app_port, message("GET", "/plain")),
        ("sample GET /orders/:id/items (api key)", args.app_port, message("GET", "/orders/123/items", key)),
    ]
    try:
        print(f"{os.cpu_count()} CPUs, load {os.getloadavg()[0]:.1f} at start, "
              f"{PROCESSES * CONNECTIONS} connections, {args.seconds:g} s per run")
        for round_ in range(args.rounds):
            for name, port, request in rows:
                rate, p50, p99, bad = measure(port, request, args.seconds)
                print(f"round {round_ + 1}  {name:40s} {rate:9.0f} req/s  p50 {p50:.3f} ms  p99 {p99:.3f} ms  non-200: {bad}")
    finally:
        for s in servers:
            s.kill()
            s.wait()


if __name__ == "__main__":
    main()
