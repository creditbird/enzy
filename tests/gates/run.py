#!/usr/bin/env python3
"""Runs the five socket gates against a server binary.

    run.py --binary <path> [--only 1,3] [--port N]

The binary is started as `<binary> <port>` and must serve the test app's
routes (see README.md). GATE_P99_MS sets the p99 limit in milliseconds
(default 10). Exit code 0: every gate passed. 1: a gate failed, or the run
could not be done (binary missing, port busy, server died). 2: bad usage.
"""
import argparse
import importlib
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import common  # noqa: E402

GATES = {
    1: "gate1_slots",
    2: "gate2_slowloris",
    3: "gate3_noread",
    4: "gate4_burst",
    5: "gate5_fds",
}


def parse_only(text):
    try:
        nums = sorted({int(x) for x in text.split(",") if x.strip()})
    except ValueError:
        nums = []
    if not nums or any(n not in GATES for n in nums):
        print("run.py: --only takes gate numbers 1 to 5, like 2 or 1,3", file=sys.stderr)
        sys.exit(2)
    return nums


def main():
    ap = argparse.ArgumentParser(description="socket gates")
    ap.add_argument("--binary", required=True, help="server to test")
    ap.add_argument("--only", default="1,2,3,4,5", help="gates to run, like 1,3")
    ap.add_argument("--port", type=int, help="fixed port (default: a free one per run)")
    ap.add_argument("--logdir", default=None, help="where server logs go")
    args = ap.parse_args()
    if args.port is not None and not (1 <= args.port <= 65535):
        ap.error("--port must be between 1 and 65535")
    gates = parse_only(args.only)

    root = os.path.dirname(os.path.dirname(HERE))
    logdir = args.logdir or os.path.join(root, "build", "gates", "logs")
    os.makedirs(logdir, exist_ok=True)
    common.install_cleanup()
    ctx = common.Ctx(os.path.abspath(args.binary), logdir, args.port)

    print("socket gates: binary=%s  p99 limit=%g ms  cpu limit=%g%%  fd limit=%d"
          % (args.binary, common.P99_MS, common.CPU_MAX_PCT, common.FD_LIMIT))
    t_all = time.monotonic()
    summary = []
    try:
        for g in gates:
            mod = importlib.import_module(GATES[g])
            print("\n== gate %d: %s ==" % (g, mod.TITLE))
            t_gate = time.monotonic()
            gate_ok = True
            for label, body in mod.CASES:
                t_case = time.monotonic()
                print("  case %s" % label)
                ok, checks = common.run_case(ctx, label, body)
                for c in checks:
                    print("    %s  %s" % ("PASS" if c.ok else "FAIL", c.text()))
                if not ok:
                    gate_ok = False
                    print("  FAIL gate %d, case %s" % (g, label))
                print("    (%.1f s)" % (time.monotonic() - t_case))
            summary.append((g, mod.TITLE, gate_ok, time.monotonic() - t_gate))
    except common.GateError as e:
        print("\nERROR: %s" % e, file=sys.stderr)
        print("The run could not be completed; exit code 1.", file=sys.stderr)
        return 1
    finally:
        common.cleanup()

    print("\n== summary ==")
    for g, title, ok, secs in summary:
        print("  gate %d  %-22s %s  %6.1f s" % (g, title, "PASS" if ok else "FAIL", secs))
    total = time.monotonic() - t_all
    failed = [g for g, _, ok, _ in summary if not ok]
    print("  total %.1f s" % total)
    if failed:
        print("FAILED: gate %s" % ", ".join(map(str, failed)))
        return 1
    print("all %d gates passed" % len(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
