# Evaluating and Mitigating Isolation-Level Contention in PostgreSQL

A benchmark of PostgreSQL 16 under flash-sale contention: many clients buy the
same few products at once. It measures what Read Committed (RC), Repeatable
Read (RR) and Serializable (SER) cost and protect, and how far three
client/schema techniques recover Serializable performance without touching the
database engine: naive retry, exponential backoff with jitter, and hot-row
splitting.

Course project, Advanced Database Management (CS717), AASTMT.

## Main results (50 clients, 80% of requests on 5 hot products)

| Method | Committed tx/s | Aborted attempts | Requests that fail | Mean latency | P95 latency | Lost updates |
|---|---:|---:|---:|---:|---:|---:|
| RC, read-modify-write | 5,380 | 0% | 0% | 10 ms | 40 ms | **65% of orders** |
| RR, no retry | 3,072 | 61% | 61% | 4 ms* | 8 ms* | 0 |
| SER, no retry | 3,530 | 56% | 56% | 6 ms* | 7 ms* | 0 |
| SER + naive retry | 2,167 | 72% | 0% | 23 ms | 140 ms | 0 |
| SER + backoff | 3,153 | 46% | 0% | 16 ms | 51 ms | 0 |
| SER + split (K=10) + naive retry | 6,176 | 16% | 0% | 8 ms | 16 ms | 0 |
| **SER + split (K=10) + backoff** | **6,311** | **16%** | **0%** | **8 ms** | **21 ms** | **0** |
| RC, atomic `UPDATE` | 6,861 | 0% | 0% | 7 ms | 27 ms | 0 |

Means of 5 runs. *Only the requests that survived; more than half were rejected, so these
latencies cannot be compared with the others.

- Splitting does the work: 2.8x the throughput of naive retry (95% CI 2.4 to 3.3). `pgbench`
  confirms the gain at 50 and 100 clients, but with more aborts left (46% at 100 clients).
- Backoff helps when the row is not split: fewer aborts and lower P95. On top of splitting it
  shows no measurable throughput gain.
- SER is faster than RR with the Python client and slower with `pgbench`. This difference
  belongs to the client, not to the isolation levels.
- When one atomic `UPDATE` can express the logic, RC is enough and simpler.

![Mitigation results](figures/fig2_mitigation.png)

The full discussion, with limitations, is in [docs/REVIEW_REPORT.md](docs/REVIEW_REPORT.md).
Corrections made before writing the paper are in [PRE_PAPER_AUDIT.md](PRE_PAPER_AUDIT.md).

## Layout

| Path | Content |
|---|---|
| `isobench/db.py` | schema, data loading, integrity audit |
| `isobench/txn.py` | purchase transaction, abort classification, retry policies |
| `isobench/runner.py` | closed-loop load generator and metrics |
| `isobench/anomalies.py` | deterministic lost update, non-repeatable read, write skew |
| `isobench/experiments.py` | experiment plan (735 runs, resumable) |
| `isobench/crosscheck.py` | repeat of the key cases with `pgbench` |
| `isobench/validate100.py` | 100-client check with `pgbench` and the testbed, wait events |
| `isobench/analyze.py` | tables and figures |
| `isobench/audit.py` | latency tables, post-hoc contrasts, index layout |
| `tests/` | 38 tests against a live server |
| `results/` | raw runs and summaries |
| `figures/` | figures as PDF and PNG |

## Setup (Windows)

1. PostgreSQL 16: either the normal installer, or the portable ZIP from
   [EnterpriseDB](https://www.enterprisedb.com/download-postgresql-binaries).
2. `pip install -r requirements.txt` (Python 3.11 or newer).
3. Create an empty database: `createdb isobench`.
4. Point the code to the server with `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`
   and `PGDATABASE`. Defaults: `127.0.0.1`, `55432`, `postgres`, empty, `isobench`.

The measured server used the PostgreSQL defaults except `shared_buffers=512MB`,
`max_wal_size=4GB`, `max_connections=200`, and `lc_messages=C`. The last one is
required, because the abort classifier reads English error messages.

**The benchmark drops and recreates `products`, `inventory` and `orders` in the
target database.** Use a database made for it.

## Run

```powershell
python -m pytest -q                      # 1 min
python -m isobench.anomalies             # which level stops which anomaly
python -m isobench.experiments --quick   # 1 min smoke run
python -m isobench.experiments           # full plan, about 2 h, resumable
python -m isobench.crosscheck            # pgbench, set PGBENCH to its path
python -m isobench.validate100           # 100 clients, 35 min, Windows only
python -m isobench.validate100 --split   # splitting at 100 clients, 7 min
python -m isobench.analyze               # tables and figures
python -m isobench.audit                 # audit tables, needs pageinspect
```

`isobench.experiments` skips runs that are already in `results/runs.csv`. Move
that file away to measure everything again. `scripts/run_all.ps1` does all steps
for a portable setup.

## AI assistance

The code, experiments and documentation were produced with the help of Claude
(Anthropic). Gemini was used earlier to brainstorm the topic.
