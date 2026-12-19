"""Tables for the pre-paper audit. Reads raw files, never changes them.

Run:  python -m isobench.audit
"""
import numpy as np
import pandas as pd
from scipy import stats

from . import db
from .analyze import FIG, INK, RES, ci95, holm, plt, save

ORDER = ["RC", "RR", "SER", "SER+naive", "SER+backoff", "SER+split",
         "SER+split+naive", "SER+split+backoff", "RC-atomic", "RC-lock"]


def ratio(d, a, b, metric):
    p = d.pivot(index="rep", columns="method", values=metric)
    r = np.log(p[a] / p[b])
    return dict(contrast=f"{a} / {b}", metric=metric, n=len(r),
                ratio=np.exp(r.mean()), lo=np.exp(r.mean() - ci95(r)),
                hi=np.exp(r.mean() + ci95(r)),
                p=stats.ttest_1samp(r, 0).pvalue,
                reps_above_1=int((r > 0).sum()))


def level_contrasts():
    d = pd.read_csv(RES / "pgbench_100.csv")
    rows = []
    for label, e in (("all 10 blocks", d), ("without block 0", d[d.rep > 0])):
        part = []
        for gen, a, b, m in [("python", "SER", "RR", "throughput"),
                             ("pgbench", "SER", "RR", "throughput"),
                             ("pgbench", "SER", "RC", "throughput"),
                             ("pgbench", "RR", "RC", "throughput"),
                             ("python", "SER", "RR", "abort_rate"),
                             ("pgbench", "SER", "RR", "abort_rate")]:
            part.append(dict(data=label, generator=gen,
                             **ratio(e[e.generator == gen], a, b, m)))
        adj = holm([x["p"] for x in part])
        rows += [dict(x, p_holm=q) for x, q in zip(part, adj)]
    split = RES / "pgbench_100_split.csv"
    if split.exists():
        s = pd.read_csv(split)
        for m in ("throughput", "abort_rate"):
            x = ratio(s, "SER+split+naive", "SER+naive", m)
            rows.append(dict(data="split check", generator="pgbench", **x,
                             p_holm=np.nan))
    out = pd.DataFrame(rows)
    out.to_csv(RES / "contrasts_100.csv", index=False)
    return out


def posthoc(main):
    """Not planned in advance: chosen after seeing the data."""
    rows = []
    for t in sorted(main.threads.unique()):
        e = main[main.threads == t]
        for a, b, m in [("SER", "RR", "throughput"),
                        ("SER+backoff", "SER+naive", "abort_rate"),
                        ("SER+backoff", "SER+naive", "lat_mean"),
                        ("SER+backoff", "SER+naive", "lat_p95"),
                        ("SER+split+backoff", "SER+split+naive", "abort_rate"),
                        ("SER+split+backoff", "SER+split+naive", "lat_mean"),
                        ("SER+split+backoff", "SER+split+naive", "lat_p95")]:
            rows.append(dict(threads=t, **ratio(e, a, b, m)))
    out = pd.DataFrame(rows)
    out["p_holm"] = holm(out.p)
    out.to_csv(RES / "contrasts_posthoc.csv", index=False)
    return out


def latency(main):
    g = main.groupby(["method", "threads"])
    cols = ["lat_mean", "lat_p50", "lat_p95", "lat_p99"]
    out = g[cols].mean().join(g[cols].agg(ci95).add_suffix("_ci"))
    out["requests_never_completed_pct"] = g.failed_pct.mean()
    out["population"] = np.where(out.requests_never_completed_pct > 0,
                                 "survivors only", "all requests")
    out = out.loc[ORDER].reset_index()
    out.to_csv(RES / "latency_summary.csv", index=False)
    return out


def waits():
    w = pd.read_csv(RES / "wait_events_100.csv")
    t = w.groupby(["generator", "method", "rep", "wait"]).mean_sessions.sum()
    t = t.unstack("rep", fill_value=0)
    out = pd.DataFrame(dict(mean_sessions=t.mean(axis=1), min=t.min(axis=1),
                            max=t.max(axis=1))).reset_index()
    out = out.sort_values(["generator", "method", "mean_sessions"],
                          ascending=[True, True, False])
    out.to_csv(RES / "summary_wait_events_100.csv", index=False)
    return out


def index_layout():
    """Index leaf and heap page of every hot row, right after loading."""
    admin = db.connect(autocommit=True)
    rows = []
    with admin.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS pageinspect")
        for k in (1, 10, 50):
            db.load_inventory(admin, k)
            cur.execute("SELECT pg_relation_size('inventory_pkey')/8192")
            for blk in range(1, cur.fetchone()[0]):
                cur.execute("SELECT type FROM bt_page_stats('inventory_pkey',%s)", (blk,))
                if cur.fetchone()[0] != "l":
                    continue
                cur.execute(
                    "SELECT i.product_id, count(*), min((i.ctid::text::point)[0])::int,"
                    " max((i.ctid::text::point)[0])::int "
                    "FROM bt_page_items('inventory_pkey', %s) t "
                    "JOIN inventory i ON i.ctid = t.htid "
                    "WHERE i.product_id = ANY(%s) GROUP BY 1 ORDER BY 1",
                    (blk, list(db.HOT_IDS)))
                for pid, n, lo, hi in cur.fetchall():
                    rows.append(dict(buckets=k, product_id=pid, index_leaf=blk,
                                     entries=n, heap_page_min=lo, heap_page_max=hi))
    admin.close()
    out = pd.DataFrame(rows)
    out.to_csv(RES / "index_layout.csv", index=False)
    return out


def figure(w):
    d = pd.read_csv(RES / "pgbench_100.csv")
    fig, (a, b) = plt.subplots(1, 2, figsize=(7.16, 2.4), constrained_layout=True,
                               width_ratios=(1, 1.7))
    gens, x = ["python", "pgbench"], np.arange(2)
    for off, m, c in ((-.2, "RR", "#f47230"), (.2, "SER", "#00b894")):
        g = d[d.method == m].groupby("generator").throughput
        a.bar(x + off, g.mean()[gens], .37, color=c, label=m, yerr=g.agg(ci95)[gens],
              error_kw=dict(lw=.8, ecolor=INK, capsize=2))
    a.set_xticks(x, ["Python testbed", "pgbench"])
    a.set_title("Committed tx/s, 100 clients, no retry", loc="left")
    a.legend(loc="upper right", ncol=2, bbox_to_anchor=(1, -0.12))
    events = [("Lock:tuple", "Row (tuple) lock", "#257de0"),
              ("LWLock:BufferContent", "Buffer content", "#f2a600"),
              ("LWLock:SerializableFinishedList", "SSI finished list", "#6a4ce2")]
    combos = [(g, m) for g in gens for m in ("RR", "SER")]
    t = w.set_index(["generator", "method", "wait"]).mean_sessions
    for i, (e, lab, c) in enumerate(events):
        b.bar(np.arange(4) + (i - 1) * .27, [t.get((*k, e), 0) for k in combos],
              .25, color=c, label=lab)
    b.set_xticks(range(4), [f"{'Python' if g == 'python' else g}\n{m}" for g, m in combos])
    b.set_title("Sessions waiting on (mean of 100)", loc="left")
    b.legend(loc="upper center", ncol=3, bbox_to_anchor=(.5, -0.22))
    for ax in (a, b):
        ax.grid(axis="x", visible=False)
    save(fig, "fig8_ser_vs_rr_100")


def main():
    runs = pd.read_csv(RES / "runs.csv")
    runs = runs[runs.experiment == "main"]
    FIG.mkdir(exist_ok=True)
    w = waits()
    with pd.option_context("display.width", 200, "display.max_columns", 30,
                           "display.max_rows", 200, "display.precision", 3):
        for name, t in (("contrasts at 100 clients", level_contrasts()),
                        ("post-hoc contrasts", posthoc(runs)),
                        ("latency (ms)", latency(runs)),
                        ("index layout", index_layout())):
            print(f"\n== {name}\n{t.to_string(index=False)}")
    figure(w)


if __name__ == "__main__":
    main()
