# Project report for external review

Project: *Evaluating and Mitigating Isolation-Level Contention in PostgreSQL*.
This report is self-contained, so that a reviewer (human or AI) can check the
design, the numbers and the conclusions. Questions for the reviewer are in
Section 9.

## 1. Research questions and short answers

| # | Question | Answer |
|---|---|---|
| RQ1 | How do RC, RR and SER differ under skewed contention? | RC never aborts, but 41 to 69% of its orders lose their stock decrement. RR and SER lose none and abort 43 to 61% of attempts. At 100 clients SER commits 0.73x the RC throughput (95% CI 0.67 to 0.80). |
| RQ2 | How much do client retries help under SER? | Any retry lets every request finish. Naive retry is expensive: 72% of attempts abort at 50 clients, P95 is 140 ms. Backoff cuts this to 46% and 51 ms. Its throughput gain (1.44x at 50 clients, CI 1.21 to 1.73) does not survive the multiple-test correction (p = 0.079). |
| RQ3 | Does hot-row splitting with backoff restore throughput? | Yes. 2.92x naive retry at 50 clients (CI 2.63 to 3.24) and 2.54x at 100 (CI 2.40 to 2.68), with zero lost updates. The gain comes from splitting; backoff on top of it shows no measurable benefit. |

## 2. Workload

Tables: `products` (10,000 rows), `inventory(product_id, bucket_id, stock)` and
`orders`. An unsplit product has one inventory row; a split hot product has K
rows that share the same total stock. All methods use the same schema and code
path, so only K differs.

One purchase: read the stock of one row, compute `stock - 1` in the client, write
the value back, insert an order, commit. This read-modify-write form is what an
ORM typically issues, and it is what exposes RC to lost updates. Two correct RC
variants are also measured: a conditional atomic `UPDATE`, and `SELECT ... FOR
UPDATE`.

With splitting, the client picks a random bucket. If it is empty, it reads the
other buckets of the product, and only reports "sold out" when all are empty. A
retry draws a new bucket.

80% of requests go to 5 hot products. Their ids are spread over the key space, so
that different hot products do not share an index page by construction.

## 3. Method

| Item | Choice |
|---|---|
| Hardware | Intel i7-1165G7, 4 cores / 8 threads, 16 GB RAM, NVMe SSD, on AC power |
| Software | Windows 11, PostgreSQL 16.16, Python 3.12.3, psycopg2 2.9.13 |
| Durability | `fsync` and `synchronous_commit` on |
| Clients | closed loop, no pause between requests, one persistent connection each; `ThreadPoolExecutor` threads over 4 processes |
| One run | fresh data, 1.5 s warm-up, 6 s measured |
| Repetitions | 5 per configuration; 10 for the finite-stock test |
| Order | randomized complete blocks: each repetition runs all configurations in a new random order |
| Backoff | full jitter, uniform in [0, min(320, 5 x 2^(i-1))] ms after abort i |
| Retries | until commit (limit 100,000, never reached; maximum seen 440) |
| Statistics | means with 95% t intervals; ratios paired by block on the log scale; Holm correction over 30 planned contrasts |

Metrics. *Throughput*: committed purchases per second. *Abort rate*: aborted
attempts / all attempts, which is not the same as failed requests. *Latency*: from
the first attempt to the commit, including retries and waits. *Lost updates*:
orders minus the stock that was really deducted, from a full audit after each run.

**Integrity checks.** After every run, the number of rows in `orders` was compared
with the commits acknowledged to the clients. They matched in all 735 runs
(19.6 million orders). Every method except RC read-modify-write had zero lost
updates and zero oversold units in every run.

## 4. Results

### 4.1 Which level stops which anomaly (deterministic schedules)

| Anomaly | RC | RR | SER |
|---|---|---|---|
| Lost update | occurs | prevented | prevented |
| Non-repeatable read | occurs | prevented | prevented |
| Write skew | occurs | **occurs** | prevented |

Write skew is the reason to prefer SER over RR. The purchase transaction has no
write skew, so in the load test RR and SER behave alike.

### 4.2 Load test, main grid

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

Aborted attempts (%) and P95 latency (ms):

| Method | Abort, 10 | 50 | 100 | P95, 10 | 50 | 100 |
|---|---:|---:|---:|---:|---:|---:|
| RR | 42.9 | 61.1 | 61.1 | 1.9* | 7.6* | 9.2* |
| SER | 43.1 | 56.0 | 54.1 | 1.9* | 6.9* | 7.5* |
| SER+naive | 54.5 | 71.8 | 69.4 | 9.3 | 139.6 | 312.7 |
| SER+backoff | 24.7 | 46.3 | 56.3 | 10.8 | 51.2 | 147.0 |
| SER+split+naive | 8.6 | 15.5 | 16.0 | 2.7 | 15.7 | 23.6 |
| SER+split+backoff | 7.3 | 16.2 | 16.2 | 5.7 | 21.1 | 45.3 |

*Survivors only: aborted requests are never completed without retry.

**Cause of the aborts.** PostgreSQL reports two causes under the same SQLSTATE
40001. In the SER runs of the main grid, 99.5% were row write conflicts
("concurrent update") and 0.5% came from SSI read/write dependency tracking. On
this workload the cost of Serializable is therefore the first-updater-wins rule
that RR has too, not SSI itself. This explains why splitting the row works.

### 4.3 Sensitivity (50 clients)

- **Buckets.** With backoff, K = 1, 2, 5, 10, 20, 50 gives 3,153 / 4,160 / 5,427 /
  6,311 / 7,014 / 7,535 tx/s and 46 / 42 / 28 / 16 / 9 / 4% aborts. There are
  diminishing returns, and the abort rate does not reach zero.
- **Backoff base.** From 1 to 50 ms, aborts fall from 56 to 25% without splitting,
  but throughput stays between 2,753 and 3,368 tx/s and P95 grows from 47 to 83 ms.
  Fewer aborts did not mean more work done.
- **Skew.** With no hot products all methods commit roughly 6,700 to 8,000 tx/s. At
  95% hot, naive retry drops to 1,902 and split+backoff holds 6,002.
- **Delay inside the transaction** (a stand-in for network round trips or
  application logic). At 5 ms: naive 718, backoff 735, `FOR UPDATE` 870,
  split+backoff 3,565 tx/s. Backoff alone loses its advantage here.

### 4.4 Finite stock (5 hot products x 100 units, 50 clients, 2,000 requests)

| Method | Oversold units | Requests aborted for good | Time to finish |
|---|---:|---:|---:|
| RC | **1,095** (CI ±15) | 0% | 0.37 s |
| RC-atomic | 0 | 0% | 0.22 s |
| SER, no retry | 0 | 64% | 0.26 s |
| SER+naive | 0 | 0% | 0.49 s |
| SER+backoff | 0 | 0% | 0.49 s |
| SER+split+naive | 0 | 0% | 0.33 s |
| SER+split+backoff | 0 | 0% | 0.33 s |

Batches of 500 and 1,000 requests are in `results/summary_flash.csv`. These runs
last under 0.5 s, so their times are rough; the oversell counts are exact.

### 4.5 Independent check with pgbench (50 clients)

pgbench is written in C and ships with PostgreSQL. It gives the same picture:

| Method | Python tx/s | pgbench tx/s | Python abort % | pgbench abort % |
|---|---:|---:|---:|---:|
| RC | 5,380 | 6,135 | 0 | 0 |
| RR | 3,072 | 3,380 | 61.1 | 64.5 |
| SER | 3,530 | 3,038 | 56.0 | 63.7 |
| SER+naive | 2,167 | 1,763 | 71.8 | 79.3 |
| SER+split | 6,283 | 6,929 | 14.8 | 25.3 |
| SER+split+naive | 6,176 | 6,156 | 15.5 | 30.5 |

Split+naive over naive is 2.85x in the Python testbed and 3.49x in pgbench (ratios of means).
The absolute abort rates differ, most of all with splitting. One known difference
is that a pgbench retry keeps the same bucket, while the testbed draws a new one.
The small SER-over-RR advantage in the Python data is reversed in pgbench, so it
should **not** be reported as a finding.

### 4.6 Cost of splitting

Reading the total stock of a hot product took 103 us with K=1 and 112 us with K=50
(single client, within noise). Five products with K=10 add 45 rows. The real cost
is complexity: the total is a `SUM`, and an empty bucket needs a fallback read.

## 5. Findings that contradict the original expectations

The planning notes predicted results that the measurements do not support:

1. **Aborts do not fall to 0%.** They fall to 16% at K=10 and 4% at K=50.
2. **Backoff adds nothing measurable on top of splitting.** The ratio is 1.03 at
   50 clients (CI 0.86 to 1.23) and 0.94 at 100 (CI 0.88 to 1.00).
3. **SER is not clearly worse than RR** on this workload.
4. **RC with an atomic `UPDATE` is hard to beat.** It is correct for a single-row
   decrement, and with K=10 it reached 9,876 tx/s, the highest of all. SER with
   splitting is justified when the rule spans several rows or needs client logic.

## 6. Differences from the approved proposal

| Proposal | Done | Reason |
|---|---|---|
| Python 3.11 | Python 3.12.3 | version installed on the machine |
| 500 to 2,000 transactions per test | 6 s windows for the main tests; the batches are used in the finite-stock test | 2,000 transactions last under 1 s, too short for stable rates |
| one thread pool | same thread pool over 4 processes | in a pilot, one process hit the Python GIL limit and inflated the abort rates |
| `products.stock` | separate `inventory` table | same code path with and without splitting |
| four baselines | plus RC-atomic, RC-lock, pgbench | a reviewer would ask for them |

## 7. Limitations

1. Server and clients share one 4-core laptop, so they compete for CPU. Relative
   results matter more than absolute ones. A 2 s smoke run on a rested machine was
   35 to 50% faster than the two-hour plan for most methods (RC 80%, naive retry 0%).
2. Local connections have almost no network delay. Section 4.3 covers this only in part.
3. Five repetitions give wide intervals for some points. One RC run at 50 clients was
   much slower (2,788 against 5,677 to 6,453 tx/s). It was kept, so RC against the other
   methods at 50 clients is not conclusive; the 100-client data are cleaner.
4. The workload is TPC-C inspired, not TPC-C: each purchase updates one row, so there
   are no deadlocks and little SSI activity. Multi-item orders were not tested.
5. The hot products are known in advance. Detecting them and rebalancing buckets
   online is out of scope.
6. In 23 of the 210 short finite-stock runs a client process used over 70% of a core,
   so the client may have limited their speed.
7. 27 runs overlapped with two manual status checks on the same machine. They were
   picked by their time, not by their result, and measured again. The originals are
   in `results/replaced_runs.csv`; new/original throughput averages 1.03.

## 8. Practical guidance

1. If one conditional `UPDATE` expresses the rule, use RC with that statement.
2. If the rule spans rows, use SER and always retry on SQLSTATE 40001.
3. Do not retry immediately on an unsplit hot row; use backoff with jitter.
4. If one row stays hot, split it. K=10 gave most of the gain here; K=20 to 50 gave more.

## 9. Questions for the reviewer

1. Is any conclusion in Sections 1 and 5 stronger than the data allow?
2. Is the abort-cause classification in `isobench/txn.py` (by message text) sound?
3. Does the bucket fallback keep the "sold out" answer correct under SER?
4. Is comparing no-retry latency with retry latency flagged clearly enough?
5. Which missing experiment would most change the conclusions?

## 10. Reproduce

See the README. All numbers above come from `results/runs.csv`, `results/pgbench.csv`
and `results/read_cost.csv` through `python -m isobench.analyze`; the printed tables
are in `results/report_tables.txt`.
