# Lakehouse//RT benchmark lab

We tested two ways to make app and dashboard queries faster on Databricks: running them on a
**Lakehouse//RT** (RT) warehouse instead of **Serverless SQL**, and changing how the tables are
laid out with **liquid clustering**. This repo has the results, the code behind them, and tools
to run the same comparison on your own tables.

## Executive summary

**RT was faster in most of our tests. On a table of about 100 GB, the layout mattered as much
as the warehouse. Cluster large tables by the columns your important queries filter on, then test RT
for the reads that need the speed.**

### What we saw

1. **On small tables, RT was much faster whatever the layout.** At about 1 GB, reading one
   customer's ledger took about 0.05 seconds on RT and 0.4 seconds on Serverless SQL.
2. **At about 100 GB, RT's lead depended on the query and the layout.** Without clustering, RT was
   faster on six of nine queries, but not on the customer ledger. With clustering it was faster on
   all nine, by 1.5 to 6 times, when requests ran one at a time.
3. **Clustering helped both warehouses under load.** At 100 GB with 16 sessions, throughput rose
   2.4 times on Serverless SQL and 3.5 times on RT. RT completed the most requests overall, but
   Serverless SQL was quicker on two of the six queries in that test, including the ledger.
4. **Clustering slowed some queries.** Looking up one invoice went from 0.08 to 0.18 seconds on RT.
   The table had been loaded in invoice order, so its original layout already suited that lookup.

| About 100 GB | Serverless, not clustered | Serverless, clustered | RT, not clustered | RT, clustered |
|---|---:|---:|---:|---:|
| One customer's ledger | 1.85 s | 0.49 s | 2.02 s | **0.22 s** |
| One customer's invoices, joined to customer details | 0.71 s | 0.53 s | 0.82 s | **0.09 s** |
| One invoice, by ID | 0.22 s | 0.29 s | **0.08 s** | 0.18 s |
| Requests per second, 16 sessions | 3.6 | 8.8 | 3.3 | **11.4** |

Times are medians of 20 requests, sent one at a time. "Not clustered" tables still had the routine maintenance that
predictive optimization runs. "Clustered" tables used `CLUSTER BY AUTO`, which picks the columns.

### What this means in production

| If you have | Then |
|---|---|
| Small Gold tables behind an app or dashboard | Try RT first. Layout made little difference to speed at 1 GB |
| A large table that is filtered by customer or tenant | Cluster it before you compare warehouses. If Serverless SQL is then fast enough, you may not need RT |
| Different queries that filter by customer, date and ID | Test all of them on a copy. Clustering for one can slow another |
| A slow join on columns the table isn't clustered by | Clustering may not fix it, and RT may not be faster. With 16 sessions, one such join took 6.8 seconds on RT and 3.6 on Serverless SQL, both clustered. Consider a pre-joined Gold table |
| Writes, long reports or large exports | Keep them on Serverless SQL. RT is read-only and stops queries at 2 minutes |

Both warehouses read the same Unity Catalog tables. You can add RT for the queries that benefit
without copying data to a separate serving database or changing the rest.

### How far to trust this

The data is synthetic and the tests ran on AWS (us-east-1) in December 2026, on one Small warehouse
of each type. We didn't measure Azure, cost, row filters or ODBC clients. The production advice is
our reading of these results, so test your own queries before you change a shared table.

Full results: [1 to 100 GB](studies/02-layout-ladder/FINDINGS.md) and
[tables under 4 GB](studies/01-clustering-sf01/FINDINGS.md).

## Where to go next

| You want to | Go to |
|---|---|
| Time your own slow query on both warehouses | [Test your own query](docs/TEST_YOUR_QUERY.md) |
| See the comparison run live in your workspace | [Deploy the lab App](docs/DEPLOY_APP.md) |
| Look at the App on your laptop first | [Try the App locally](#try-the-app-locally) |
| Rerun the clustering tests | [1 to 100 GB study](studies/02-layout-ladder/README.md) or the smaller, cheaper [study under 4 GB](studies/01-clustering-sf01/README.md) |
| Check RT's limits on Azure | [Lakehouse//RT on Azure](#lakehousert-on-azure) |

## Try the App locally

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Node 22.13+ and npm.

```sh
./lab local
```

This builds the web client, creates a tiny DuckDB dataset under `.local/`, and serves
the console at `http://127.0.0.1:8787` (or the next free port). Both "warehouses" are
separate connections to the same DuckDB file. That tests the App, not warehouse
performance. Stop it with Ctrl+C.

## Lakehouse//RT on Azure

Checked against Microsoft Learn on 29 December 2026. These can change, so check again.

- **Status:** Public Preview. An admin controls access from the Previews page. Australia East
  and Australia Southeast are listed
  ([overview](https://learn.microsoft.com/en-us/azure/databricks/compute/sql-warehouse/real-time),
  [regions](https://learn.microsoft.com/en-us/azure/databricks/resources/feature-region-support)).
- **Good fit:** short, repeated, read-only queries on managed tables.
- **Poor fit:** writes, long queries (2-minute limit), external tables, Delta Sharing tables,
  Genie and job tasks. It also doesn't speed up the visuals of a BI model that is imported
  on a schedule.
- **Files:** a query can read up to 10,000 files after pruning by default.
- **Drivers:** ODBC needs the open source Databricks ODBC driver, which is in Beta. The Simba
  Spark ODBC driver and the Databricks ODBC Driver aren't supported, so plan for a driver
  change.
- **Access control:** row filters, column masks and ABAC are supported on read. Python UDFs are
  in Beta, are scalar only and can't be used in row filters. The listed Azure regions are
  Central US, East US, East US 2 and West Europe
  ([Python UDFs](https://learn.microsoft.com/en-us/azure/databricks/compute/sql-warehouse/real-time-python-udfs)).
  If your access function is written in Python, check this first.
- **Clustering:** recommended preparation, not a requirement.

## What's in the repo

| Path | Contents |
|---|---|
| `studies/` | The clustering tests: code, results and findings |
| `scripts/compare_sql.py` | Times your own queries on one or more warehouses |
| `scripts/verify_run.py` | Checks an App run against Query History |
| `app/`, `web/` | The lab App: the page you use, and the worker that sends the queries |
| `data/` | Builds the synthetic finance tables. For larger sizes, see [CALIBRATION.md](data/CALIBRATION.md) |
| `lab`, `databricks.yml`, `resources/` | Commands and bundle for deploying the App |
| `docs/` | Setup, operations and design notes |
| `tests/` | Offline tests. Run them with `./lab lint` |

## Licence

[Apache-2.0](LICENSE). Third-party packages are installed from public registries and keep their
own licences. See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). This is sample code, not a
supported product.
