# Study 2: does clustering help more as tables grow?

**Yes, for queries that filter on the clustering columns.** At 1 GB it made little consistent
difference to speed. At 100 GB, one customer's ledger went from 1.8 to 0.5 seconds on Serverless
SQL and from 2.0 to 0.2 seconds on Lakehouse//RT. Some other queries got slower.

Read [FINDINGS.md](FINDINGS.md) for the results. This page explains how the test works and how to
rerun it. It ran on AWS (us-east-1), not on Azure.

[Study 1](../01-clustering-sf01/README.md) used tables under 4 GB. This one asks:

- Does the effect grow with table size, at about 1, 10 and 100 GB?
- Do single-table reads and multi-table joins behave differently?
- How much comes from predictive optimization (PO) alone, before any clustering? PO is the
  Databricks service that compacts files and refreshes statistics for you.

The full tables are in [`results/ladder_report.md`](results/ladder_report.md).

## Data

`gen_wide.py` generates a synthetic finance mart with realistic, wide rows: currency and
FX, cost centre, entity, department, project, references and descriptions. Journal rows
compress to about 33 bytes and invoice rows to about 22 bytes, as calibrated by
`calibrate.py`. Customer sizes are skewed, so a few customers hold most invoices. Every
value is a hash of the row ID, so every layout holds identical rows. The `product_line` labels in
the generator were renamed after the published run. No benchmark query reads that column.

| Tier | Invoices | Journal lines | Journal size | Customers |
|---|---:|---:|---:|---:|
| t1 | 8M | ~30M | ~1 GB | 10k |
| t10 | 80M | ~300M | ~10 GB | 80k |
| t100 | 800M | ~3B | ~100 GB | 800k |

Tables: `customers` (dimension), `invoices` (headers), `journal` (balanced postings, the
largest table) and `gold_customer_month` (pre-aggregated customer × month).

## Layouts

All three layouts hold the same files to begin with. The journal and invoices are
loaded in 40 quarterly batches, the way a real table accumulates small files.

| Layout | Schema setting | After loading |
|---|---|---|
| `nopo` | `DISABLE PREDICTIVE OPTIMIZATION`, `CLUSTER BY NONE` | Nothing. Files stay as loaded, with no compaction and no refreshed statistics |
| `po` | PO enabled, `CLUSTER BY NONE` | `OPTIMIZE` (compaction) and `ANALYZE ... FOR ALL COLUMNS`, which is what PO runs |
| `auto` | PO enabled, `CLUSTER BY AUTO` | 150 sample queries (60 at t100), then `OPTIMIZE EXTENDED` (PO picks and applies keys) and `ANALYZE` |

`po` and `auto` are `DEEP CLONE`s of `nopo`: the same data files, then their own
maintenance. PO runs asynchronously and can take hours to act on new tables, so
`maintain.py` runs PO's operations on demand. It first records whatever PO had already
done.

## Queries (`queries_wide.py`)

| Kind | Query | Filter |
|---|---|---|
| Gold | `gold_trend`, `gold_kpi` | One customer |
| Gold | `gold_month` | One month, all customers |
| Raw | `raw_invoice` | One invoice ID |
| Raw | `raw_ledger` | One customer, journal only |
| Join | `join_drill` | One customer's open invoices joined to their journal lines on `source_id` |
| Join | `join_360` | Customer dimension joined to invoices for one customer |
| Join | `join_month_close` | Invoices for one month joined to customers, by region and segment |
| Join | `join_cc_pnl` | Journal for one month joined to enterprise customers, by cost centre |

Half the customer keys come from the busiest 1% of customers.

## Runs

Each table size (tier) runs as a serverless job in the same region as the warehouses. Every
combination of size, layout and warehouse goes through these phases:

1. **Prewarm:** a full scan, at 1 GB and 10 GB only.
2. **Warm pass:** excluded from the results.
3. **Sequential:** N keys × 9 queries.
4. **Burst:** mixed requests from 16 sessions.

Statements time out at 120 s, the RT ceiling. Each combination has a time budget; work skipped
for budget is counted, not hidden. The result cache is off, and answers are checked to
be identical across layouts and warehouses.

Warehouses: a dedicated Serverless SQL Small warehouse (1 cluster) and a Lakehouse//RT
Small warehouse (1 cluster). Builds run on a separate Medium warehouse.

## Rerun

You need the Databricks CLI, Python 3.11+, `jq` and an existing Unity Catalog volume for the results.
A workspace admin must also enable the `OPTIMIZE EXTENDED` preview. Without it, the script falls back
to plain `OPTIMIZE` and may not choose clustering keys straight away.

From this folder, with `pip install -r ../01-clustering-sf01/requirements.txt`:

```sh
export LCB_PROFILE=<profile> LCB_CATALOG=<catalog> LCB_SERVERLESS=<benchmark warehouse> LCB_RT=<rt warehouse>
BUILD=<build warehouse id>
mkdir -p logs
python calibrate.py                                # optional: bytes/row on your workspace
for t in t1 t10 t100; do
  python build.py $t --warehouse $BUILD            # load nopo, clone po and auto
  python maintain.py $t --warehouse $BUILD         # PO-equivalent; the published t100 run added --train 60
  python describe.py $t                            # results/layout_<tier>.json
done
export LCB_SRC=/Workspace/Users/<you>/layout-study-02 LCB_VOLUME=/Volumes/<catalog>/<schema>/<volume>
mkdir -p .job_src && cp common.py gen_wide.py queries_wide.py run_ladder.py .job_src/
databricks workspace import-dir .job_src "$LCB_SRC" --overwrite --profile $LCB_PROFILE
./job_submit.sh ladder-t1 --tier t1 --reps 2 --seq 10 --burst 200
./job_submit.sh ladder-t10 --tier t10 --reps 2 --seq 10 --burst 200
./job_submit.sh ladder-t100 --tier t100 --reps 2 --seq 10 --burst 200 --cell-budget-s 900
# copy each run folder back from the volume, then:
python report_ladder.py results/t1-<run> results/t10-<run> results/t100-<run>
```

To rebuild the published report without a workspace, pass the published folders:

```sh
python3 report_ladder.py results/t1-20261223-080550-fc3c results/t10-20261223-082307-847c \
  results/t100-20261223-085603-4a3c
```

Each published folder holds `requests.csv` (one row per statement, with client and server
metrics) and `bursts.csv`. Statement IDs were removed.

The 100 GB tier is the expensive part. It writes about 360 GB in total (load plus two
clones) and rewrites most of it again during maintenance. Agree on a spend limit first.

## Cleanup

```sql
-- for t in t1, t10, t100 and layout in nopo, po, auto:
DROP SCHEMA <catalog>.lcb_<t>_<layout> CASCADE;
```

Delete the build and benchmark warehouses if you created them for this study.
