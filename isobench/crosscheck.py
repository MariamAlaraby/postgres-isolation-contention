"""Independent check of the main findings with pgbench (a C load generator),
plus the read cost of a split product.

Run:  python -m isobench.crosscheck        (needs pgbench: set PGBENCH or PATH)
"""
import csv
import os
import pathlib
import re
import subprocess
import tempfile
import time

from . import db

RESULTS = pathlib.Path(__file__).parents[1] / "results"
PGBENCH = os.environ.get("PGBENCH", "pgbench")

SCRIPT = r"""
\set hot random(1, 100)
\set b 0
\if :hot <= 80
\set pid 1001 + 2000 * random(0, 4)
\set b random(0, {k} - 1)
\else
\set pid random(1, 1000)
\endif
BEGIN ISOLATION LEVEL {level};
SELECT stock AS s FROM inventory WHERE product_id = :pid AND bucket_id = :b \gset
UPDATE inventory SET stock = :s - 1 WHERE product_id = :pid AND bucket_id = :b;
INSERT INTO orders(product_id, bucket_id, worker_id) VALUES (:pid, :b, :client_id);
COMMIT;
"""
CASES = [  # method, level, K, max tries (0 = unlimited)
    ("RC", "READ COMMITTED", 1, 1),
    ("RR", "REPEATABLE READ", 1, 1),
    ("SER", "SERIALIZABLE", 1, 1),
    ("SER+naive", "SERIALIZABLE", 1, 0),
    ("SER+split", "SERIALIZABLE", 10, 1),
    ("SER+split+naive", "SERIALIZABLE", 10, 0),
]


def number(pattern, text):
    m = re.search(pattern, text)
    return float(m.group(1)) if m else 0.0


def pgbench_case(admin, level, k, tries, clients=50, seconds=6):
    db.load_inventory(admin, k)
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "buy.sql"
        path.write_text(SCRIPT.format(level=level, k=k))
        env = dict(os.environ, PGPASSWORD=db.DSN["password"])
        out = subprocess.run(
            [PGBENCH, "-n", "-c", str(clients), "-j", "4", "-T", str(seconds),
             f"--max-tries={tries}", "--failures-detailed", "-f", str(path),
             "-h", db.DSN["host"], "-p", str(db.DSN["port"]),
             "-U", db.DSN["user"], db.DSN["dbname"]],
            capture_output=True, text=True, check=True, env=env).stdout
    commits = number(r"actually processed: (\d+)", out)
    failed = number(r"number of failed transactions: (\d+)", out)
    retries = number(r"total number of retries: (\d+)", out)
    aborts = failed + retries
    audit = db.audit(admin, 1_000_000, 1_000_000)
    return dict(throughput=number(r"tps = ([\d.]+)", out), commits=int(commits),
                aborts=int(aborts),
                abort_rate=100 * aborts / (commits + aborts),
                lost_updates=audit["lost_updates"], orders=audit["orders"])


def read_cost(admin, k, n=5000):
    """Mean time of 'total stock of one hot product' without concurrency."""
    db.load_inventory(admin, k)
    with admin.cursor() as cur:
        q = "SELECT sum(stock) FROM inventory WHERE product_id=%s"
        for i in range(500):
            cur.execute(q, (1001,))
        t = time.perf_counter()
        for i in range(n):
            cur.execute(q, (db.HOT_IDS[i % 5],))
            cur.fetchone()
        return (time.perf_counter() - t) / n * 1e6


def write_csv(name, rows):
    with open(RESULTS / name, "w", newline="") as f:
        w = csv.DictWriter(f, rows[0])
        w.writeheader()
        w.writerows(rows)


def main(reps=5):
    admin = db.connect(autocommit=True)
    db.create_schema(admin)
    rows = []
    for rep in range(reps):
        for method, level, k, tries in CASES[rep:] + CASES[:rep]:
            r = dict(method=method, rep=rep,
                     **pgbench_case(admin, level, k, tries))
            rows.append(r)
            print(r, flush=True)
    write_csv("pgbench.csv", rows)
    cost = [dict(buckets=k, rep=rep, read_us=read_cost(admin, k))
            for rep in range(reps) for k in (1, 2, 5, 10, 20, 50)]
    write_csv("read_cost.csv", cost)
    admin.close()


if __name__ == "__main__":
    main()
