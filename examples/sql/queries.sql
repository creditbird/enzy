-- name: AddAuthor :exec
INSERT INTO authors (id, name, bio) VALUES ($1, $2, $3);

-- name: GetAuthor :one
SELECT id, name, bio, active FROM authors WHERE id = $1;

-- name: ListAuthors :many
SELECT * FROM authors ORDER BY id LIMIT $1 OFFSET $2;

-- name: SetAuthorActive :exec
UPDATE authors SET active = $2 WHERE id = $1;

-- name: AddBook :one
INSERT INTO books (id, author_id, title, price, rating, note)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING id, title, rating, note;

-- name: BooksByAuthor :many
SELECT b.id, b.title, b.price, a.name AS author
FROM books AS b
JOIN authors a ON a.id = b.author_id
WHERE a.name = $1
ORDER BY b.id;

-- name: AuthorsWithBooks :many
SELECT a.id, a.name, b.title, b.rating
FROM authors a
LEFT JOIN books b ON b.author_id = a.id
ORDER BY a.id, b.id;

-- name: AuthorTotals :many
SELECT a.id, count(b.id) AS books, sum(b.price) AS total,
       min(b.price) AS cheapest, max(b.title) AS last_title,
       CAST(avg(b.price) AS double precision) AS average
FROM authors a
LEFT JOIN books b ON b.author_id = a.id
GROUP BY a.id
HAVING count(*) >= $1
ORDER BY a.id;

-- name: CountBooks :one
SELECT count(*) AS n FROM books;

-- name: SearchBooks :many
SELECT id, title FROM books
WHERE title LIKE $1 AND price BETWEEN $2 AND $3 AND id IN ($4, $5)
ORDER BY id;

-- name: BooksWithoutNote :many
SELECT id, title FROM books WHERE note IS NULL ORDER BY id;

-- name: UpsertTag :one
INSERT INTO tags (id, label) VALUES ($1, $2)
ON CONFLICT (id) DO UPDATE SET label = excluded.label
RETURNING id, label;

-- name: TagBook :exec
INSERT INTO book_tags (book_id, tag_id) VALUES ($1, $2) ON CONFLICT DO NOTHING;

-- name: TagsOfBook :many
SELECT t.label FROM book_tags bt
INNER JOIN tags t ON t.id = bt.tag_id
WHERE bt.book_id = $1
ORDER BY t.label;

-- name: Reprice :many
UPDATE books SET price = price + $1 WHERE author_id = $2 RETURNING id, price;

-- name: RateBook :exec
UPDATE books SET rating = $2, note = $3 WHERE id = $1;

-- name: DeleteBook :one
DELETE FROM books WHERE id = $1 RETURNING title;
