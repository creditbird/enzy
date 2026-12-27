"""Lock release and call cost of the generated modules, on real databases.

usage: extra_db.py lock|bench sqlite|postgres OUTDIR LINK_FILE...

OUTDIR must hold a fresh database for sqlite (roundtrip.db), and the postgres
schema must be fresh too. LINK_FILE are the runtime, its driver and the module
generated from examples/sql.
"""
import os
import sqlite3
import subprocess
import sys
import time

from make_roundtrip import add_author, connect
from rulmod import COPY_AT, Lib, Program

SELECT = "SELECT id, name, bio, active FROM authors WHERE id = "
ROUNDS = 15
CAPS = {"sqlite": "FFI|DIVERGE", "postgres": "NET|CLOCK|DIVERGE"}


def pause(p):
    """Tells the parent process to look, then waits for one byte from it."""
    off, _ = p.put("R")
    p.emit("_ = SysWrite 1 {buf} %d 1" % off)
    p.emit("_ = SysRead 0 {buf} %d 1" % COPY_AT)


def build(p, out, name, libs, cap, mode=(), **options):
    source = os.path.join(out, name + ".rul")
    with open(source, "w", encoding="utf-8") as fh:
        fh.write(p.module(" ".join(libs), cap, **options))
    linked = os.path.join(out, name + ".rl")
    binary = os.path.join(out, name)
    subprocess.run(["rul", "link", *mode, *libs, source, "-o", linked], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["rul", "build", *mode, "-o", binary, linked], check=True, stdout=subprocess.DEVNULL)
    return binary


def hand_prepare(p, engine):
    """Registers the SELECT of GetAuthor straight on the driver."""
    sql = SELECT + ("?1" if engine == "sqlite" else "$1")
    off, n = p.put(sql)
    if engine == "sqlite":
        p.local("test::to_sql", [p.i64(off), p.i64(n), p.i64(0)])
        p.eq("sqlitx::prepare", 0, n, 1)
    else:
        at = p.call("pg::stmt", 1, n)
        p.local("test::to_tx", [p.i64(off), p.i64(n), at])


# -- lock -------------------------------------------------------------------

def can_write(path):
    """True when another connection can take the database for writing now."""
    db = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        db.execute("BEGIN EXCLUSIVE")
        db.execute("INSERT INTO tags (id, label) VALUES (abs(random() % 1000000000), hex(randomblob(8)))")
        db.execute("COMMIT")
        return True
    except sqlite3.OperationalError as err:
        if "locked" not in str(err):
            raise
        return False
    finally:
        db.close()


def paused_run(binary, path):
    """(could write while the program waited, exit status)."""
    child = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        ready = child.stdout.read(1)
        free = can_write(path) if ready == b"R" else None
        child.communicate(b"\n", timeout=60)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    return free, child.returncode


def lock(engine, out, libs):
    path = os.path.join(out, "roundtrip.db")
    lib = Lib(libs)
    cap = CAPS[engine] + "|STDIO"
    failed = 0
    for mode in ((), ("--optimize",)):
        p = Program(lib)
        connect(p, engine)
        p.group("abandon a :many result")
        for i in range(1, 4):
            add_author(p, i + 100 * len(mode), "n%d%s" % (i, mode), None)
            p.eq("db::AddAuthor", 1)
        p.eq("db::ListAuthors", 3 * (1 + len(mode)), 100, 0)
        p.eq("db::ListAuthors_next", 1)
        pause(p)
        p.eq("db::ListAuthors_next", 1)
        free, status = paused_run(build(p, out, "lock", libs, cap, mode, exit_status=True), path)

        # Control: a statement left in the middle of a result must block the writer.
        p = Program(lib)
        connect(p, engine)
        p.group("hold a read lock")
        off, n = p.put("SELECT id FROM authors")
        p.local("test::to_sql", [p.i64(off), p.i64(n), p.i64(0)])
        p.eq("sqlitx::prepare", 0, n, 1)
        p.eq("sqlitx::step", 100, 1)
        pause(p)
        held, control = paused_run(build(p, out, "lock_control", libs, cap, mode, exit_status=True), path)
        name = "optimize" if mode else "plain"
        ok = free is True and status == 0 and held is False and control == 0
        failed += not ok
        print("%s lock %s: writer %s while :many is abandoned (exit %d); control holding a cursor: writer %s"
              % ("ok  " if ok else "FAIL", name, "succeeds" if free else "is blocked", status,
                 "succeeds" if held else "is blocked"))
    return 1 if failed else 0


# -- bench ------------------------------------------------------------------

def loop(p, times, body):
    p.emit("local %i = 0")
    p.emit("%i = 0\nBlock\n  Loop proof=1")
    p.emit("$c = CmpLt %%i %d\n$e = MaskNot $c\nBrIf $e 1" % times)
    body()
    p.emit("%i = Add %i 1\nBr 0\n  End\nEnd")


def generated(p, engine, times):
    def body():
        p.eq("db::GetAuthor", 1, 1)
        p.eq("db::GetAuthor_get_id", 1)
        p.eq("db::GetAuthor_get_name_len", 3)
        p.eq("db::GetAuthor_get_name_copy", 3, COPY_AT)
        p.eq("db::GetAuthor_isnull_bio", 1)
        p.eq("db::GetAuthor_get_active", 1)
    # One call outside the loop, so preparing is not part of the measure.
    p.eq("db::GetAuthor", 1, 1)
    p.group("loop")
    loop(p, times, body)


def handwritten(p, engine, times):
    def sqlite_body():
        p.eq("sqlitx::bind_int64", 0, 1, 1, 1)
        p.eq("sqlitx::step", 100, 1)
        p.eq("sqlitx::column_int64", 1, 1, 0)
        p.eq("sqlitx::column_text", 3, 1, 1)
        p.eq("sqlitx::column_type", 5, 1, 2)
        p.eq("sqlitx::column_int64", 1, 1, 3)
        p.eq("sqlitx::reset", 0, 1)
        p.eq("sqlitx::clear_bindings", 0, 1)

    def pg_body():
        p.eq("pg::begin", 0, 1)
        p.eq("pg::p_i64", 0, 1)
        p.eq("pg::exec", 1)
        p.eq("pg::next_row", 1)
        p.eq("pg::col_i64", 1, 0)
        p.eq("pg::col_len", 3, 1)
        p.call("pg::col_off", 1)
        p.eq("pg::col_len", -1, 2)
        p.eq("pg::col_bool", 1, 3)

    hand_prepare(p, engine)
    p.group("loop")
    loop(p, times, sqlite_body if engine == "sqlite" else pg_body)


def timed(binary):
    start = time.perf_counter()
    done = subprocess.run([binary], capture_output=True, timeout=600)
    spent = time.perf_counter() - start
    if done.returncode != 0 or int.from_bytes(done.stdout, "little") != 0:
        raise SystemExit("%s failed: exit %d, check %r" % (binary, done.returncode, done.stdout))
    return spent


def bench(engine, out, libs):
    lib = Lib(libs)
    times = 500000 if engine == "sqlite" else 20000
    seed = "INSERT INTO authors (id, name, bio) VALUES (1, 'Ann', NULL);"
    if engine == "sqlite":
        db = sqlite3.connect(os.path.join(out, "roundtrip.db"))
        db.executescript(seed)
        db.close()
    else:
        subprocess.run(["docker", "exec", "-i", os.environ["ENZY_PG_CONTAINER"], "psql", "-q", "-v",
                        "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-U", "postgres", "-d", "pgtest", "-c", seed],
                       check=True)
    for mode in ((), ("--optimize",)):
        binaries = {}
        for who, make in (("generated", generated), ("handwritten", handwritten)):
            for n in (0, times):
                p = Program(lib)
                connect(p, engine)
                p.group("setup")
                make(p, engine, n)
                binaries[who, n > 0] = build(p, out, "bench_%s_%d" % (who, n > 0), libs, CAPS[engine], mode)
        # Rounds alternate between the programs; the fastest run of each is the
        # one least disturbed by the rest of the machine.
        best = {}
        for _ in range(ROUNDS):
            for key, binary in binaries.items():
                best[key] = min(timed(binary), best.get(key, 1e9))
        per_call = {who: (best[who, True] - best[who, False]) / times * 1e6 for who in ("generated", "handwritten")}
        print("bench %s %s: :one generated %.2f us, handwritten %.2f us (x%.2f), best of %d, %d calls"
              % (engine, "optimize" if mode else "plain", per_call["generated"], per_call["handwritten"],
                 per_call["generated"] / per_call["handwritten"], ROUNDS, times))
    return 0


if __name__ == "__main__":
    what, engine, out, libs = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
    sys.exit({"lock": lock, "bench": bench}[what](engine, out, libs))
