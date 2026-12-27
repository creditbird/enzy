CREATE TABLE IF NOT EXISTS orders (
    id          integer PRIMARY KEY,
    customer    text NOT NULL,
    sku         text NOT NULL,
    quantity    integer NOT NULL CHECK (quantity > 0),
    total_cents integer NOT NULL CHECK (total_cents >= 0),
    status      text NOT NULL DEFAULT 'created'
);
