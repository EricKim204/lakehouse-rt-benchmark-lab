"""Time your own SELECT statements on one or more SQL warehouses, one request at a time.

Usage:
  python scripts/compare_sql.py --profile <PROFILE> \\
      --warehouse serverless=<ID> --warehouse rt=<ID> \\
      --sql with_filter=with_filter.sql --sql literal_ids=literal_ids.sql \\
      [--params params.json] [--reps 20] [--out results.csv]

Each SQL file holds one read-only statement. Use ? markers for values that change, and list
the value sets in params.json, for example [[1001, "2026-01-01"], [1002, "2026-01-01"]].

Every combination gets one warm-up run that is excluded, then --reps timed runs per value set
in a shuffled order. client_ms covers execute plus fetch. The result cache is off and nothing
is retried. The script compares row digests, so a fast wrong answer shows up as a mismatch.

Needs the packages in studies/01-clustering-sf01/requirements.txt. It uses warehouse compute.
"""

import argparse
import csv
import hashlib
import json
import math
import random
import re
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

FIELDS = ("warehouse", "sql", "params", "rep", "client_ms", "rows", "digest", "statement_id",
          "error")


def load_sql(path):
    text = Path(path).read_text().strip().rstrip(";").strip()
    body = re.sub(r"--[^\n]*|/\*.*?\*/", " ", text, flags=re.DOTALL).strip().lower()
    if not body.startswith(("select", "with")):
        raise ValueError(f"{path}: only SELECT or WITH statements are allowed")
    return text


def digest(rows):
    """Ignores row order, because many queries don't fix it."""
    return hashlib.sha256(repr(sorted(repr(tuple(r)) for r in rows)).encode()).hexdigest()[:16]


def percentile(values, q):
    values = sorted(values)
    return values[max(0, math.ceil(q * len(values)) - 1)]


def run(connections, statements, params, reps, seed=42, clock=time.perf_counter):
    """Return one record per timed request. Failures are kept, never retried."""
    records = []
    combos = [(w, s) for w in connections for s in statements]

    def once(warehouse, name, values, rep):
        cursor = connections[warehouse].cursor()
        record = {"warehouse": warehouse, "sql": name, "params": json.dumps(values), "rep": rep,
                  "rows": None, "digest": None, "error": None}
        started = clock()
        try:
            cursor.execute(statements[name], values)
            rows = cursor.fetchall()
            record |= {"client_ms": round((clock() - started) * 1000, 2), "rows": len(rows),
                       "digest": digest(rows)}
        except Exception as err:  # noqa: BLE001  report every failure
            record |= {"client_ms": round((clock() - started) * 1000, 2),
                       "error": f"{type(err).__name__}: {err}"[:300]}
        record["statement_id"] = getattr(cursor, "query_id", None)
        cursor.close()
        return record

    for warehouse, name in combos:
        once(warehouse, name, params[0], "warm-up")
    order = random.Random(seed)
    for rep in range(reps):
        work = [(w, s, p) for w, s in combos for p in params]
        order.shuffle(work)
        records += [once(w, s, p, rep) for w, s, p in work]
    return records


def summarise(records):
    groups, answers = defaultdict(list), defaultdict(set)
    for r in records:
        groups[r["warehouse"], r["sql"]].append(r)
        if not r["error"]:
            answers[r["params"]].add(r["digest"])
    lines = ["| warehouse | sql | n | failed | p50 ms | p95 ms |", "|---|---|---:|---:|---:|---:|"]
    for (warehouse, name), rows in groups.items():
        ok = [r["client_ms"] for r in rows if not r["error"]]
        p50 = f"{statistics.median(ok):,.0f}" if ok else "–"
        p95 = f"{percentile(ok, .95):,.0f}" if len(ok) >= 20 else "–"
        lines.append(f"| {warehouse} | {name} | {len(rows)} | {len(rows) - len(ok)} "
                     f"| {p50} | {p95} |")
    different = sum(len(v) > 1 for v in answers.values())
    lines += ["", f"Value sets where any two answers differ: {different} of {len(answers)}"]
    return "\n".join(lines)


def pairs(items):
    out = dict(item.split("=", 1) for item in items)
    if len(out) != len(items):
        raise ValueError("Names must be unique")
    return out


def connect(profile, warehouse):
    from databricks import sql
    from databricks.sdk import WorkspaceClient

    w = WorkspaceClient(profile=profile)
    return sql.connect(
        server_hostname=w.config.host.removeprefix("https://").rstrip("/"),
        http_path=f"/sql/1.0/warehouses/{warehouse}",
        access_token=w.config.authenticate()["Authorization"].removeprefix("Bearer "),
        use_kernel=True,
        session_configuration={"use_cached_result": "false", "statement_timeout": "60"},
        _retry_stop_after_attempts_count=1,
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--warehouse", action="append", required=True, metavar="NAME=ID")
    ap.add_argument("--sql", action="append", required=True, metavar="NAME=FILE")
    ap.add_argument("--params", help="JSON file: a list of value lists")
    ap.add_argument("--reps", type=int, default=20)
    ap.add_argument("--out", default="compare_results.csv")
    args = ap.parse_args()
    statements = {name: load_sql(path) for name, path in pairs(args.sql).items()}
    params = json.loads(Path(args.params).read_text()) if args.params else [[]]
    if args.reps < 1 or not params or not all(isinstance(p, list) for p in params):
        sys.exit("Use --reps of at least 1, and a params file holding a list of lists.")
    connections = {name: connect(args.profile, i) for name, i in pairs(args.warehouse).items()}
    try:
        records = run(connections, statements, params, args.reps)
    finally:
        for connection in connections.values():
            connection.close()
    with open(args.out, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(records)
    print(summarise(records))


if __name__ == "__main__":
    main()
