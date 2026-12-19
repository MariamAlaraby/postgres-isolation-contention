"""Tests run against a live PostgreSQL (see README)."""
import random
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from isobench import anomalies, db, txn
from isobench.runner import Bench, make_spec, summarize
from isobench.txn import COMMITTED, SOLD_OUT


@pytest.fixture(scope="module")
def bench():
    with Bench(procs=2) as b:
        yield b


@pytest.fixture(scope="module")
def admin(bench):
    return bench.admin


def test_anomaly_matrix_matches_postgres_documentation():
    got = {(r["anomaly"], r["isolation"]): r["occurred"]
           for r in anomalies.matrix()}
    assert got == {
        ("lost_update", "RC"): True, ("lost_update", "RR"): False,
        ("lost_update", "SER"): False,
        ("non_repeatable_read", "RC"): True,
        ("non_repeatable_read", "RR"): False,
        ("non_repeatable_read", "SER"): False,
        ("write_skew", "RC"): True, ("write_skew", "RR"): True,
        ("write_skew", "SER"): False,
    }


@pytest.mark.parametrize("k", [1, 3, 10, 50])
def test_split_keeps_total_stock(admin, k):
    db.load_inventory(admin, k, hot_stock=101, cold_stock=7)
    with admin.cursor() as cur:
        cur.execute("SELECT count(*), sum(stock) FROM inventory "
                    "WHERE product_id=%s", (db.HOT_IDS[0],))
        assert cur.fetchone() == (k, 101)
    assert db.audit(admin, 101, 7)["lost_updates"] == 0


def test_audit_detects_lost_update_and_oversell(admin):
    db.load_inventory(admin, 1, hot_stock=1, cold_stock=5)
    with admin.cursor() as cur:
        cur.execute("INSERT INTO orders(product_id,bucket_id,worker_id) "
                    "VALUES (1001,0,0),(1001,0,1)")
        cur.execute("UPDATE inventory SET stock=0 WHERE product_id=1001")
    a = db.audit(admin, 1, 5)
    assert (a["orders"], a["lost_updates"], a["oversold"]) == (2, 1, 1)


def test_abort_causes_are_told_apart(admin):
    """Same SQLSTATE, two causes: row conflict (ww) and SSI (rw)."""
    causes = []
    for schedule in ("ww", "rw"):
        db.load_inventory(admin, 2)
        a, b = db.connect("SER"), db.connect("SER")
        ca, cb = a.cursor(), b.cursor()
        read = "SELECT sum(stock) FROM inventory WHERE product_id=1001"
        ca.execute(read); cb.execute(read)
        w = "UPDATE inventory SET stock=stock-1 WHERE product_id=1001 AND bucket_id=%s"
        ca.execute(w, (0,)); a.commit()
        with pytest.raises(txn.errors.SerializationFailure) as e:
            cb.execute(w, (0 if schedule == "ww" else 1,)); b.commit()
        causes.append(txn.abort_cause(e.value))
        a.close(); b.close()
    assert causes == [txn.WW, txn.RW]


def test_backoff_bounds():
    rng = random.Random(0)
    for attempt in (1, 3, 8, 500):
        hi = min(0.32, 0.005 * 2 ** (attempt - 1))
        xs = [txn.backoff_delay(rng, attempt, 0.005, 0.32) for _ in range(2000)]
        assert 0 <= min(xs) and max(xs) <= hi and max(xs) > 0.9 * hi


def test_product_skew():
    rng = random.Random(1)
    hot = np.mean([txn.pick_product(rng, 0.8) in txn.HOT_SET for _ in range(20000)])
    assert abs(hot - 0.8) < 0.02


def test_summarize_window_and_abort_rate():
    spec = make_spec(warmup_s=1.0, measure_s=2.0)
    done = np.array([[0.5, .1, 0, 1], [1.5, .01, 0, 1], [2.0, .03, 0, 2],
                     [2.5, .02, txn.FAILED, 1], [3.5, .1, 0, 1]])
    aborts = np.array([[0.4, txn.WW], [1.9, txn.WW], [2.5, txn.RW]])
    s = summarize(spec, done, aborts, t0=0.0)
    assert s["commits"] == 2 and s["throughput"] == 1.0
    assert s["aborts_ww"] == 1 and s["aborts_rw"] == 1
    assert s["abort_rate"] == 50.0 and s["lat_mean"] == pytest.approx(20)


@pytest.mark.parametrize("kw", [
    dict(retry="naive"), dict(retry="backoff"),
    dict(retry="backoff", buckets=10), dict(retry="naive", buckets=10),
    dict(isolation="RC", mode="atomic"), dict(isolation="RC", mode="lock"),
    dict(isolation="RC", mode="atomic", buckets=10),
])
def test_scarce_stock_is_sold_exactly_once(bench, kw):
    """2000 requests for 5 x 20 hot units: sells all hot units, none twice."""
    r = bench.run(threads=20, batch=2000, hot_stock=20, hot_fraction=1.0, **kw)
    assert r["orders"] == r["acked_commits"] == 100
    assert r["sold_out"] == 1900
    assert r["lost_updates"] == r["oversold"] == r["negative_products"] == 0


def test_read_committed_rmw_loses_updates(bench):
    r = bench.run(isolation="RC", threads=20, batch=2000)
    assert r["orders"] == 2000 and r["lost_updates"] > 0


# ---- abort classification ----

@pytest.mark.parametrize("state, message, cause", [
    ("40001", "could not serialize access due to concurrent update", txn.WW),
    ("40001", "could not serialize access due to concurrent delete", txn.WW),
    ("40001", "could not serialize access due to read/write dependencies "
              "among transactions", txn.RW),
    ("40P01", "deadlock detected", txn.DEADLOCK),
    ("40001", "some future concurrent message", txn.UNKNOWN),
    ("40001", None, txn.UNKNOWN),
])
def test_abort_cause_is_explicit(state, message, cause):
    diag = SimpleNamespace(sqlstate=state, message_primary=message)
    assert txn.abort_cause(SimpleNamespace(diag=diag)) == cause


def test_real_delete_conflict_and_deadlock_are_classified(admin):
    db.load_inventory(admin, 2)
    a, b = db.connect("SER"), db.connect("SER")
    ca, cb = a.cursor(), b.cursor()
    cb.execute("SELECT 1 FROM inventory WHERE product_id=1001")
    ca.execute("DELETE FROM inventory WHERE product_id=1001 AND bucket_id=0")
    a.commit()
    with pytest.raises(txn.errors.SerializationFailure) as e:
        cb.execute("UPDATE inventory SET stock=1 WHERE product_id=1001 "
                   "AND bucket_id=0")
    assert txn.abort_cause(e.value) == txn.WW
    a.close(); b.close()

    db.load_inventory(admin, 2)
    a, b = db.connect("RC"), db.connect("RC")
    ca, cb = a.cursor(), b.cursor()
    w = "UPDATE inventory SET stock=1 WHERE product_id=1001 AND bucket_id=%s"
    ca.execute(w, (0,)); cb.execute(w, (1,))
    caught = []

    def cross(conn, cur, bucket):
        try:
            cur.execute(w, (bucket,))
        except txn.errors.DeadlockDetected as exc:
            caught.append(txn.abort_cause(exc))
        conn.rollback()
    ts = [threading.Thread(target=cross, args=x) for x in ((a, ca, 1), (b, cb, 0))]
    [t.start() for t in ts]; [t.join() for t in ts]
    a.close(); b.close()
    assert caught == [txn.DEADLOCK]


# ---- competition for the last unit ----

class FirstBucket(random.Random):
    """Always starts at bucket 0, so the empty-bucket fallback is exercised."""
    def randrange(self, *a):
        return 0


@pytest.mark.parametrize("level", ["RR", "SER"])
@pytest.mark.parametrize("k, last", [(1, 0), (10, 0), (10, 7)])
def test_two_buyers_one_last_unit(admin, monkeypatch, level, k, last):
    """Both buyers read the last unit before either writes. Exactly one commits,
    the other aborts with a row conflict, and its retry reports sold out."""
    db.load_inventory(admin, k, hot_stock=0)
    with admin.cursor() as cur:
        cur.execute("UPDATE inventory SET stock=1 WHERE product_id=1001 "
                    "AND bucket_id=%s", (last,))
    barrier = threading.Barrier(2, timeout=10)
    monkeypatch.setattr(txn.time, "sleep", lambda s: barrier.wait())
    conns = [db.connect(level) for _ in range(2)]
    first = [None, None]

    def buy(i, think):
        return txn.purchase(conns[i], conns[i].cursor(), FirstBucket(i), 1001, k,
                            "rmw", i, think)

    def attempt(i):
        try:
            first[i] = buy(i, 1)
        except txn.errors.SerializationFailure as exc:
            conns[i].rollback()
            first[i] = txn.abort_cause(exc) + 100
    ts = [threading.Thread(target=attempt, args=(i,)) for i in range(2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(first) == [COMMITTED, txn.WW + 100]
    loser = first.index(txn.WW + 100)
    assert buy(loser, 0) == SOLD_OUT
    with admin.cursor() as cur:
        cur.execute("SELECT count(*) FROM orders"); assert cur.fetchone()[0] == 1
        cur.execute("SELECT sum(stock), min(stock) FROM inventory "
                    "WHERE product_id=1001"); assert cur.fetchone() == (0, 0)
    [c.close() for c in conns]


@pytest.mark.parametrize("k", [1, 10])
@pytest.mark.parametrize("retry", ["naive", "backoff"])
def test_last_unit_race_repeated(bench, k, retry):
    """20 clients race for 1 unit per hot product, 15 times."""
    for seed in range(15):
        r = bench.run(threads=20, batch=200, hot_stock=1, hot_fraction=1.0,
                      buckets=k, retry=retry, seed=seed)
        assert (r["orders"], r["acked_commits"], r["sold_out"]) == (5, 5, 195)
        assert r["lost_updates"] == r["oversold"] == r["negative_products"] == 0
        assert r["aborts_unknown"] == 0


# ---- physical layout claim ----

def leaf_pages(admin, k):
    """Index leaf page -> set of hot products that have an entry on it."""
    db.load_inventory(admin, k)
    pages = {}
    with admin.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS pageinspect")
        cur.execute("SELECT pg_relation_size('inventory_pkey')/8192")
        for blk in range(1, cur.fetchone()[0]):
            cur.execute("SELECT type FROM bt_page_stats('inventory_pkey', %s)", (blk,))
            if cur.fetchone()[0] != "l":
                continue
            cur.execute("SELECT i.product_id FROM bt_page_items('inventory_pkey', %s) t "
                        "JOIN inventory i ON i.ctid = t.htid", (blk,))
            hot = {r[0] for r in cur.fetchall()} & txn.HOT_SET
            if hot:
                pages[blk] = hot
    return pages


@pytest.mark.parametrize("k", [1, 10, 50])
def test_hot_products_use_separate_index_leaves(admin, k):
    pages = leaf_pages(admin, k)
    assert all(len(hot) == 1 for hot in pages.values())
    assert set().union(*pages.values()) == txn.HOT_SET
