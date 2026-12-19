"""Full experiment plan. Resumable: finished runs are skipped on restart.

Run:  python -m isobench.experiments [--reps 5] [--quick]

Order: randomized complete blocks. Every repetition runs each configuration
once in a fresh random order, so slow drift (temperature, background load)
does not favour one method.
"""
import argparse
import csv
import json
import os
import pathlib
import platform
import random
import sys
import time

from . import db
from .runner import Bench

RESULTS = pathlib.Path(__file__).parents[1] / "results"

METHODS = {
    "RC": dict(isolation="RC"),
    "RR": dict(isolation="RR"),
    "SER": dict(),
    "SER+naive": dict(retry="naive"),
    "SER+backoff": dict(retry="backoff"),
    "SER+split": dict(buckets=10),
    "SER+split+naive": dict(buckets=10, retry="naive"),
    "SER+split+backoff": dict(buckets=10, retry="backoff"),
    "RC-atomic": dict(isolation="RC", mode="atomic"),
    "RC-lock": dict(isolation="RC", mode="lock"),
}
THREADS = (10, 25, 50, 75, 100)


def plan():
    """Yields (experiment, method label, settings)."""
    for t in THREADS:
        for m, kw in METHODS.items():
            yield "main", m, dict(kw, threads=t)
    for k in (2, 5, 20, 50):                      # K = 1 and 10 are in "main"
        for m in ("SER+split+naive", "SER+split+backoff"):
            yield "buckets", m, dict(METHODS[m], buckets=k)
    for base in (1, 2, 10, 20, 50):               # 5 ms is in "main"
        for m in ("SER+backoff", "SER+split+backoff"):
            yield "backoff", m, dict(METHODS[m], backoff_base_ms=base)
    for h in (0.0, 0.25, 0.5, 0.95):              # 0.8 is in "main"
        for m in ("RC", "SER+naive", "SER+backoff", "SER+split+naive",
                  "SER+split+backoff"):
            yield "skew", m, dict(METHODS[m], hot_fraction=h)
    for think in (1, 5):                          # 0 ms is in "main"
        for m in ("RC", "SER+naive", "SER+backoff", "SER+split+naive",
                  "SER+split+backoff", "RC-lock"):
            yield "think", m, dict(METHODS[m], think_ms=think)
    for m in ("SER+naive", "SER+backoff", "SER+split+naive",
              "SER+split+backoff"):
        yield "rr", m.replace("SER", "RR"), dict(METHODS[m], isolation="RR")
    yield "rc_split", "RC-atomic+split", dict(METHODS["RC-atomic"], buckets=10)


def flash_plan():
    """Finite stock: 5 hot products x 100 units, fixed request batches."""
    for batch in (500, 1000, 2000):
        for m in ("RC", "RC-atomic", "SER", "SER+naive", "SER+backoff",
                  "SER+split+naive", "SER+split+backoff"):
            yield "flash", m, dict(METHODS[m], batch=batch, hot_stock=100)


def key(exp, method, kw, rep):
    return json.dumps([exp, method, kw, rep], sort_keys=True)


def environment(admin):
    import psycopg2
    with admin.cursor() as cur:
        cur.execute("SELECT version()")
        version = cur.fetchone()[0]
        cur.execute("SELECT name, setting, unit, source FROM pg_settings WHERE "
                    "source <> 'default' OR name IN ('fsync',"
                    "'synchronous_commit','wal_sync_method','autovacuum',"
                    "'max_pred_locks_per_transaction') ORDER BY 1")
        private = ("directory", "_file", "path")
        settings = {n: f"{s} {u or ''}".strip() for n, s, u, _ in cur.fetchall()
                    if not any(x in n for x in private)}
    gaps = []
    for _ in range(200):
        t = time.perf_counter()
        time.sleep(0.002)
        gaps.append((time.perf_counter() - t) * 1000)
    return dict(postgres=version, python=sys.version.split()[0],
                psycopg2=psycopg2.__version__, os=platform.platform(),
                cpu=platform.processor(), logical_cpus=os.cpu_count(),
                sleep_2ms_actual_median_ms=round(sorted(gaps)[100], 3),
                settings=settings)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--flash-reps", type=int, default=10)
    ap.add_argument("--procs", type=int, default=4)
    ap.add_argument("--quick", action="store_true",
                    help="2-minute smoke run, written to results/quick.csv")
    ap.add_argument("--out", default="runs.csv",
                    help="file in results/ that receives the runs")
    args = ap.parse_args()

    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / ("quick.csv" if args.quick else args.out)
    if args.quick:
        out.unlink(missing_ok=True)
        jobs = [(e, m, kw, 0) for e, m, kw in plan()
                if e == "main" and kw["threads"] == 50]
        extra = dict(warmup_s=0.5, measure_s=2.0)
    else:
        jobs, extra = [], {}
        for rep in range(args.reps):
            block = [(e, m, kw, rep) for e, m, kw in plan()]
            random.Random(1000 + rep).shuffle(block)
            jobs += block
        for rep in range(args.flash_reps):
            block = [(e, m, kw, rep) for e, m, kw in flash_plan()]
            random.Random(2000 + rep).shuffle(block)
            jobs += block

    finished, header = set(), None
    if out.exists():
        with open(out, newline="") as f:
            reader = csv.DictReader(f)
            finished = {r["key"] for r in reader}
            header = reader.fieldnames
    jobs = [j for j in jobs if key(*j) not in finished]
    print(f"{len(finished)} runs done, {len(jobs)} to go", flush=True)

    started = time.time()
    with Bench(args.procs) as bench:
        if not args.quick:
            (RESULTS / "environment.json").write_text(
                json.dumps(environment(bench.admin), indent=2))
        with open(out, "a", newline="") as f:
            writer = None
            for i, (exp, method, kw, rep) in enumerate(jobs, 1):
                row = dict(key=key(exp, method, kw, rep), experiment=exp,
                           method=method, rep=rep)
                row.update(bench.run(seed=rep + 1, **kw, **extra))
                if row["orders"] != row["acked_commits"]:
                    raise RuntimeError(f"audit mismatch: {row}")
                if header and header != list(row):
                    raise SystemExit(f"{out} was written by an older version; "
                                     "use --out for a new file")
                if writer is None:
                    writer = csv.DictWriter(f, row)
                    if f.tell() == 0:
                        writer.writeheader()
                writer.writerow(row)
                f.flush()
                if args.quick or i % 25 == 0 or i == len(jobs):
                    eta = (time.time() - started) / i * (len(jobs) - i) / 60
                    print(f"[{i}/{len(jobs)}] {exp:<8} {method:<18} "
                          f"{row['throughput']:8.0f} tx/s  "
                          f"abort {row['abort_rate']:5.1f}%  "
                          f"p95 {row['lat_p95']:7.1f} ms  "
                          f"lost {row['lost_updates']:6d}  eta {eta:.0f} min",
                          flush=True)


if __name__ == "__main__":
    main()
