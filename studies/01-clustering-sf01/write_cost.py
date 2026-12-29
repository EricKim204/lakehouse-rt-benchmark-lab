"""Write-side cost of each layout: wall and task time of the CTAS and OPTIMIZE statements.

Reads statement IDs from logs/variants.log and logs/auto-train.log, pulls their metrics
from the Query History API and writes results/write_cost.md. Task time is the closest
proxy for compute spent; it is not a DBU or dollar figure.
"""
import re
from pathlib import Path

from common import client
from report import fetch_history

lines = []
for log in ("logs/variants.log", "logs/auto-train.log"):  # tee setup.py output here
    for line in Path(log).read_text().splitlines():
        m = re.match(r"\s+(\w+)\.(\w+) (create|optimize full|optimize extended|optimize): "
                     r"(\d+)s \(([\w-]+)\)", line)
        if m:
            lines.append(m.groups())
hist = fetch_history(client(), {g[4] for g in lines})
out = ["| layout | table | step | wall s | task s |", "|---|---|---|---:|---:|"]
totals = {}
for layout, table, step, wall, sid in lines:
    task = (hist.get(sid, {}).get("total_task_duration_ms") or 0) / 1e3
    totals[layout] = totals.get(layout, 0) + task
    out.append(f"| {layout} | {table} | {step} | {wall} | {task:,.0f} |")
out += ["", "| layout | total task s |", "|---|---:|"]
out += [f"| {k} | {v:,.0f} |" for k, v in totals.items()]
Path("results/write_cost.md").write_text("\n".join(out) + "\n")
print("\n".join(out))
