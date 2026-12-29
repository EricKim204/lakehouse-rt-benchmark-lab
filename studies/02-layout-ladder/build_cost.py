"""Write-side cost per tier and layout: wall and task time of every build/maintenance step.

Reads logs/build_<tier>.jsonl (written by build.py and maintain.py), pulls task time from
the Query History API, and writes results/build_cost.md. Task time is a compute proxy,
not DBUs. OPTIMIZE EXTENDED runs on PO-managed compute, so its task time shows as 0 here
and its cost appears only in system.storage.predictive_optimization_operations_history.
"""
import json
from collections import defaultdict
from pathlib import Path

from common import client
from report_ladder import history

rows = []
for tier in ("t1", "t10", "t100"):
    p = Path("logs") / f"build_{tier}.jsonl"
    if p.exists():
        rows += [json.loads(line) for line in p.open()]
hist = history(client(), {r["statement_id"] for r in rows if r.get("state") == "SUCCEEDED"})
agg = defaultdict(lambda: [0.0, 0.0, 0])
for r in rows:
    if r.get("state") != "SUCCEEDED":
        continue
    step = {"customers": "load", "gold": "load", "cluster_none": "ddl", "cluster_mode": "ddl",
            "schema": "ddl", "schema_po": "ddl"}.get(r["step"], r["step"])
    k = (r["tier"], r["layout"], step)
    agg[k][0] += r["wall_s"]
    agg[k][1] += ((hist.get(r["statement_id"]) or {}).get("task_ms") or 0) / 1e3
    agg[k][2] += 1
out = ["| tier | layout | step | statements | wall min | task min |", "|---|---|---|---:|---:|---:|"]
for (tier, layout, step), (wall, task, n) in sorted(agg.items(), key=lambda kv: (int(kv[0][0][1:]), kv[0][1], kv[0][2])):
    if step == "ddl":
        continue
    out.append(f"| {tier} | {layout} | {step} | {n} | {wall / 60:,.1f} | {task / 60:,.1f} |")
Path("results").mkdir(exist_ok=True)
Path("results/build_cost.md").write_text("\n".join(out) + "\n")
print("\n".join(out))
