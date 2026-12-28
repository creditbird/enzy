"""Writes the round-trip program for the queries in examples/sql.

usage: make_roundtrip.py sqlite|postgres OUT.rul LINK_FILE...

LINK_FILE are the modules the program is linked with, the generated query
module among them. The database must already hold examples/sql/schema.sql and
no rows. The program returns 0, or the number of the first check that failed.
"""
import sys

from rulmod import Lib, Program

MAX = 2**63 - 1
MIN = -(2**63)
INT_MAX = 2**31 - 1
BUF_SIZE = 204472320
ODD = "'; DROP TABLE x; --"
UTF = "Ti\u1ebfng Vi\u1ec7t \U0001F600 \"q\" \\ ; -- $1"
PG_PORT = 16461


def connect(p, engine):
    p.group("connect")
    if engine == "sqlite":
        p.eq("sqlitx::init", 0)
        path = "build/sql/roundtrip.db"
        off, n = p.put(path)
        p.local("test::to_sql", [p.i64(off), p.i64(n), p.i64(0)])
        p.eq("sqlitx::open", 0, n)
    else:
        p.eq("pg::init", 0, 0, 0)
        p.eq("pg::set_addr", 0, 0x7F000001, PG_PORT)
        login = "postgres" "pgpass" "pgtest"
        off, n = p.put(login)
        at = p.call("pg::set_login", 8, 6, 6)
        p.local("test::to_tx", [p.i64(off), p.i64(n), at])
        at = p.call("pg::set_seed", 32)
        off, n = p.put(bytes((i * 37 + 11) & 255 for i in range(32)))
        p.local("test::to_tx", [p.i64(off), p.i64(n), at])
        p.eq("pg::connect", 0)


def add_author(p, ident, name, bio):
    p.call("db::AddAuthor_set_id", ident)
    p.call("db::AddAuthor_set_name", name)
    if bio is None:
        p.call("db::AddAuthor_setnull_bio")
    else:
        p.call("db::AddAuthor_set_bio", bio)


def author(p, ident, name, bio, active):
    p.eq("db::GetAuthor", 1, ident)
    p.eq("db::GetAuthor_get_id", ident)
    p.text("db::GetAuthor_get_name", name)
    p.eq("db::GetAuthor_isnull_bio", 1 if bio is None else 0)
    if bio is not None:
        p.text("db::GetAuthor_get_bio", bio)
    p.eq("db::GetAuthor_get_active", active)


def authors(p):
    p.group("authors")
    rows = [(1, "Ann", None), (2, "Bob", ""), (3, ODD, UTF), (MAX, "max", "x"), (MIN, "min", "y")]
    for row in rows:
        add_author(p, *row)
        p.eq("db::AddAuthor", 1)
    # A missing parameter is an error, never the value of an earlier call.
    p.eq("db::AddAuthor", -2)
    p.call("db::AddAuthor_set_id", 4)
    p.eq("db::AddAuthor", -2)
    add_author(p, 1, "again", "z")
    p.eq("db::AddAuthor", -4)
    for ident, name, bio in rows:
        author(p, ident, name, bio, 1)
    p.eq("db::GetAuthor", 0, 999)
    p.eq("db::GetAuthor", 1, 1)
    # _copy bounds: overflow, negative, at/past buffer end must return -1 (E_ARG), never trap.
    p.eq("db::GetAuthor_get_name_copy", -1, MAX)
    p.eq("db::GetAuthor_get_name_copy", -1, -1)
    p.eq("db::GetAuthor_get_name_copy", -1, MIN)
    p.eq("db::GetAuthor_get_name_copy", -1, BUF_SIZE)
    p.eq("db::GetAuthor_get_name_copy", -1, BUF_SIZE - 2)
    p.eq("db::GetAuthor_get_name_copy", -1, BUF_SIZE + 1)
    p.eq("db::GetAuthor_get_name_copy", 3, BUF_SIZE - 3)
    p.group("list authors")
    p.eq("db::SetAuthorActive", 1, 2, 0)
    author(p, 2, "Bob", "", 0)
    p.eq("db::GetAuthor_get_bio_copy", -1, MAX)
    p.eq("db::GetAuthor_get_bio_copy", -1, BUF_SIZE + 1)
    p.eq("db::GetAuthor_get_bio_copy", 0, BUF_SIZE)
    p.eq("db::ListAuthors", 5, 10, 0)
    for ident, name, bio in [rows[4], rows[0], rows[1], rows[2], rows[3]]:
        p.eq("db::ListAuthors_next", 1)
        p.eq("db::ListAuthors_get_id", ident)
        p.text("db::ListAuthors_get_name", name)
        p.eq("db::ListAuthors_isnull_bio", 1 if bio is None else 0)
        if bio is not None:
            p.text("db::ListAuthors_get_bio", bio)
    p.eq("db::ListAuthors_next", 0)
    p.eq("db::ListAuthors", 2, 2, 1)


def add_book(p, ident, who, title, price, rating, note):
    p.call("db::AddBook_set_id", ident)
    p.call("db::AddBook_set_author_id", who)
    p.call("db::AddBook_set_title", title)
    p.call("db::AddBook_set_price", price)
    if rating is None:
        p.call("db::AddBook_setnull_rating")
    else:
        p.call("db::AddBook_set_rating", rating)
    if note is None:
        p.call("db::AddBook_setnull_note")
    else:
        p.call("db::AddBook_set_note", note)


def books(p):
    p.group("books")
    for row in [(10, 1, "Alpha", 100, 4.5, "n"), (11, 1, "Beta", INT_MAX, None, None), (12, 3, "Gamma", 0, -0.1, "")]:
        add_book(p, *row)
        p.eq("db::AddBook", 1)
        ident, _, title, _, rating, note = row
        p.eq("db::AddBook_get_id", ident)
        p.text("db::AddBook_get_title", title)
        p.eq("db::AddBook_isnull_rating", 1 if rating is None else 0)
        if rating is not None:
            p.eq("db::AddBook_get_rating", float(rating))
        p.eq("db::AddBook_isnull_note", 1 if note is None else 0)
        if note is not None:
            p.text("db::AddBook_get_note", note)
    add_book(p, 13, 1, "bad", -1, None, None)
    p.eq("db::AddBook", -4)
    p.group("joins")
    p.eq("db::BooksByAuthor", 2, "Ann")
    for ident, title, price in [(10, "Alpha", 100), (11, "Beta", INT_MAX)]:
        p.eq("db::BooksByAuthor_next", 1)
        p.eq("db::BooksByAuthor_get_id", ident)
        p.text("db::BooksByAuthor_get_title", title)
        p.eq("db::BooksByAuthor_get_price", price)
        p.text("db::BooksByAuthor_get_author", "Ann")
    p.eq("db::BooksByAuthor_next", 0)
    p.eq("db::AuthorsWithBooks", 6)
    for ident, title, rating in [(MIN, None, None), (1, "Alpha", 4.5), (1, "Beta", None),
                                 (2, None, None), (3, "Gamma", -0.1), (MAX, None, None)]:
        p.eq("db::AuthorsWithBooks_next", 1)
        p.eq("db::AuthorsWithBooks_get_id", ident)
        p.eq("db::AuthorsWithBooks_isnull_title", 1 if title is None else 0)
        if title is not None:
            p.text("db::AuthorsWithBooks_get_title", title)
        p.eq("db::AuthorsWithBooks_isnull_rating", 1 if rating is None else 0)
        if rating is not None:
            p.eq("db::AuthorsWithBooks_get_rating", float(rating))
    p.group("aggregates")
    p.eq("db::AuthorTotals", 5, 1)
    p.eq("db::AuthorTotals_next", 1)
    p.eq("db::AuthorTotals_get_id", MIN)
    p.eq("db::AuthorTotals_get_books", 0)
    p.eq("db::AuthorTotals_isnull_total", 1)
    p.eq("db::AuthorTotals_isnull_average", 1)
    p.eq("db::AuthorTotals_next", 1)
    p.eq("db::AuthorTotals_get_books", 2)
    p.eq("db::AuthorTotals_get_total", INT_MAX + 100)
    p.eq("db::AuthorTotals_get_cheapest", 100)
    p.text("db::AuthorTotals_get_last_title", "Beta")
    p.eq("db::AuthorTotals_get_average", (INT_MAX + 100) / 2)
    p.eq("db::CountBooks", 1)
    p.eq("db::CountBooks_get_n", 3)
    # A newer query replaces the result of an older one.
    p.eq("db::AuthorTotals_next", -8)
    p.group("search")
    p.call("db::SearchBooks_set_p1", "%a%")
    p.call("db::SearchBooks_set_price", 0)
    p.call("db::SearchBooks_set_price_3", INT_MAX)
    p.call("db::SearchBooks_set_id", 10)
    p.call("db::SearchBooks_set_id_5", 12)
    p.eq("db::SearchBooks", 2)
    for ident, title in [(10, "Alpha"), (12, "Gamma")]:
        p.eq("db::SearchBooks_next", 1)
        p.eq("db::SearchBooks_get_id", ident)
        p.text("db::SearchBooks_get_title", title)
    p.eq("db::BooksWithoutNote", 1)
    p.eq("db::BooksWithoutNote_next", 1)
    p.eq("db::BooksWithoutNote_get_id", 11)
    p.text("db::BooksWithoutNote_get_title", "Beta")


def writes(p):
    p.group("tags")
    for ident, label in [(1, "red"), (1, "blue"), (2, "apple")]:
        p.eq("db::UpsertTag", 1, ident, label)
        p.eq("db::UpsertTag_get_id", ident)
        p.text("db::UpsertTag_get_label", label)
    p.eq("db::TagBook", 1, 10, 1)
    p.eq("db::TagBook", 0, 10, 1)
    p.eq("db::TagBook", 1, 10, 2)
    p.eq("db::TagsOfBook", 2, 10)
    for label in ["apple", "blue"]:
        p.eq("db::TagsOfBook_next", 1)
        p.text("db::TagsOfBook_get_label", label)
    p.group("returning")
    p.eq("db::Reprice", 2, -5, 1)
    ids, prices = [], []
    for _ in range(2):
        p.eq("db::Reprice_next", 1)
        ids.append(p.call("db::Reprice_get_id"))
        prices.append(p.call("db::Reprice_get_price"))
    for values, want in ((ids, 21), (prices, 95 + INT_MAX - 5)):
        total = p.new()
        p.emit("%s = Add %s %s" % (total, values[0], values[1]))
        p.check(total, p.i64(want))
    p.call("db::RateBook_set_id", 11)
    p.call("db::RateBook_set_rating", 2.25)
    p.call("db::RateBook_setnull_note")
    p.eq("db::RateBook", 1)
    p.eq("db::DeleteBook", 1, 12)
    p.text("db::DeleteBook_get_title", "Gamma")
    p.eq("db::DeleteBook", 0, 12)
    p.eq("db::CountBooks", 1)
    p.eq("db::CountBooks_get_n", 2)


def _pattern_text(length, seed):
    """Position-dependent printable ASCII string that catches any shift/overlap bug."""
    return "".join(chr(65 + ((i * 31 + (i >> 8) * 17 + seed) % 26)) for i in range(length))


def _check_words(p, q, col, want):
    """Verifies every byte of `want` via dbrt::word(q, col, w) and OOB == 0.

    Requires locals %w=0, %b=1, %acc=2, %end=3 declared at the top of the group.
    """
    off, n = p.put(want)
    words = (n + 7) // 8
    p.eq("dbrt::len", n, q, col)
    v_n = p.i64(n)
    v_off = p.i64(off)
    p.emit("%w = 0")
    p.emit("Block\n  Loop proof=1")
    c, e = p.new(), p.new()
    p.emit("%s = CmpLt %%w %d\n%s = MaskNot %s\nBrIf %s 1" % (c, words, e, c, e))
    wi = p.new()
    p.emit("%s = Add %%w 0" % wi)
    got = p.call("dbrt::word", q, col, wi)
    pos, rem, gt8 = p.new(), p.new(), p.new()
    p.emit("%s = Shl %%w 3" % pos)
    p.emit("%s = Sub %s %s" % (rem, v_n, pos))
    p.emit("%%end = %s" % rem)
    p.emit("%s = CmpGt %%end 8\nIf %s\n  %%end = 8\nEnd" % (gt8, gt8))
    p.emit("%acc = 0\n%b = 0")
    p.emit("Block\n  Loop proof=1")
    cb, eb = p.new(), p.new()
    p.emit("%s = CmpLt %%b %%end\n%s = MaskNot %s\nBrIf %s 1" % (cb, eb, cb, eb))
    idx0, idx, u, v, sh, sv = (p.new() for _ in range(6))
    p.emit("%s = Add %s %s" % (idx0, v_off, pos))
    p.emit("%s = Add %s %%b" % (idx, idx0))
    p.emit("%s = RegionLoad u8x1 {buf} %s" % (u, idx))
    p.emit("%s = Cast i64x1 %s" % (v, u))
    p.emit("%s = Shl %%b 3" % sh)
    p.emit("%s = Shl %s %s" % (sv, v, sh))
    p.emit("%%acc = BitOr %%acc %s" % sv)
    p.emit("%b = Add %b 1\nBr 0\n  End\nEnd")
    exp = p.new()
    p.emit("%s = Add %%acc 0" % exp)
    p.check(got, exp)
    p.emit("%w = Add %w 1\nBr 0\n  End\nEnd")
    p.eq("dbrt::word", 0, q, col, words)


def sqlite_regressions(p):
    """SQLite-specific regression tests for dbrt::word bounds and >32 KiB TEXT shift."""
    q_get_author = 1  # GetAuthor: col 0=id, col 1=name, col 2=bio, col 3=active
    shift_oob_indices = ((1 << 61) - 1, (1 << 61) - 2, 1 << 60, MAX, -1)

    p.group("sqlite dbrt::word shift overflow and empty boundary")
    p.emit("local %w = 0\nlocal %b = 1\nlocal %acc = 2\nlocal %end = 3")
    # B1: col 1 holds secret data, col 2 holds public data; shifted i must never read col 1.
    add_author(p, 1001, "SECRET_COL1_DATA", "public_col2")
    p.eq("db::AddAuthor", 1)
    p.eq("db::GetAuthor", 1, 1001)
    _check_words(p, q_get_author, 2, "public_col2")
    for bad_i in shift_oob_indices:
        p.eq("dbrt::word", 0, q_get_author, 2, bad_i)

    # Empty column boundary (%n == 0): %i == 0 and shift-overflow indices must all return 0.
    add_author(p, 1002, "SECRET_BEFORE_EMPTY", "")
    p.eq("db::AddAuthor", 1)
    p.eq("db::GetAuthor", 1, 1002)
    p.eq("dbrt::len", 0, q_get_author, 2)
    p.eq("dbrt::word", 0, q_get_author, 2, 0)
    for bad_i in shift_oob_indices:
        p.eq("dbrt::word", 0, q_get_author, 2, bad_i)

    p.group("sqlite short text before >32 KiB text shift")
    p.emit("local %w = 0\nlocal %b = 1\nlocal %acc = 2\nlocal %end = 3")
    # N2: short TEXT before >32 KiB TEXT (overlapping shift 32768 -> 32776 and non-overlapping 40960).
    cases = [
        (1003, "short-overlap-1", _pattern_text(32776, 3)),
        (1004, "short-alpha-01", _pattern_text(40960, 7)),
    ]
    for ident, short_name, long_bio in cases:
        add_author(p, ident, short_name, long_bio)
        p.eq("db::AddAuthor", 1)
        p.eq("db::GetAuthor", 1, ident)
        # Verify TEXT_BASE shifted to len(long_bio) and byte-exact via dbrt::off / Form C _copy.
        p.eq("dbrt::off", len(long_bio), q_get_author, 1)
        p.eq("dbrt::off", len(long_bio) + len(short_name), q_get_author, 2)
        p.text("db::GetAuthor_get_name", short_name)
        p.text("db::GetAuthor_get_bio", long_bio)
        # Verify byte-exact via dbrt::word for both columns and B1 bounds after shift.
        _check_words(p, q_get_author, 1, short_name)
        _check_words(p, q_get_author, 2, long_bio)
        for bad_i in shift_oob_indices:
            p.eq("dbrt::word", 0, q_get_author, 2, bad_i)


def main(argv):
    engine, out, link = argv[0], argv[1], argv[2:]
    p = Program(Lib(link))
    connect(p, engine)
    authors(p)
    books(p)
    writes(p)
    if engine == "sqlite":
        sqlite_regressions(p)
        text = p.module(" ".join(link), "FFI|DIVERGE", ["sqlitx.sql"])
    else:
        text = p.module(" ".join(link), "NET|CLOCK|DIVERGE", ["pg.tx"])
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print("%s: %d checks" % (engine, p.step))


if __name__ == "__main__":
    main(sys.argv[1:])
