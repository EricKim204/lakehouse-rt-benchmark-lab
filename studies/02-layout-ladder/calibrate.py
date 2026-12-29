"""Measure compressed bytes per row for the wide generator before sizing the tiers.

Loads customers plus 12 monthly batches at the calibration tier, compacts, then reports
active bytes per row for each table. Tier row counts are chosen from these numbers.
"""
import sys

from common import CATALOG, client, run_sql
from gen_wide import TIERS, customers_sql, invoices_month_sql, journal_month_sql

tier = TIERS["cal"]
ns = f"{CATALOG}.lcb_cal"
w = client()
run_sql(w, f"CREATE SCHEMA IF NOT EXISTS {ns}")
run_sql(w, f"CREATE OR REPLACE TABLE {ns}.customers AS {customers_sql(tier)}", label="customers")
for t in ("invoices", "journal"):
    run_sql(w, f"DROP TABLE IF EXISTS {ns}.{t}")
months = int(sys.argv[1]) if len(sys.argv) > 1 else 12
for m in range(months):
    for t, fn in (("invoices", invoices_month_sql), ("journal", journal_month_sql)):
        sql = fn(tier, m)
        if m == 0:
            run_sql(w, f"CREATE TABLE {ns}.{t} AS {sql}", label=f"{t} m{m}")
        else:
            run_sql(w, f"INSERT INTO {ns}.{t} {sql}")
for t in ("customers", "invoices", "journal"):
    run_sql(w, f"OPTIMIZE {ns}.{t}")
    d = run_sql(w, f"DESCRIBE DETAIL {ns}.{t}")[0]
    n = int(run_sql(w, f"SELECT count(*) AS n FROM {ns}.{t}")[0]["n"])
    size = int(d["sizeInBytes"])
    print(f"{t}: {n:,} rows, {size / 1e6:,.1f} MB, {size / n:.1f} B/row, {d['numFiles']} files")
# Balance check: every posting line set must net to zero.
print(run_sql(w, f"SELECT sum(debit) - sum(credit) AS imbalance FROM {ns}.journal"))
print(run_sql(w, f"""SELECT count(*) AS orphan_lines FROM {ns}.journal j
    LEFT ANTI JOIN {ns}.invoices i ON i.invoice_id = j.source_id"""))
print(run_sql(w, f"SELECT * FROM {ns}.journal LIMIT 2"))
