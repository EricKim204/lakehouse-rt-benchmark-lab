"""Query set for the size-ladder study: Gold single-table, raw single-table and joins.

Each query takes one key kind as positional parameters:
  customer  one customer_id (half the keys come from the busiest 1% of customers)
  invoice   one invoice_id
  month     the first day of one month
"""

import datetime as dt

QUERIES = {
    # --- Gold: one pre-aggregated table, what a BI tile should normally read ---------
    "gold_trend": ("gold", "customer", """
SELECT period, revenue, receipts, receivable_change
FROM {ns}.gold_customer_month WHERE customer_id = ? ORDER BY period"""),
    "gold_kpi": ("gold", "customer", """
SELECT sum(revenue) AS revenue, sum(receipts) AS receipts,
       sum(receivable_change) AS open_receivables, sum(invoices) AS invoices
FROM {ns}.gold_customer_month WHERE customer_id = ?"""),
    "gold_month": ("gold", "month", """
SELECT region, segment, sum(revenue) AS revenue, count(*) AS active_customers
FROM {ns}.gold_customer_month WHERE period = ?
GROUP BY region, segment ORDER BY region, segment"""),
    # --- Raw single table ----------------------------------------------------------------
    "raw_invoice": ("raw", "invoice", """
SELECT invoice_id, customer_id, invoice_date, due_date, currency, amount, paid_amount, status
FROM {ns}.invoices WHERE invoice_id = ?"""),
    "raw_ledger": ("raw", "customer", """
SELECT year(posted_date) AS fiscal_year, account, sum(debit) AS debit, sum(credit) AS credit
FROM {ns}.journal WHERE customer_id = ?
GROUP BY year(posted_date), account ORDER BY fiscal_year, account"""),
    # --- Joins across raw tables ---------------------------------------------------------
    # Open invoices for one customer with their posting lines. The journal side is only
    # reachable through the join key (source_id), as in most hand-written drill-downs.
    "join_drill": ("join", "customer", """
SELECT i.invoice_id, i.invoice_date, i.amount, i.paid_amount, j.account, j.debit, j.credit,
       j.posted_date
FROM {ns}.invoices i JOIN {ns}.journal j ON j.source_id = i.invoice_id
WHERE i.customer_id = ? AND i.status <> 'paid'
ORDER BY i.invoice_date DESC, i.invoice_id, j.line_id LIMIT 50"""),
    # Customer 360: dimension + headers + ledger, filtered on the shared customer key.
    "join_360": ("join", "customer", """
SELECT c.customer_name, c.segment, c.region, count(DISTINCT i.invoice_id) AS invoices,
       sum(i.amount) AS billed, sum(i.amount - i.paid_amount) AS outstanding,
       max(i.invoice_date) AS last_invoice
FROM {ns}.customers c JOIN {ns}.invoices i ON i.customer_id = c.customer_id
WHERE c.customer_id = ?
GROUP BY c.customer_name, c.segment, c.region"""),
    # Month close by region and segment: date range on the fact, join to the dimension.
    "join_month_close": ("join", "month", """
SELECT c.region, c.segment, count(*) AS invoices, sum(i.amount) AS billed,
       sum(i.amount - i.paid_amount) AS outstanding
FROM {ns}.invoices i JOIN {ns}.customers c ON c.customer_id = i.customer_id
WHERE i.invoice_date >= ? AND i.invoice_date < add_months(?, 1)
GROUP BY c.region, c.segment ORDER BY c.region, c.segment"""),
    # Cost-centre revenue for enterprise customers in one month: the broadest query.
    "join_cc_pnl": ("join", "month", """
SELECT j.cost_centre, sum(j.credit) AS revenue, count(DISTINCT j.customer_id) AS customers
FROM {ns}.journal j JOIN {ns}.customers c ON c.customer_id = j.customer_id
WHERE j.account = 'revenue' AND c.segment = 'Enterprise'
  AND j.posted_date >= ? AND j.posted_date < add_months(?, 1)
GROUP BY j.cost_centre ORDER BY revenue DESC, j.cost_centre LIMIT 20"""),
}

# Burst mix: what a dashboard plus a few drill-downs would send.
BURST_MIX = ["gold_trend", "gold_kpi", "raw_invoice", "raw_ledger", "join_drill", "join_360",
             "gold_trend", "gold_kpi"]


def keys_for(rng, n, tier):
    hot = max(1, tier.customers // 100)
    out = []
    for i in range(n):
        month = rng.randrange(120)
        out.append({
            "customer": rng.randint(1, hot) if i % 2 else rng.randint(1, tier.customers),
            "invoice": rng.randint(1, tier.per_month * 120),
            "month": dt.date(2016 + month // 12, month % 12 + 1, 1),
        })
    return out


def render(name, ns, key, tag=""):
    _, kind, sql = QUERIES[name]
    values = [key["month"], key["month"]] if kind == "month" and sql.count("?") == 2 else [key[kind]]
    return tag + sql.format(ns=ns).strip(), values


def render_inline(name, ns, key):
    sql, values = render(name, ns, key)
    for v in values:
        lit = f"DATE '{v.isoformat()}'" if isinstance(v, dt.date) else str(int(v))
        sql = sql.replace("?", lit, 1)
    return sql
