"""Checks the `enzy sql` command line without a database.

Usage: python3 tests/sql/check_cli.py CLI [--fuzz N] [--seed S]

Covers: the examples for both engines, byte-identical output, rejected input
with its file and line, wrong usage, hostile input sizes and N mutated files
(the command must finish and leave with 0, 1 or 2).
"""
import argparse
import collections
import concurrent.futures
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

SCHEMA = "examples/sql/schema.sql"
QUERIES = "examples/sql/queries.sql"
ENGINES = ("sqlite", "postgres")

BASE = "CREATE TABLE t (id bigint PRIMARY KEY, a text NOT NULL, b integer);\n"

# (what it is, queries text, line of the message, part of the message)
BAD_QUERIES = [
    ("unknown table", "-- name: Q :many\nSELECT id\nFROM nope;\n", 3, "nope"),
    ("unknown column", "-- name: Q :many\nSELECT id,\n  zz\nFROM t;\n", 3, "zz"),
    ("unknown column in WHERE", "-- name: Q :many\nSELECT id FROM t\nWHERE zz = $1;\n", 3, "zz"),
    ("type mismatch", "-- name: Q :many\nSELECT id FROM t\nWHERE id = 'x';\n", 3, ""),
    ("parameter gap", "-- name: Q :many\nSELECT id FROM t\nWHERE id = $2;\n", None, ""),
    ("untyped parameter", "-- name: Q :one\nSELECT $1 AS x FROM t;\n", 2, ""),
    ("unnamed column", "-- name: Q :one\nSELECT count(*)\nFROM t;\n", 2, "name"),
    ("too many values", "-- name: Q :exec\nINSERT INTO t (id, a) VALUES ($1,\n $2, $3);\n", 3, "values"),
    ("missing NOT NULL", "-- name: Q :exec\nINSERT INTO t (id) VALUES ($1);\n", None, "NOT NULL"),
    ("no header", "SELECT id FROM t;\n", 1, "name"),
    ("two statements", "-- name: Q :exec\nDELETE FROM t;\nDELETE FROM t;\n", 3, ""),
    ("name twice", "-- name: Q :exec\nDELETE FROM t;\n-- name: Q :exec\nDELETE FROM t;\n", 3, "twice"),
    ("reserved part in name", "-- name: Q_next :exec\nDELETE FROM t;\n", 1, "_next"),
    ("unsupported function", "-- name: Q :many\nSELECT id FROM t\nWHERE coalesce(b, 0) = 1;\n", 3, ""),
    ("subquery", "-- name: Q :many\nSELECT id FROM t\nWHERE id IN (SELECT id FROM t);\n", 3, ""),
    ("comma join", "-- name: Q :many\nSELECT t.id FROM t,\n t AS u;\n", 2, "JOIN"),
    ("misspelled WHERE", "-- name: Q :many\nSELECT id, count(*) AS n FROM t\nWERE id = $1\nGROUP BY id;\n", 3, ""),
    ("misspelled FROM", "-- name: Q :many\nSELECT id, a\nFORM t;\n", 3, "FROM"),
    ("unterminated string", "-- name: Q :many\nSELECT id FROM t\nWHERE a = 'x;\n", 3, ""),
    ("unterminated comment", "-- name: Q :many\nSELECT id FROM t\n/* x\n", 3, ""),
    ("NUL in line comment", "-- name: Q :one\nSELECT id -- hi\x00bye\nFROM t WHERE id = $1;\n", 2, "NUL byte in input"),
    ("NUL in header comment", "-- name: Q :one\x00\nSELECT id FROM t WHERE id = $1;\n", 1, "NUL byte in input"),
    ("RETURNING unknown", "-- name: Q :one\nDELETE FROM t\nRETURNING zz;\n", 3, "zz"),
    ("empty file", "", None, "name"),
]

BAD_SCHEMA = [
    ("unknown type", "CREATE TABLE t (\n id blob9\n);\n", 2),
    ("table twice", "CREATE TABLE t (id bigint);\nCREATE TABLE t (id bigint);\n", 2),
    ("column twice", "CREATE TABLE t (id bigint,\n id text);\n", 2),
    ("index on unknown column", "CREATE TABLE t (id bigint);\nCREATE INDEX i ON t (zz);\n", 2),
    ("unsupported statement", "CREATE TABLE t (id bigint);\nDROP TABLE t;\n", 2),
    ("NUL in schema line comment", "CREATE TABLE t (id bigint); -- a\x00b\n", 1),
]

failures = []


def check(ok, what, detail=""):
    if not ok:
        failures.append("%s %s" % (what, detail))


class Cli:
    def __init__(self, path, work):
        self.path = os.path.abspath(path)
        self.work = work

    def run(self, args):
        try:
            done = subprocess.run([self.path] + args, capture_output=True, timeout=20)
        except subprocess.TimeoutExpired:
            return "timeout", ""
        return done.returncode, done.stderr.decode(errors="replace")

    def generate(self, engine, schema, queries, out):
        return self.run(["--engine", engine, "--schema", schema, "--queries", queries, "--out", out])


def write(path, data):
    with open(path, "wb") as fh:
        fh.write(data.encode() if isinstance(data, str) else data)
    return path


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


def examples(cli):
    for engine in ENGINES:
        first = os.path.join(cli.work, "a.rul")
        second = os.path.join(cli.work, "b.rul")
        code, err = cli.generate(engine, SCHEMA, QUERIES, first)
        check(code == 0, "examples rejected (%s)" % engine, err)
        if code != 0:
            continue
        # Same content under other paths: the output must not depend on them.
        schema = shutil.copy(SCHEMA, os.path.join(cli.work, "s.sql"))
        queries = shutil.copy(QUERIES, os.path.join(cli.work, "q.sql"))
        code, err = cli.generate(engine, schema, queries, second)
        check(code == 0 and read(first) == read(second), "output differs between runs (%s)" % engine, err)
        text = read(first)
        check(os.path.abspath(SCHEMA).encode() not in text
              and os.path.abspath(QUERIES).encode() not in text
              and cli.work.encode() not in text, "output holds a path (%s)" % engine)
        if shutil.which("rul"):
            done = subprocess.run(["rul", "check", "--module", first], capture_output=True)
            check(done.returncode == 0, "rul check fails (%s)" % engine, done.stdout.decode()[-300:])


def rejected(cli):
    out = os.path.join(cli.work, "out.rul")
    cases = [(w, BASE, q, "q", n, part) for w, q, n, part in BAD_QUERIES]
    cases += [(w, s, "-- name: Q :exec\nDELETE FROM t;\n", "s", n, "") for w, s, n in BAD_SCHEMA]
    for what, schema_text, query_text, which, line, part in cases:
        schema = write(os.path.join(cli.work, "s.sql"), schema_text)
        queries = write(os.path.join(cli.work, "q.sql"), query_text)
        for engine in ENGINES:
            if os.path.exists(out):
                os.remove(out)
            code, err = cli.generate(engine, schema, queries, out)
            name = queries if which == "q" else schema
            want = re.escape(name) + (r":%d: " % line if line else r":(\d+:)? ")
            check(code == 1 and not os.path.exists(out) and re.match(want, err) and part in err,
                  "rejection '%s' (%s): line %s" % (what, engine, line), "exit %s %r" % (code, err))
    return len(cases)


def usage(cli):
    out = os.path.join(cli.work, "u.rul")
    good = ["--engine", "sqlite", "--schema", SCHEMA, "--queries", QUERIES, "--out", out]
    for args in (["-h"], ["--help"], ["--engine", "sqlite", "-h"]):
        done = subprocess.run([cli.path] + args, capture_output=True, text=True, timeout=15)
        check(done.returncode == 0 and "usage: enzy sql " in done.stdout and done.stderr == "",
              "help %r" % args, "exit %s out=%r err=%r" % (done.returncode, done.stdout, done.stderr))
    for args in (
        [],
        good[2:],
        good[:-2],
        good + ["--nope", "1"],
        good + ["--buf"],
        ["--engine", "mysql"] + good[2:],
        good + ["--buf", "a b"],
        good + ["--buf", "x:0"],
        good + ["--buf", "app.buf:00"],
        good + ["--buf", "app.buf:0100"],
        good + ["--buf", "app.buf:268435457"],
        good + ["--buf", "app.buf:4294967295"],
        good + ["--buf", "app.buf:4294967296"],
        good + ["--buf", "app.buf:10000000009"],
        good + ["--buf", "app.buf:99999999999999999999"],
        ["--engine", "sqlite", "--engine", "postgres", "--schema", SCHEMA, "--queries", QUERIES, "--out", out],
        ["--engine", "sqlite", "--schema", SCHEMA, "--schema", SCHEMA, "--queries", QUERIES, "--out", out],
        ["--engine", "sqlite", "--schema", SCHEMA, "--queries", QUERIES, "--queries", QUERIES, "--out", out],
        ["--engine", "sqlite", "--schema", SCHEMA, "--queries", QUERIES, "--out", out, "--out", out + "2"],
        ["--engine", "sqlite", "--schema", SCHEMA, "--queries", QUERIES, "--buf", "a.b:64", "--buf", "c.d:64"],
    ):
        if os.path.exists(out):
            os.remove(out)
        code, err = cli.run(args)
        check(code == 2 and not os.path.exists(out), "usage %r" % args, "exit %s %r" % (code, err))
    for flag, value in (("--schema", "/nonexistent"), ("--queries", "/nonexistent"),
                        ("--out", "/nonexistent/x.rul")):
        args = list(good)
        args[args.index(flag) + 1] = value
        code, err = cli.run(args)
        check(code == 1, "unreadable %s" % flag, "exit %s %r" % (code, err))


def hostile(cli):
    """Sizes a person would not write; only a clean end matters."""
    head = "-- name: Q :many\nSELECT id FROM t WHERE "
    many = ", ".join("$%d" % i for i in range(1, 3000))
    cases = [
        head + "(" * 100000 + "1" + ")" * 100000 + " = 1;\n",
        head + "(" * 100000,
        head + "NOT " * 100000 + "TRUE;\n",
        head + "- " * 100000 + "1 = 1;\n",
        head + "id = 1" + " AND id = 1" * 100000 + ";\n",
        head + "id IN (%s);\n" % many,
        head + "id = " + "1 + " * 100000 + "1;\n",
        "-- name: Q :many\nSELECT " + ", ".join("id AS c%d" % i for i in range(5000)) + " FROM t;\n",
        "".join("-- name: Q%d :exec\nDELETE FROM t;\n" % i for i in range(2000)),
        "-- name: " + "Q" * 100000 + " :exec\nDELETE FROM t;\n",
        "-- " + "x" * (8 << 20) + "\n",
        "\0" * 100000,
    ]
    schema = write(os.path.join(cli.work, "s.sql"), BASE)
    out = os.path.join(cli.work, "h.rul")
    for i, text in enumerate(cases):
        queries = write(os.path.join(cli.work, "h.sql"), text)
        for engine in ENGINES:
            code, err = cli.generate(engine, schema, queries, out)
            check(code in (0, 1), "hostile case %d (%s)" % (i, engine), "exit %s %r" % (code, err[:200]))
    wide = "CREATE TABLE t (%s);\n" % ", ".join("c%d bigint" % i for i in range(5000))
    tables = "".join("CREATE TABLE t%d (id bigint);\n" % i for i in range(3000))
    queries = write(os.path.join(cli.work, "h.sql"), "-- name: Q :exec\nDELETE FROM t;\n")
    for i, text in enumerate((wide, tables)):
        schema = write(os.path.join(cli.work, "s.sql"), text)
        code, err = cli.generate("sqlite", schema, queries, out)
        check(code in (0, 1), "hostile schema %d" % i, "exit %s %r" % (code, err[:200]))


WORDS = [b"SELECT", b"FROM", b"WHERE", b"JOIN", b"LEFT", b"ON", b"GROUP", b"BY", b"ORDER", b"AS",
         b"RETURNING", b"VALUES", b"SET", b"CONFLICT", b"DO", b"UPDATE", b"(", b")", b",", b";",
         b"'", b'"', b"$", b"$1", b"$999", b"*", b".", b"--", b"/*", b"*/", b"\n", b"::", b"=",
         b"-- name: X :one\n", b"\x00", b"\xff", b"\xc3", b"99999999999999999999", b"NULL", b"CAST"]


def mutate(rng, data):
    for _ in range(rng.choice((1, 1, 1, 2, 3, 6))):
        kind = rng.randrange(8)
        at = rng.randrange(len(data) + 1)
        if kind == 0:
            data = data[:at] + data[at + rng.randrange(1, 20):]
        elif kind == 1:
            data = data[:at] + rng.choice(WORDS) + data[at:]
        elif kind == 2:
            data = data[:at] + b" " + rng.choice(WORDS) + b" " + data[at + rng.randrange(1, 8):]
        elif kind == 3:
            data = data[:at] + bytes([rng.randrange(256)]) + data[at + 1:]
        elif kind == 4:
            data = data[:at]
        elif kind == 5:
            data = data[:at] + data[rng.randrange(len(data) + 1):][:rng.randrange(1, 80)] + data[at:]
        else:
            tokens = re.split(rb"(\W)", data)
            words = [i for i, x in enumerate(tokens) if x.strip()]
            if len(words) > 1:
                i, j = rng.choice(words), rng.choice(words)
                if kind == 6:
                    tokens[i], tokens[j] = tokens[j], tokens[i]
                else:
                    tokens[i] = tokens[j]
                data = b"".join(tokens)
    return data


def fuzz(cli, count, seed):
    schema, queries = read(SCHEMA), read(QUERIES)
    blocks = [b"-- name:" + x for x in queries.split(b"-- name:")[1:]]
    codes = collections.Counter()

    def one(n):
        rng = random.Random(seed * 1000003 + n)
        s, q = schema, rng.choice(blocks)
        if rng.random() < 0.25:
            q = queries
        if rng.random() < 0.2:
            s = mutate(rng, s)
        else:
            q = mutate(rng, q)
        base = os.path.join(cli.work, "f%d" % n)
        write(base + ".s", s)
        write(base + ".q", q)
        engine = ENGINES[n % 2]
        code, err = cli.generate(engine, base + ".s", base + ".q", base + ".rul")
        problem = None
        if code not in (0, 1):
            problem = "exit %s %r" % (code, err[:200])
        elif code == 1 and (os.path.exists(base + ".rul") or not err.startswith(base)):
            problem = "bad rejection %r" % err[:200]
        elif code == 0 and n % 20 < 2 and shutil.which("rul"):
            done = subprocess.run(["rul", "check", "--module", base + ".rul"], capture_output=True)
            codes["checked"] += 1
            if done.returncode != 0:
                problem = "accepted but the module fails rul check: %s" % done.stdout.decode()[-300:]
        if problem:
            problem = "%s\n  schema %r\n  queries %r" % (problem, s[:0] if s == schema else s, q[:600])
        for suffix in (".s", ".q", ".rul"):
            if os.path.exists(base + suffix):
                os.remove(base + suffix)
        return code, problem

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for n, (code, problem) in enumerate(pool.map(one, range(count))):
            codes[code] += 1
            check(problem is None, "fuzz %d" % n, problem or "")
    return codes


def engine_rules(cli):
    """Engine-specific checks that need no database."""
    out = os.path.join(cli.work, "eng.rul")

    # NUMERIC / DECIMAL and SERIAL are accepted on PostgreSQL, rejected on SQLite.
    s_pg = write(os.path.join(cli.work, "pg_types.sql"),
                 "CREATE TABLE m (id serial PRIMARY KEY, amt numeric(12, 2) NOT NULL);\n")
    q_pg = write(os.path.join(cli.work, "pg_q.sql"),
                 "-- name: GetAmt :one\nSELECT id, amt FROM m WHERE id = $1;\n")
    code, err = cli.generate("postgres", s_pg, q_pg, out)
    check(code == 0, "pg numeric/serial accepted", err)
    if code == 0:
        text = read(out).decode()
        check("db::GetAmt_get_amt_len" in text and "db::GetAmt_get_amt_copy" in text,
              "pg numeric mapped to text")
    if os.path.exists(out):
        os.remove(out)
    code, _ = cli.generate("sqlite", s_pg, q_pg, out)
    check(code == 1 and not os.path.exists(out), "sqlite rejects serial/numeric")

    # TEXT PRIMARY KEY without NOT NULL is nullable in SQLite, non-null in PostgreSQL.
    s_pk = write(os.path.join(cli.work, "pk.sql"), "CREATE TABLE k (id text PRIMARY KEY);\n")
    q_pk = write(os.path.join(cli.work, "pk_q.sql"),
                 "-- name: GetK :one\nSELECT id FROM k WHERE id = $1;\n")
    for eng, want_null, want_hex in (("sqlite", True, b"3f31"), ("postgres", False, b"2431")):
        code, err = cli.generate(eng, s_pk, q_pk, out)
        check(code == 0, "pk check (%s)" % eng, err)
        if code == 0:
            raw = read(out)
            has_null = b"db::GetK_isnull_id" in raw
            check(has_null == want_null, "TEXT PRIMARY KEY nullability (%s)" % eng)
            check(want_hex in raw, "placeholder encoding (%s)" % eng)

    # Query count caps: 64 for SQLite, 256 for PostgreSQL.
    s_base = write(os.path.join(cli.work, "cap_s.sql"), BASE)
    q65 = write(os.path.join(cli.work, "q65.sql"),
                "".join("-- name: Q%d :exec\nDELETE FROM t;\n" % i for i in range(65)))
    q257 = write(os.path.join(cli.work, "q257.sql"),
                 "".join("-- name: Q%d :exec\nDELETE FROM t;\n" % i for i in range(257)))
    if os.path.exists(out):
        os.remove(out)
    code, _ = cli.generate("sqlite", s_base, q65, out)
    check(code == 1 and not os.path.exists(out), "sqlite rejects >64 queries")
    code, err = cli.generate("postgres", s_base, q65, out)
    check(code == 0, "postgres accepts 65 queries", err)
    if os.path.exists(out):
        os.remove(out)
    code, _ = cli.generate("postgres", s_base, q257, out)
    check(code == 1 and not os.path.exists(out), "postgres rejects >256 queries")

    # ALTER TABLE ... ADD COLUMN ... PRIMARY KEY follows the same nullability rules.
    s_alt = write(os.path.join(cli.work, "alt_pk.sql"),
                  "CREATE TABLE alt_pk (name text);\n"
                  "ALTER TABLE alt_pk ADD COLUMN id bigint PRIMARY KEY;\n"
                  "CREATE TABLE alt_ipk (name text);\n"
                  "ALTER TABLE alt_ipk ADD COLUMN id integer PRIMARY KEY;\n")
    q_alt = write(os.path.join(cli.work, "alt_q.sql"),
                  "-- name: GetAlt :one\nSELECT id FROM alt_pk WHERE id = $1;\n"
                  "-- name: GetAltI :one\nSELECT id FROM alt_ipk WHERE id = $1;\n")
    for eng, want_big_null in (("sqlite", True), ("postgres", False)):
        code, err = cli.generate(eng, s_alt, q_alt, out)
        check(code == 0, "alter pk check (%s)" % eng, err)
        if code == 0:
            raw = read(out)
            check((b"db::GetAlt_isnull_id" in raw) == want_big_null,
                  "ALTER TABLE BIGINT PRIMARY KEY nullability (%s)" % eng)
            check(b"db::GetAltI_isnull_id" not in raw,
                  "ALTER TABLE INTEGER PRIMARY KEY non-null (%s)" % eng)

    # Custom --buf region and size, including valid boundary sizes 1 and 268435456.
    for size in (1, 65536, 268435456):
        code, err = cli.run(["--engine", "sqlite", "--schema", SCHEMA, "--queries", QUERIES,
                             "--out", out, "--buf", "app.scratch:%d" % size])
        check(code == 0, "custom --buf %d" % size, err)
        if code == 0:
            text = read(out).decode()
            check("import region app.scratch" in text and ("hi=%d" % size) in text,
                  "custom --buf %d emitted" % size)
            if shutil.which("rul"):
                done = subprocess.run(["rul", "check", "--module", out], capture_output=True)
                check(done.returncode == 0, "custom --buf %d rul check" % size, done.stdout.decode()[-300:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cli")
    ap.add_argument("--fuzz", type=int, default=600)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as work:
        cli = Cli(args.cli, work)
        examples(cli)
        engine_rules(cli)
        count = rejected(cli)
        usage(cli)
        hostile(cli)
        codes = fuzz(cli, args.fuzz, args.seed)
    for text in failures[:20]:
        print("FAIL", text)
    print("sql cli: %d rejection cases x 2 engines, %d mutated files (exit 0: %d, 1: %d, "
          "%d accepted modules checked), %d failure(s)"
          % (count, args.fuzz, codes[0], codes[1], codes["checked"], len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
