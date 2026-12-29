"""USD serving tables and append-only measurement history for frozen finance fixtures."""

from time import monotonic
from uuid import uuid4

if __package__:
    from .generate import parameters
else:
    from generate import parameters


BASE = {
    "invoices": ("source", "invoice", "invoice_date"),
    "spend": ("source", "spend transaction", "spend_date"),
    "journal": ("journal", "posting line", "posted_date"),
    "monthly": ("summary", "customer month", "period"),
}
GOLD = {
    "gold_sales": ("gold", "invoice", "invoice_date"),
    "gold_spend": ("gold", "spend transaction", "spend_date"),
    "gold_cash_flow": ("gold", "customer active cash day", "cash_date"),
    "gold_balances": ("gold", "customer month end", "snapshot_date"),
    "gold_pnl": ("gold", "customer month", "period"),
}
MIN_GOLD_BYTES = 100_000_000_000
MIN_FACT_ROWS = 10_000_000_000


def _queries(namespace):
    return {
        "gold_sales": f"""SELECT invoice_id, customer_id, invoice_date,
            CAST(date_trunc('month', invoice_date) AS DATE) AS period,
            amount, paid_amount, amount - paid_amount AS outstanding,
            CASE WHEN paid_amount = 0 THEN 'open' WHEN paid_amount = amount THEN 'paid'
                ELSE 'partial' END AS payment_status
            FROM {namespace}.invoices""",
        "gold_spend": f"""SELECT spend_id, customer_id, spend_date,
            CAST(date_trunc('month', spend_date) AS DATE) AS period, amount,
            year(spend_date) AS fiscal_year, quarter(spend_date) AS fiscal_quarter
            FROM {namespace}.spend""",
        "gold_cash_flow": f"""SELECT customer_id, posted_date AS cash_date,
            SUM(debit) AS receipts, SUM(credit) AS payments, SUM(debit - credit) AS net_cash
            FROM {namespace}.journal WHERE account = 'cash'
            GROUP BY customer_id, posted_date""",
        "gold_balances": f"""WITH changes AS (
            SELECT customer_id, last_day(invoice_date) AS snapshot_date,
                SUM(amount - paid_amount) AS movement
            FROM {namespace}.invoices GROUP BY customer_id, last_day(invoice_date)
        ) SELECT customer_id, snapshot_date,
            SUM(movement) OVER (PARTITION BY customer_id ORDER BY snapshot_date
                ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS receivable,
            CAST(0 AS DECIMAL(18,2)) AS payable FROM changes""",
        "gold_pnl": f"""SELECT customer_id, period, revenue, expense, budget,
            revenue - expense AS profit, expense - budget AS variance
            FROM {namespace}.monthly""",
    }


def _first(execute, sql, dialect):
    result = execute(sql)
    return result.first() if dialect == "spark" else result.fetchone()


def _build_gold(execute, namespace, dialect):
    for table, query in _queries(namespace).items():
        target = f"{namespace}.{table}"
        if dialect == "spark":
            execute(f"CREATE TABLE IF NOT EXISTS {target} USING DELTA AS {query}")
            execute(f"OPTIMIZE {target}").collect()
        else:
            execute(f"CREATE TABLE IF NOT EXISTS {target} AS {query}")
        # Both directions preserve multiplicities and catch stale tables on setup reuse.
        mismatch = _first(execute, f"""WITH expected_rows AS ({query}),
            missing AS (SELECT * FROM expected_rows EXCEPT ALL SELECT * FROM {target}),
            extra AS (SELECT * FROM {target} EXCEPT ALL SELECT * FROM expected_rows)
            SELECT (SELECT COUNT(*) FROM missing) + (SELECT COUNT(*) FROM extra)""", dialect)
        if mismatch[0] != 0:
            raise ValueError(f"{table}: Gold reconciliation failed")


def _layout(execute, target):
    detail = execute(f"DESCRIBE DETAIL {target}").first()
    size, files = detail["sizeInBytes"], detail["numFiles"]
    if detail["format"] != "delta" or any(type(metric) is not int or metric <= 0
                                          for metric in (size, files)):
        raise ValueError(f"{target}: invalid active Delta file metrics")
    return size, files


def build_manifest(execute, namespace, scale, seed, dialect, *, counts, started):
    """After base validation, reconcile Gold and append all measurements in one insert."""
    parameters(namespace, scale, seed, dialect)
    if counts.keys() != BASE.keys():
        raise ValueError("expected all four validated base counts")
    _build_gold(execute, namespace, dialect)
    spark = dialect == "spark"
    digest = "xxhash64(*)" if spark else "hash(records)"
    rows = []
    gold_bytes = 0 if spark else None
    fact_rows = 0
    for table, (layer, grain, date) in (BASE | GOLD).items():
        target = f"{namespace}.{table}"
        count, first, last, fingerprint = _first(execute, f"""
            SELECT COUNT(*), MIN({date}), MAX({date}), SUM(CAST({digest} AS DECIMAL(38,0)))
            FROM {target} AS records""", dialect)
        if not count or count != counts.get(table, count) or first is None or last is None:
            raise ValueError(f"{table}: empty or changed during measurement")
        if layer in ("source", "journal"):
            fact_rows += count
        metrics = "NULL, NULL, NULL"
        if spark:
            size, files = _layout(execute, target)
            metrics = f"{size}, {files}, {size / count}"
            if layer == "gold":
                gold_bytes += size
        rows.append(f"('{layer}', '{table}', '{grain}', {count}, {metrics}, "
                    f"'{int(fingerprint)}', DATE '{first}', DATE '{last}')")

    if scale == "sf1" and (
        fact_rows < MIN_FACT_ROWS or gold_bytes is None or gold_bytes < MIN_GOLD_BYTES
    ):
        raise ValueError(f"sf1 requires >= {MIN_FACT_ROWS} facts and >= {MIN_GOLD_BYTES} "
                         f"active Gold bytes; measured {fact_rows} facts, {gold_bytes} bytes")

    storage = " USING DELTA" if spark else ""
    manifest = f"{namespace}.scale_manifest"
    execute(f"""CREATE TABLE IF NOT EXISTS {manifest} (
        manifest_id STRING, measured_at TIMESTAMP, generator_version STRING, scale STRING,
        seed INT, layer STRING, table_name STRING, grain STRING, row_count BIGINT,
        active_bytes BIGINT, num_files BIGINT, bytes_per_row DOUBLE, fingerprint STRING,
        min_date DATE, max_date DATE, setup_seconds DOUBLE){storage}""")
    manifest_id = uuid4().hex
    elapsed = monotonic() - started
    execute(f"""INSERT INTO {manifest}
        SELECT '{manifest_id}', current_timestamp, 'finance-v2', '{scale}', {seed},
            measurements.*, {elapsed} FROM (VALUES {','.join(rows)}) AS measurements(
                layer, table_name, grain, row_count, active_bytes, num_files,
                bytes_per_row, fingerprint, min_date, max_date)""")
    return {"manifest_id": manifest_id, "scale": scale, "gold_active_bytes": gold_bytes,
            "gold_minimum_met": gold_bytes >= MIN_GOLD_BYTES if spark else None,
            "setup_seconds": elapsed}
