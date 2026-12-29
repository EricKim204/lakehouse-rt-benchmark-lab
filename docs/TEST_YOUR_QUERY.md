# Test your own query

Run every command from the repository root. Start with one slow query from your app and answer one question at a time. Everything here
uses warehouse compute, so agree on a spend limit first.

> **Untested:** `scripts/compare_sql.py` has offline tests against DuckDB. It hasn't been run
> against a SQL warehouse, and we haven't measured row filters or access functions. The
> steps below are a method, not a result.

## 1. Save the query as your app sends it

Copy the statement text from Query History into a file such as `with_filter.sql`. Replace the
values that change with `?` and list a few real value sets in `params.json`:

```json
[[1001, "2026-01-01"], [1002, "2026-01-01"], [1003, "2025-07-01"]]
```

Include a small, a typical and your largest customer. Keep these files out of Git if the values
are sensitive.

## 2. Compare warehouses

```sh
python3 -m venv .venv-compare
.venv-compare/bin/pip install -r studies/01-clustering-sf01/requirements.txt
.venv-compare/bin/python scripts/compare_sql.py --profile <PROFILE> \
  --warehouse serverless=<SERVERLESS_ID> --warehouse rt=<RT_ID> \
  --sql with_filter=with_filter.sql --params params.json --reps 20
```

It runs one request at a time in shuffled order with the result cache off. Each statement times out
after 60 seconds. For slower queries, raise `statement_timeout` in `scripts/compare_sql.py`. It prints p50, p95,
failures and whether the answers match, and writes each request with its statement ID to
`compare_results.csv`. Use the IDs to see files read and pruned in Query History.

RT runs read-only ANSI SQL on Unity Catalog managed tables. If the query fails there, that is
your first finding. See [limits](../README.md#lakehousert-on-azure).

## 3. Compare with and without your row filter

If the filter is a function joined into the query, time these versions:

| Version | What it contains | What the gap tells you |
|---|---|---|
| `with_filter` | The query as your app sends it | Your starting point |
| `literal_ids` | The same query, with the function replaced by the list of IDs it returns | The cost of calling and joining the function. Rows must match `with_filter` |
| `filter_only` | Only the function call | The time to work out what the user can see |

```sh
.venv-compare/bin/python scripts/compare_sql.py --profile <PROFILE> \
  --warehouse serverless=<SERVERLESS_ID> --warehouse rt=<RT_ID> \
  --sql with_filter=with_filter.sql --sql literal_ids=literal_ids.sql --reps 20
```

There is no `--params` here: write one user's values directly into both files, because
`literal_ids` holds that user's IDs. Repeat for a small and a large user. Run `filter_only` by itself,
because its rows differ and would show as a mismatch.

Don't use "no filter at all" as the comparison. It returns more rows and measures a different
query. Run test versions as an account that is allowed to see the data, and never point an app
at `literal_ids`.

If the filter is a native Unity Catalog row filter or an ABAC policy, compare the filtered table
with a test copy that has no policy and has the same predicate in the query.

## 4. Compare with and without clustering

Work on copies in a test schema:

```sql
CREATE TABLE <catalog>.<test>.fact_plain DEEP CLONE <catalog>.<schema>.<fact>;
ALTER TABLE <catalog>.<test>.fact_plain CLUSTER BY NONE;

CREATE TABLE <catalog>.<test>.fact_clustered DEEP CLONE <catalog>.<schema>.<fact>;
ALTER TABLE <catalog>.<test>.fact_clustered CLUSTER BY (<customer key>, <date>);
OPTIMIZE <catalog>.<test>.fact_clustered FULL;

DESCRIBE DETAIL <catalog>.<test>.fact_clustered;
```

If the source table is already clustered, `CLUSTER BY NONE` doesn't undo the layout of existing
rows, so `fact_plain` isn't an unclustered baseline. Write one query file per copy and run them
with `compare_sql.py`. Check files read, not only time.

To run all three layouts from the study on your tables, follow
[`studies/01-clustering-sf01`](../studies/01-clustering-sf01/README.md): change `TABLES` in
`common.py` and the queries in `matrix_queries.py`. The lab App is less suited to this. Its
queries live in `app/workloads.py` and take one integer key from 1 to 100.

## 5. Test through your real client

The scripts use Python. Repeat the winning setup from your own app and driver before you decide,
because driver, network and rendering time count for your users.
