"""Query set for the clustering matrix.

Eight queries are dashboard tiles that each filter on one customer (or one invoice). One extra query, month_close, filters on a date range across all
customers. It is the case where arrival (date) order should beat customer clustering, so
the report shows the trade-off instead of only the queries clustering was designed for.
"""

import datetime as dt

# Dashboard tile queries, each parameterised by one key (positional ?).
QUERIES = {
    "invoice": {
        "title": 'Invoice lookup',
        "sql": """SELECT invoice_id, customer_id, invoice_date,
       amount, paid_amount, amount - paid_amount AS outstanding
FROM {ns}.invoices WHERE invoice_id = ?""",
    },
    "aging": {
        "title": 'Receivables by vintage',
        "sql": """SELECT year(invoice_date) AS vintage,
       count(*) AS open_invoices, sum(amount - paid_amount) AS outstanding
FROM {ns}.invoices WHERE customer_id = ? AND amount > paid_amount
GROUP BY year(invoice_date) ORDER BY vintage""",
    },
    "receivable_kpi": {
        "title": 'Open receivables (USD)',
        "sql": """SELECT CAST(coalesce(sum(amount - paid_amount), 0) AS DOUBLE) AS value
FROM {ns}.invoices WHERE customer_id = ? ORDER BY value""",
    },
    "spend": {
        "title": 'Annual procurement',
        "sql": """SELECT year(spend_date) AS fiscal_year,
       count(*) AS purchases, sum(amount) AS total_spend
FROM {ns}.spend WHERE customer_id = ?
GROUP BY year(spend_date) ORDER BY fiscal_year""",
    },
    "pnl": {
        "title": 'Ledger by account',
        "sql": """WITH totals AS (
  SELECT year(posted_date) AS fiscal_year, account, sum(credit - debit) AS net_credit
  FROM {ns}.journal WHERE customer_id = ? GROUP BY year(posted_date), account
)
SELECT fiscal_year, account, net_credit,
       lag(net_credit) OVER (PARTITION BY account ORDER BY fiscal_year) AS prior_balance
FROM totals ORDER BY fiscal_year, account""",
    },
    "cash_flow": {
        "title": 'Monthly cash movement and cumulative balance',
        "sql": """WITH movements AS (
  SELECT CAST(date_trunc('month', posted_date) AS DATE) AS period,
         sum(debit) AS inflow, sum(credit) AS outflow
  FROM {ns}.journal WHERE customer_id = ? AND account = 'cash'
  GROUP BY CAST(date_trunc('month', posted_date) AS DATE)
)
SELECT period, inflow, outflow, sum(inflow - outflow) OVER (ORDER BY period) AS balance
FROM movements ORDER BY period""",
    },
    "revenue": {
        "title": 'Monthly revenue trend',
        "sql": """SELECT period, revenue,
       revenue - lag(revenue) OVER (ORDER BY period) AS change_from_prior
FROM {ns}.monthly WHERE customer_id = ? ORDER BY period""",
    },
    "variance": {
        "title": 'Budget variance',
        "sql": """SELECT period, expense, budget,
       expense - budget AS variance,
       sum(expense - budget) OVER (PARTITION BY year(period) ORDER BY period) AS ytd_variance
FROM {ns}.monthly WHERE customer_id = ? ORDER BY period""",
    },
}

CUSTOMERS = 100_000  # sf0.1
INVOICES = 100_000_000

EXTRA = {
    "month_close": {
        "table": "invoices",
        "title": "Month-close top outstanding (all customers, one month)",
        "sql": """SELECT customer_id, sum(amount) AS billed,
       sum(amount - paid_amount) AS outstanding
FROM {ns}.invoices WHERE invoice_date >= ? AND invoice_date < add_months(?, 1)
GROUP BY customer_id ORDER BY outstanding DESC, customer_id LIMIT 20""",
    },
}

# What each query filters on, and which table it reads (for the report).
MATRIX = {
    "invoice": ("invoice", "invoices"),          # point lookup by invoice_id
    "aging": ("customer", "invoices"),           # customer filter, invoices
    "receivable_kpi": ("customer", "invoices"),
    "spend": ("customer", "spend"),
    "pnl": ("customer", "journal"),              # largest table
    "cash_flow": ("customer", "journal"),
    "revenue": ("customer", "monthly"),
    "variance": ("customer", "monthly"),
    "month_close": ("month", "invoices"),        # date range, all customers
}


def sql_for(name):
    return EXTRA[name]["sql"] if name in EXTRA else QUERIES[name]["sql"]


def keys_for(rng, n):
    """n parameter sets, each with a customer, an invoice and a month start."""
    out = []
    for _ in range(n):
        month = rng.randrange(120)
        out.append({
            "customer": rng.randint(1, CUSTOMERS),
            "invoice": rng.randint(1, INVOICES),
            "month": dt.date(2016 + month // 12, month % 12 + 1, 1),
        })
    return out


def params(name, key):
    kind = MATRIX[name][0]
    return [key["month"], key["month"]] if kind == "month" else [key[kind]]


def render(name, ns, key, inline=False, tag=""):
    """SQL text plus positional parameters. inline=True substitutes literals (REST API)."""
    sql = sql_for(name).format(ns=ns)
    values = params(name, key)
    if inline:
        for v in values:
            lit = f"DATE '{v.isoformat()}'" if isinstance(v, dt.date) else str(int(v))
            sql = sql.replace("?", lit, 1)
        return (tag + sql) if tag else sql
    return (tag + sql), values
