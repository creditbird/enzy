"""Compares `enzy sql` with a real database on random statements.

usage: crosscheck.py CLI sqlite|postgres [COUNT] [SEED]

COUNT statements that are right and COUNT that are wrong (default 300 each).
A right statement must be accepted, and the database must report the same
number and kind of parameters, the same column names and kinds. A wrong one
must be rejected with exit code 1 and the file and line of the mistake.
PostgreSQL is reached through `docker exec $ENZY_PG_CONTAINER psql`.
"""
import collections
import os
import re
import sqlite3
import subprocess
import sys
import tempfile

from statements import Gen, SCHEMA

SCHEMA_SQL = open("examples/sql/schema.sql", encoding="utf-8").read()
ROWS = """
INSERT INTO authors (id, name, bio) VALUES (1, 'x', NULL), (42, 'it''s', 'x'), (0, '', '');
INSERT INTO books (id, author_id, title, price, rating, note) VALUES
  (1, 1, 'x', 42, NULL, NULL), (42, 42, 'it''s', 0, 1.5, ''), (0, 1, '', 1, -0.25, 'x');
INSERT INTO tags (id, label) VALUES (1, 'x'), (42, 'it''s');
INSERT INTO book_tags (book_id, tag_id) VALUES (1, 1), (42, 42);
"""
INT, BOOL, FLOAT, TEXT = 1, 2, 3, 4


def run_cli(cli, engine, work, mode, lines):
    queries = os.path.join(work, "queries.sql")
    out = os.path.join(work, "out.rul")
    with open(queries, "w", encoding="utf-8") as fh:
        fh.write("-- name: Q :%s\n%s;\n" % (mode, "\n".join(lines)))
    if os.path.exists(out):
        os.remove(out)
    done = subprocess.run([cli, "--engine", engine, "--schema", "examples/sql/schema.sql",
                           "--queries", queries, "--out", out], capture_output=True, timeout=30)
    return done, queries, out


def shape(out):
    """What the generated module says: parameter kinds and (name, kind, nullable) columns."""
    text = open(out, encoding="utf-8").read()
    binder = re.search(r"# Binds text parameter[^\n]*\nFunc (\d+)", text)
    main = re.search(r"^Func db::Q\n(.*?)^End 0", text, re.M | re.S)[1]
    params = {}
    for name, idx in re.findall(r"Call dbrt::bind_([ibfs])\((\d+),", main):
        params[int(idx)] = {"i": INT, "b": BOOL, "f": FLOAT, "s": TEXT}[name]
    if binder:
        for idx in re.findall(r"Call %s\((\d+)," % binder[1], main):
            params[int(idx)] = TEXT
    codes = [(int(i), int(c)) for i, c in re.findall(r"Call dbrt::col\((\d+), (\d+)\)", main)]
    names = []
    for n in re.findall(r"^export func db::Q_(?:get_|isnull_)(\w+?)(?:_len|_copy)? \d+", text, re.M):
        if n not in names:
            names.append(n)
    cols = [(names[i], c & 7, bool(c & 8)) for i, c in sorted(codes)]
    return [params[k] for k in sorted(params)], cols


def sqlite_check(db, sql, params, cols):
    """Runs the statement; returns a description of the first difference."""
    sample = {INT: 1, BOOL: 1, FLOAT: 1.5, TEXT: "x"}
    bound = {str(i + 1): sample[k] for i, k in enumerate(params)}
    try:
        db.execute("EXPLAIN " + re.sub(r"\$(\d+)", r"?\1", sql), [sample[k] for k in params])
    except sqlite3.Error as err:
        return "database rejects it: %s" % err
    del bound
    db.execute("SAVEPOINT s")
    try:
        cur = db.execute(re.sub(r"\$(\d+)", r"?\1", sql), [sample[k] for k in params])
        names = [d[0].lower() for d in cur.description or []]
        if names != [c[0] for c in cols]:
            return "columns %s, database %s" % ([c[0] for c in cols], names)
        for row in cur.fetchall():
            for value, (name, kind, nullable) in zip(row, cols):
                if value is None:
                    if not nullable:
                        return "column %s is NULL but declared not nullable" % name
                    continue
                ok = {INT: int, BOOL: int, FLOAT: (int, float), TEXT: str}[kind]
                if not isinstance(value, ok):
                    return "column %s has a %s value, declared kind %d" % (name, type(value).__name__, kind)
    except sqlite3.IntegrityError:
        pass  # the sample values break a constraint; the statement itself is fine
    finally:
        db.execute("ROLLBACK TO s")
        db.execute("RELEASE s")
    return None


PG_KIND = {"smallint": INT, "integer": INT, "bigint": INT, "boolean": BOOL, "real": FLOAT,
           "double precision": FLOAT, "text": TEXT, "uuid": TEXT, "json": TEXT, "numeric": TEXT}


def psql(script):
    return subprocess.run(["docker", "exec", "-i", os.environ["ENZY_PG_CONTAINER"], "psql", "-X", "-Atq",
                           "-h", "127.0.0.1", "-U", "postgres", "-d", "pgtest"],
                          input=script, capture_output=True, text=True, timeout=600)


def pg_describe(statements):
    """[(error or None, parameter types, [(column, type)])] for each statement."""
    script = ["SET client_min_messages = warning;", "DROP SCHEMA public CASCADE;", "CREATE SCHEMA public;", SCHEMA_SQL]
    for i, sql in enumerate(statements):
        flat = sql.replace("\n", " ")
        script += ["\\echo @@%d" % i, "PREPARE s AS %s;" % flat,
                   "\\echo @@params",
                   "SELECT 'ok|' || array_to_string(parameter_types::text[], '|') FROM pg_prepared_statements WHERE name = 's';",
                   "DEALLOCATE ALL;", "\\echo @@cols", "%s \\gdesc" % flat]
    done = psql("\n".join(script) + "\n")
    blocks = re.split(r"^@@(\d+)\n", done.stdout, flags=re.M)[1:]
    result = {}
    for i, body in zip(blocks[::2], blocks[1::2]):
        rest = body.partition("@@params\n")[2]
        types, _, cols = rest.partition("@@cols\n")
        line = types.strip("\n")
        described = [tuple(x.split("|", 1)) for x in cols.split("\n") if "|" in x]
        ok = line.startswith("ok|")
        params = line[3:].split("|") if line[3:] else []
        result[int(i)] = (None if ok else "rejected", params, described)
    return result, done.stderr


def right_line(text, queries, line, how):
    """The message names the broken line. An unclosed parenthesis is only
    visible further on, as PostgreSQL reports it, so a later line is accepted."""
    found = re.match(re.escape(str(queries)) + r":(\d+):", text)
    if not found:
        return False
    got = int(found.group(1))
    return got == line or (how == "paren" and got > line)


def main(argv):
    cli, engine = argv[0], argv[1]
    count = int(argv[2]) if len(argv) > 2 else 300
    seed = int(argv[3]) if len(argv) > 3 else 1
    gen = Gen(seed)
    problems = []
    kinds = collections.Counter()
    with tempfile.TemporaryDirectory() as work:
        accepted = []
        for _ in range(count):
            mode, lines = gen.statement()
            done, _, out = run_cli(cli, engine, work, mode, lines)
            if done.returncode != 0:
                problems.append(("right statement rejected", lines, done.stderr.decode(errors="replace")))
                continue
            accepted.append((lines, shape(out)))
        if engine == "sqlite":
            db = sqlite3.connect(":memory:", isolation_level=None)
            db.executescript(SCHEMA_SQL)
            db.executescript(ROWS)
            for lines, (params, cols) in accepted:
                why = sqlite_check(db, "\n".join(lines), params, cols)
                if why:
                    problems.append(("differs from the database", lines, why))
        else:
            described, errors = pg_describe(["\n".join(l) for l, _ in accepted])
            for i, (lines, (params, cols)) in enumerate(accepted):
                error, types, names = described.get(i, ("no answer", [], []))
                if error:
                    problems.append(("database rejects it", lines, errors[-600:]))
                    continue
                theirs = [PG_KIND.get(t) for t in types]
                if theirs != params:
                    problems.append(("parameter kinds differ", lines, "%s, database %s" % (params, types)))
                mine = [(n, k) for n, k, _ in cols]
                db_cols = [(n, PG_KIND.get(t)) for n, t in names]
                if mine != db_cols:
                    problems.append(("columns differ", lines, "%s, database %s" % (mine, names)))
        for _ in range(count):
            mode, lines, at, how = gen.broken()
            done, queries, out = run_cli(cli, engine, work, mode, lines)
            kinds[how] += 1
            want = "%s:%d:" % (queries, at + 2)
            text = done.stderr.decode(errors="replace")
            if done.returncode != 1 or os.path.exists(out):
                problems.append(("wrong statement accepted (%s)" % how, lines, "exit %d %s" % (done.returncode, text)))
            elif not right_line(text, queries, at + 2, how):
                problems.append(("wrong line (%s), expected line %d" % (how, at + 2), lines, text))
    print("%s: %d right accepted, %d wrong checked %s, %d problem(s)"
          % (engine, len(accepted), count, dict(sorted(kinds.items())), len(problems)))
    seen = collections.Counter()
    for title, lines, detail in problems:
        key = title.split(",")[0] + re.sub(r"\d+|'[^']*'", "", detail)[-50:]
        seen[key] += 1
        if seen[key] == 1 and len(seen) <= 15:
            print("--- %s\n%s\n>>> %s" % (title, "\n".join(lines), detail.strip()[-400:]))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
