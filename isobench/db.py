"""Connection settings, schema creation, data loading and integrity audit."""
import os

import psycopg2
from psycopg2 import extensions as ext

DSN = dict(
    host=os.environ.get("PGHOST", "127.0.0.1"),
    port=int(os.environ.get("PGPORT", "55432")),
    user=os.environ.get("PGUSER", "postgres"),
    password=os.environ.get("PGPASSWORD", ""),
    dbname=os.environ.get("PGDATABASE", "isobench"),
)

ISOLATION = {
    "RC": ext.ISOLATION_LEVEL_READ_COMMITTED,
    "RR": ext.ISOLATION_LEVEL_REPEATABLE_READ,
    "SER": ext.ISOLATION_LEVEL_SERIALIZABLE,
}

N_PRODUCTS = 10_000
# Hot ids are spread over the key space. tests/test_isobench.py checks with
# pageinspect that different hot products sit on different index leaf pages.
HOT_IDS = (1001, 3001, 5001, 7001, 9001)

SCHEMA = """
DROP TABLE IF EXISTS orders, inventory, products CASCADE;
CREATE TABLE products (
    product_id INT PRIMARY KEY,
    name       TEXT NOT NULL,
    is_hot     BOOLEAN NOT NULL
);
-- An unsplit product owns one row (bucket 0); a split product owns K rows.
-- There is deliberately no CHECK (stock >= 0): it would hide the anomalies
-- that the benchmark is meant to count.
CREATE TABLE inventory (
    product_id INT NOT NULL REFERENCES products,
    bucket_id  INT NOT NULL,
    stock      INT NOT NULL,
    PRIMARY KEY (product_id, bucket_id)
);
CREATE TABLE orders (
    order_id   BIGSERIAL PRIMARY KEY,
    product_id INT NOT NULL,
    bucket_id  INT NOT NULL,
    worker_id  INT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def connect(isolation=None, autocommit=False):
    conn = psycopg2.connect(**DSN)
    if autocommit:
        conn.autocommit = True
    elif isolation:
        conn.set_session(isolation_level=ISOLATION[isolation])
    return conn


def create_schema(conn):
    with conn.cursor() as cur:
        cur.execute(SCHEMA)
        cur.execute(
            "INSERT INTO products SELECT i, 'product ' || i, i = ANY(%s) "
            "FROM generate_series(1, %s) i", (list(HOT_IDS), N_PRODUCTS))
        cur.execute("ANALYZE products")


def load_inventory(conn, buckets=1, hot_stock=1_000_000, cold_stock=1_000_000):
    """Reset inventory and orders. Total stock per product is independent of K."""
    with conn.cursor() as cur:
        cur.execute("TRUNCATE inventory, orders RESTART IDENTITY")
        cur.execute(
            """
            INSERT INTO inventory
            SELECT p.product_id, b,
                   CASE WHEN p.is_hot
                        THEN %(s)s / %(k)s + (b < %(s)s %% %(k)s)::int
                        ELSE %(c)s END
            FROM products p
            CROSS JOIN LATERAL generate_series(
                0, CASE WHEN p.is_hot THEN %(k)s - 1 ELSE 0 END) b
            ORDER BY p.product_id, b
            """, dict(s=hot_stock, k=buckets, c=cold_stock))
        cur.execute("VACUUM ANALYZE inventory")
        cur.execute("VACUUM ANALYZE orders")
        cur.execute("CHECKPOINT")
        cur.execute("SELECT pg_stat_reset()")


def audit(conn, hot_stock, cold_stock):
    """Compare the order log with the stock that was really deducted.

    lost_updates: orders whose decrement is missing from the stock.
    oversold:     orders beyond the initial stock of their product.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            WITH o AS (SELECT product_id, count(*) n FROM orders GROUP BY 1),
                 i AS (SELECT product_id, sum(stock) s, min(stock) m
                       FROM inventory GROUP BY 1),
                 j AS (SELECT p.product_id, coalesce(o.n, 0) n, i.s, i.m,
                              CASE WHEN p.is_hot THEN %s ELSE %s END init
                       FROM products p JOIN i USING (product_id)
                       LEFT JOIN o USING (product_id))
            SELECT sum(n), sum(n - (init - s)), sum(greatest(n - init, 0)),
                   count(*) FILTER (WHERE m < 0) FROM j
            """, (hot_stock, cold_stock))
        orders, lost, oversold, negative = (int(x) for x in cur.fetchone())
    return dict(orders=orders, lost_updates=lost, oversold=oversold,
                negative_products=negative)
