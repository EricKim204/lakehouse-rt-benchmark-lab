"""Build one size tier in three layouts, loading month by month like a real table.

Usage: python build.py <tier> [--layouts nopo,po,auto] [--from-month N]

Per layout:
  1. Schemas with predictive optimization DISABLED (nopo) or ENABLED (po, auto).
  2. nopo: customers, then 40 quarterly batches into invoices and journal (CREATE for
     the first, INSERT after), then gold_customer_month. Clustering forced to NONE.
  3. po and auto: DEEP CLONE of every nopo table (same files), clustering NONE or AUTO.
  4. Maintenance is separate (maintain.py): none for nopo, OPTIMIZE + ANALYZE for po,
     training queries + OPTIMIZE EXTENDED + ANALYZE for auto.

Every statement is logged to logs/build_<tier>.jsonl with its statement ID and wall
time, so build cost can be reconciled with Query History and billing afterwards.
"""

import argparse
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import CATALOG, LAYOUTS, TABLES, client, schema
from databricks.sdk.service.sql import Disposition, Format, StatementState
from gen_wide import (
    BATCH_MONTHS,
    MONTHS,
    TIERS,
    customers_sql,
    gold_sql,
    invoices_month_sql,
    journal_month_sql,
)

LOGS = Path(__file__).parent / "logs"
_lock = threading.Lock()


def execute(w, warehouse, sql, log, **meta):
    """Run one statement to completion; log ID, state and wall time. Raises on failure."""
    t0 = time.time()
    r = w.statement_execution.execute_statement(
        statement=sql, warehouse_id=warehouse, wait_timeout="30s",
        disposition=Disposition.INLINE, format=Format.JSON_ARRAY)
    while r.status.state in (StatementState.PENDING, StatementState.RUNNING):
        time.sleep(3)
        r = w.statement_execution.get_statement(r.statement_id)
    rec = {**meta, "statement_id": r.statement_id, "state": str(r.status.state.value),
           "wall_s": round(time.time() - t0, 1), "at": t0}
    if r.status.state != StatementState.SUCCEEDED:
        rec["error"] = (r.status.error.message if r.status.error else "")[:400]
    with _lock:
        log.write(json.dumps(rec) + "\n")
        log.flush()
    if "error" in rec:
        raise RuntimeError(f"{meta}: {rec['error']}")
    return r


def clause(layout):
    # CLUSTER BY NONE is only valid in ALTER TABLE; "none" layouts create bare and alter.
    return "CLUSTER BY AUTO" if layout == "auto" else ""


def build_tier(w, warehouse, tier, log, start_month, layouts):
    """Load nopo month by month, then DEEP CLONE it into the PO layouts.

    A deep clone copies the exact data files, so po and auto start with the same small-file
    history the monthly loads produced. Only then does their maintenance (maintain.py)
    diverge. This generates each tier once instead of three times.
    """
    def run(sql, step, layout, **m):
        return execute(w, warehouse, sql, log, tier=tier.name, layout=layout, step=step, **m)

    ns0 = f"{CATALOG}.{schema(tier.name, 'nopo')}"
    if start_month == 0:
        for layout in layouts:
            ns = f"{CATALOG}.{schema(tier.name, layout)}"
            run(f"CREATE SCHEMA IF NOT EXISTS {ns}", "schema", layout)
            po = "DISABLE" if layout == "nopo" else "ENABLE"
            run(f"ALTER SCHEMA {ns} {po} PREDICTIVE OPTIMIZATION", "schema_po", layout)
        run(f"CREATE OR REPLACE TABLE {ns0}.customers AS {customers_sql(tier)}", "customers",
            "nopo")
    t0 = time.time()

    def load(table, fn):
        # invoices and journal load in parallel threads; each is independent SQL.
        for month in range(start_month, MONTHS, BATCH_MONTHS):
            sql = fn(tier, month)
            if month == 0:
                run(f"CREATE OR REPLACE TABLE {ns0}.{table} AS {sql}", "load", "nopo",
                    table=table, month=month)
            else:
                run(f"INSERT INTO {ns0}.{table} {sql}", "load", "nopo", table=table, month=month)
            if month % 30 == 0:
                print(f"  {tier.name}.{table}: month {month} loaded "
                      f"({(time.time() - t0) / 60:.1f} min)", flush=True)

    with ThreadPoolExecutor(2) as pool:
        for f in [pool.submit(load, "invoices", invoices_month_sql),
                  pool.submit(load, "journal", journal_month_sql)]:
            f.result()
    run(f"CREATE OR REPLACE TABLE {ns0}.gold_customer_month AS {gold_sql(ns0)}", "gold", "nopo")
    # New tables default to clusterByAuto on this workspace; force every nopo table off.
    for table in TABLES:
        run(f"ALTER TABLE {ns0}.{table} CLUSTER BY NONE", "cluster_none", "nopo", table=table)
    for layout in layouts:
        if layout == "nopo":
            continue
        ns = f"{CATALOG}.{schema(tier.name, layout)}"
        for table in TABLES:
            run(f"CREATE OR REPLACE TABLE {ns}.{table} DEEP CLONE {ns0}.{table}", "clone",
                layout, table=table)
            run(f"ALTER TABLE {ns}.{table} CLUSTER BY {'AUTO' if layout == 'auto' else 'NONE'}",
                "cluster_mode", layout, table=table)
        print(f"  {tier.name}/{layout}: cloned", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tier", choices=[t for t in TIERS if t != "cal"])
    ap.add_argument("--layouts", default=",".join(LAYOUTS))
    ap.add_argument("--warehouse", required=True, help="build warehouse ID")
    ap.add_argument("--from-month", type=int, default=0, help="resume a failed load")
    args = ap.parse_args()
    tier = TIERS[args.tier]
    LOGS.mkdir(exist_ok=True)
    w = client()
    t0 = time.time()
    with open(LOGS / f"build_{tier.name}.jsonl", "a") as log:
        build_tier(w, args.warehouse, tier, log, args.from_month, args.layouts.split(","))
    print(f"{tier.name}: built in {(time.time() - t0) / 60:.1f} min")


if __name__ == "__main__":
    main()
