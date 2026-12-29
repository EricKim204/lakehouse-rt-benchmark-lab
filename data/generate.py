"""Finance v1: USD, calendar years 2016–2025, one settlement at most per invoice."""

import re
from typing import NamedTuple


class Size(NamedTuple):
    invoices: int
    spend: int
    customers: int

    @property
    def journal(self):
        return 2 * (self.invoices + self.spend + self.invoices * 9 // 10)


SCALES = {
    "tiny": Size(12_000, 21_600, 100),
    "smoke": Size(120_000, 216_000, 1_000),
    "sf0.01": Size(10_000_000, 18_000_000, 10_000),
    "sf0.1": Size(100_000_000, 180_000_000, 100_000),
    "sf1": Size(1_000_000_000, 1_800_000_000, 1_000_000),
}


def parameters(namespace, scale, seed, dialect):
    if dialect not in ("duckdb", "spark"):
        raise ValueError("unsupported dialect")
    name = r"[A-Za-z_][A-Za-z0-9_]*"
    pattern = "main" if dialect == "duckdb" else rf"{name}\.{name}"
    if not isinstance(namespace, str) or not re.fullmatch(pattern, namespace):
        raise ValueError("invalid namespace")
    if scale not in SCALES:
        raise ValueError("invalid scale")
    if type(seed) is not int or not 0 <= seed <= 2_147_483_647:
        raise ValueError("seed must be a nonnegative 32-bit signed integer")
    return SCALES[scale]


def _source(count, customers, seed, dialect, sales):
    month = f"CAST(FLOOR(id / {customers}) AS INT) % 120"
    day = f"CAST((id * 17 + {seed} + {0 if sales else 11}) % 28 AS INT)"
    if dialect == "spark":
        date = f"date_add(add_months(DATE '2016-01-01', {month}), {day})"
    else:
        date = f"CAST(DATE '2016-01-01' + ({month}) * INTERVAL '1 month' AS DATE) + {day}"
    if sales:
        fields = f"""id + 1 AS invoice_id, customer_id, event_date AS invoice_date, amount,
            CAST(CASE (id + FLOOR(id / {customers}) + FLOOR(id / {120 * customers})
                + {seed}) % 10
                WHEN 0 THEN 0 WHEN 1 THEN ROUND(amount * 0.5, 2)
                ELSE amount END AS DECIMAL(18,2)) AS paid_amount"""
    else:
        fields = "id + 1 AS spend_id, customer_id, event_date AS spend_date, amount"
    return f"""WITH activity AS (
        SELECT id, id % {customers} + 1 AS customer_id, {date} AS event_date,
            1000 + (id * {104729 if sales else 65537} + CAST({seed} AS BIGINT) * 7919)
                % {990000 if sales else 375000} AS cents
        FROM range({count}) AS events(id)
    ), priced AS (
        SELECT id, customer_id, event_date,
            CAST(cents * 0.01 * CASE WHEN customer_id % 20 = 0 THEN 5 ELSE 1 END
                AS DECIMAL(18,2)) AS amount
        FROM activity
    ) SELECT {fields} FROM priced"""


def budget_sql(size, seed):
    return f"""CAST((4000 + (customer_id * 37 + month(period) * 71 + {seed}) % 2000)
            * CASE WHEN customer_id % 20 = 0 THEN 5 ELSE 1 END
            * (90 + 2 * (year(period) - 2016)) * 0.01 * {size.invoices // (120 * size.customers)}
            AS DECIMAL(18,2))"""


def generate(execute, namespace, scale, seed, dialect, *, missing_only=False):
    """Create missing Delta tables or rebuild a local fixture. Pass list.append to render."""
    size = parameters(namespace, scale, seed, dialect)
    storage = " USING DELTA" if dialect == "spark" else ""

    def create(table, query):
        ddl = 'CREATE TABLE IF NOT EXISTS' if storage or missing_only else 'CREATE OR REPLACE TABLE'
        execute(f"{ddl} {namespace}.{table}{storage} AS\n{query}")

    create("invoices", _source(size.invoices, size.customers, seed, dialect, True))
    create("spend", _source(size.spend, size.customers, seed, dialect, False))
    create("journal", f"""WITH postings AS (
        SELECT 'invoice' AS kind, invoice_id AS source_id, customer_id,
            invoice_date AS posted_date, 'receivable' AS dr, 'revenue' AS cr, amount
        FROM {namespace}.invoices
        UNION ALL
        SELECT 'receipt', invoice_id, customer_id, invoice_date, 'cash', 'receivable', paid_amount
        FROM {namespace}.invoices WHERE paid_amount > 0
        UNION ALL
        SELECT 'spend', spend_id, customer_id, spend_date, 'expense', 'cash', amount
        FROM {namespace}.spend
    ) SELECT kind, source_id, customer_id, posted_date,
        CASE WHEN side = 0 THEN dr ELSE cr END AS account,
        CASE WHEN side = 0 THEN amount ELSE 0 END AS debit,
        CASE WHEN side = 1 THEN amount ELSE 0 END AS credit
    FROM postings CROSS JOIN range(2) AS sides(side)""")
    create("monthly", f"""WITH totals AS (
        SELECT customer_id, CAST(date_trunc('month', posted_date) AS DATE) AS period,
            SUM(credit) AS revenue, SUM(debit) AS expense
        FROM {namespace}.journal WHERE account IN ('revenue', 'expense')
        GROUP BY customer_id, CAST(date_trunc('month', posted_date) AS DATE)
    ) SELECT customer_id, period, revenue, expense,
        {budget_sql(size, seed)} AS budget
    FROM totals""")
