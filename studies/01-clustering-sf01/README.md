# Study 1: what does clustering change on tables under 4 GB?

**Mostly the compute used, not the speed of a single query.** Compared with
`CLUSTER BY AUTO`, a burst of 400 requests without clustering used about 3 times the compute on
Serverless SQL and 1.7 times on Lakehouse//RT. Serverless SQL also completed about 30% fewer requests
per second. A month-end query across all
customers read more data once tables were clustered by customer.

Read [FINDINGS.md](FINDINGS.md) for the results. This page explains how the test works and how to
rerun it. Predictive optimization (PO), the Databricks service that compacts files and refreshes
statistics for you, stayed on throughout. The data is synthetic: 100M invoices, 180M spend rows
and 740M journal lines.

For tables up to 100 GB, see [study 2](../02-layout-ladder/README.md).

## How the test works

The same rows are copied into three schemas that differ only in physical layout. Each
copy starts in arrival order (sorted by business date), and PO stays on in all three.

| Layout | How it's built |
|---|---|
| off | CTAS, then `ALTER TABLE ... CLUSTER BY NONE` and `OPTIMIZE` (compaction only) |
| manual | CTAS with `CLUSTER BY (customer_id)`, then `OPTIMIZE FULL` |
| AUTO | CTAS with `CLUSTER BY AUTO`, 240 representative queries, then `OPTIMIZE EXTENDED` |

Each layout is queried on a Serverless SQL warehouse and a Lakehouse//RT warehouse with
nine queries:

- eight dashboard tiles that each filter on one customer or one invoice
- one month-close query across all customers, where date order should win

Every combination runs in four phases:

1. **Prewarm:** a full scan of each table, so cache state is the same for every layout.
2. **Warm pass:** one run of each query, excluded from the results.
3. **Sequential:** each query × 20 keys, one at a time.
4. **Burst:** 400 mixed requests from 16 sessions at once.

The run order is shuffled across three repetitions, and the result cache is off.
Server-side timings, files read and pruned, bytes and task time come from the Query
History API for every statement. Answers are checked to be identical across layouts and
warehouses.

## Rerun it

You need:

- a Unity Catalog catalog where you can create schemas, with PO enabled
- a Serverless SQL warehouse and a Lakehouse//RT warehouse
- the Databricks CLI, Python 3.11+ and `jq`

To force AUTO key selection straight away, a workspace admin must enable the
`OPTIMIZE EXTENDED` preview. Without it, PO picks keys on its own schedule.

Run from this folder.

```sh
pip install -r requirements.txt
export LCB_PROFILE=<cli profile> LCB_CATALOG=<catalog>
export LCB_SERVERLESS=<serverless warehouse id> LCB_RT=<rt warehouse id>

mkdir -p logs
python setup.py base                          # generate sf0.1 (about 1 minute on Small)
python setup.py variants | tee logs/variants.log
python setup.py auto-train | tee logs/auto-train.log
python setup.py describe                      # results/layout.json

# Run the matrix as a serverless job next to the warehouses (about 20 minutes)
export LCB_SRC=/Workspace/Users/<you>/layout-study-01
export LCB_VOLUME=/Volumes/$LCB_CATALOG/lc_bench_base/results
databricks volumes create $LCB_CATALOG lc_bench_base results MANAGED --profile $LCB_PROFILE
databricks workspace import-dir . "$LCB_SRC" --overwrite --profile $LCB_PROFILE
./job_submit.sh lc-bench --reps 3 --seq 20 --conc 16 --burst 400

# Fetch and summarise
databricks fs cp -r dbfs:$LCB_VOLUME/<run_id> results/<run_id> --profile $LCB_PROFILE
python report.py results/<run_id>
python write_cost.py                          # write-side task time per layout
```

To test your own tables instead, point `TABLES` in `common.py` and the queries in
`matrix_queries.py` at them. Then build the three layouts with `setup.py variants`.

## Cost and cleanup

Setup and one full run take well under an hour of Small warehouse time, plus a short
serverless job. Drop everything afterwards:

```sql
DROP SCHEMA <catalog>.lc_bench_off CASCADE;
DROP SCHEMA <catalog>.lc_bench_manual CASCADE;
DROP SCHEMA <catalog>.lc_bench_auto CASCADE;
DROP SCHEMA <catalog>.lc_bench_base CASCADE;  -- includes the results volume
```

## Files

| Path | What it is |
|---|---|
| `FINDINGS.md` | Results and interpretation |
| `results/<run_id>/report.md` | Full per-query and burst tables from the published run |
| `results/<run_id>/cells.csv`, `bursts.json` | The same numbers in machine-readable form |
| `results/layout.json`, `write_cost.md` | Files, sizes and clustering keys per layout; build cost |
| `generate.py` | Deterministic synthetic finance generator (SQL) |
| `setup.py` | Builds the base data and the three layouts |
| `matrix_queries.py` | The nine benchmark queries and key sampling |
| `run_matrix.py` | Runs the matrix and logs every statement |
| `report.py` | Joins the log with Query History and writes the report |

The published run used an AWS workspace in us-east-1 and wasn't repeated on Azure. Lakehouse//RT
is in Public Preview on Azure as of 29 December 2026
([limits and supported SQL](https://learn.microsoft.com/en-us/azure/databricks/compute/sql-warehouse/real-time)).
The raw request log isn't published because it holds statement IDs. A new run writes its own.
