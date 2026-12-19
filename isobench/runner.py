"""Closed-loop load generator.

Clients are threads of a ThreadPoolExecutor. They are spread over a few worker
processes so that the Python GIL does not become the measured bottleneck.
"""
import itertools
import json
import multiprocessing as mp
import random
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import db
from .txn import (COMMITTED, DEADLOCK, FAILED, RW, SOLD_OUT, UNKNOWN, WW,
                  abort_cause, run_request)

DEFAULTS = dict(
    isolation="SER", mode="rmw", retry="none", buckets=1, threads=50,
    hot_fraction=0.8, think_ms=0.0, max_attempts=100_000,
    backoff_base_ms=5.0, backoff_cap_ms=320.0,
    hot_stock=1_000_000, cold_stock=1_000_000,
    warmup_s=1.5, measure_s=6.0,
    batch=0,        # >0: run exactly this many requests, not a time window
    seed=1,
)


def make_spec(**kw):
    unknown = set(kw) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown settings: {unknown}")
    return {**DEFAULTS, **kw}


def _client(wid, spec, conn, t0, t_end, quota):
    rng = random.Random(spec["seed"] * 100_003 + wid)
    cur = conn.cursor()
    done, aborts, messages = [], [], Counter()
    now = time.perf_counter

    def on_abort(exc):
        aborts.append((now(), abort_cause(exc)))
        d = exc.diag  # original evidence, kept next to the classification
        text = " | ".join(x for x in (d.sqlstate, d.message_primary,
                                      d.message_detail) if x)
        messages[re.sub(r"pivot \d+", "pivot <xid>", text)] += 1

    time.sleep(max(0.0, t0 - now()))
    while True:
        start = now()
        if quota is not None:
            if next(quota) <= 0:
                break
        elif start >= t_end:
            break
        outcome, attempts = run_request(conn, cur, rng, spec, wid, on_abort)
        end = now()
        done.append((end, end - start, outcome, attempts))
    return done, aborts, messages


def _worker(pipe, index):
    """Long-lived process: receives a spec, runs its share of the clients."""
    while True:
        msg = pipe.recv()
        if msg is None:
            return
        spec, wids, quota_n = msg
        conns = []
        try:
            conns = [db.connect(spec["isolation"]) for _ in wids]
            pipe.send("ready")
            t0 = pipe.recv()
            t_end = t0 + spec["warmup_s"] + spec["measure_s"]
            quota = itertools.count(quota_n, -1) if spec["batch"] else None
            cpu = time.process_time()
            with ThreadPoolExecutor(len(wids)) as pool:
                futs = [pool.submit(_client, w, spec, c, t0, t_end, quota)
                        for w, c in zip(wids, conns)]
                res = [f.result() for f in futs]
            cpu = time.process_time() - cpu
            done = np.array([r for d, _, _ in res for r in d]).reshape(-1, 4)
            aborts = np.array([r for _, a, _ in res for r in a]).reshape(-1, 2)
            messages = sum((m for _, _, m in res), Counter())
            pipe.send((done, aborts, cpu, messages))
        except Exception as exc:  # report to the parent instead of hanging it
            pipe.send(exc)
        finally:
            for c in conns:
                c.close()


class Bench:
    def __init__(self, procs=4):
        ctx = mp.get_context("spawn")
        self.pipes, self.workers = [], []
        for i in range(procs):
            parent, child = ctx.Pipe()
            p = ctx.Process(target=_worker, args=(child, i), daemon=True)
            p.start()
            self.pipes.append(parent)
            self.workers.append(p)
        self.admin = db.connect(autocommit=True)
        db.create_schema(self.admin)

    def close(self):
        for p in self.pipes:
            p.send(None)
        for w in self.workers:
            w.join(5)
        self.admin.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @staticmethod
    def _recv(pipe):
        msg = pipe.recv()
        if isinstance(msg, Exception):
            raise msg
        return msg

    def run(self, **kw):
        """Run one configuration and return a flat dict of metrics."""
        spec = make_spec(**kw)
        db.load_inventory(self.admin, spec["buckets"], spec["hot_stock"],
                          spec["cold_stock"])
        n = min(len(self.pipes), spec["threads"])
        pipes = self.pipes[:n]
        for i, p in enumerate(pipes):
            wids = list(range(i, spec["threads"], n))
            share = spec["batch"] // n + (i < spec["batch"] % n)
            p.send((spec, wids, share))
        for p in pipes:
            self._recv(p)
        t0 = time.perf_counter() + 0.2  # QPC clock is shared by all processes
        for p in pipes:
            p.send(t0)
        parts = [self._recv(p) for p in pipes]
        done = np.vstack([x[0] for x in parts])
        aborts = np.vstack([x[1] for x in parts])
        row = dict(spec)
        row.update(summarize(spec, done, aborts, t0))
        row["client_cpu_max"] = max(x[2] for x in parts) / (
            (done[:, 0].max() - t0) if len(done) else 1)
        row.update(db.audit(self.admin, spec["hot_stock"], spec["cold_stock"]))
        row["abort_messages"] = json.dumps(
            dict(sum((x[3] for x in parts), Counter()).most_common()))
        row["acked_commits"] = int((done[:, 2] == COMMITTED).sum())
        with self.admin.cursor() as cur:
            cur.execute("SELECT pg_stat_force_next_flush()")
            cur.execute("SELECT n_tup_upd, n_tup_hot_upd FROM "
                        "pg_stat_user_tables WHERE relname='inventory'")
            upd, hot = cur.fetchone()
        row["hot_update_pct"] = 100 * hot / upd if upd else 0.0
        return row


def summarize(spec, done, aborts, t0):
    """Metrics over the measurement window (whole run in batch mode)."""
    if spec["batch"]:
        lo, hi = t0, done[:, 0].max()
    else:
        lo = t0 + spec["warmup_s"]
        hi = lo + spec["measure_s"]
    d = done[(done[:, 0] >= lo) & (done[:, 0] <= hi)]
    a = aborts[(aborts[:, 0] >= lo) & (aborts[:, 0] <= hi)]
    dur = hi - lo
    ok = d[d[:, 2] == COMMITTED]
    sold_out = int((d[:, 2] == SOLD_OUT).sum())
    failed = int((d[:, 2] == FAILED).sum())
    attempts = len(ok) + sold_out + len(a)
    lat = ok[:, 1] * 1000
    q = (lambda p: float(np.percentile(lat, p))) if len(lat) else (lambda p: np.nan)
    return dict(
        duration_s=dur,
        commits=len(ok),
        throughput=len(ok) / dur,
        attempts=attempts,
        aborts=len(a),
        abort_rate=100 * len(a) / attempts if attempts else 0.0,
        aborts_ww=int((a[:, 1] == WW).sum()),
        aborts_rw=int((a[:, 1] == RW).sum()),
        aborts_deadlock=int((a[:, 1] == DEADLOCK).sum()),
        aborts_unknown=int((a[:, 1] == UNKNOWN).sum()),
        failed_requests=failed,
        failed_pct=100 * failed / len(d) if len(d) else 0.0,
        sold_out=sold_out,
        attempts_per_commit=attempts / len(ok) if len(ok) else np.nan,
        max_attempts_seen=int(d[:, 3].max()) if len(d) else 0,
        lat_mean=float(lat.mean()) if len(lat) else np.nan,
        lat_p50=q(50), lat_p95=q(95), lat_p99=q(99),
        lat_max=float(lat.max()) if len(lat) else np.nan,
    )
