# Related work: verified references and corrected statements

Bibliographic data come from the Crossref publisher records. Claims were checked
against the official PVLDB PDFs (arXiv preprint for Brook-2PL). The proposal has
already been submitted, so it is not edited here; the paper must use this version.

## References (IEEE style)

[1] F. Habibi, J. Fang, T. Lorido-Botran, and F. Nawab, "Brook-2PL: Tolerating high
contention workloads with a deadlock-free two-phase locking protocol," *Proc. ACM
Manag. Data*, vol. 3, no. 6, pp. 1–27, Dec. 2025, doi: 10.1145/3769767.

[2] Q. Zhuang, W. Lu, S. Liu, Y. Chen, X. Shi, Z. Zhao, Y. Sun, A. Pan, and X. Du,
"TxnSails: Achieving serializable transaction scheduling with self-adaptive
isolation level selection," *Proc. VLDB Endow.*, vol. 18, no. 11, pp. 4227–4240,
Jul. 2025, doi: 10.14778/3749646.3749689.

[3] B. Vandevoort, A. Fekete, B. Ketsman, F. Neven, and S. Vansummeren, "Using read
promotion and mixed isolation levels for performant yet serializable execution of
transaction programs," *Proc. VLDB Endow.*, vol. 18, no. 9, pp. 2846–2858, May 2025,
doi: 10.14778/3746405.3746412.

[4] Q. Zhang, Y. Xiang, J. Wei, Y. Yang, Y. Li, X. Gong, and W. Liu,
"Rebirth-Retire: A concurrency control protocol adaptable to different levels of
contention," *Proc. VLDB Endow.*, vol. 18, no. 9, pp. 3162–3174, May 2025,
doi: 10.14778/3746405.3746435.

[5] A. Cheng, A. Kabcenell, J. Chan, X. Shi, P. Bailis, N. Crooks, and I. Stoica,
"Towards optimal transaction scheduling," *Proc. VLDB Endow.*, vol. 17, no. 11,
pp. 2694–2707, Jul. 2024, doi: 10.14778/3681954.3681956.

| Ref. | Compared with the proposal |
|---|---|
| [1] | **Corrected.** Published Dec. 2025, pp. 1–27. The proposal had 2026 and pp. 1–26. The year 2026 belongs to the SIGMOD conference that presents it, not to the journal issue. |
| [2]–[5] | Authors, title, volume, issue, pages, year and DOI match. |

## What each paper does, and how this project differs

| Ref. | Approach | Where it acts | Difference from this project |
|---|---|---|---|
| [1] | Static analysis (SLW-Graph) fixes the lock order; partial transaction chopping releases locks early | 2PL concurrency control | Targets locking engines; PostgreSQL SERIALIZABLE uses SSI |
| [2] | Picks the isolation level at run time and validates across levels | middle tier between application and DBMS; no kernel change | Needs an extra tier; here only the client retry code and the schema change |
| [3] | Finds the lowest isolation level per transaction template that stays serializable, with read promotion | offline analysis of transaction templates | Reduces the cost of isolation; does not spread writes to one hot row |
| [4] | Adapts conflict handling to the contention level | engine, implemented in the DBx1000 prototype | Not available in PostgreSQL |
| [5] | Orders transactions to shorten the makespan (SMF) | scheduler in R-SMF, a modified RocksDB | Changes the order of conflicting transactions; splitting removes part of the conflicts |

## Statements in the proposal that must not be repeated

1. **Cheng et al. [5].** The proposal says the method "requires upfront centralized
   visibility into transaction hot-key access sets". This is inaccurate. The *offline*
   analysis assumes known accesses. The *online* system, R-SMF, does not: a classifier
   predicts hot-key operations from application hints, and is retrained on recent
   traces. A fair limitation: it needs a scheduler inside the storage system, and its
   accuracy depends on the quality of the hints.
2. **"Strict serializability".** PostgreSQL SERIALIZABLE provides serializable
   execution through Serializable Snapshot Isolation (SSI). Strict serializability also
   requires the serial order to respect real time, which PostgreSQL does not promise.
   Write "serializable execution" or "serializability guarantees".
3. **"Limited empirical work evaluates..."** Five papers do not prove this. Write "the
   reviewed studies do not evaluate..." unless a wider search supports more.

## Research gap, corrected

> The reviewed studies reduce contention by changing the locking protocol [1] or the
> engine's conflict handling [4], by selecting isolation levels in a middle tier [2] or
> from transaction templates [3], or by ordering transactions with predicted hot-key
> accesses [5]. They do not evaluate what an application team can do on an unmodified
> PostgreSQL server using only its schema and its retry code. This work measures that
> case. It separates the effect of hot-row splitting from that of client backoff under
> PostgreSQL SERIALIZABLE isolation, and compares both with correct Read Committed
> alternatives.
