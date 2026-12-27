-- Schema of the enzy sql example. It is valid for SQLite and PostgreSQL.

CREATE TABLE authors (
    id      bigint PRIMARY KEY,
    name    text NOT NULL UNIQUE,
    bio     text,
    active  boolean NOT NULL DEFAULT true
);

CREATE TABLE books (
    id        bigint PRIMARY KEY,
    author_id bigint NOT NULL REFERENCES authors (id),
    title     text NOT NULL,
    price     integer NOT NULL CHECK (price >= 0),
    rating    double precision
);

ALTER TABLE books ADD COLUMN note text;

CREATE INDEX books_by_author ON books (author_id);

CREATE TABLE tags (
    id    integer PRIMARY KEY,
    label text NOT NULL,
    UNIQUE (label)
);

CREATE TABLE book_tags (
    book_id bigint NOT NULL REFERENCES books (id) ON DELETE CASCADE,
    tag_id  integer NOT NULL REFERENCES tags (id),
    PRIMARY KEY (book_id, tag_id)
);
