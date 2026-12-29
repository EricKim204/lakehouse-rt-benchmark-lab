"""Shared settings and a small SQL helper for the liquid clustering benchmark.

Configure with environment variables (no defaults for anything workspace-specific):

  LCB_PROFILE      Databricks CLI profile (local runs only; jobs use their own identity)
  LCB_CATALOG      Unity Catalog catalog you can create schemas in
  LCB_SERVERLESS   Serverless SQL warehouse ID
  LCB_RT           Lakehouse//RT warehouse ID

Long statements (CTAS, OPTIMIZE) go through the Statement Execution API with polling,
so a laptop can drive them without holding a connection open.
"""

import os
import sys
import time

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import Disposition, Format, StatementState


def _env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Set {name} (see common.py).")
    return value


CATALOG = os.environ.get("LCB_CATALOG", "")
# Three layouts of the same rows, loaded the same way (40 quarterly batches):
#   nopo  - predictive optimization disabled on the schema, no clustering. Files stay as
#           the loads wrote them; no compaction, no statistics refresh.
#   po    - PO enabled, clustering explicitly NONE. PO compacts and analyses.
#   auto  - PO enabled, CLUSTER BY AUTO. PO also picks and applies clustering keys.
LAYOUTS = ("nopo", "po", "auto")


def schema(tier, layout):
    return f"lcb_{tier}_{layout}"


TABLES = ("customers", "invoices", "journal", "gold_customer_month")

WAREHOUSES = {
    "serverless": os.environ.get("LCB_SERVERLESS", ""),
    "rt": os.environ.get("LCB_RT", ""),
}


def check_config():
    _env("LCB_CATALOG")
    _env("LCB_SERVERLESS")
    _env("LCB_RT")


def client():
    check_config()
    return WorkspaceClient(profile=_env("LCB_PROFILE"))


def run_sql(w, sql, warehouse=None, label=None, poll=5):
    """Run one statement to completion and return its rows (inline JSON, small results)."""
    started = time.monotonic()
    resp = w.statement_execution.execute_statement(
        statement=sql,
        warehouse_id=warehouse or WAREHOUSES["serverless"],
        wait_timeout="30s",
        disposition=Disposition.INLINE,
        format=Format.JSON_ARRAY,
    )
    while resp.status.state in (StatementState.PENDING, StatementState.RUNNING):
        time.sleep(poll)
        resp = w.statement_execution.get_statement(resp.statement_id)
    if resp.status.state != StatementState.SUCCEEDED:
        err = resp.status.error.message if resp.status.error else resp.status.state
        raise RuntimeError(f"{label or sql[:80]}: {err}")
    if label:
        print(f"  {label}: {time.monotonic() - started:.0f}s ({resp.statement_id})", flush=True)
    rows = resp.result.data_array if resp.result and resp.result.data_array else []
    cols = [c.name for c in resp.manifest.schema.columns] if resp.manifest else []
    return [dict(zip(cols, r)) for r in rows]
