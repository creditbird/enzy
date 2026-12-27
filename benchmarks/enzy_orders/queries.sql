-- name: GetOrder :one
SELECT id, customer, sku, quantity, total_cents, status
FROM orders
WHERE id = $1;

-- name: CreateOrder :one
INSERT INTO orders (customer, sku, quantity, total_cents, status)
VALUES ($1, $2, $3, $4, 'created')
RETURNING id;
