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


def main(argv):
    engine, out, link = argv[0], argv[1], argv[2:]
    p = Program(Lib(link))
    connect(p, engine)
    authors(p)
    books(p)
    writes(p)
    if engine == "sqlite":
        text = p.module(" ".join(link), "FFI|DIVERGE", ["sqlitx.sql"])
    else:
        text = p.module(" ".join(link), "NET|CLOCK|DIVERGE", ["pg.tx"])
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print("%s: %d checks" % (engine, p.step))


if __name__ == "__main__":
    main(sys.argv[1:])
