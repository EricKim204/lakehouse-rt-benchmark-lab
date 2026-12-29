# Liquid clustering on vs off, predictive optimization on: findings

Run `20261223-060737-88a8`, 23 December 2026, one AWS workspace (us-east-1).
Synthetic finance data at sf0.1, not customer data. Claims are tagged `[tested]` (this run), `[docs]` or `[unverified]`. Full tables are in
`results/20261223-060737-88a8/report.md` and the method is in `README.md`.

## Short answer

`[tested]` At this data size (tables of 0.1–3.4 GB), switching clustering off barely changed how
fast a single query came back. It did change how much work each query did. Unclustered
tables made every customer query read every file. Under a 16-session burst that cost
about 1.7× the compute on RT and about 3× on Serverless SQL, compared with AUTO.
Serverless SQL also completed about 30% fewer requests per second.

`[tested]` Clustering by customer also had a cost. A month-end query across all customers read
about 19× more data once the table was sorted by customer instead of by date.

## What we ran

- **Same rows, three layouts.** Every copy starts in arrival (date) order, and PO is on
  for all three:
  - **off:** `CLUSTER BY NONE`. PO still compacts files.
  - **manual:** `CLUSTER BY (customer_id)`.
  - **AUTO:** `CLUSTER BY AUTO`. After 240 representative queries, PO chose
    `customer_id` for spend and journal and `customer_id, invoice_id` for invoices. It
    left monthly unclustered because the table was too small.
- **Two Small warehouses:** Serverless SQL and Lakehouse//RT.
- **Nine queries:** eight dashboard tiles that filter on one customer, plus a month-close
  query that filters on dates across all customers.
- **Each cell:** caches prewarmed, then 20 keys per query one at a time, then a burst of
  400 requests from 16 sessions. Three repetitions in shuffled order. The client ran as a
  serverless job in the same region.
- **Checks:** 10,602 statements, 0 failures, 0 result-cache hits, and identical answers
  for all 440 keys across every layout and warehouse.

## 1. Data read per query: clustering does what it says

Median per query, from Query History (Serverless SQL shown; RT pruned the same files):

| Query (table) | off | manual | AUTO |
|---|---|---|---|
| Customer ledger (journal, 740M rows) | 67 files, 2,258 MB | 1 file, 39 MB | 1 file, 18 MB |
| Customer spend (spend, 180M) | 13 files, 470 MB | 1 file, 49 MB | 1 file, 18 MB |
| Customer receivables (invoices, 100M) | 11 files, 416 MB | 1 file, 99 MB | 4 files, 157 MB |
| Month-close, all customers (invoices) | **1 file, 39 MB** | 8 files, 735 MB | 14 files, 607 MB |

Without clustering, a customer filter can't skip files, because every file holds some of
every customer. Clustering by customer fixes that, but it scatters each month across all
files, so date-range queries lose the skipping they had in arrival order.

## 2. Single-query latency: small differences at this scale

Median server time per query in ms. Each cell is off / manual / AUTO.

| Query | Serverless SQL | RT |
|---|---|---|
| Customer ledger (journal) | 300 / 284 / 205 | 35 / 79 / 44 |
| Customer spend | 192 / 236 / 158 | 18 / 30 / 22 |
| Customer receivables | 192 / 257 / 302 | 19 / 13 / 17 |
| Invoice lookup by ID | 130 / 212 / 191 | 11 / 18 / 13 |
| Month-close | 150 / 224 / 205 | 29 / 29 / 27 |

RT answered every query in under 80 ms whatever the layout. Even reading all 67 journal
files (about 2 GB, served from cache) took only 35 ms. On Serverless SQL, AUTO was
fastest on the two largest tables. Manual clustering was slower than off on several
queries. Its files were up to 4× larger, and on RT the single-file reads were slower than the
parallel unclustered ones. This run doesn't isolate the cause.

## 3. Under load: clustering mostly saves compute

Burst of 400 mixed requests from 16 sessions. Median of three repetitions.

| Warehouse | Layout | Requests/s | p50 / p95 ms | Task time (s of compute) |
|---|---|---:|---:|---:|
| Serverless SQL | off | 38.7 | 365 / 591 | 247 |
| Serverless SQL | manual | 38.7 | 325 / 977 | 113 |
| Serverless SQL | AUTO | 55.9 | 256 / 407 | 75 |
| RT | off | 191 | 71 / 154 | 86 |
| RT | manual | 169 | 66 / 169 | 51 |
| RT | AUTO | 199 | 60 / 151 | 49 |

- **RT:** throughput and latency were roughly flat across layouts, because our 16
  sessions were the limit, not the warehouse. The unclustered layout used about 1.7×
  the compute for the same 400 answers. That is headroom you lose at higher concurrency
  or with bigger tables.
- **Serverless SQL:** off used about 3.3× AUTO's compute and completed about 30% fewer
  requests per second. The manual layout's first burst had a slow tail (p95 2.7 s) that
  didn't recur, so treat its p95 with care.

Task time is a proxy for compute, not billed DBUs or dollars.

## 4. Write side

Building the tables, as total task time across all four tables:

- **off:** 870 s. Sorting by date, then compaction.
- **manual:** 1,201 s, about 1.4× off, because clustering happens on write. For the
  740M-row journal it was 938 s against 531 s.
- **AUTO:** 676 s of warehouse task time, plus `OPTIMIZE EXTENDED` (78–212 s wall clock
  per table). That ran on managed compute and didn't show up on the warehouse. It should
  appear in `system.storage.predictive_optimization_operations_history`, which hadn't
  caught up at the time of writing.

This was a one-off bulk load. The cost of ongoing appends and incremental PO clustering
wasn't measured.

## What this means if you're deciding on clustering

1. **Check what "off" means on your tables.** `[tested]` On the test workspace a table created
   without `CLUSTER BY` came back with `clusterByAuto=true`, so your tables may already
   be on AUTO. `[docs]` `DESCRIBE DETAIL` shows `clusteringColumns` and `clusterByAuto`, and AUTO
   needs PO ([automatic liquid clustering](https://learn.microsoft.com/en-us/azure/databricks/tables/automatic-liquid-clustering), checked 2026-12-29).
2. **Turning it off doesn't undo the existing layout.** `[docs]` `ALTER TABLE ... CLUSTER BY NONE`
   doesn't rewrite data ([liquid clustering](https://learn.microsoft.com/en-us/azure/databricks/tables/clustering), checked 2026-12-29). New writes aren't clustered, so pruning decays over time as
   data arrives. Our "off" result is that end state.
3. **Keep AUTO unless a measured query pattern argues otherwise.** It matched or beat
   manual clustering, cut compute the most, and avoided picking keys for a table too
   small to benefit.
4. **Pick keys to match the predicates that matter.** If month-end or date-range reports
   matter as much as per-customer lookups, `[unverified]` test multi-key clustering, for example
   `(customer_id, invoice_date)`, against your own query history.
5. **The gap grows with table size.** `[tested]` in
   [study 2](../02-layout-ladder/FINDINGS.md), which repeats the question at 1, 10 and 100 GB.

## Open questions (not tested)

- Tables above 3.4 GB in this study. Study 2 goes to about 100 GB.
- Cold caches, freshly written data, or streaming appends.
- Billed DBUs and dollars.
- Concurrency above 16 sessions.
- Whether Serverless SQL scaled out during bursts.
- Multi-key clustering, and RT with bigger sizes or more clusters.
