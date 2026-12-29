DASHBOARD = (
    "sales_kpi",
    "expense_kpi",
    "margin_kpi",
    "receivable_kpi",
    "revenue",
    "spend",
    "variance",
    "aging",
)


QUERIES = {
    "invoice": {
        "category": "Receivables",
        "title": "Invoice lookup",
        "sql": """SELECT invoice_id, customer_id, invoice_date,
       amount, paid_amount, amount - paid_amount AS outstanding
FROM {ns}.invoices WHERE invoice_id = ?""",
    },
    "aging": {
        "category": "Receivables",
        "title": "Receivables by vintage",
        "sql": """SELECT year(invoice_date) AS vintage,
       count(*) AS open_invoices, sum(amount - paid_amount) AS outstanding
FROM {ns}.invoices WHERE customer_id = ? AND amount > paid_amount
GROUP BY year(invoice_date) ORDER BY vintage""",
    },
    "spend": {
        "category": "Procurement",
        "title": "Annual procurement",
        "sql": """SELECT year(spend_date) AS fiscal_year,
       count(*) AS purchases, sum(amount) AS total_spend
FROM {ns}.spend WHERE customer_id = ?
GROUP BY year(spend_date) ORDER BY fiscal_year""",
    },
    "revenue": {
        "category": "Performance",
        "title": "Monthly revenue trend",
        "sql": """SELECT period, revenue,
       revenue - lag(revenue) OVER (ORDER BY period) AS change_from_prior
FROM {ns}.monthly WHERE customer_id = ? ORDER BY period""",
    },
    "variance": {
        "category": "Planning",
        "title": "Budget variance",
        "sql": """SELECT period, expense, budget,
       expense - budget AS variance,
       sum(expense - budget) OVER (PARTITION BY year(period) ORDER BY period) AS ytd_variance
FROM {ns}.monthly WHERE customer_id = ? ORDER BY period""",
    },
    "pnl": {
        "category": "Ledger",
        "title": "Ledger by account",
        "sql": """WITH totals AS (
  SELECT year(posted_date) AS fiscal_year, account, sum(credit - debit) AS net_credit
  FROM {ns}.journal WHERE customer_id = ? GROUP BY year(posted_date), account
)
SELECT fiscal_year, account, net_credit,
       lag(net_credit) OVER (PARTITION BY account ORDER BY fiscal_year) AS prior_balance
FROM totals ORDER BY fiscal_year, account""",
    },
    "sales_kpi": {
        "category": "KPI",
        "title": "Total sales (USD)",
        "sql": """SELECT CAST(coalesce(sum(revenue), 0) AS DOUBLE) AS value
FROM {ns}.monthly WHERE customer_id = ? ORDER BY value""",
    },
    "expense_kpi": {
        "category": "KPI",
        "title": "Total expenses (USD)",
        "sql": """SELECT CAST(coalesce(sum(expense), 0) AS DOUBLE) AS value
FROM {ns}.monthly WHERE customer_id = ? ORDER BY value""",
    },
    "margin_kpi": {
        "category": "KPI",
        "title": "Operating margin (%)",
        "sql": """SELECT coalesce(100 * CAST(sum(revenue - expense) AS DOUBLE)
                / nullif(sum(revenue), 0), 0) AS value
FROM {ns}.monthly WHERE customer_id = ? ORDER BY value""",
    },
    "receivable_kpi": {
        "category": "KPI",
        "title": "Open receivables (USD)",
        "sql": """SELECT CAST(coalesce(sum(amount - paid_amount), 0) AS DOUBLE) AS value
FROM {ns}.invoices WHERE customer_id = ? ORDER BY value""",
    },
    "open_invoices": {
        "category": "Receivables",
        "title": "Largest open balances",
        "sql": """SELECT invoice_id, invoice_date, amount - paid_amount AS outstanding
FROM {ns}.invoices WHERE customer_id = ? AND amount > paid_amount
ORDER BY outstanding DESC, invoice_id LIMIT 10""",
    },
    "settlements": {
        "category": "Receivables",
        "title": "Invoice settlement mix",
        "sql": """WITH classified AS (
  SELECT CASE WHEN paid_amount = 0 THEN 'Unpaid' WHEN paid_amount < amount THEN 'Partial'
              ELSE 'Paid' END AS settlement, amount, paid_amount
  FROM {ns}.invoices WHERE customer_id = ?
)
SELECT settlement, count(*) AS invoices, sum(amount) AS billed, sum(paid_amount) AS collected
FROM classified GROUP BY settlement ORDER BY settlement""",
    },
    "collections": {
        "category": "Receivables",
        "title": "Collection rate by invoice quarter",
        "sql": """SELECT year(invoice_date) AS fiscal_year, quarter(invoice_date) AS fiscal_quarter,
       100 * CAST(sum(paid_amount) AS DOUBLE) / nullif(sum(amount), 0) AS collected_pct
FROM {ns}.invoices WHERE customer_id = ?
GROUP BY year(invoice_date), quarter(invoice_date) ORDER BY fiscal_year, fiscal_quarter""",
    },
    "purchase_size": {
        "category": "Procurement",
        "title": "Monthly purchase sizes",
        "sql": """SELECT CAST(date_trunc('month', spend_date) AS DATE) AS period,
       min(amount) AS smallest, round(avg(amount), 2) AS mean_purchase, max(amount) AS largest
FROM {ns}.spend WHERE customer_id = ?
GROUP BY CAST(date_trunc('month', spend_date) AS DATE) ORDER BY period""",
    },
    "peak_spend": {
        "category": "Procurement",
        "title": "Highest spend day per year",
        "sql": """WITH daily AS (
  SELECT spend_date, sum(amount) AS total_spend FROM {ns}.spend
  WHERE customer_id = ? GROUP BY spend_date
), ranked AS (
  SELECT spend_date, total_spend, row_number() OVER (
    PARTITION BY year(spend_date) ORDER BY total_spend DESC, spend_date) AS position_in_year
  FROM daily
)
SELECT spend_date, total_spend FROM ranked WHERE position_in_year = 1 ORDER BY spend_date""",
    },
    "spend_mix": {
        "category": "Procurement",
        "title": "Quarterly share of annual spend",
        "sql": """WITH quarterly AS (
  SELECT year(spend_date) AS fiscal_year, quarter(spend_date) AS fiscal_quarter,
         sum(amount) AS purchases FROM {ns}.spend WHERE customer_id = ?
  GROUP BY year(spend_date), quarter(spend_date)
)
SELECT fiscal_year, fiscal_quarter, purchases, 100 * CAST(purchases AS DOUBLE)
       / nullif(sum(purchases) OVER (PARTITION BY fiscal_year), 0) AS share_pct
FROM quarterly ORDER BY fiscal_year, fiscal_quarter""",
    },
    "trailing_margin": {
        "category": "Performance",
        "title": "Trailing 12-month operating margin",
        "sql": """WITH rolling AS (
  SELECT period, sum(revenue) OVER months AS sales, sum(expense) OVER months AS costs,
         count(*) OVER months AS observations
  FROM {ns}.monthly WHERE customer_id = ?
  WINDOW months AS (ORDER BY period ROWS BETWEEN 11 PRECEDING AND CURRENT ROW)
)
SELECT period, sales, costs, 100 * CAST(sales - costs AS DOUBLE) / nullif(sales, 0) AS margin_pct
FROM rolling WHERE observations = 12 ORDER BY period""",
    },
    "annual_growth": {
        "category": "Performance",
        "title": "Year-over-year profit change",
        "sql": """WITH annual AS (
  SELECT year(period) AS fiscal_year, sum(revenue - expense) AS profit
  FROM {ns}.monthly WHERE customer_id = ? GROUP BY year(period)
)
SELECT fiscal_year, profit, profit - lag(profit) OVER (ORDER BY fiscal_year) AS profit_change
FROM annual ORDER BY fiscal_year""",
    },
    "seasonality": {
        "category": "Performance",
        "title": "Sales seasonality by calendar month",
        "sql": """SELECT month(period) AS calendar_month, min(revenue) AS low_sales,
       round(avg(revenue), 2) AS mean_sales, max(revenue) AS high_sales
FROM {ns}.monthly WHERE customer_id = ? GROUP BY month(period) ORDER BY calendar_month""",
    },
    "budget_usage": {
        "category": "Planning",
        "title": "Remaining annual budget by month",
        "sql": """SELECT period, sum(budget) OVER (PARTITION BY year(period))
       - sum(expense) OVER (PARTITION BY year(period) ORDER BY period) AS remaining_budget
FROM {ns}.monthly WHERE customer_id = ? ORDER BY period""",
    },
    "overruns": {
        "category": "Planning",
        "title": "Annual budget overrun frequency and cost",
        "sql": """SELECT year(period) AS fiscal_year,
       sum(CASE WHEN expense > budget THEN 1 ELSE 0 END) AS months_over,
       sum(greatest(expense - budget, 0)) AS gross_overrun
FROM {ns}.monthly WHERE customer_id = ? GROUP BY year(period) ORDER BY fiscal_year""",
    },
    "cash_flow": {
        "category": "Ledger",
        "title": "Monthly cash movement and cumulative balance",
        "sql": """WITH movements AS (
  SELECT CAST(date_trunc('month', posted_date) AS DATE) AS period,
         sum(debit) AS inflow, sum(credit) AS outflow
  FROM {ns}.journal WHERE customer_id = ? AND account = 'cash'
  GROUP BY CAST(date_trunc('month', posted_date) AS DATE)
)
SELECT period, inflow, outflow, sum(inflow - outflow) OVER (ORDER BY period) AS balance
FROM movements ORDER BY period""",
    },
    "trial_balance": {
        "category": "Ledger",
        "title": "Daily ledger balance check",
        "sql": """SELECT posted_date, sum(debit) AS debits, sum(credit) AS credits,
       sum(debit - credit) AS imbalance
FROM {ns}.journal WHERE customer_id = ? GROUP BY posted_date ORDER BY posted_date""",
    },
    "raw_profit": {
        "category": "Reconciliation",
        "title": "Monthly profit (raw invoices and spend)",
        "sql": """WITH selected AS (SELECT CAST(? AS BIGINT) AS customer_id),
activity AS (
  SELECT invoice_date AS activity_date, amount AS sales, 0 AS costs
  FROM {ns}.invoices JOIN selected USING (customer_id)
  UNION ALL
  SELECT spend_date AS activity_date, 0 AS sales, amount AS costs
  FROM {ns}.spend JOIN selected USING (customer_id)
)
SELECT CAST(date_trunc('month', activity_date) AS DATE) AS period,
       sum(sales) AS revenue, sum(costs) AS expense, sum(sales - costs) AS profit
FROM activity GROUP BY CAST(date_trunc('month', activity_date) AS DATE) ORDER BY period""",
    },
    "gold_profit": {
        "category": "Reconciliation",
        "title": "Monthly profit (Gold)",
        "sql": """SELECT period, revenue, expense, profit
FROM {ns}.gold_pnl WHERE customer_id = ? ORDER BY period""",
    },
    "gold_cash": {
        "category": "Gold",
        "title": "Daily cash movements",
        "sql": """SELECT cash_date, receipts, payments, net_cash
FROM {ns}.gold_cash_flow WHERE customer_id = ? ORDER BY cash_date""",
    },
    "gold_balances": {
        "category": "Gold",
        "title": "Month-end receivable balance",
        "sql": """SELECT snapshot_date, receivable, payable
FROM {ns}.gold_balances WHERE customer_id = ? ORDER BY snapshot_date""",
    },
    "gold_bridge": {
        "category": "Gold",
        "title": "Sales and spend by month",
        "sql": """WITH selected AS (SELECT CAST(? AS BIGINT) AS customer_id),
sales AS (SELECT period, sum(amount) AS revenue, sum(outstanding) AS outstanding
 FROM {ns}.gold_sales JOIN selected USING (customer_id) GROUP BY period),
costs AS (SELECT period, sum(amount) AS expense
 FROM {ns}.gold_spend JOIN selected USING (customer_id) GROUP BY period)
SELECT period, revenue, expense, revenue - expense AS profit, outstanding
FROM sales JOIN costs USING (period) ORDER BY period""",
    },
    "inventory": {
        "category": "Dataset",
        "title": "Measured table inventory",
        "sql": """WITH history AS (
  SELECT *, dense_rank() OVER (ORDER BY measured_at DESC, manifest_id DESC) AS snapshot_rank
  FROM {ns}.scale_manifest
)
SELECT manifest_id, scale, seed, layer, table_name, grain, row_count, active_bytes,
       num_files, min_date, max_date, fingerprint
FROM history WHERE snapshot_rank = ? ORDER BY layer, table_name""",
    },
    "cash_bridge": {
        "category": "Reconciliation",
        "title": "Annual profit to cash reconciliation",
        "sql": """WITH selected AS (SELECT CAST(? AS BIGINT) AS customer_id),
earnings AS (
  SELECT year(period) AS fiscal_year, sum(revenue - expense) AS profit
  FROM {ns}.monthly JOIN selected USING (customer_id) GROUP BY year(period)
), unpaid AS (
  SELECT year(invoice_date) AS fiscal_year, sum(amount - paid_amount) AS outstanding
  FROM {ns}.invoices JOIN selected USING (customer_id) GROUP BY year(invoice_date)
), cash AS (
  SELECT year(posted_date) AS fiscal_year, sum(debit - credit) AS movement
  FROM {ns}.journal JOIN selected USING (customer_id) WHERE account = 'cash'
  GROUP BY year(posted_date)
)
SELECT fiscal_year, profit, outstanding, movement, profit - outstanding - movement AS difference
FROM earnings JOIN unpaid USING (fiscal_year) JOIN cash USING (fiscal_year)
ORDER BY fiscal_year""",
    },
}
