# Pre-paper audit

Scope: statistics, transaction correctness, latency reporting, terminology,
references and claims. The original 735 runs were not repeated. No original raw file
was changed; SHA-256 hashes taken before the audit match after it.

**Decision: READY TO WRITE THE PAPER**, provided the paper follows Section 4.

## 1. Summary

| # | Severity | Issue | Resolved |
|---|---|---|---|
| 1 | Major | SER/RR difference at 100 clients was not reported; it depends on the load generator | Yes |
| 2 | Major | Unknown serialization errors were counted as SSI conflicts | Yes |
| 3 | Major | "The cost of SER is not SSI itself" was not supported | Yes |
| 4 | Major | Average latency, required by the proposal, was missing from the tables | Yes |
| 5 | Major | Latencies of survivors and of all requests stood side by side | Yes |
| 6 | Major | Competition for the last unit had no deterministic test | Yes |
| 7 | Major | The proposal misstates the limitation of Cheng et al. | Yes, for the paper |
| 8 | Minor | RQ2 and RQ3 wording did not match the evidence | Yes |
| 9 | Minor | Index page claim had no evidence | Yes, confirmed |
| 10 | Minor | Brook-2PL year and pages were wrong | Yes, for the paper |
| 11 | Minor | "Strict serializability" used for PostgreSQL SERIALIZABLE | Yes, for the paper |
| 12 | Minor | 50-client pgbench script used a smaller cold key range | Documented |
| 13 | Minor | Long P99 tail under SER was not reported | Yes |
| 14 | Major | Main splitting result had no independent check at 100 clients; its abort rate does not transfer | Yes |

No critical issue was found.

## 2. Details

### Issue 1 (Major): SER against RR at 100 clients

- **Location:** `results/contrasts.csv`; `docs/REVIEW_REPORT.md`, old Sections 4.1, 4.5 and 5.
- **Calculation:** correct. Paired log ratios reproduce 1.150, CI 1.089 to 1.215,
  p = 0.0020, Holm p = 0.039. The five ratios are 1.09, 1.22, 1.17, 1.17 and 1.11. One pair
  used a run that had been measured again; the other four give the same direction. With
  n = 5, a Wilcoxon test cannot go below p = 0.0625, so the result rests on the t test.
- **Other loads:** 0.98 at 10 clients, 0.95 at 25, 1.15 at 50 (CI 0.99 to 1.34), 1.15 at 75
  (CI 1.07 to 1.23, post-hoc).
- **What the raw data show:** attempts per second are nearly equal (SER/RR 0.975). SER has
  fewer aborts, a lower median latency (1.95 against 2.78 ms) and a far longer tail (P99 327
  against 18 ms). Some sessions stall, and the rest meet less competition.
- **New test:** 10 randomized blocks, 100 clients, 30 s per run, both generators in each
  block (`results/pgbench_100.csv`).

  | Generator | SER / RR throughput | 95% CI | Blocks with SER faster |
  |---|---:|---|---:|
  | Python | 1.150 | 1.095 to 1.208 | 10 of 10 |
  | pgbench | 0.833 | 0.814 to 0.852 | 0 of 10 |

  Programs were still being closed around the start of block 0. Without it the ratios are
  1.164 and 0.825, so the conclusion does not change.
- **Mechanism:** with the Python client, 60 of 100 sessions wait on the internal SSI lock
  `SerializableFinishedList` (58 to 62 in three samples). With pgbench this queue does not
  form (`results/wait_events_100.csv`).
- **Verdict:** repeatable for each client, but not a property of the isolation levels. The
  old report was right not to generalize it, and wrong not to state it.
- **Correction:** report Section 4.3 and Figure 8 present both results.

### Issue 2 (Major): abort classification

- **Location:** `isobench/txn.py`, `abort_cause()`.
- **Evidence:** the old code searched for the word "concurrent" in the message and counted
  everything else as SSI.
- **Correction:** exact match on `diag.sqlstate` and `diag.message_primary`. Anything else is
  `UNKNOWN` and has its own column. New runs also store the original messages with their
  reason codes.
- **Effect on the original data:** the original runs did not store messages, so they cannot
  be reclassified directly. The indirect evidence is strong. In the new Python runs every
  one of about 3.07 million aborts matched a known message, with none unknown. RR cannot
  raise SSI errors, and no original RR run has a count in that class.
- **Tests:** real update, delete, SSI and deadlock errors, plus made-up unknown messages.

### Issue 3 (Major): cost of SSI

- **Location:** old report, Section 4.2: "the cost of Serializable is therefore the
  first-updater-wins rule that RR has too, not SSI itself".
- **Evidence against it:** 99.5% of the aborts are row conflicts, but this says nothing about
  the cost of SSI bookkeeping. In pgbench SER commits 17% less than RR at 100 clients with
  almost the same abort rate (63.7 against 65.3%).
- **Correction:** the report separates the *cause of aborts* from the *cost of SSI*.

### Issues 4 and 5 (Major): latency

- **Location:** `isobench/runner.py`, `summarize()`; README and report tables.
- **Evidence:** the calculation is correct for what it measures: committed requests, from the
  first attempt to the commit, including retries and waits. `lat_mean` was recorded but not
  shown. At 100 clients, 54% of SER requests without retry never finish and are missing from
  the distribution.
- **Correction:** `results/latency_summary.csv` lists mean, P50, P95 and P99 for all 50
  configurations with a `population` column. The report has two separate tables and a warning
  against comparing them. Attempt-level latency was not recorded and is not claimed.

### Issue 6 (Major): last unit and splitting

- **Location:** `tests/test_isobench.py`.
- **Review result:** no correctness defect was found.

  | Property | Evidence |
  |---|---|
  | Bucket initialization, total preserved | `test_split_keeps_total_stock`, K = 1, 3, 10, 50 |
  | Random choice and empty-bucket fallback | code review; `test_two_buyers_one_last_unit` with the unit in bucket 7 and the search starting at 0 |
  | Last unit: one buyer commits, the other aborts, its retry says sold out | the same test, 6 cases over RR and SER |
  | Repeated race for single units | `test_last_unit_race_repeated`, 60 rounds |
  | Sold out only when empty; no oversell, no negative stock | `test_scarce_stock_is_sold_exactly_once`, 7 methods |
  | Acknowledged commits = orders = stock deducted | audit after all 735 original runs, except that RC read-modify-write loses updates, as expected |

- **Why "sold out" is correct:** the transaction reads all buckets in one snapshot and must
  commit. Stock only falls in this workload, so once all buckets are empty they stay empty.
  With restocking, this argument would need to be revisited.
- **Test run:** 38 tests pass.

### Issue 7 (Major): Cheng et al. (2024)

- **Location:** submitted proposal, Sections 3.1 and 3.2.
- **Evidence:** Section 4 of the paper: a classifier predicts hot-key accesses from
  application hints. Only the offline analysis assumes known accesses.
- **Correction:** `docs/RELATED_WORK_NOTES.md` has the corrected limitation and gap text.

### Issue 8 (Minor): wording of RQ2 and RQ3

- **Evidence:** the throughput gain of backoff at 50 clients has Holm p = 0.079. Its effects
  on the abort rate and P95 are clear (post-hoc corrected p of 0.0014 and 0.0032). Adding
  backoff to splitting changes throughput by 1.03x (CI 0.86 to 1.23).
- **Correction:** RQ2 separates these effects; RQ3 uses the revised question. The report says
  that RQ3 was reworded after the data were seen.

### Issue 9 (Minor): index pages

- **Location:** `isobench/db.py` comment; report Section 2.
- **Evidence:** `pageinspect` shows every hot product on its own leaf page for K = 1, 10 and
  50, for example leaves 4, 10, 15, 21 and 26 for K = 10 (`results/index_layout.csv`). A test
  now checks this.
- **Qualification:** this holds right after loading. Buckets of one product share pages.

### Issues 10 and 11 (Minor): metadata and terminology

- **Evidence:** Crossref gives Dec. 2025 and pp. 1–27 for Brook-2PL; the proposal has 2026 and
  1–26. The other four references match. "Strict serializability" appears in the proposal
  (RQ3 objective, gap, contributions) and not in the repository documents.
- **Correction:** see `docs/RELATED_WORK_NOTES.md`.

### Issue 12 (Minor): cold key range in the 50-client pgbench script

- **Location:** `isobench/crosscheck.py`.
- **Evidence:** cold products came from ids 1 to 1,000, against 10,000 in the testbed. This
  concerns 20% of requests and makes cold conflicts slightly more likely.
- **Status:** the old result is kept and the difference is listed as a limitation. The new
  100-client runs use the full range.

### Issue 13 (Minor): tail latency

- **Evidence:** at 100 clients the P99 of SER with splitting is 280 to 368 ms, although its P95
  is 24 to 45 ms.
- **Correction:** P99 is in the tables and in the conclusions.

### Issue 14 (Major): splitting at 100 clients with pgbench

- **Why it was added:** issue 1 showed that the generator matters at 100 clients, and the main
  result had been checked only at 50. This run was not requested in the audit brief.
- **Evidence:** `results/pgbench_100_split.csv`, 5 blocks of 30 s. Split+naive commits 3.39x as
  much as naive (CI 3.13 to 3.67; testbed 2.69x). Its abort rate is 46%, against 16% in the
  testbed.
- **Verdict:** the throughput gain is confirmed. The 16% abort rate is specific to the testbed
  and must not be stated as a general result. With pgbench, split SER stays slightly below RC.
- **Correction:** report Section 4.4 and conclusions 1 and 5.

## 3. Differences from the approved proposal

Listed with reasons in Section 6 of `docs/REVIEW_REPORT.md`: Python version, timed windows,
four client processes, separate `inventory` table, additional baselines, the revised RQ3 and
the terminology.

## 4. Conditions for the paper

1. Report the SER/RR result with both generators, as a client-dependent effect.
2. Credit splitting, not the hybrid, for the throughput gain.
3. Never compare survivor latency with all-request latency.
4. Present RC-atomic as a correct, strong baseline.
5. Label post-hoc contrasts as post-hoc.
6. Use the corrected references and gap text.
7. Give the abort rate after splitting for both generators (16% and 46% at 100 clients),
   and say that splitting brings SER close to RC, not past it.

## 5. Unresolved issues

None blocks the paper. All belong in its limitations section.

1. Why the SSI queue forms with the Python client and not with pgbench is unknown.
2. Backoff has no independent check, because pgbench cannot wait between retries.
3. One machine, with clients and server sharing the CPU.
4. Original abort messages were not stored (issue 2).
5. Related work covers five papers. The paper needs a wider search of 2024 to 2026 work.
6. The ACM article number of Brook-2PL was not confirmed; Crossref gives none.

## 6. Files

**Changed:** `isobench/txn.py`, `isobench/runner.py`, `isobench/db.py` (comment),
`isobench/experiments.py` (`--out`, refuses to mix file versions),
`tests/test_isobench.py` (18 to 38 tests), `README.md`, `docs/REVIEW_REPORT.md`.

**New code:** `isobench/validate100.py`, `isobench/audit.py`.

**New results:** `pgbench_100.csv`, `pgbench_100_split.csv`, `wait_events_100.csv`,
`summary_wait_events_100.csv`, `contrasts_100.csv`, `contrasts_posthoc.csv`,
`latency_summary.csv`, `index_layout.csv`.

**Figures:** `fig8_ser_vs_rr_100` is new. Figures 1 to 7 needed no correction.
