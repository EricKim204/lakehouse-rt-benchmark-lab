"""Build the sf0.1 base data and three layout copies for the liquid clustering test.

Usage (from this folder, with LCB_* set as described in common.py):
  python setup.py base
  python setup.py variants
  python setup.py auto-train      # representative queries, then OPTIMIZE EXTENDED
  python setup.py describe        # writes results/layout.json

Each step is idempotent at the table level (CREATE TABLE IF NOT EXISTS for base,
CREATE OR REPLACE for variants), so a failed step can simply be rerun.
"""

import json
import random
import sys
from pathlib import Path

from common import BASE, CATALOG, LAYOUTS, TABLES, client, run_sql
from generate import generate

SCALE, SEED = "sf0.1", 42
OUT = Path(__file__).resolve().parent / "results"


def base(w):
    run_sql(w, f"CREATE SCHEMA IF NOT EXISTS {CATALOG}.{BASE}", label="schema base")
    statements = []
    # The synthetic finance generator (generate.py), rendered to SQL. Spark dialect = CREATE TABLE IF NOT EXISTS.
    generate(statements.append, f"{CATALOG}.{BASE}", SCALE, SEED, "spark")
    for sql in statements:
        table = sql.split()[5] if sql.startswith("CREATE TABLE IF NOT EXISTS") else sql[:40]
        run_sql(w, sql, label=f"generate {table}")
    for table in TABLES:
        row = run_sql(w, f"SELECT count(*) AS n FROM {CATALOG}.{BASE}.{table}")[0]
        print(f"  {table}: {int(row['n']):,} rows")


def _clause(layout):
    # Explicit NONE matters: on this workspace new tables default to clusterByAuto=true,
    # so leaving CLUSTER BY out would silently give us a third AUTO table, not "off".
    # CLUSTER BY NONE is only valid in ALTER TABLE, so "off" creates bare and alters after.
    return {"off": "", "manual": "CLUSTER BY (customer_id)",
            "auto": "CLUSTER BY AUTO"}[layout]


def variants(w, only=None):
    for layout, schema in LAYOUTS.items():
        if only and layout != only:
            continue
        ns = f"{CATALOG}.{schema}"
        run_sql(w, f"CREATE SCHEMA IF NOT EXISTS {ns}", label=f"schema {schema}")
        for table, date_col in TABLES.items():
            # Every copy starts from the same arrival order (by business date), so the only
            # difference afterwards is what clustering does to it.
            run_sql(w, f"""CREATE OR REPLACE TABLE {ns}.{table} {_clause(layout)}
                AS SELECT * FROM {CATALOG}.{BASE}.{table} ORDER BY {date_col}""",
                    label=f"{layout}.{table} create")
            if layout == "off":
                # Belt and braces: make sure no auto flag survived the CTAS.
                run_sql(w, f"ALTER TABLE {ns}.{table} CLUSTER BY NONE")
                run_sql(w, f"OPTIMIZE {ns}.{table}", label=f"{layout}.{table} optimize")
            elif layout == "manual":
                run_sql(w, f"OPTIMIZE {ns}.{table} FULL", label=f"{layout}.{table} optimize full")
            # auto: left as written until auto-train has given PO some query history.


def auto_train(w, queries=240):
    """Give PO the same query shapes the benchmark uses, then force key selection."""
    from matrix_queries import MATRIX, keys_for, render

    ns = f"{CATALOG}.{LAYOUTS['auto']}"
    rng = random.Random(7)
    keys = keys_for(rng, 60)
    for i in range(queries):
        name = list(MATRIX)[i % len(MATRIX)]
        sql = render(name, ns, keys[i % len(keys)], inline=True)
        run_sql(w, sql)
        if i % 40 == 0:
            print(f"  trained {i}/{queries}", flush=True)
    for table in TABLES:
        try:
            run_sql(w, f"OPTIMIZE {ns}.{table} EXTENDED", label=f"auto.{table} optimize extended")
        except RuntimeError as err:
            # OPTIMIZE EXTENDED is Beta and needs an admin preview toggle. Without it, PO picks
            # keys on its own schedule and we record whatever it has chosen at run time.
            print(f"  auto.{table}: OPTIMIZE EXTENDED unavailable ({err}); falling back to OPTIMIZE")
            run_sql(w, f"OPTIMIZE {ns}.{table}", label=f"auto.{table} optimize")


def describe(w):
    OUT.mkdir(exist_ok=True)
    layout = {}
    for name, schema in LAYOUTS.items():
        for table in TABLES:
            d = run_sql(w, f"DESCRIBE DETAIL {CATALOG}.{schema}.{table}")[0]
            layout[f"{name}.{table}"] = {
                "clusteringColumns": d["clusteringColumns"],
                "clusterByAuto": d.get("clusterByAuto"),
                "numFiles": int(d["numFiles"]),
                "sizeInBytes": int(d["sizeInBytes"]),
                "mean_file_mb": round(int(d["sizeInBytes"]) / int(d["numFiles"]) / 1e6, 1),
            }
            print(f"  {name}.{table}: {layout[f'{name}.{table}']}")
    (OUT / "layout.json").write_text(json.dumps(layout, indent=2))


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    w = client()
    if step == "base":
        base(w)
    elif step == "variants":
        variants(w, sys.argv[2] if len(sys.argv) > 2 else None)
    elif step == "auto-train":
        auto_train(w)
    elif step == "describe":
        describe(w)
    else:
        sys.exit("step: base | variants [layout] | auto-train | describe")
