"""Turn results/*.csv into summary tables and figures.

Run:  python -m isobench.analyze
"""
import pathlib

import matplotlib
import numpy as np
import pandas as pd
from scipy import stats

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = pathlib.Path(__file__).parents[1]
RES, FIG = ROOT / "results", ROOT / "figures"

INK, MUTED, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
# One fixed colour and marker per method, in every figure.
STYLE = {
    "RC": ("#257de0", "o"), "RR": ("#f47230", "s"), "SER": ("#00b894", "^"),
    "SER+naive": ("#f2a600", "D"), "SER+backoff": ("#ee7fac", "v"),
    "SER+split+naive": ("#008a17", "P"), "SER+split+backoff": ("#6a4ce2", "X"),
    "RC-lock": ("#ec4647", "h"),
}
METRICS = ["throughput", "abort_rate", "failed_pct", "attempts_per_commit",
           "lat_mean", "lat_p50", "lat_p95", "lat_p99", "lost_pct",
           "hot_update_pct", "client_cpu_max", "rw_share", "oversold",
           "duration_s", "orders"]
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8, "axes.edgecolor": AXIS,
    "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED,
    "text.color": INK, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
    "axes.axisbelow": True, "axes.titlesize": 8.5, "legend.frameon": False,
    "pdf.fonttype": 42,
})


def ci95(x):
    x = np.asarray(x, float)
    return stats.t.ppf(0.975, len(x) - 1) * x.std(ddof=1) / len(x) ** 0.5 \
        if len(x) > 1 else np.nan


def load():
    d = pd.read_csv(RES / "runs.csv")
    d["lost_pct"] = 100 * d.lost_updates / d.orders
    d["rw_share"] = (100 * d.aborts_rw / d.aborts.where(d.aborts > 0))
    return d


def agg(d, by):
    g = d.groupby(by)[METRICS]
    out = g.mean().join(g.agg(ci95).add_suffix("_ci"))
    out.insert(0, "n", g.size())
    return out.reset_index().sort_values(by, ignore_index=True)


def lines(ax, s, x, y, methods, log=False):
    for m in methods:
        q = s[s.method == m].sort_values(x)
        c, mk = STYLE[m]
        ax.errorbar(q[x], q[y], yerr=q[y + "_ci"], color=c, marker=mk, ms=5,
                    lw=1.6, capsize=2, elinewidth=0.8, mec="white", mew=0.6,
                    label=m)
    if log:
        ax.set_yscale("log")
    else:
        ax.set_ylim(bottom=0)


def save(fig, name, handles_from=None, ncol=4):
    if handles_from is not None:
        h, l = handles_from.get_legend_handles_labels()
        fig.legend(h, l, loc="upper center", ncol=ncol, labelcolor=MUTED,
                   bbox_to_anchor=(0.5, 0.0))
    for e in ("pdf", "png"):
        fig.savefig(FIG / f"{name}.{e}", bbox_inches="tight", dpi=300)
    plt.close(fig)


def panels(s, x, specs, methods, name, xlabel, xlog=False, ncol=4):
    fig, axes = plt.subplots(1, len(specs), figsize=(7.16, 2.3),
                             constrained_layout=True)
    for ax, (y, title, log) in zip(np.atleast_1d(axes), specs):
        lines(ax, s, x, y, methods, log)
        ax.set_title(title, loc="left")
        ax.set_xlabel(xlabel)
        ticks = sorted(s[x].unique())
        if xlog:
            ax.set_xscale("log")
        ax.set_xticks(ticks, [f"{t:g}" for t in ticks])
        ax.minorticks_off()
    save(fig, name, np.atleast_1d(axes)[0], ncol)


def paired_ratio(d, a, b, metric="throughput", **where):
    """Geometric mean of a/b over blocks with a 95% paired t interval."""
    for k, v in where.items():
        d = d[d[k] == v]
    p = d.pivot_table(index="rep", columns="method", values=metric)
    r = np.log(p[a] / p[b]).dropna()
    h = ci95(r)
    return dict(contrast=f"{a} / {b}", metric=metric, **where, n=len(r),
                ratio=np.exp(r.mean()), lo=np.exp(r.mean() - h),
                hi=np.exp(r.mean() + h),
                p=stats.ttest_1samp(r, 0).pvalue)


def holm(p):
    p = np.asarray(p)
    order = np.argsort(p)
    adj = np.maximum.accumulate(p[order] * (len(p) - np.arange(len(p))))
    out = np.empty(len(p))
    out[order] = np.minimum(adj, 1)
    return out


def main():
    FIG.mkdir(exist_ok=True)
    d = load()
    main_d = d[d.experiment == "main"]
    s = agg(main_d, ["method", "threads"])
    s.to_csv(RES / "summary_main.csv", index=False)

    thr = ("throughput", "Committed tx/s", False)
    ab = ("abort_rate", "Aborted attempts (%)", False)
    p95 = ("lat_p95", "P95 request latency (ms, log)", True)
    panels(s, "threads", [thr, ab, ("lost_pct", "Lost updates (% of orders)", False)],
           ["RC", "RR", "SER"], "fig1_isolation", "Concurrent clients")
    mit = ["RC", "SER+naive", "SER+backoff", "SER+split+naive", "SER+split+backoff"]
    panels(s, "threads", [thr, ab, p95], mit, "fig2_mitigation",
           "Concurrent clients", ncol=5)

    at50 = main_d[main_d.threads == 50]

    def sweep(exp, col, extra, methods, specs, name, xlabel, **kw):
        q = pd.concat([d[d.experiment == exp], extra[extra.method.isin(methods)]])
        q = agg(q, ["method", col])
        q.to_csv(RES / f"summary_{exp}.csv", index=False)
        panels(q, col, specs, methods, name, xlabel, **kw)

    k1 = at50[at50.method.isin(["SER+naive", "SER+backoff"])].copy()
    k1["method"] = k1.method.str.replace("SER+", "SER+split+", regex=False)
    sweep("buckets", "buckets", pd.concat([k1, at50[at50.buckets == 10]]),
          ["SER+split+naive", "SER+split+backoff"], [thr, ab, p95],
          "fig3_buckets", "Buckets per hot product (K)", xlog=True)
    sweep("backoff", "backoff_base_ms", at50, ["SER+backoff", "SER+split+backoff"],
          [thr, ab, p95], "fig4_backoff", "Backoff base (ms)", xlog=True)
    sweep("skew", "hot_fraction", at50, mit, [thr, ab, p95], "fig5_skew",
          "Share of requests on 5 hot products", ncol=5)
    sweep("think", "think_ms", at50, mit + ["RC-lock"], [thr, ab, p95],
          "fig6_think", "Delay between read and write (ms)", ncol=6)
    agg(d[d.experiment.isin(["rr", "rc_split"])], ["method"]).to_csv(
        RES / "summary_rr_rcsplit.csv", index=False)

    f = agg(d[d.experiment == "flash"], ["method", "batch"])
    f.to_csv(RES / "summary_flash.csv", index=False)

    # Planned contrasts, paired by block, Holm-corrected as one family.
    rows = []
    for t in (10, 50, 100):
        for a, b in [("RR", "RC"), ("SER", "RC"), ("SER", "RR"),
                     ("SER+backoff", "SER+naive"),
                     ("SER+split+naive", "SER+naive"),
                     ("SER+split+backoff", "SER+naive"),
                     ("SER+split+backoff", "SER+backoff"),
                     ("SER+split+backoff", "SER+split+naive"),
                     ("SER+split+backoff", "RC"),
                     ("SER+split+backoff", "RC-atomic")]:
            rows.append(paired_ratio(main_d, a, b, threads=t))
    c = pd.DataFrame(rows)
    c["p_holm"] = holm(c.p)
    c.to_csv(RES / "contrasts.csv", index=False)

    if (RES / "pgbench.csv").exists():
        pg = pd.read_csv(RES / "pgbench.csv")
        order = list(dict.fromkeys(pg.method))
        fig, axes = plt.subplots(1, 2, figsize=(7.16, 2.3), constrained_layout=True)
        for ax, (y, title) in zip(axes, [("throughput", "Committed tx/s, 50 clients"),
                                         ("abort_rate", "Aborted attempts (%), 50 clients")]):
            xs = np.arange(len(order))
            for off, src, lab, col in [(-.2, at50, "Python testbed", "#257de0"),
                                       (.2, pg, "pgbench", "#f47230")]:
                g = src.groupby("method")[y]
                ax.bar(xs + off, g.mean()[order], 0.37, color=col, label=lab,
                       yerr=g.agg(ci95)[order],
                       error_kw=dict(lw=0.8, ecolor=INK, capsize=2))
            ax.set_xticks(xs, [o.replace("SER+split+", "SER+split\n+") for o in order],
                          fontsize=6.5)
            ax.grid(axis="x", visible=False)
            ax.set_title(title, loc="left")
        save(fig, "fig7_pgbench", axes[0])
        pg.groupby("method", sort=False)[["throughput", "abort_rate", "lost_updates"]] \
            .agg(["mean", ci95]).to_csv(RES / "summary_pgbench.csv")

    with pd.option_context("display.width", 220, "display.max_columns", 30,
                           "display.max_rows", 200, "display.precision", 2):
        show = ["n", "throughput", "throughput_ci", "abort_rate", "rw_share",
                "failed_pct", "attempts_per_commit", "lat_mean", "lat_p95",
                "lat_p99", "lost_pct", "client_cpu_max"]
        print(s[["method", "threads"] + show].to_string())
        for name in ("buckets", "backoff", "skew", "think", "rr_rcsplit"):
            q = pd.read_csv(RES / f"summary_{name}.csv")
            print(f"\n== {name}")
            print(q[[q.columns[0], q.columns[1]] + show[1:9] + ["lost_pct"]].to_string())
        print("\n== flash")
        print(f[["method", "batch", "n", "orders", "oversold", "oversold_ci",
                 "failed_pct", "duration_s", "abort_rate", "lat_p95"]].to_string())
        print("\n== contrasts")
        print(c.to_string())
        for name in ("summary_pgbench.csv", "read_cost.csv"):
            if (RES / name).exists():
                print(f"\n== {name}")
                q = pd.read_csv(RES / name)
                print(q.groupby("buckets").read_us.agg(["mean", ci95])
                      if "read_us" in q else q.to_string())


if __name__ == "__main__":
    main()
