"""Deterministic two-session schedules that show which level stops which anomaly.

Run:  python -m isobench.anomalies
"""
import csv
import pathlib

from psycopg2 import errors

from . import db

LEVELS = ("RC", "RR", "SER")


def _setup(admin, rows):
    with admin.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS demo;"
                    "CREATE TABLE demo(id INT PRIMARY KEY, stock INT NOT NULL)")
        cur.executemany("INSERT INTO demo VALUES (%s,%s)", rows)


def _stock(admin):
    with admin.cursor() as cur:
        cur.execute("SELECT stock FROM demo ORDER BY id")
        return [r[0] for r in cur.fetchall()]


def _finish(conn, cur, sql, args):
    """Write and commit; returns True when the transaction committed."""
    try:
        cur.execute(sql, args)
        conn.commit()
        return True
    except errors.SerializationFailure:
        conn.rollback()
        return False


def lost_update(level, admin):
    """T1 and T2 both read 10; each writes back its own value minus 1."""
    _setup(admin, [(1, 10)])
    c1, c2 = db.connect(level), db.connect(level)
    with c1.cursor() as a, c2.cursor() as b:
        a.execute("SELECT stock FROM demo WHERE id=1"); x = a.fetchone()[0]
        b.execute("SELECT stock FROM demo WHERE id=1"); y = b.fetchone()[0]
        w = "UPDATE demo SET stock=%s WHERE id=1"
        ok = [_finish(c1, a, w, (x - 1,)), _finish(c2, b, w, (y - 1,))]
    c1.close(); c2.close()
    return sum(ok) != 10 - _stock(admin)[0], sum(ok)


def non_repeatable_read(level, admin):
    """T1 reads twice; T2 commits a change in between."""
    _setup(admin, [(1, 10)])
    c1, c2 = db.connect(level), db.connect(level)
    with c1.cursor() as a, c2.cursor() as b:
        a.execute("SELECT stock FROM demo WHERE id=1"); x = a.fetchone()[0]
        ok = [_finish(c2, b, "UPDATE demo SET stock=%s WHERE id=1", (9,))]
        a.execute("SELECT stock FROM demo WHERE id=1"); y = a.fetchone()[0]
        c1.commit(); ok.append(True)
    c1.close(); c2.close()
    return x != y, sum(ok)


def write_skew(level, admin):
    """Rule: two warehouses must keep at least 1 unit together.

    Both sessions see a total of 2, then each takes the last unit of a
    different warehouse, so no row is written twice.
    """
    _setup(admin, [(1, 1), (2, 1)])
    c1, c2 = db.connect(level), db.connect(level)
    with c1.cursor() as a, c2.cursor() as b:
        ok = []
        a.execute("SELECT sum(stock) FROM demo"); x = a.fetchone()[0]
        b.execute("SELECT sum(stock) FROM demo"); y = b.fetchone()[0]
        w = "UPDATE demo SET stock=stock-1 WHERE id=%s"
        if x >= 2:
            ok.append(_finish(c1, a, w, (1,)))
        if y >= 2:
            ok.append(_finish(c2, b, w, (2,)))
    c1.close(); c2.close()
    return sum(_stock(admin)) < 1, sum(ok)


SCHEDULES = dict(lost_update=lost_update,
                 non_repeatable_read=non_repeatable_read,
                 write_skew=write_skew)


def matrix():
    admin = db.connect(autocommit=True)
    rows = []
    for name, fn in SCHEDULES.items():
        for level in LEVELS:
            occurred, commits = fn(level, admin)
            rows.append(dict(anomaly=name, isolation=level,
                             occurred=occurred, commits_of_2=commits))
    with admin.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS demo")
    admin.close()
    return rows


if __name__ == "__main__":
    rows = matrix()
    for r in rows:
        print(f"{r['anomaly']:<20} {r['isolation']:<4} "
              f"{'ANOMALY' if r['occurred'] else 'prevented':<10} "
              f"committed {r['commits_of_2']}/2")
    out = pathlib.Path(__file__).parents[1] / "results" / "anomaly_matrix.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, rows[0])
        w.writeheader()
        w.writerows(rows)
