# Study 2 findings: clustering at 1, 10 and 100 GB

Measured on 23 December 2026 in one AWS workspace (us-east-1) with synthetic finance data.
It was not run on Azure. Every table below can be rebuilt from the published request logs
with `python report_ladder.py`; no workspace is needed.

## If you have about 100 GB

These compare clustered tables with tables that had predictive optimization's maintenance but no
clustering (`auto` against `po` below).

1. **Clustering mattered most for selective reads of the largest table.** Reading one
   customer's ledger from a 93 GB table took a median of 1,847 ms on Serverless SQL and
   2,021 ms on Lakehouse//RT without clustering. With `CLUSTER BY AUTO` it took 485 ms and
   215 ms. The query went from reading all 2,560 files to a median of 56.
2. **It also helped under load.** In a burst from 16 sessions, clustering raised throughput
   2.4× on Serverless SQL and 3.5× on RT. Against tables with no maintenance at all (`nopo`),
   the gains were 3.1× and 5.1×.
3. **At this size, RT needed clustering to be the faster choice under load.** Without it, RT
   completed 3.3 requests a second and Serverless SQL 3.6. With it, RT completed 11.4 and
   Serverless SQL 8.8.
4. **Some queries got slower.** Invoice lookup and month close were slower with clustering on
   both warehouses. Test the queries you care about before you change a shared table.

Check the size of the table your query scans, not only the total. If your 100 GB is spread
over many tables, the 10 GB results may be closer to your case.

## What was compared

The same rows in three layouts. `nopo` was loaded first. The other two started as deep clones.

| Layout | Meaning |
|---|---|
| `nopo` | Predictive optimization (PO) off, no clustering, files as loaded |
| `po` | PO enabled, `OPTIMIZE` and `ANALYZE` run by hand, no clustering |
| `auto` | PO enabled, `CLUSTER BY AUTO`, sample queries, `OPTIMIZE EXTENDED`, `ANALYZE` |

Each ran on one Small Serverless SQL warehouse and one Small RT warehouse, both fixed at one
cluster. The result cache was off. The client ran as a serverless job in the same region.

| Phase | Samples at 100 GB, per layout and warehouse |
|---|---|
| One request at a time | 20 per query: 10 keys × 2 repetitions |
| Burst | 400 requests: 200 × 2 repetitions, 16 sessions |

**Client and server times.** Unless a table says otherwise, latency is client-side: execute
plus fetch, as the job saw it. Files, bytes, task time and server time come from Query History.
All 10,764 statements were matched there. None failed, none used the result cache, and all
360 query and key pairs returned the same answer on every layout and warehouse.

## 100 GB, one request at a time

Median client ms:

| Query | Serverless `nopo` | Serverless `po` | Serverless `auto` | RT `nopo` | RT `po` | RT `auto` |
|---|---:|---:|---:|---:|---:|---:|
| Gold trend, one customer | 441 | 430 | 586 | 162 | 147 | 139 |
| Gold KPIs, one customer | 320 | 315 | 388 | 81 | 63 | 103 |
| Gold month, all customers | 338 | 407 | 343 | 179 | 127 | 115 |
| Invoice lookup by ID | 215 | 218 | 288 | 66 | 78 | 175 |
| Customer ledger | 1,786 | 1,847 | 485 | 2,643 | 2,021 | 215 |
| Open invoices joined to ledger | 1,728 | 1,599 | 1,501 | 2,229 | 1,779 | 872 |
| Customer 360 join | 1,080 | 709 | 526 | 838 | 816 | 88 |
| Month close join | 485 | 574 | 609 | 353 | 380 | 405 |
| Cost-centre month join | 532 | 601 | 627 | 451 | 363 | 162 |

Median files and GB read per query on Serverless SQL:

| Query | `nopo` | `po` | `auto` |
|---|---:|---:|---:|
| Customer ledger | 2,560 files, 19.05 GB | 2,560 files, 19.05 GB | 56 files, 0.69 GB |
| Customer 360 join | 2,407 files, 8.99 GB | 282 files, 7.10 GB | 21 files, 0.48 GB |
| Open invoices joined to ledger | 2,976 files, 12.70 GB | 851 files, 11.11 GB | 1,691 files, 13.15 GB |
| Invoice lookup by ID | 1 file, under 0.01 GB | 1 file, 0.03 GB | 18 files, 0.09 GB |
| Month close join | 86 files, 0.09 GB | 4 files, 0.08 GB | 82 files, 0.44 GB |

The first two filter directly on `customer_id`, which clustering can use to skip files. The
third reaches the ledger through `source_id`, which isn't a clustering key, so it still reads
most of the table.

## 100 GB, burst from 16 sessions

QPS is 400 requests divided by the combined time of both bursts. Percentiles are shown for
each repetition. Task time and storage reads are totals for both.

| Warehouse | Layout | QPS | p50 ms | p95 ms | Task s | GB from cloud storage |
|---|---|---:|---:|---:|---:|---:|
| Serverless SQL | `nopo` | 2.8 | 1,649 / 1,417 | 28,388 / 31,980 | 3,845 | 0 |
| Serverless SQL | `po` | 3.6 | 1,449 / 1,244 | 19,957 / 24,342 | 2,896 | 4 |
| Serverless SQL | `auto` | 8.8 | 786 / 647 | 6,085 / 5,798 | 1,136 | under 1 |
| RT | `nopo` | 2.2 | 3,167 / 3,093 | 20,024 / 24,304 | 4,960 | 504 |
| RT | `po` | 3.3 | 2,445 / 2,391 | 17,842 / 20,157 | 3,804 | 433 |
| RT | `auto` | 11.4 | 276 / 213 | 7,029 / 7,019 | 1,189 | 15 |

On the unclustered layout, RT kept fetching data from cloud storage while Serverless SQL
served its reads from cache. That fits with the slower RT result, but this test doesn't prove
the cause.

The p95 with clustering is still 6 to 7 seconds. The slow requests are mostly the
open-invoices join, whose median in the RT burst was 6,794 ms on `auto`, 4,420 ms on
`po` and 6,269 ms on `nopo`. Clustering didn't fix this join, which can't use the keys.

RT's higher QPS doesn't mean every query was quicker. In the clustered burst, Serverless SQL had the
lower median on that join (3,569 ms) and on the customer ledger (716 ms, against 1,335 ms on RT).

## How the effect changes with size

Customer ledger, one at a time, median client ms:

| Size | Serverless `nopo` | Serverless `po` | Serverless `auto` | RT `nopo` | RT `po` | RT `auto` |
|---|---:|---:|---:|---:|---:|---:|
| 1 GB | 362 | 370 | 380 | 51 | 45 | 49 |
| 10 GB | 621 | 513 | 262 | 220 | 139 | 76 |
| 100 GB | 1,786 | 1,847 | 485 | 2,643 | 2,021 | 215 |

Burst QPS, one value per repetition:

| Size | Serverless `nopo` | Serverless `po` | Serverless `auto` | RT `nopo` | RT `po` | RT `auto` |
|---|---:|---:|---:|---:|---:|---:|
| 1 GB | 18.2, 20.1 | 18.0, 20.2 | 14.3, 20.1 | 158, 207 | 189, 231 | 175, 254 |
| 10 GB | 10.4, 10.5 | 10.9, 11.2 | 16.3, 20.2 | 26, 42 | 29, 49 | 69, 82 |
| 100 GB | 2.8, 2.8 | 3.6, 3.6 | 8.6, 9.0 | 2.5, 2.0 | 3.3, 3.2 | 10.8, 11.9 |

At 1 GB the layout made little consistent difference, and RT was much faster on every layout.

## Results that go against clustering

- **Invoice lookup was slower at 100 GB:** 215 to 288 ms on Serverless SQL and 66 to 175 ms on
  RT. The rows were loaded in invoice order, so the unclustered table already skipped to one file.
- **Month close was slower on both:** 485 to 609 ms and 353 to 405 ms. The unclustered table
  was loaded in date order, which suits a date filter.
- **Three more queries were slower on Serverless SQL:** the Gold trend, Gold KPIs and
  cost-centre join. Gold KPIs were also slower on RT, 81 to 103 ms.
- **Storage grew.** The clustered ledger was 125 GB against 93 GB.
- **Building the layout costs compute.** `OPTIMIZE EXTENDED` took 19 minutes of wall time at
  100 GB. It ran on managed compute, so its cost isn't in our task-time figures. See
  [`results/build_cost.md`](results/build_cost.md).

## Limits of this test

- **The sample queries favoured AUTO.** Keys were chosen after 60 queries at 100 GB (150 at 1
  and 10 GB) with the same shapes as the benchmark. Your workload will be more varied.
- **`po` isn't a clean test of compaction at 100 GB.** `OPTIMIZE` left the ledger at 2,560
  files of about 36 MB, so `po` and `nopo` read the same ledger files.
- **`auto` changes two things.** It clusters the ledger and also rewrites it into fewer, larger
  files. The test doesn't separate those effects.
- **Two repetitions, one day, one region, one warehouse size.** Treat small differences as noise.
- **The burst repeats 40 query and key pairs five times.** It includes no month-range query.
- **No full-table prewarm at 100 GB.** Each layout and warehouse got one untimed run per query.
- **Some sampled customers have no invoices,** so 108 of the 3,480 timed statements in the
  100 GB run returned no rows.

**Not measured:** Azure, row filters or access functions, ODBC or .NET clients, larger or
multi-cluster warehouses, more than 16 sessions, continuous writes during reads, manual keys
at these sizes, DBUs and cost.

A smaller 100 GB run (`t100-20261223-084757-57c6`, one repetition, 4 keys, burst of 64) came
first. It is published but not pooled with the results above.

## What to do with this

1. Run `DESCRIBE DETAIL` on the tables behind your query. Check `clusteringColumns`,
   `clusterByAuto`, `numFiles` and `sizeInBytes`. AUTO can be on with no keys chosen yet.
2. Copy the largest table to a test schema. Compare it as it is with a clustered copy, using
   the columns your query filters on.
3. Enabling clustering doesn't rewrite existing rows. Use `OPTIMIZE FULL` on the test copy
   before you measure it
   ([Azure docs](https://learn.microsoft.com/en-us/azure/databricks/tables/clustering), checked
   29 December 2026).
4. Include a query you expect to get slower.
