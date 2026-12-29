"""Retain the last observed paired inventory without adding SQL to a measured run."""

TABLES = {
    "invoices",
    "spend",
    "monthly",
    "journal",
    "gold_sales",
    "gold_spend",
    "gold_pnl",
    "gold_balances",
    "gold_cash_flow",
}


def observed_inventory(run, inventory_sql, warehouses):
    if not run or run["status"] != "completed" or run["config"]["query"] != "inventory":
        return None
    context = run.get("context") or {}
    if context.get("warehouses") != warehouses or context.get("queries") != [inventory_sql]:
        return None
    events = run["events"]
    if len(events) != 2 or {event["target"] for event in events} != {"a", "b"}:
        return None
    if any(
        event["error"] or not event["digest"] or event["rows"] != len(TABLES) for event in events
    ):
        return None
    first, second = events
    rows = first["preview"]
    if first["digest"] != second["digest"] or rows != second["preview"] or len(rows) != len(TABLES):
        return None
    if {row["table_name"] for row in rows} != TABLES:
        return None
    identities = {(row["manifest_id"], row["seed"], row["scale"]) for row in rows}
    if len(identities) != 1:
        return None
    manifest, seed, scale = identities.pop()
    return {
        "inventory_run": run["id"],
        "observed_at": run["updated"],
        "manifest_id": manifest,
        "seed": seed,
        "scale": scale,
        "fingerprints": {row["table_name"]: row["fingerprint"] for row in rows},
    }
