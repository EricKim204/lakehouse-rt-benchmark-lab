"""Reconcile an exported lab run with Databricks SQL query history."""

import argparse
import json
import re
import subprocess
from collections import Counter
from hashlib import sha256
from pathlib import Path

SIDES = ("a", "b")
MAX_DASHBOARD_USERS = 500
MAX_SQL_CONCURRENCY = 40
LOOKUP_LIMIT = 320
TILES = (
    "sales_kpi",
    "expense_kpi",
    "margin_kpi",
    "receivable_kpi",
    "revenue",
    "spend",
    "variance",
    "aging",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def history(profile, statement_id):
    result = subprocess.run(
        [
            "databricks",
            "api",
            "get",
            f"/api/2.0/sql/history/queries/{statement_id}",
            "--profile",
            profile,
            "--output",
            "json",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def interval(record, event, run_id, warehouse, sql=None):
    statement = event["statement_id"]
    require(record.get("is_final") is True, f"{statement}: history is not final")
    for field, expected in [
        ("query_id", statement),
        ("warehouse_id", warehouse),
        ("status", "FINISHED"),
    ]:
        require(record.get(field) == expected, f"{statement}: unexpected {field}")
    tags = record["query_tags"]
    require(isinstance(tags, list), f"{statement}: invalid query_tags")
    require(isinstance(sql, str) and sql.count("?") == 1, "missing SQL snapshot")
    text = record.get("query_text")
    require(
        isinstance(text, str)
        and text.strip() in (sql.strip(), sql.replace("?", str(event["key"])).strip()),
        f"{statement}: history SQL unavailable or different",
    )
    expected_tags = {
        "run_id": run_id,
        "target": event["target"],
        "query": event["query"],
        "bind_key": str(event["key"]),
        "sql_sha256": sha256(sql.encode()).hexdigest(),
    }
    for key, value in expected_tags.items():
        values = [tag.get("value") for tag in tags if tag["key"] == key]
        require(values == [value], f"{statement}: unexpected {key} tag")
    start, end = record["query_start_time_ms"], record["query_end_time_ms"]
    require(integer(start, 1) and integer(end, start + 1), f"{statement}: invalid interval")
    return start, end


def peak(intervals):
    changes = [(start, 1) for start, _ in intervals] + [(end, -1) for _, end in intervals]
    active = maximum = 0
    for _, delta in sorted(changes):
        active += delta
        maximum = max(maximum, active)
    return maximum


def check_series(series, counts):
    require(isinstance(series, list), "invalid series")
    seen = set()
    totals = Counter()
    for bucket in series:
        side, stage, second = bucket["target"], bucket["stage"], bucket["second"]
        identity = side, stage, second
        require(
            identity not in seen
            and integer(second)
            and integer(stage, 1)
            and (side, stage) in counts,
            "invalid bucket",
        )
        seen.add(identity)
        require(
            integer(bucket["failed"]) and not bucket["failed"] and integer(bucket["success"]),
            "invalid series counts",
        )
        totals[side, stage] += bucket["success"]
    require(totals == counts, "series coverage mismatch")


def check_config(config):
    mode, query, users = config["mode"], config["query"], config["concurrency"]
    require(mode in ("single", "batch", "dashboard", "sustained", "staircase"), "unknown mode")
    dashboard = mode == "dashboard"
    fixed = mode in ("single", "batch", "dashboard")
    limit = {"single": 1, "dashboard": MAX_DASHBOARD_USERS}.get(mode, 100)
    require(
        integer(users, 2 if mode == "staircase" else 1) and users <= limit, "invalid concurrency"
    )
    if dashboard:
        cap = config.get("sql_concurrency", MAX_SQL_CONCURRENCY)
        require(integer(cap, 1) and cap <= MAX_SQL_CONCURRENCY, "invalid sql_concurrency")
    require(
        isinstance(query, str) and query.strip() and (query == "dashboard") == dashboard,
        "invalid query",
    )
    require(integer(config["key"], 1) and config["key"] <= 100, "invalid key")
    seconds = config["seconds"]
    max_seconds = 30 if mode == "staircase" else 120
    require(
        integer(seconds) and (seconds == 0 if fixed else 1 <= seconds <= max_seconds),
        "invalid seconds",
    )
    stages = {users}
    if mode == "staircase":
        stages.update(step for step in (1, 5, 25, 50, 100) if step <= users)
    return stages, fixed


def check_events(run, stages, fixed):
    config = run["config"]
    dashboard = config["mode"] == "dashboard"
    width = len(TILES) if dashboard else 1
    events = run["events"]
    limit = len(SIDES) * MAX_DASHBOARD_USERS * width if dashboard else 200
    require(isinstance(events, list) and 0 < len(events) <= limit, "invalid event count")
    statements = set()
    counts = Counter()
    results = {side: {} for side in SIDES}
    for event in events:
        side, seq, stage = event["target"], event["seq"], event["stage"]
        require(side in SIDES and integer(seq, 1) and seq not in results[side], "invalid sequence")
        require(integer(stage, 1) and stage in stages, "invalid stage")
        ordinal = event.get("stage_seq", seq) if config["mode"] == "staircase" else seq
        require(integer(ordinal, 1), "invalid stage sequence")
        user, tile = divmod(ordinal - 1, width)
        require(
            event["query"] == (TILES[tile] if dashboard else config["query"]), "unexpected query"
        )
        require(
            integer(event["key"], 1) and event["key"] == (config["key"] - 1 + user) % 100 + 1,
            "unexpected key",
        )
        statement = event["statement_id"]
        require(
            isinstance(statement, str)
            and re.fullmatch(r"[A-Za-z0-9_-]+", statement)
            and statement not in statements,
            "missing, unsafe or duplicate statement_id",
        )
        statements.add(statement)
        require(
            event["error"] is None
            and integer(event["rows"])
            and isinstance(event["digest"], str)
            and event["digest"].strip(),
            "missing result",
        )
        results[side][seq] = (stage, event["rows"], event["digest"])
        counts[side, stage] += 1

    for side in SIDES:
        stats = run["summary"][side]
        total = config["concurrency"] * width if fixed else len(results[side])
        require(
            all(
                integer(stats[name]) and stats[name] == expected
                for name, expected in [("attempted", total), ("success", total), ("failed", 0)]
            ),
            f"{side}: incomplete summary or truncated events",
        )
        require(
            set(results[side]) == set(range(1, total + 1))
            and all(counts[side, stage] for stage in stages),
            f"{side}: incomplete coverage",
        )
    if "series" in run:
        check_series(run["series"], counts)
    require(results["a"] == results["b"], "unpaired or mismatched results")
    return len(results["a"])


def verify(run, profile, warehouses, *, allow_large_run=False):
    require(
        profile.strip() and all(warehouses[side].strip() for side in SIDES),
        "profile and warehouse IDs required",
    )
    require(warehouses["a"] != warehouses["b"], "expected distinct warehouses")
    run_id = run["id"]
    require(isinstance(run_id, str) and run_id.strip(), "missing run ID")
    require(run["status"] == "completed" and run["error"] is None, "run not completed cleanly")
    config = run["config"]
    stages, fixed = check_config(config)
    pairs = check_events(run, stages, fixed)
    events = run["events"]
    context = run["context"]
    require(
        context["local"] is False and context["warehouses"] == [warehouses[side] for side in SIDES],
        "wrong warehouse context",
    )
    queries = {item["id"]: item["sql"] for item in context["queries"]}
    require(
        len(queries) == len(context["queries"])
        and set(queries) == {event["query"] for event in events},
        "invalid SQL snapshots",
    )
    require(
        len(events) <= LOOKUP_LIMIT or allow_large_run is True,
        f"{len(events)} statement lookups exceed the limit of {LOOKUP_LIMIT}; "
        "pass --allow-large-run to verify every statement",
    )
    intervals = {side: [] for side in SIDES}
    for event in events:
        side = event["target"]
        record = history(profile, event["statement_id"])
        intervals[side].append(
            interval(record, event, run_id, warehouses[side], queries[event["query"]])
        )
    peaks = {side: peak(intervals[side]) for side in SIDES}
    report = {
        "run_id": run_id,
        "verified": fixed,
        "scope": "Final statement records, SQL text and client-supplied bind tags; not a performance certification",
        "mode": config["mode"],
        "history_records": len(events),
        "digest_pairs": pairs,
        "peak_overlap": peaks,
        "combined_peak": peak(intervals["a"] + intervals["b"]),
    }
    if fixed:
        report["fanout_per_target"] = pairs
        report["full_fanout"] = {side: peaks[side] == pairs for side in SIDES}
        if config["mode"] == "dashboard":
            cap = config.get("sql_concurrency", MAX_SQL_CONCURRENCY)
            report["sql_concurrency"] = cap
            report["effective_sql_concurrency"] = min(cap, pairs)
    else:
        report["reason"] = "Timed runs are diagnostic only"
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("export", type=Path)
    parser.add_argument("--profile", required=True)
    parser.add_argument(
        "--allow-large-run",
        action="store_true",
        help=f"Allow more than {LOOKUP_LIMIT} statement history lookups across both targets",
    )
    for side in SIDES:
        parser.add_argument(f"--warehouse-{side}", required=True)
    args = parser.parse_args(argv)
    try:
        run = json.loads(args.export.read_text(encoding="utf-8"))
        report = verify(
            run,
            args.profile,
            {"a": args.warehouse_a, "b": args.warehouse_b},
            allow_large_run=args.allow_large_run,
        )
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as exc:
        report = {"verified": False, "error": str(exc)}
    print(json.dumps(report))
    return 0 if report["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
