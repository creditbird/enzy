#!/usr/bin/env python3
"""End-to-end tests of unified `enzy <gen|build|sql>` dispatch and `--optimize` CLI build.

Usage: cli_sql.py --enzy build/enzy

Verifies:
  1. Top-level CLI help (`-h`, `--help`) exits 0 on stdout with
     `usage: enzy <gen|build|sql>`, and missing/unknown subcommands exit 2 on stderr.
  2. `enzy sql` for both `sqlite` and `postgres` exits 0, passes `rul check --module`,
     and matches the standalone `enzy_sql_main` binary byte-for-byte.
  3. SQL/schema errors through `enzy sql` exit 1 with `<file>:<line>:` on stderr
     and leave no output file behind.
  4. Usage/argument errors through `enzy sql` exit 2 and create no output file.
  5. Linking and building the unified `enzy` binary with `--optimize` and `-O`
     produces a working CLI across `sql`, `gen`, and `build` (byte-for-byte identical
     outputs to the plain CLI).

Run from the repository root (standard library only).
"""

import argparse
import os
import pathlib
import subprocess
import sys
import tempfile
import traceback

from run import APP, ROOT, check, run

USAGE_PREFIX = "usage: enzy <gen|build|sql>"
SCHEMA_SQL = "examples/sql/schema.sql"
QUERIES_SQL = "examples/sql/queries.sql"


def rul_ext_dir():
    return pathlib.Path(os.environ.get("RUL_EXT") or (ROOT / "build/deps/rul-ext"))


def test_top_level_usage(enzy):
    for flag in ("-h", "--help"):
        done = subprocess.run([enzy, flag], cwd=ROOT, capture_output=True, text=True)
        check(done.returncode == 0, f"{flag}: want exit 0, got {done.returncode} stderr={done.stderr!r}")
        check(USAGE_PREFIX in done.stdout, f"{flag}: want {USAGE_PREFIX!r} in stdout, got {done.stdout!r}")
        check(done.stderr == "", f"{flag}: expected empty stderr, got {done.stderr!r}")

    for argv in (["sql", "-h"], ["sql", "--help"], ["sql", "--engine", "sqlite", "-h"]):
        done = subprocess.run([enzy, *argv], cwd=ROOT, capture_output=True, text=True)
        check(done.returncode == 0, f"{argv}: want exit 0, got {done.returncode} stderr={done.stderr!r}")
        check("usage: enzy sql " in done.stdout, f"{argv}: want 'usage: enzy sql ' in stdout, got {done.stdout!r}")
        check(done.stderr == "", f"{argv}: expected empty stderr, got {done.stderr!r}")

    for argv in ([], ["bogus"], ["sq"], ["sqlx"], ["sql", "--bogus", "-h"]):
        done = subprocess.run([enzy, *argv], cwd=ROOT, capture_output=True, text=True)
        check(done.returncode == 2, f"{argv}: want exit 2, got {done.returncode} stdout={done.stdout!r}")
        expected_usage = "usage: enzy sql " if argv and argv[0] == "sql" else USAGE_PREFIX
        check(expected_usage in done.stderr, f"{argv}: want {expected_usage!r} in stderr, got {done.stderr!r}")
        check(done.stdout == "", f"{argv}: expected empty stdout, got {done.stdout!r}")


def test_sql_parity_with_standalone(enzy, work):
    standalone_rl = work / "enzy_sql_standalone.rl"
    standalone_bin = work / "enzy_sql_standalone"
    run("rul", "link", "src/cli/enzy_sql.rul", "tests/sql/enzy_sql_main.rul", "-o", str(standalone_rl))
    run("rul", "build", str(standalone_rl), "-o", str(standalone_bin))

    unified_outputs = {}
    for engine in ("sqlite", "postgres"):
        u_out = work / f"unified_{engine}.rul"
        s_out = work / f"standalone_{engine}.rul"
        run(enzy, "sql", "--engine", engine, "--schema", SCHEMA_SQL, "--queries", QUERIES_SQL, "--out", str(u_out))
        run("rul", "check", "--module", str(u_out))
        run(str(standalone_bin), "--engine", engine, "--schema", SCHEMA_SQL, "--queries", QUERIES_SQL, "--out", str(s_out))
        u_bytes = u_out.read_bytes()
        s_bytes = s_out.read_bytes()
        check(u_bytes == s_bytes, f"{engine}: unified `enzy sql` differs from standalone `enzy_sql_main`")
        unified_outputs[engine] = u_bytes

    # Also verify optional --buf flag parity
    u_buf = work / "unified_buf.rul"
    s_buf = work / "standalone_buf.rul"
    run(enzy, "sql", "--engine", "sqlite", "--schema", SCHEMA_SQL, "--queries", QUERIES_SQL,
        "--buf", "app.buf:65536", "--out", str(u_buf))
    run("rul", "check", "--module", str(u_buf))
    run(str(standalone_bin), "--engine", "sqlite", "--schema", SCHEMA_SQL, "--queries", QUERIES_SQL,
        "--buf", "app.buf:65536", "--out", str(s_buf))
    check(u_buf.read_bytes() == s_buf.read_bytes(), "--buf: unified `enzy sql` differs from standalone")

    return unified_outputs


def test_sql_errors(enzy, work):
    bad_queries = work / "bad_queries.sql"
    bad_queries.write_text("-- name: BadCol :one\nSELECT missing_col FROM authors WHERE id = $1;\n", encoding="utf-8")

    bad_schema = work / "bad_schema.sql"
    bad_schema.write_text("DROP TABLE authors;\n", encoding="utf-8")

    # 1) SQL/schema errors -> exit 1, stderr has `<file>:<line>:`, no output file left behind
    err_cases = [
        ("bad query", [
            "sql", "--engine", "sqlite", "--schema", SCHEMA_SQL,
            "--queries", str(bad_queries), "--out", str(work / "err_q.rul"),
        ], f"{bad_queries}:2:", work / "err_q.rul"),
        ("bad schema", [
            "sql", "--engine", "postgres", "--schema", str(bad_schema),
            "--queries", QUERIES_SQL, "--out", str(work / "err_s.rul"),
        ], f"{bad_schema}:1:", work / "err_s.rul"),
        ("missing schema file", [
            "sql", "--engine", "sqlite", "--schema", str(work / "nope.sql"),
            "--queries", QUERIES_SQL, "--out", str(work / "err_missing.rul"),
        ], ":", work / "err_missing.rul"),
    ]
    for label, argv, want, out_path in err_cases:
        done = subprocess.run([enzy, *argv], cwd=ROOT, capture_output=True, text=True)
        check(done.returncode == 1, f"{label}: want exit 1, got {done.returncode} stderr={done.stderr!r}")
        check(want in done.stderr, f"{label}: want {want!r} in stderr, got {done.stderr!r}")
        check(not out_path.exists(), f"{label}: output file {out_path} must not exist on error")

    # 2) Argument/usage errors -> exit 2, no output file created
    usage_cases = [
        ("no sql args", ["sql"], None),
        ("unknown engine", [
            "sql", "--engine", "mysql", "--schema", SCHEMA_SQL,
            "--queries", QUERIES_SQL, "--out", str(work / "u_eng.rul"),
        ], work / "u_eng.rul"),
        ("unknown flag", [
            "sql", "--bogus", "1", "--engine", "sqlite", "--schema", SCHEMA_SQL,
            "--queries", QUERIES_SQL, "--out", str(work / "u_flag.rul"),
        ], work / "u_flag.rul"),
        ("duplicate flag", [
            "sql", "--engine", "sqlite", "--engine", "sqlite", "--schema", SCHEMA_SQL,
            "--queries", QUERIES_SQL, "--out", str(work / "u_dup.rul"),
        ], work / "u_dup.rul"),
        ("missing --out", [
            "sql", "--engine", "sqlite", "--schema", SCHEMA_SQL, "--queries", QUERIES_SQL,
        ], None),
        ("invalid --buf zero", [
            "sql", "--engine", "sqlite", "--schema", SCHEMA_SQL, "--queries", QUERIES_SQL,
            "--buf", "enzy.buf:0", "--out", str(work / "u_buf.rul"),
        ], work / "u_buf.rul"),
    ]
    for label, argv, out_path in usage_cases:
        done = subprocess.run([enzy, *argv], cwd=ROOT, capture_output=True, text=True)
        check(done.returncode == 2, f"{label}: want exit 2, got {done.returncode} stderr={done.stderr!r}")
        if out_path is not None:
            check(not out_path.exists(), f"{label}: output file {out_path} must not be created")


def test_optimized_unified_cli(plain_enzy, work, plain_sql_outputs):
    openapi = rul_ext_dir() / "openapi/openapi.rul"
    check(openapi.is_file(), f"openapi.rul not found at {openapi}")

    opt_rl = work / "enzy.opt.rl"
    opt_bin = work / "enzy.opt"
    run("rul", "link", "--optimize",
        str(openapi),
        "src/cli/enzy_gen.rul",
        "src/cli/enzy_build.rul",
        "src/cli/enzy_sql.rul",
        "src/cli/enzy_cli.rul",
        "-o", str(opt_rl), "--entry", "enzy_cli::main")
    run("rul", "build", "-O", str(opt_rl), "-o", str(opt_bin))

    opt = str(opt_bin)
    test_top_level_usage(opt)

    # `enzy sql` under --optimize + -O
    for engine in ("sqlite", "postgres"):
        out_rul = work / f"opt_sql_{engine}.rul"
        run(opt, "sql", "--engine", engine, "--schema", SCHEMA_SQL, "--queries", QUERIES_SQL, "--out", str(out_rul))
        run("rul", "check", "--module", str(out_rul))
        check(out_rul.read_bytes() == plain_sql_outputs[engine],
              f"{engine}: optimized `enzy sql` output differs from plain `enzy sql`")

    # `enzy sql` error handling under --optimize + -O
    opt_errs = work / "opt_errs"
    opt_errs.mkdir()
    test_sql_errors(opt, opt_errs)

    # `enzy gen` under --optimize + -O matches plain `enzy gen` byte-for-byte
    plain_gen = work / "plain_gen"
    opt_gen = work / "opt_gen"
    plain_gen.mkdir()
    opt_gen.mkdir()
    run(plain_enzy, "gen", "--out", str(plain_gen), *APP)
    run(opt, "gen", "--out", str(opt_gen), *APP)
    for fn in ("enzy_entry.gen.rul", "enzy_schema.gen.rul", "openapi.json", "docs.html"):
        check((opt_gen / fn).read_bytes() == (plain_gen / fn).read_bytes(),
              f"optimized `enzy gen` differs from plain in {fn}")
    run("rul", "check", "--module", str(opt_gen / "enzy_entry.gen.rul"))
    run("rul", "check", "--module", str(opt_gen / "enzy_schema.gen.rul"))

    # `enzy build` under --optimize + -O matches plain `enzy build` byte-for-byte
    plain_bld = work / "plain_build"
    opt_bld = work / "opt_build"
    plain_bld.mkdir()
    opt_bld.mkdir()
    run(plain_enzy, "build", "--out", str(plain_bld), *APP)
    run(opt, "build", "--out", str(opt_bld), *APP)
    for fn in ("enzy_entry.gen.rul", "enzy_schema.gen.rul", "openapi.json", "docs.html", "build.sh"):
        check((opt_bld / fn).read_bytes() == (plain_bld / fn).read_bytes(),
              f"optimized `enzy build` differs from plain in {fn}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--enzy", default="build/enzy")
    args = parser.parse_args()
    enzy = str(pathlib.Path(args.enzy).resolve())
    failed = 0
    (ROOT / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
        work = pathlib.Path(tmp)
        plain_sql_outputs = {}
        tests = [
            ("unified CLI top-level -h/--help/missing/bogus usage", lambda: test_top_level_usage(enzy)),
            ("unified `enzy sql` byte-for-byte parity with standalone", lambda: plain_sql_outputs.update(test_sql_parity_with_standalone(enzy, work))),
            ("unified `enzy sql` SQL/schema (exit 1) and usage (exit 2) errors", lambda: test_sql_errors(enzy, work)),
            ("optimized unified `enzy` (`--optimize` + `-O`) across sql/gen/build", lambda: test_optimized_unified_cli(enzy, work, plain_sql_outputs)),
        ]
        for label, fn in tests:
            try:
                fn()
                print(f"PASS {label}")
            except Exception:
                failed += 1
                print(f"FAIL {label}")
                traceback.print_exc()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
