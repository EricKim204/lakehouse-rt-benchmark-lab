"""Read-only reconciliation. Only scalar summaries leave the SQL engine."""

if __package__:
    from .generate import budget_sql, parameters
else:
    from generate import budget_sql, parameters


def validate(execute, namespace, scale, seed, dialect):
    """Use DuckDB execute or Spark SQL; raise ValueError instead of returning partial counts."""
    size = parameters(namespace, scale, seed, dialect)
    counts = {}

    def check(table, expected, sql):
        result = execute(sql)
        count, errors = result.fetchone() if dialect == "duckdb" else result.first()
        if count != expected or errors != 0:
            raise ValueError(f"{table}: expected {expected} rows, got {count}, errors={errors}")
        counts[table] = count

    for table, key, date, expected in (
        ("invoices", "invoice_id", "invoice_date", size.invoices),
        ("spend", "spend_id", "spend_date", size.spend),
    ):
        payment = "AND paid_amount BETWEEN 0 AND amount" if table == "invoices" else ""
        multiplier, modulus, offset = (
            (104729, 990000, 0) if table == "invoices" else (65537, 375000, 11)
        )
        check(table, expected, f"""
            SELECT COUNT(*), COUNT(*) - COUNT(DISTINCT {key}) + SUM(CASE WHEN
                {key} BETWEEN 1 AND {expected}
                AND customer_id = 1 + ({key} - 1) % {size.customers}
                AND {date} BETWEEN DATE '2016-01-01' AND DATE '2025-12-31'
                AND day({date}) = 1 + (({key} - 1) * 17 + {seed} + {offset}) % 28
                AND amount * 100 = (1000 + (({key} - 1) * {multiplier}
                    + {seed * 7919 % modulus}) % {modulus})
                    * CASE WHEN customer_id % 20 = 0 THEN 5 ELSE 1 END
                {payment} THEN 0 ELSE 1 END)
            FROM {namespace}.{table}""")

    check("journal", size.journal, f"""
        WITH expected AS (
            SELECT 'invoice' AS kind, invoice_id AS source_id, customer_id,
                invoice_date AS posted_date, amount FROM {namespace}.invoices
            UNION ALL
            SELECT 'receipt', invoice_id, customer_id, invoice_date, paid_amount
            FROM {namespace}.invoices WHERE paid_amount > 0
            UNION ALL
            SELECT 'spend', spend_id, customer_id, spend_date, amount FROM {namespace}.spend
        ), actual AS (
            SELECT kind, source_id, customer_id, posted_date, COUNT(*) AS lines,
                SUM(debit) AS dr, SUM(credit) AS cr,
                SUM(CASE WHEN (debit > 0 AND credit = 0 AND account = CASE kind
                    WHEN 'invoice' THEN 'receivable' WHEN 'receipt' THEN 'cash'
                    WHEN 'spend' THEN 'expense' END)
                    OR (credit > 0 AND debit = 0 AND account = CASE kind
                    WHEN 'invoice' THEN 'revenue' WHEN 'receipt' THEN 'receivable'
                    WHEN 'spend' THEN 'cash' END) THEN 0 ELSE 1 END) AS invalid
            FROM {namespace}.journal GROUP BY kind, source_id, customer_id, posted_date
        ) SELECT SUM(lines), SUM(CASE WHEN lines = 2 AND invalid = 0
            AND dr = amount AND cr = amount THEN 0 ELSE 1 END)
        FROM expected FULL OUTER JOIN actual USING (kind, source_id, customer_id, posted_date)""")

    check("monthly", size.customers * 120, f"""
        WITH activity AS (
            SELECT customer_id, invoice_date AS dt, amount AS sales, 0 AS costs
            FROM {namespace}.invoices
            UNION ALL
            SELECT customer_id, spend_date, 0, amount FROM {namespace}.spend
        ), expected AS (
            SELECT customer_id, CAST(date_trunc('month', dt) AS DATE) AS period,
                SUM(sales) AS sales_total, SUM(costs) AS costs_total
            FROM activity GROUP BY customer_id, CAST(date_trunc('month', dt) AS DATE)
        ) SELECT COUNT(*), SUM(CASE WHEN sales_total = revenue AND costs_total = expense
            AND budget = {budget_sql(size, seed)} THEN 0 ELSE 1 END)
        FROM expected FULL OUTER JOIN {namespace}.monthly USING (customer_id, period)""")
    return counts
