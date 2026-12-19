"""The purchase transaction and the client-side retry policies."""
import time

from psycopg2 import errors

from .db import HOT_IDS, N_PRODUCTS

HOT_SET = frozenset(HOT_IDS)

COMMITTED, SOLD_OUT, FAILED = 0, 1, 2
WW, RW, DEADLOCK, UNKNOWN = 0, 1, 2, 3  # abort causes

Q_READ = "SELECT stock FROM inventory WHERE product_id=%s AND bucket_id=%s"
Q_READ_LOCK = Q_READ + " FOR UPDATE"
Q_OTHERS = ("SELECT bucket_id, stock FROM inventory "
            "WHERE product_id=%s AND stock > 0")
Q_WRITE = "UPDATE inventory SET stock=%s WHERE product_id=%s AND bucket_id=%s"
Q_ATOMIC = ("UPDATE inventory SET stock=stock-1 "
            "WHERE product_id=%s AND bucket_id=%s AND stock > 0")
Q_ORDER = "INSERT INTO orders(product_id, bucket_id, worker_id) VALUES (%s,%s,%s)"


def pick_product(rng, hot_fraction):
    if rng.random() < hot_fraction:
        return rng.choice(HOT_IDS)
    while True:
        pid = rng.randint(1, N_PRODUCTS)
        if pid not in HOT_SET:
            return pid


def purchase(conn, cur, rng, pid, buckets, mode, worker_id, think_s=0.0):
    """Buy one unit. Returns COMMITTED or SOLD_OUT; raises on abort.

    mode "rmw":    read, compute in the client, write back (ORM style).
    mode "lock":   same, but the read is SELECT ... FOR UPDATE.
    mode "atomic": one conditional UPDATE ... SET stock = stock - 1.
    """
    k = buckets if pid in HOT_SET else 1
    b = rng.randrange(k) if k > 1 else 0

    if mode == "atomic":
        order = [b] if k == 1 else [(b + i) % k for i in range(k)]
        for b in order:
            cur.execute(Q_ATOMIC, (pid, b))
            if cur.rowcount == 1:
                break
        else:
            conn.commit()
            return SOLD_OUT
    else:
        read = Q_READ_LOCK if mode == "lock" else Q_READ
        cur.execute(read, (pid, b))
        stock = cur.fetchone()[0]
        while stock <= 0:
            # The chosen bucket is empty: look for another one with stock.
            rows = []
            if k > 1:
                cur.execute(Q_OTHERS, (pid,))
                rows = cur.fetchall()
            if not rows:
                conn.commit()  # a sold-out answer must also pass validation
                return SOLD_OUT
            b, stock = rng.choice(rows)
            if mode == "lock":
                cur.execute(read, (pid, b))
                stock = cur.fetchone()[0]
        if think_s:
            time.sleep(think_s)
        cur.execute(Q_WRITE, (stock - 1, pid, b))

    cur.execute(Q_ORDER, (pid, b, worker_id))
    conn.commit()
    return COMMITTED


# Exact (sqlstate, primary message) pairs raised by PostgreSQL 16 with
# lc_messages = C. Anything else is counted as UNKNOWN, never guessed.
_NO_ACCESS = "could not serialize access due to "
KNOWN_ABORTS = {
    ("40001", _NO_ACCESS + "concurrent update"): WW,
    ("40001", _NO_ACCESS + "concurrent delete"): WW,
    ("40001", _NO_ACCESS + "read/write dependencies among transactions"): RW,
    ("40P01", "deadlock detected"): DEADLOCK,
}


def abort_cause(exc):
    """Row conflicts and SSI conflicts share SQLSTATE 40001; only the primary
    message tells them apart."""
    return KNOWN_ABORTS.get((exc.diag.sqlstate, exc.diag.message_primary),
                            UNKNOWN)


def backoff_delay(rng, attempt, base_s, cap_s):
    """Exponential backoff with full jitter; attempt starts at 1."""
    return rng.uniform(0.0, min(cap_s, base_s * 2 ** min(attempt - 1, 30)))


def run_request(conn, cur, rng, spec, worker_id, on_abort, pid=None):
    """Execute one customer request under the retry policy of the spec.

    Returns (outcome, attempts). on_abort(exc) is called for every abort.
    """
    if pid is None:
        pid = pick_product(rng, spec["hot_fraction"])
    attempt = 0
    while True:
        attempt += 1
        try:
            return (purchase(conn, cur, rng, pid, spec["buckets"], spec["mode"],
                             worker_id, spec["think_ms"] / 1000), attempt)
        except (errors.SerializationFailure, errors.DeadlockDetected) as exc:
            conn.rollback()
            on_abort(exc)
        if spec["retry"] == "none" or attempt >= spec["max_attempts"]:
            return FAILED, attempt
        if spec["retry"] == "backoff":
            time.sleep(backoff_delay(rng, attempt, spec["backoff_base_ms"] / 1000,
                                     spec["backoff_cap_ms"] / 1000))
