"""Build the size-ladder report from one or more run folders.

Usage: python report_ladder.py results/<tier>-<run_id> [results/<tier>-<run_id> ...]

Step 1, only for a new run that still has events.jsonl: join every statement with the Query
History API and write requests.csv and bursts.csv. Needs LCB_* set (see common.py). Those two
files hold no statement IDs, so they can be shared.

Step 2: read requests.csv and bursts.csv and write results/ladder_report.md, ladder_cells.csv
and ladder_bursts.json. Needs no workspace, so anyone can recompute the published numbers.

client_ms is measured in the benchmark client and covers execute plus fetch. Columns starting
with srv_ come from Query History. Server medians appear only when at least 95% of a cell's
statements were found there.
"""

import csv
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

LAYOUTS = ("nopo", "po", "auto")
OUT = Path(__file__).parent / "results"
KEYS = ("tier", "rep", "layout", "warehouse", "phase", "query", "i", "key", "offset_s",
        "client_ms", "rows", "digest", "error")
METRICS = {"srv_total_ms": "total_time_ms", "srv_compile_ms": "compilation_time_ms",
           "srv_exec_ms": "execution_time_ms", "srv_task_ms": "task_total_time_ms",
           "srv_files_read": "read_files_count", "srv_files_pruned": "pruned_files_count",
           "srv_read_bytes": "read_bytes", "srv_remote_bytes": "read_remote_bytes",
           "srv_result_cache": "result_from_cache"}


def fetch_history(w, warehouses, start_ms, end_ms):
    """Page through Query History for the benchmark window. One list call covers 1,000 rows."""
    found = {}
    for warehouse in warehouses:
        body = {"filter_by": {"warehouse_ids": [warehouse], "query_start_time_range": {
            "start_time_ms": start_ms, "end_time_ms": end_ms}}}
        while True:
            body |= {"max_results": 1000, "include_metrics": True}
            page = w.api_client.do("GET", "/api/2.0/sql/history/queries", body=body)
            for q in page.get("res", []):
                found[q["query_id"]] = q.get("metrics") or {}
            if not page.get("has_next_page"):
                break
            body = {"page_token": page["next_page_token"]}
    return found


def write_csv(path, rows, fields):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def collect(folder, history=None):
    """events.jsonl + Query History -> requests.csv + bursts.csv, without statement IDs."""
    events = [json.loads(line) for line in (folder / "events.jsonl").open()]
    stmts = [e for e in events if e["phase"] in ("warm", "seq", "burst")]
    first = min(e["start"] for e in stmts)
    if history is None:
        from common import WAREHOUSES, client
        last = max(e["start"] for e in stmts)
        history = fetch_history(client(), WAREHOUSES.values(), int(first * 1000) - 120_000,
                                int(last * 1000) + 180_000)
    rows = []
    for e in stmts:
        metrics = history.get(e["statement_id"], {})
        rows.append({k: e[k] for k in KEYS if k in e}
                    | {"key": json.dumps(e["key"], default=str),
                       "offset_s": round(e["start"] - first, 3)}
                    | {name: metrics.get(field) for name, field in METRICS.items()})
    write_csv(folder / "requests.csv", rows, [*KEYS, *METRICS])
    fields = ["tier", "rep", "layout", "warehouse", "sessions", "requests", "not_dispatched",
              "seq_skipped", "wall_s"]
    write_csv(folder / "bursts.csv",
              [{k: e[k] for k in fields} for e in events if e["phase"] == "burst_summary"], fields)


def number(row, name):
    return float(row[name]) if row[name] not in ("", None) else None


def med(xs):
    xs = [x for x in xs if x is not None]
    return st.median(xs) if xs else None


def p95(xs):
    """Nearest rank. None below 20 samples, because small-sample p95s mislead."""
    xs = sorted(x for x in xs if x is not None)
    return xs[-(-len(xs) * 95 // 100) - 1] if len(xs) >= 20 else None


def fmt(v, d=0):
    return "–" if v is None else f"{v:,.{d}f}"


def summarise(rows):
    """Medians for a group of requests. Server values need 95% history coverage."""
    ok = [r for r in rows if not r["error"]]
    seen = [r for r in ok if r["srv_total_ms"] != ""]
    covered = bool(ok) and len(seen) / len(ok) >= .95
    server = {name: med([number(r, name) for r in seen]) if covered else None
              for name in METRICS if name != "srv_result_cache"}
    return {"n": len(rows), "failed": len(rows) - len(ok),
            "coverage": round(len(seen) / len(ok), 3) if ok else 0,
            "client_p50_ms": med([number(r, "client_ms") for r in ok])} | server


def main(folders):
    requests, bursts = [], []
    for folder in map(Path, folders):
        if not (folder / "requests.csv").exists():
            collect(folder)
        requests += csv.DictReader((folder / "requests.csv").open())
        bursts += csv.DictReader((folder / "bursts.csv").open())

    answers = defaultdict(set)
    seq, burst = defaultdict(list), defaultdict(list)
    queries = []
    for r in requests:
        if r["phase"] == "warm":
            continue
        answers[r["tier"], r["query"], r["key"]].add(r["digest"])
        if r["phase"] == "seq":
            seq[r["tier"], r["warehouse"], r["query"], r["layout"]].append(r)
            if r["query"] not in queries:
                queries.append(r["query"])
        else:
            burst[r["tier"], r["warehouse"], r["layout"], r["rep"]].append(r)
    cells = {k: summarise(v) for k, v in seq.items()}
    write_csv(OUT / "ladder_cells.csv",
              [dict(zip(("tier", "warehouse", "query", "layout"), k, strict=True)) | v
               for k, v in sorted(cells.items())],
              ["tier", "warehouse", "query", "layout", *next(iter(cells.values()))])

    burst_rows = []
    for b in bursts:
        rows = burst[b["tier"], b["warehouse"], b["layout"], b["rep"]]
        ok = [r for r in rows if not r["error"]]
        latency = [number(r, "client_ms") for r in ok]
        wall = float(b["wall_s"])
        burst_rows.append({
            "tier": b["tier"], "warehouse": b["warehouse"], "layout": b["layout"],
            "rep": int(b["rep"]), "sent": len(rows), "failed": len(rows) - len(ok),
            "not_sent": int(b["not_dispatched"]), "wall_s": wall, "qps": round(len(ok) / wall, 2),
            "p50_ms": med(latency), "p95_ms": p95(latency),
            "task_s": round(sum(number(r, "srv_task_ms") or 0 for r in ok) / 1000, 1),
            "remote_gb": round(sum(number(r, "srv_remote_bytes") or 0 for r in ok) / 1e9, 1)})
    tier_order = sorted({t for t, *_ in cells}, key=lambda t: int(t[1:]))
    burst_rows.sort(key=lambda b: (tier_order.index(b["tier"]), b["warehouse"] == "rt",
                                   LAYOUTS.index(b["layout"]), b["rep"]))
    (OUT / "ladder_bursts.json").write_text(json.dumps(burst_rows, indent=1) + "\n")

    failed = sum(bool(r["error"]) for r in requests)
    matched = sum(r["srv_total_ms"] != "" for r in requests)
    cached = sum(r["srv_result_cache"] == "True" for r in requests)
    lines = ["# Size-ladder results", "",
             "Generated by `report_ladder.py` from `requests.csv` and `bursts.csv` in: "
             + ", ".join(f"`{Path(f).name}`" for f in folders) + ".", "",
             (f"- Statements: {len(requests):,} ({failed} failed); matched in Query History: "
             f"{matched:,}"),
             f"- Result-cache hits: {cached} (must be 0)",
             (f"- Answer mismatches across layouts and warehouses: "
             f"{sum(len(v) > 1 for v in answers.values())} of {len(answers)} query and key pairs"),
             "", ("Layouts: `nopo` (as loaded), `po` (OPTIMIZE and ANALYZE, no clustering), "
             "`auto` (`CLUSTER BY AUTO`)."), ""]
    names = {"serverless": "Serverless SQL", "rt": "Lakehouse//RT"}
    head = "| query | " + " | ".join(LAYOUTS) + " |"
    rule = "|---|" + "---:|" * len(LAYOUTS)
    for tier in tier_order:
        for wh, title in names.items():
            sel = {k[2:]: v for k, v in cells.items() if k[:2] == (tier, wh)}
            counts = "/".join(map(str, sorted({v["n"] for v in sel.values()})))
            lines += [f"## {tier}, {title}, one request at a time (n={counts} per cell)", "",
                      "Client median ms (server median ms):", "", head, rule]
            for q in queries:
                lines.append(f"| {q} | " + " | ".join(
                    f"{fmt(sel[q, lay]['client_p50_ms'])} ({fmt(sel[q, lay]['srv_total_ms'])})"
                    for lay in LAYOUTS) + " |")
            lines += ["", "Median files read / GB read:", "", head, rule]
            for q in queries:
                lines.append(f"| {q} | " + " | ".join(
                    f"{fmt(sel[q, lay]['srv_files_read'])} / "
                    f"{fmt((sel[q, lay]['srv_read_bytes'] or 0) / 1e9, 2)}"
                    for lay in LAYOUTS) + " |")
            lines.append("")
    lines += ["## Bursts", "",
              ("Latency and QPS are client-side. Task seconds and GB fetched from cloud storage "
              "come from Query History and are totals for the burst."), "",
              ("| tier | warehouse | layout | rep | sent | failed | wall s | QPS | p50 ms | p95 ms "
              "| task s | remote GB |"), "|---|---|---|" + "---:|" * 9]
    for b in burst_rows:
        lines.append(f"| {b['tier']} | {b['warehouse']} | {b['layout']} | {b['rep']} | "
                     f"{b['sent']} | {b['failed']} | {b['wall_s']:.1f} | {b['qps']:.2f} | "
                     f"{fmt(b['p50_ms'])} | {fmt(b['p95_ms'])} | {fmt(b['task_s'], 1)} | "
                     f"{fmt(b['remote_gb'], 1)} |")
    text = "\n".join(lines) + "\n"
    (OUT / "ladder_report.md").write_text(text)
    print(text)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
