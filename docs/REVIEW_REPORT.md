# Project report for external review

Project: *Evaluating and Mitigating Isolation-Level Contention in PostgreSQL*.
Version 2, after the pre-paper audit. The list of corrections is in
[PRE_PAPER_AUDIT.md](../PRE_PAPER_AUDIT.md), and the verified references are in
[RELATED_WORK_NOTES.md](RELATED_WORK_NOTES.md).

RC, RR and SER stand for PostgreSQL's READ COMMITTED, REPEATABLE READ and
SERIALIZABLE isolation levels. SER is implemented with Serializable Snapshot
Isolation (SSI).

## 1. Research questions and short answers

| # | Question | Answer |
|---|---|---|
| RQ1 | How do RC, RR and SER differ in throughput, latency and abort rate under skewed contention? | RC never aborts, but 41 to 69% of its read-modify-write orders lose their stock decrement. RR and SER lose none, and abort 43 to 61% of attempts. Both commit less than RC; at 100 clients this is significant with both generators. **Whether SER is faster or slower than RR depends on the client program** (Section 4.3). |
| RQ2 | To what extent do client retries help under SER? | Any retry lets every request finish. On an unsplit hot row, backoff cuts the abort rate from 72 to 46% and P95 latency from 140 to 51 ms at 50 clients, compared with naive retry. Its throughput gain there (1.44x, CI 1.21 to 1.73) is not significant after correction (p = 0.079). |
| RQ3 (revised) | To what extent does hot-row splitting improve Serializable throughput, and does adding backoff provide further measurable benefits? | Splitting with K=10 commits 2.84x as much as naive retry at 50 clients (CI 2.43 to 3.31) and 2.69x at 100 (CI 2.58 to 2.82). Adding backoff to splitting gives no measurable throughput gain (1.03x at 50 clients, CI 0.86 to 1.23; 0.94x at 100, CI 0.88 to 1.00). |

RQ3 was reworded after the data were seen. The proposal asked about the combination of
splitting and backoff; the data show that the two parts must be judged separately. The
combination itself reaches 2.92x naive retry at 50 clients (CI 2.63 to 3.24).

## 2. Workload

Tables: `products` (10,000 rows), `inventory(product_id, bucket_id, stock)` and
`orders`. An unsplit product has one inventory row; a split hot product has K rows that
share the same total stock. All methods use the same schema and code path, so only K
differs.

One purchase: read the stock of one row, compute `stock - 1` in the client, write the
value back, insert an order, commit. This read-modify-write form is common in
application code, and it is what exposes RC to lost updates. Two correct RC variants
are also measured: a conditional atomic `UPDATE` (RC-atomic) and `SELECT ... FOR UPDATE`
(RC-lock).

With splitting, the client picks a random bucket. If it is empty, it reads the other
buckets, and reports "sold out" only when all are empty. A retry draws a new bucket.

80% of requests go to 5 hot products. Right after loading, these sit on different index
leaf pages and different heap pages. This was checked with `pageinspect` for K = 1, 10
and 50 (`results/index_layout.csv`). Buckets of the *same* product do share pages, and
updated row versions can move to other heap pages during a run.

## 3. Method

| Item | Choice |
|---|---|
| Hardware | Intel i7-1165G7, 4 cores / 8 threads, 16 GB RAM, NVMe SSD, on AC power |
| Software | Windows 11, PostgreSQL 16.16, Python 3.12.3, psycopg2 2.9.13 |
| Durability | `fsync` and `synchronous_commit` on |
| Clients | closed loop, no pause, one persistent connection each; `ThreadPoolExecutor` threads over 4 processes |
| One run | fresh data, 1.5 s warm-up, 6 s measured |
| Repetitions | 5 per configuration; 10 for the finite-stock test |
| Order | randomized complete blocks |
| Backoff | full jitter, uniform in [0, min(320, 5 x 2^(i-1))] ms after abort i |
| Retries | until commit (limit 100,000, never reached; maximum seen 440) |
| Statistics | means with 95% t intervals; ratios paired by block on the log scale; Holm correction over 30 planned contrasts. Post-hoc contrasts form a separate, labelled family of 35. |

**Metrics.** *Throughput*: committed purchases per second. *Abort rate*: aborted
attempts / all attempts; it differs from the share of failed requests. *Lost updates*:
orders minus the stock really deducted, from a full audit after each run.

**Latency needs care.** It is measured for committed requests, from the first attempt to
the commit, and includes retries and backoff waits. Two groups result:

- *With retry, and for RC*: every request finishes, so the numbers describe all requests.
- *RR, SER and SER+split without retry*: aborted requests never finish and are missing.
  The numbers describe only the survivors, which are the lucky, fast ones.

Latencies must not be compared across the two groups. The latency of single attempts was
not recorded.

**Integrity.** After each of the 735 runs, the rows in `orders` equalled the commits
acknowledged to the clients (19.6 million orders). Every method except RC
read-modify-write had zero lost updates, zero oversold units and no negative stock.

## 4. Results

### 4.1 Which level stops which anomaly (deterministic schedules)

| Anomaly | RC | RR | SER |
|---|---|---|---|
| Lost update | occurs | prevented | prevented |
| Non-repeatable read | occurs | prevented | prevented |
| Write skew | occurs | **occurs** | prevented |

Write skew is the reason to choose SER over RR. The purchase transaction has none.

### 4.2 Main grid

Throughput in committed tx/s:

| Method | 10 | 25 | 50 | 75 | 100 clients |
|---|---:|---:|---:|---:|---:|
| RC | 5,949 | 6,296 | 5,380 | 5,350 | 4,836 |
| RR | 4,173 | 3,351 | 3,072 | 3,103 | 3,066 |
| SER | 4,083 | 3,200 | 3,530 | 3,553 | 3,527 |
| SER+naive | 3,447 | 2,236 | 2,167 | 2,371 | 2,456 |
| SER+backoff | 3,194 | 3,277 | 3,153 | 3,036 | 2,753 |
| SER+split | 6,134 | 6,431 | 6,283 | 6,424 | 6,235 |
| SER+split+naive | 6,412 | 6,532 | 6,176 | 6,424 | 6,612 |
| SER+split+backoff | 5,103 | 6,121 | 6,311 | 6,345 | 6,230 |
| RC-atomic | 7,126 | 8,199 | 6,861 | 6,363 | 5,044 |
| RC-lock | 5,730 | 5,710 | 4,871 | 5,137 | 4,199 |

Aborted attempts (%):

| Method | 10 | 25 | 50 | 75 | 100 clients |
|---|---:|---:|---:|---:|---:|
| RR | 42.9 | 56.7 | 61.1 | 61.2 | 61.1 |
| SER | 43.1 | 56.5 | 56.0 | 54.0 | 54.1 |
| SER+naive | 54.5 | 72.5 | 71.8 | 70.7 | 69.4 |
| SER+backoff | 24.7 | 37.0 | 46.3 | 51.9 | 56.3 |
| SER+split+naive | 8.6 | 16.3 | 15.5 | 15.8 | 16.0 |
| SER+split+backoff | 7.3 | 14.9 | 16.2 | 15.9 | 16.2 |

Request latency in ms, **methods where every request finishes**:

| Method | Mean, 10 | 50 | 100 | P95, 10 | 50 | 100 | P99, 100 |
|---|---:|---:|---:|---:|---:|---:|---:|
| RC | 1.8 | 10.2 | 20.1 | 3.4 | 40.0 | 46.7 | 457 |
| SER+naive | 2.9 | 23.2 | 40.6 | 9.3 | 139.6 | 312.7 | 573 |
| SER+backoff | 3.1 | 16.2 | 36.3 | 10.8 | 51.2 | 147.0 | 770 |
| SER+split+naive | 1.6 | 8.2 | 15.1 | 2.7 | 15.7 | 23.6 | 368 |
| SER+split+backoff | 2.0 | 7.9 | 15.9 | 5.7 | 21.1 | 45.3 | 355 |
| RC-atomic | 1.4 | 7.3 | 21.3 | 2.9 | 26.8 | 94.8 | 221 |
| RC-lock | 1.7 | 10.4 | 24.2 | 3.7 | 39.1 | 93.2 | 357 |

Request latency in ms, **survivors only** (do not compare with the table above):

| Method | Never completed, 100 | Mean, 10 | 50 | 100 | P95, 10 | 50 | 100 | P99, 100 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| RR | 61% | 1.4 | 3.8 | 4.1 | 1.9 | 7.6 | 9.1 | 18 |
| SER | 54% | 1.4 | 5.9 | 12.4 | 1.9 | 6.9 | 7.5 | 327 |
| SER+split | 16% | 1.5 | 6.1 | 11.9 | 2.0 | 8.0 | 28.1 | 280 |

All client counts with intervals: `results/latency_summary.csv`.

**Effect of backoff.** On an unsplit row, backoff lowers the abort rate at every client
count and lowers P95 from 25 clients up (post-hoc, all corrected p ≤ 0.011). On top of
splitting it lowers the abort rate slightly at 10 and 25 clients, and it *raises* P95 at
10 clients from 2.7 to 5.7 ms (corrected p = 0.025). No benefit was measured from 50
clients up.

**Cause of the aborts.** In the SER runs of the grid, 99.5% of aborts were row write
conflicts and 0.5% were SSI read/write dependency failures. This explains why splitting
the row works: it removes write conflicts. It does **not** mean that SSI is free; see 4.3.

### 4.3 SER against RR at 100 clients

The grid showed SER 1.15x *faster* than RR at 100 clients (CI 1.09 to 1.21, Holm
p = 0.039), in all 5 pairs. This was unexpected, so it was tested again with 10 new
blocks of 30 s runs, using both load generators in the same blocks:

| Generator | RR tx/s | SER tx/s | SER / RR (95% CI) | Blocks with SER faster | RR abort % | SER abort % |
|---|---:|---:|---|---:|---:|---:|
| Python testbed | 3,076 | 3,540 | **1.15** (1.10 to 1.21) | 10 of 10 | 60.2 | 53.6 |
| pgbench | 3,128 | 2,603 | **0.83** (0.81 to 0.85) | 0 of 10 | 65.3 | 63.7 |

Both effects are repeatable, and they point in opposite directions. The result is
therefore real for each client, but it is **not** a general property of the two
isolation levels.

Sampling `pg_stat_activity` shows where the two differ (mean sessions out of 100, 3 runs):

| Waiting on | Python RR | Python SER | pgbench RR | pgbench SER |
|---|---:|---:|---:|---:|
| Row (tuple) lock | 55 | 4 | 49 | 24 |
| Buffer content | 1 | 5 | 1 | 33 |
| `SerializableFinishedList` (SSI internal) | 0 | **60** | 0 | 1 |

With the Python client, 60%
of the sessions queue on an internal SSI lock. They are then not competing for the hot
rows, so fewer attempts conflict and more commit. The price is a long tail: P99 is
341 ms under SER and 19 ms under RR. The queue acts as accidental admission control. With
pgbench the queue does not form, and the bookkeeping cost of SSI shows as lower
throughput.

Why the queue forms only with the Python client was not determined. One hypothesis is
that Python threads pause longer inside transactions, so finished transactions stay on
the SSI list for longer. This was not tested.

![SER and RR at 100 clients](../figures/fig8_ser_vs_rr_100.png)

### 4.4 Independent check with pgbench

At 50 clients (5 runs of 6 s):

| Method | Python tx/s | pgbench tx/s | Python abort % | pgbench abort % |
|---|---:|---:|---:|---:|
| RC | 5,380 | 6,135 | 0 | 0 |
| RR | 3,072 | 3,380 | 61.1 | 64.5 |
| SER | 3,530 | 3,038 | 56.0 | 63.7 |
| SER+naive | 2,167 | 1,763 | 71.8 | 79.3 |
| SER+split | 6,283 | 6,929 | 14.8 | 25.3 |
| SER+split+naive | 6,176 | 6,156 | 15.5 | 30.5 |

At 100 clients, pgbench gives SER/RC = 0.53 (CI 0.52 to 0.55) and RR/RC = 0.64 (CI 0.61
to 0.67). The main result was also checked there (5 runs of 30 s):

| Method, 100 clients | Python tx/s | pgbench tx/s | Python abort % | pgbench abort % |
|---|---:|---:|---:|---:|
| SER+naive | 2,456 | 1,315 | 69.4 | 80.5 |
| SER+split+naive | 6,612 | 4,458 | 16.0 | **45.8** |
| Ratio (95% CI) | 2.69 (2.58 to 2.82) | 3.39 (3.13 to 3.67) | | |

So the gain from splitting over naive retry holds with both generators. The abort rate
does not transfer: with pgbench it grows from 30 to 46% between 50 and 100 clients, while
it stays at 16% in the testbed. Two likely reasons are that a pgbench retry keeps its bucket
while the testbed draws a new one, and that the SSI queue of Section 4.3 limits the
competition in the testbed. With pgbench, split SER is also slightly below RC at 100 clients
(4,458 against 4,886 tx/s, measured in separate sessions), while the testbed shows it above.
Splitting should therefore be described as bringing SER *close to* RC, not past it.
pgbench cannot wait between retries, so **backoff has no independent check**.

### 4.5 Sensitivity (50 clients)

- **Buckets.** With backoff, K = 1, 2, 5, 10, 20, 50 gives 3,153 / 4,160 / 5,427 / 6,311 /
  7,014 / 7,535 tx/s and 46 / 42 / 28 / 16 / 9 / 4% aborts. Returns diminish, and the abort
  rate does not reach zero.
- **Backoff base.** From 1 to 50 ms, aborts fall from 56 to 25% without splitting, but
  throughput stays between 2,753 and 3,368 tx/s and P95 grows from 47 to 83 ms.
- **Skew.** With no hot products all methods commit roughly 6,700 to 8,000 tx/s. At 95%
  hot, naive retry drops to 1,902 and split+backoff holds 6,002.
- **Delay inside the transaction.** At 5 ms: naive 718, backoff 735, RC-lock 870,
  split+backoff 3,565 tx/s.

### 4.6 Finite stock (5 hot products x 100 units, 50 clients, 2,000 requests)

| Method | Oversold units | Requests aborted for good | Time to finish |
|---|---:|---:|---:|
| RC | **1,095** (CI ±15) | 0% | 0.37 s |
| RC-atomic | 0 | 0% | 0.22 s |
| SER, no retry | 0 | 64% | 0.26 s |
| SER+naive | 0 | 0% | 0.49 s |
| SER+backoff | 0 | 0% | 0.49 s |
| SER+split+naive | 0 | 0% | 0.33 s |
| SER+split+backoff | 0 | 0% | 0.33 s |

These runs last under 0.5 s, so their times are rough; the oversell counts are exact.

**The last unit.** Deterministic tests let two buyers read the same last unit before
either writes, under RR and SER, for an unsplit product, for a split product, and when the
unit is in another bucket than the one first chosen. In every case one buyer commits, the
other aborts with a row conflict, and its retry reports sold out. A repeated race (20
clients, 5 single units, 60 rounds) never sold a unit twice.

### 4.7 Cost of splitting

Reading the total stock of a hot product took 103 us with K=1 and 112 us with K=50 (single
client, within noise). The real cost is complexity: the total is a `SUM`, and an empty
bucket needs a fallback read.

## 5. Conclusions

1. Hot-row splitting is the main source of the improvement under SER. It commits 2.7 to
   3.5 times as much as naive retry from 50 clients up, with either load generator.
2. Backoff is useful on an unsplit hot row: fewer aborts and a lower P95 than naive retry.
   It has no demonstrated benefit on top of splitting, and can add latency at low load.
3. RC with an atomic `UPDATE` is a strong, correct baseline for a single-row decrement. It
   was faster than or similar to every SER method up to 75 clients, and with K=10 it
   reached 9,876 tx/s at 50 clients, the highest value measured at that load.
4. SER and RR do not have the same throughput, and their order depends on the client.
5. Aborts do not disappear. At 50 clients 16% remain at K=10 and 4% at K=50 in the testbed;
   with pgbench at 100 clients and K=10 it is 46%. Retry code stays necessary. The P99 under SER stays
   above 250 ms at 100 clients even with splitting.

**When to use what**

| Situation | Choice |
|---|---|
| The rule fits in one conditional `UPDATE` of one row | RC with that statement; split the row too if it is very hot |
| The rule spans several rows, or write skew is possible | SER, always with retry on SQLSTATE 40001 |
| SER, hot row, schema cannot change | backoff with jitter, not immediate retry |
| SER, hot row, schema can change, quantity is divisible | splitting, with either retry policy; start near K=10 |
| Quantity is not divisible, or its exact total is read in most transactions | splitting does not fit; not evaluated here |

## 6. Differences from the approved proposal

| Proposal | Done | Reason |
|---|---|---|
| Python 3.11 | Python 3.12.3 | version installed on the machine |
| batches of 500 to 2,000 transactions | 6 s windows in the main tests; the batches are used in the finite-stock test | 2,000 transactions last under 1 s, too short for stable rates |
| one `ThreadPoolExecutor` | the same executor in each of 4 processes | in a pilot, one process hit the Python GIL limit and inflated the abort rates |
| `products.stock` | separate `inventory` table | same schema and code with and without splitting |
| four baselines | plus RC-atomic, RC-lock and pgbench | correct RC alternatives and an independent generator are needed for a fair comparison |
| RQ3 on the combined method | RQ3 separates splitting from backoff | the gain comes from splitting |
| "strict serializability" | "serializable execution" | PostgreSQL does not promise strict serializability |

## 7. Limitations

1. Server and clients share one 4-core laptop. In the 100-client validation the CPU was
   over 99% busy and ran at about 80% of its nominal performance. Ratios matter more than
   absolute values. A 2 s smoke run on a rested machine was 35 to 50% faster than the
   two-hour plan for most methods (RC 80%, naive retry 0%).
2. The client program can change the sign of small differences (4.3). Differences of about
   15% between methods should not be generalized from one generator.
3. Local connections have almost no network delay.
4. Five repetitions give wide intervals for some points. One RC run at 50 clients was much
   slower (2,788 against 5,677 to 6,453 tx/s) and was kept.
5. The workload is TPC-C inspired, not TPC-C: each purchase updates one row, so there are
   no deadlocks and few SSI conflicts. Multi-item orders were not tested.
6. Hot products are known in advance. Detection and online rebalancing are out of scope.
7. In 23 of the 210 finite-stock runs a client process used over 70% of a core.
8. 27 runs overlapped with two manual status checks. They were picked by time, not by
   result, and measured again. The originals are in `results/replaced_runs.csv`;
   new/original throughput averages 1.03.
9. The 50-client pgbench check drew cold products from ids 1 to 1,000 instead of 10,000.
   This affects 20% of its requests. The 100-client checks use all 10,000.
10. The original 735 runs stored abort counts, not messages. See audit issue 2.

## 8. Reproduce

See the README. Numbers come from `results/runs.csv`, `pgbench.csv`, `pgbench_100.csv`,
`pgbench_100_split.csv`, `wait_events_100.csv` and `read_cost.csv` through
`python -m isobench.analyze` and `python -m isobench.audit`.
