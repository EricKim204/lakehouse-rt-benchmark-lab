"""Join a matrix run with system.query.history and write report.md + cells.csv.

Usage: python report.py results/<run_id>   (with LCB_* set, see common.py)

Server metrics come from system.query.history by statement_id. That table lags a few
minutes behind execution, so the script reports how many statements it matched and
refuses to summarise a cell whose coverage is below 95%.
"""

import csv
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

from common import LAYOUTS, WAREHOUSES, client
from matrix_queries import MATRIX

# Query History API fields (available seconds after a statement ends, unlike the
# system table) mapped to the names used below.
FIELDS = {
    "total_duration_ms": "total_time_ms",
    "execution_duration_ms": "execution_time_ms",
    "compilation_duration_ms": "compilation_time_ms",
    "total_task_duration_ms": "task_total_time_ms",
    "read_files": "read_files_count",
    "pruned_files": "pruned_files_count",
    "read_bytes": "read_bytes",
    "read_rows": "rows_read_count",
    "cache_pct": "bytes_read_from_cache_percentage",
    "from_result_cache": "result_from_cache",
}


def pct(values, q):
    """Nearest-rank percentile. None below 20 samples: small-sample p95s mislead."""
    if len(values) < 20:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, round(q / 100 * len(s) + 0.5) - 1)]


def med(values):
    return st.median(values) if values else None


def fetch_history(w, ids):
    """One GET per statement with include_metrics, 16 at a time."""
    from concurrent.futures import ThreadPoolExecutor

    def one(statement_id):
        try:
            r = w.api_client.do("GET", f"/api/2.0/sql/history/queries/{statement_id}",
                                query={"include_metrics": "true"})
        except Exception:  # noqa: BLE001  a missing history row is reported as lower coverage
            return statement_id, None
        m = r.get("metrics") or {}
        row = {k: m.get(v) for k, v in FIELDS.items()}
        row |= {"status": r.get("status"), "warehouse_id": r.get("warehouse_id"),
                "queue_ms": (m.get("queue_end_time_ms") or 0) - (r.get("query_start_time_ms") or 0)
                if m.get("queue_end_time_ms") else 0}
        return statement_id, row

    with ThreadPoolExecutor(16) as pool:
        pairs = pool.map(one, sorted(i for i in ids if i))
    return {k: v for k, v in pairs if v}


def num(row, col):
    v = row.get(col) if row else None
    return None if v is None else float(v)


def main(run_dir):
    run_dir = Path(run_dir)
    events = [json.loads(line) for line in (run_dir / "events.jsonl").open()]
    stmts = [e for e in events if e["phase"] in ("seq", "burst", "warm")]
    bursts = [e for e in events if e["phase"] == "burst_summary"]
    w = client()
    hist = fetch_history(w, {e["statement_id"] for e in stmts})
    (run_dir / "history.json").write_text(json.dumps(hist, indent=1))

    # ---- correctness: every layout and warehouse must return the same rows per key ----
    answers = defaultdict(set)
    for e in stmts:
        if e["phase"] != "warm" and e["digest"]:
            answers[(e["query"], json.dumps(e["key"], default=str))].add(e["digest"])
    mismatched = [k for k, v in answers.items() if len(v) > 1]
    errors = [e for e in stmts if e["error"]]
    cached = [e for e in stmts if hist.get(e["statement_id"], {}).get("from_result_cache") is True]

    # ---- per query x layout x warehouse, sequential phase ----
    groups = defaultdict(list)
    for e in stmts:
        if e["phase"] == "seq" and not e["error"]:
            groups[(e["query"], e["layout"], e["warehouse"])].append(e)
    rows = []
    for (q, lay, wh), evs in sorted(groups.items()):
        h = [hist.get(e["statement_id"]) for e in evs]
        matched = [x for x in h if x]
        cov = len(matched) / len(evs)
        rows.append({
            "query": q, "table": MATRIX[q][1], "filter": MATRIX[q][0], "layout": lay,
            "warehouse": wh, "n": len(evs), "history_coverage": round(cov, 3),
            "client_p50_ms": med([e["client_ms"] for e in evs]),
            "client_p95_ms": pct([e["client_ms"] for e in evs], 95),
            "server_total_p50_ms": med([num(x, "total_duration_ms") for x in matched]) if cov >= .95 else None,
            "server_exec_p50_ms": med([num(x, "execution_duration_ms") for x in matched]) if cov >= .95 else None,
            "read_files_p50": med([num(x, "read_files") for x in matched if num(x, "read_files") is not None]),
            "pruned_files_p50": med([num(x, "pruned_files") for x in matched if num(x, "pruned_files") is not None]),
            "read_mb_p50": med([num(x, "read_bytes") / 1e6 for x in matched if num(x, "read_bytes") is not None]),
            "read_rows_p50": med([num(x, "read_rows") for x in matched if num(x, "read_rows") is not None]),
            "cache_pct_p50": med([num(x, "cache_pct") for x in matched if num(x, "cache_pct") is not None]),
            "task_ms_p50": med([num(x, "total_task_duration_ms") for x in matched if num(x, "total_task_duration_ms") is not None]),
        })
    with (run_dir / "cells.csv").open("w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)

    # ---- burst phase ----
    burst_rows = []
    bgroups = defaultdict(list)
    for e in stmts:
        if e["phase"] == "burst":
            bgroups[(e["layout"], e["warehouse"], e["rep"])].append(e)
    for b in bursts:
        evs = bgroups[(b["layout"], b["warehouse"], b["rep"])]
        ok = [e for e in evs if not e["error"]]
        h = [hist.get(e["statement_id"]) for e in ok]
        burst_rows.append({
            "layout": b["layout"], "warehouse": b["warehouse"], "rep": b["rep"],
            "requests": b["requests"], "sessions": b["sessions"], "failed": len(evs) - len(ok),
            "wall_s": b["wall_s"], "qps": round(len(ok) / b["wall_s"], 1),
            "client_p50_ms": med([e["client_ms"] for e in ok]),
            "client_p95_ms": pct([e["client_ms"] for e in ok], 95),
            "queue_p50_ms": med([num(x, "queue_ms") or 0 for x in h if x]),
            "task_s_total": round(sum(num(x, "total_task_duration_ms") or 0 for x in h if x) / 1e3, 1),
        })
    (run_dir / "bursts.json").write_text(json.dumps(burst_rows, indent=1))

    # ---- markdown ----
    def fmt(v, d=0):
        return "–" if v is None else f"{v:,.{d}f}"

    lines = [f"# Liquid clustering matrix — run {run_dir.name}", ""]
    lines += [(f"- Statements: {len(stmts)} ({len(errors)} failed), history matched "
               f"{sum(1 for e in stmts if e['statement_id'] in hist)}"),
              f"- Result-cache hits: {len(cached)} (must be 0)",
              f"- Answer mismatches across layouts/warehouses: {len(mismatched)} of {len(answers)} keys",
              ""]
    layout_file = run_dir.parent / "layout.json"
    if layout_file.exists():
        lay = json.loads(layout_file.read_text())
        lines += ["## Physical layout at run time", "",
                  "| table | layout | clustering columns | auto | files | size MB | mean file MB |",
                  "|---|---|---|---|---:|---:|---:|"]
        for k, v in lay.items():
            name, table = k.split(".")
            lines.append(f"| {table} | {name} | {v['clusteringColumns']} | {v['clusterByAuto']} | "
                         f"{v['numFiles']} | {v['sizeInBytes'] / 1e6:,.0f} | {v['mean_file_mb']} |")
        lines.append("")
    for wh in WAREHOUSES:
        lines += [f"## Sequential, {wh} (median of {rows[0]['n'] if rows else 0} per cell)", "",
                  "| query | table | filter | " + " | ".join(
                      f"{lay} server ms | {lay} files read | {lay} MB read" for lay in LAYOUTS) + " |",
                  "|---|---|---|" + "---:|" * (3 * len(LAYOUTS))]
        for q in MATRIX:
            cells = {r["layout"]: r for r in rows if r["query"] == q and r["warehouse"] == wh}
            parts = []
            for lay in LAYOUTS:
                r = cells.get(lay, {})
                parts += [fmt(r.get("server_total_p50_ms")), fmt(r.get("read_files_p50")),
                          fmt(r.get("read_mb_p50"), 1)]
            lines.append(f"| {q} | {MATRIX[q][1]} | {MATRIX[q][0]} | " + " | ".join(parts) + " |")
        lines.append("")
    lines += ["## Burst (closed loop)", "",
              "| warehouse | layout | rep | requests | sessions | failed | wall s | QPS | client p50 ms | client p95 ms | queue p50 ms | task s |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for b in sorted(burst_rows, key=lambda b: (b["warehouse"], b["layout"], b["rep"])):
        lines.append(f"| {b['warehouse']} | {b['layout']} | {b['rep']} | {b['requests']} | "
                     f"{b['sessions']} | {b['failed']} | {b['wall_s']} | {b['qps']} | "
                     f"{fmt(b['client_p50_ms'])} | {fmt(b['client_p95_ms'])} | "
                     f"{fmt(b['queue_p50_ms'])} | {b['task_s_total']} |")
    (run_dir / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    if errors:
        print("\nFirst errors:", *[e["error"] for e in errors[:3]], sep="\n")


if __name__ == "__main__":
    main(sys.argv[1])
