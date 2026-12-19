"""Tests run against a live PostgreSQL (see README)."""
import random

import numpy as np
import pytest

from isobench import anomalies, db, txn
from isobench.runner import Bench, make_spec, summarize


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
