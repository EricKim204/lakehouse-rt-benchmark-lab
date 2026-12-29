"""Bring the PO-enabled layouts to the state predictive optimization converges to.

Usage: python maintain.py <tier> --warehouse <build warehouse id> [--layouts po,auto]

PO runs asynchronously and can take hours to act on new tables. A benchmark cannot wait
an unknown time, so this script runs what PO would run, on demand, and logs it:

  nopo  nothing (PO disabled on the schema; files stay as the monthly loads wrote them)
  po    OPTIMIZE (compaction; no clustering keys) + ANALYZE ... FOR ALL COLUMNS
  auto  representative queries, then OPTIMIZE EXTENDED (PO picks and applies keys)
        + ANALYZE ... FOR ALL COLUMNS

Before running anything it records what PO has already done on these tables, from
system.storage.predictive_optimization_operations_history, so the report can say
whether PO acted on its own.
"""

import argparse
import json
import random
import time

from build import LOGS, execute
from common import CATALOG, TABLES, client, run_sql, schema
from gen_wide import TIERS
from queries_wide import QUERIES, keys_for, render_inline


def po_history(w, warehouse, tier):
    rows = run_sql(w, f"""SELECT schema_name, table_name, operation_type, operation_status,
            start_time, usage_quantity
        FROM system.storage.predictive_optimization_operations_history
        WHERE catalog_name = '{CATALOG}' AND schema_name LIKE 'lcb_{tier}_%'
        ORDER BY start_time""", warehouse=warehouse)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tier")
    ap.add_argument("--warehouse", required=True)
    ap.add_argument("--layouts", default="po,auto")
    ap.add_argument("--train", type=int, default=150, help="training queries for auto")
    args = ap.parse_args()
    tier = TIERS[args.tier]
    w = client()
    LOGS.mkdir(exist_ok=True)
    before = po_history(w, args.warehouse, tier.name)
    (LOGS / f"po_history_before_maintain_{tier.name}.json").write_text(json.dumps(before, indent=1))
    print(f"PO operations already recorded for {tier.name}: {len(before)}")
    with open(LOGS / f"build_{tier.name}.jsonl", "a") as log:
        for layout in args.layouts.split(","):
            ns = f"{CATALOG}.{schema(tier.name, layout)}"
            run = lambda sql, step, layout=layout, **m: execute(
                w, args.warehouse, sql, log, tier=tier.name, layout=layout, step=step, **m)
            if layout == "auto":
                rng = random.Random(11)
                keys = keys_for(rng, 40, tier)
                names = list(QUERIES)
                t0 = time.time()
                for i in range(args.train):
                    run(render_inline(names[i % len(names)], ns, keys[i % len(keys)]), "train")
                print(f"  {tier.name}/auto: {args.train} training queries in "
                      f"{time.time() - t0:.0f}s", flush=True)
            for table in TABLES:
                if layout == "auto":
                    try:
                        run(f"OPTIMIZE {ns}.{table} EXTENDED", "optimize_extended", table=table)
                    except RuntimeError as err:
                        print(f"  OPTIMIZE EXTENDED failed on {table}: {err}; plain OPTIMIZE")
                        run(f"OPTIMIZE {ns}.{table}", "optimize", table=table)
                else:
                    run(f"OPTIMIZE {ns}.{table}", "optimize", table=table)
                run(f"ANALYZE TABLE {ns}.{table} COMPUTE STATISTICS FOR ALL COLUMNS", "analyze",
                    table=table)
                print(f"  {tier.name}/{layout}.{table}: maintained", flush=True)


if __name__ == "__main__":
    main()
