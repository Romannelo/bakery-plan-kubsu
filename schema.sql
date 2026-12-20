CREATE TABLE IF NOT EXISTS stores (
    store_id TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    sku TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL,
    batch INTEGER NOT NULL CHECK (batch > 0)
);

CREATE TABLE IF NOT EXISTS movements (
    store_id TEXT NOT NULL REFERENCES stores(store_id),
    sku TEXT NOT NULL REFERENCES products(sku),
    day TEXT NOT NULL,
    slot TEXT NOT NULL CHECK (slot IN ('07:00', '14:00')),
    opening INTEGER NOT NULL CHECK (opening >= 0),
    baked INTEGER NOT NULL CHECK (baked >= 0),
    sold INTEGER NOT NULL CHECK (sold >= 0),
    waste INTEGER NOT NULL CHECK (waste >= 0),
    closing INTEGER NOT NULL CHECK (closing >= 0),
    PRIMARY KEY (store_id, sku, day, slot),
    CHECK (opening + baked = sold + waste + closing)
);

CREATE TABLE IF NOT EXISTS plans (
    store_id TEXT NOT NULL REFERENCES stores(store_id),
    sku TEXT NOT NULL REFERENCES products(sku),
    day TEXT NOT NULL,
    slot TEXT NOT NULL CHECK (slot IN ('07:00', '14:00')),
    opening INTEGER NOT NULL CHECK (opening >= 0),
    capacity INTEGER NOT NULL CHECK (capacity >= 0),
    forecast REAL,
    planned INTEGER,
    status TEXT NOT NULL CHECK (status IN ('manual', 'ready', 'shortage')),
    PRIMARY KEY (store_id, sku, day, slot),
    CHECK (
        (status = 'manual' AND forecast IS NULL AND planned IS NULL)
        OR (status <> 'manual' AND forecast IS NOT NULL AND planned IS NOT NULL
            AND forecast >= 0 AND planned BETWEEN 0 AND capacity)
    )
);
