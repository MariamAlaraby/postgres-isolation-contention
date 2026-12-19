"""Independent check of the isolation levels at 100 clients.

Run:  python -m isobench.validate100 [--reps 10]      (Windows; set PGBENCH)

Every block runs five cases in random order: RC, RR and SER with pgbench, and a
fresh repeat of RR and SER with the Python testbed. No case retries.
  pgbench: 5 s warm-up run, inventory reload, 30 s measured run.
  Python:  inventory reload, 5 s warm-up, 30 s measured, no pause in between.
With --split, two cases with unlimited immediate retry are run instead: SER with
K=1 and with K=10 (results/pgbench_100_split.csv).
Afterwards, separate runs sample pg_stat_activity to show what sessions wait for.
"""
import argparse
import csv
import ctypes
import os
import pathlib
import random
import subprocess
import tempfile
import threading
import time
from collections import Counter

from . import db
from .crosscheck import PGBENCH, RESULTS, SCRIPT, number
from .runner import Bench

LEVELS = {"RC": "READ COMMITTED", "RR": "REPEATABLE READ", "SER": "SERIALIZABLE"}
SPLIT_CASES = {"SER+naive": 1, "SER+split+naive": 10}  # method -> K
CASES = [("pgbench", m) for m in LEVELS] + [("python", "RR"), ("python", "SER")]
CLIENTS, WARMUP_S, MEASURE_S = 100, 5, 30
COUNTERS = {"cpu_pct": r"\Processor(_Total)\% Processor Time",
            "cpu_perf_pct": r"\Processor Information(_Total)\% Processor Performance",
            "free_mb": r"\Memory\Available MBytes",
            "disk_queue": r"\PhysicalDisk(_Total)\Current Disk Queue Length"}
# crosscheck.py draws cold products from ids 1..1000; here from all 10,000,
# like the Python testbed.
SCRIPT = SCRIPT.replace("random(1, 1000)", "random(1, 10000)")


def on_ac_power():
    class Status(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte),
                    ("percent", ctypes.c_byte), ("saver", ctypes.c_byte),
                    ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    s = Status()
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s))
    return s.ac == 1


class Monitor:
    """Mean of a few Windows performance counters while the block runs."""
    def __enter__(self):
        self.p = subprocess.Popen(["typeperf", *COUNTERS.values(), "-si", "3"],
                                  stdout=subprocess.PIPE, text=True,
                                  stderr=subprocess.DEVNULL)
        return self

    def __exit__(self, *exc):
        self.p.terminate()
        rows = [r for r in csv.reader(self.p.stdout) if len(r) == len(COUNTERS) + 1]
        vals = []
        for r in rows[2:]:  # header and the first, partial sample
            try:
                vals.append([float(x) for x in r[1:]])
            except ValueError:
                pass
        n = max(len(vals), 1)
        self.means = {k: round(sum(v[i] for v in vals) / n, 2) if vals else ""
                      for i, k in enumerate(COUNTERS)}


def pgbench(path, seconds, tries=1):
    return subprocess.run(
        [PGBENCH, "-n", "-c", str(CLIENTS), "-j", "4", "-T", str(seconds),
         f"--max-tries={tries}", "--failures-detailed", "-f", str(path),
         "-h", db.DSN["host"], "-p", str(db.DSN["port"]), "-U", db.DSN["user"],
         db.DSN["dbname"]], capture_output=True, text=True, check=True,
        env=dict(os.environ, PGPASSWORD=db.DSN["password"])).stdout


def pgbench_case(admin, method, tmp):
    path = pathlib.Path(tmp) / "buy.sql"
    k, tries = SPLIT_CASES.get(method, 1), 0 if method in SPLIT_CASES else 1
    path.write_text(SCRIPT.format(level=LEVELS[method.split("+")[0]], k=k))
    db.load_inventory(admin, k)
    pgbench(path, WARMUP_S, tries)
    db.load_inventory(admin, k)
    with Monitor() as mon:
        out = pgbench(path, MEASURE_S, tries)
    commits = int(number(r"actually processed: (\d+)", out))
    failed = int(number(r"number of failed transactions: (\d+)", out))
    retries = int(number(r"total number of retries: (\d+)", out))
    aborts = failed + retries
    audit = db.audit(admin, 1_000_000, 1_000_000)
    return dict(
        throughput=number(r"tps = ([\d.]+)", out), commits=commits,
        failed_transactions=failed,
        serialization_failures=int(number(r"serialization failures: (\d+)", out)),
        deadlock_failures=int(number(r"deadlock failures: (\d+)", out)),
        retries=retries, abort_rate=100 * aborts / (commits + aborts),
        lat_mean_all=number(r"latency average = ([\d.]+)", out), **audit,
        audit_ok=audit["orders"] == commits, **mon.means)


def python_case(bench, method, rep):
    with Monitor() as mon:
        r = bench.run(isolation=method, threads=CLIENTS, warmup_s=WARMUP_S,
                      measure_s=MEASURE_S, seed=500 + rep)
    return dict(
        throughput=r["throughput"], commits=r["commits"],
        failed_transactions=r["failed_requests"],
        serialization_failures=r["aborts_ww"] + r["aborts_rw"] + r["aborts_unknown"],
        deadlock_failures=r["aborts_deadlock"], retries=0,
        abort_rate=r["abort_rate"], lat_mean=r["lat_mean"], lat_p50=r["lat_p50"],
        lat_p95=r["lat_p95"], lat_p99=r["lat_p99"], lat_max=r["lat_max"],
        aborts_ww=r["aborts_ww"], aborts_rw=r["aborts_rw"],
        aborts_unknown=r["aborts_unknown"], abort_messages=r["abort_messages"],
        orders=r["orders"], lost_updates=r["lost_updates"], oversold=r["oversold"],
        negative_products=r["negative_products"],
        audit_ok=r["orders"] == r["acked_commits"], **mon.means)


FIELDS = ("generator method rep position ac_power throughput commits "
          "failed_transactions serialization_failures deadlock_failures retries "
          "abort_rate lat_mean_all lat_mean lat_p50 lat_p95 lat_p99 lat_max "
          "aborts_ww aborts_rw aborts_unknown orders lost_updates oversold "
          "negative_products audit_ok cpu_pct cpu_perf_pct free_mb disk_queue "
          "abort_messages").split()


def sample_waits(work):
    """Run work() and sample what the client backends are waiting for."""
    counts, stop = Counter(), threading.Event()

    def loop():
        conn = db.connect(autocommit=True)
        with conn.cursor() as cur:
            while not stop.wait(0.1):
                cur.execute(
                    "SELECT state, coalesce(wait_event_type || ':' || wait_event,"
                    " 'running'), count(*) FROM pg_stat_activity WHERE "
                    "backend_type='client backend' AND pid <> pg_backend_pid() "
                    "AND application_name <> 'admin' GROUP BY 1, 2")
                for state, event, n in cur.fetchall():
                    counts[(state or "", event)] += n
                counts["samples"] += 1
        conn.close()
    t = threading.Thread(target=loop)
    t.start()
    try:
        work()
    finally:
        stop.set()
        t.join()
    n = counts.pop("samples")
    return {k: v / n for k, v in counts.items()}


def diagnose(bench, tmp, reps=3):
    rows = []
    with bench.admin.cursor() as cur:
        cur.execute("SET application_name = 'admin'")
    for rep in range(reps):
        for gen in ("pgbench", "python"):
            for m in ("RR", "SER") if rep % 2 else ("SER", "RR"):
                if gen == "pgbench":
                    path = pathlib.Path(tmp) / "buy.sql"
                    path.write_text(SCRIPT.format(level=LEVELS[m], k=1))
                    db.load_inventory(bench.admin, 1)
                    waits = sample_waits(lambda: pgbench(path, 10))
                else:
                    waits = sample_waits(lambda: bench.run(
                        isolation=m, threads=CLIENTS, warmup_s=1, measure_s=9,
                        seed=900 + rep))
                for (state, event), mean in sorted(waits.items(), key=lambda x: -x[1]):
                    rows.append(dict(generator=gen, method=m, rep=rep, state=state,
                                     wait=event, mean_sessions=round(mean, 2)))
    with open(RESULTS / "wait_events_100.csv", "w", newline="") as f:
        w = csv.DictWriter(f, rows[0])
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("--out", default="pgbench_100.csv")
    ap.add_argument("--seconds", type=int, default=MEASURE_S)
    ap.add_argument("--split", action="store_true")
    args = ap.parse_args()
    if args.split:
        args.out = "pgbench_100_split.csv"
    cases = [("pgbench", m) for m in SPLIT_CASES] if args.split else CASES
    globals()["MEASURE_S"] = args.seconds
    out = RESULTS / args.out
    if out.exists():
        raise SystemExit(f"{out} exists; results are never overwritten")
    if not on_ac_power():
        raise SystemExit("plug in the charger first")
    with Bench(4) as bench, tempfile.TemporaryDirectory() as tmp, \
            open(out, "w", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        for rep in range(args.reps):
            block = cases[:]
            random.Random(3000 + rep).shuffle(block)
            for pos, (gen, m) in enumerate(block):
                r = (pgbench_case(bench.admin, m, tmp) if gen == "pgbench"
                     else python_case(bench, m, rep))
                r.update(generator=gen, method=m, rep=rep, position=pos,
                         ac_power=on_ac_power())
                w.writerow(r)
                f.flush()
                print(rep, gen, m, f"{r['throughput']:.0f} tx/s",
                      f"{r['abort_rate']:.1f}%", "audit", r["audit_ok"],
                      "cpu", r["cpu_pct"], "perf", r["cpu_perf_pct"], flush=True)
        if args.out == "pgbench_100.csv":
            diagnose(bench, tmp)


if __name__ == "__main__":
    main()
