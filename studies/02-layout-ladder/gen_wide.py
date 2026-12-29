"""Wide, realistic finance rows for the size-ladder study (SQL generator, Spark dialect).

Why a separate generator: the lab's core generator (data/generate.py) produces narrow rows
that compress to about 3 bytes each, so a 100 GB table would need tens of billions of
rows. Real fact tables carry currency, cost centre, references and descriptions. These
rows add those attributes so the tiers reach 1 / 10 / 100 GB at realistic row counts.
The lab's App fixtures are untouched.

Everything is deterministic: every value is a hash of (row id, attribute, seed), so every
layout loaded from this generator holds exactly the same rows, batch by batch.

Tables per tier:
  customers            dimension, one row per customer
  invoices             one row per invoice (header)
  journal              about 3.9 posting lines per invoice (the largest table)
  gold_customer_month  pre-aggregated customer x month, built after loading
"""

from typing import NamedTuple

MONTHS = 120  # 2016-01 .. 2025-12
BATCH_MONTHS = 3  # one load per quarter: 40 commits per table (each commit costs ~20 s)
SEED = 42


class Tier(NamedTuple):
    name: str
    invoices: int  # total invoice headers across all months

    @property
    def customers(self):
        # Roughly 1,000 invoices per customer over ten years, at least 10,000 customers.
        return max(10_000, self.invoices // 1_000)

    @property
    def per_month(self):
        return self.invoices // MONTHS


# Row counts come from calibration (calibrate.py): bytes per row measured at 1M invoices.
TIERS = {
    "cal": Tier("cal", 12_000_000),  # calibration loads only 12 of the 120 months
    # Calibrated 2026-12-23: journal ~33 B/row, invoices ~22 B/row, ~3.8 lines per invoice.
    "t1": Tier("t1", 8_000_000),        # journal ~1 GB
    "t10": Tier("t10", 80_000_000),     # journal ~10 GB
    "t100": Tier("t100", 800_000_000),  # journal ~100 GB
}


def u(expr_id, k):
    """Deterministic uniform [0, 1) from a row id and an attribute number."""
    return f"(pmod(xxhash64({expr_id}, {k}, {SEED}), 1000000) / 1000000.0)"


def pick(expr_id, k, options):
    """Deterministic choice from a literal list."""
    arr = "array(" + ", ".join(f"'{o}'" for o in options) + ")"
    return f"element_at({arr}, CAST(floor({u(expr_id, k)} * {len(options)}) AS INT) + 1)"


REGIONS = ["ANZ", "APAC", "EMEA", "AMER", "UK"]
CURRENCY = {"ANZ": ("AUD", 0.66), "APAC": ("SGD", 0.74), "EMEA": ("EUR", 1.08),
            "AMER": ("USD", 1.0), "UK": ("GBP", 1.27)}
SEGMENTS = ["Enterprise", "Mid-market", "SMB"]
# Labels were renamed after the published run. No benchmark query reads product_line.
PRODUCTS = ["Hardware", "Software", "Maintenance", "Subscription", "Training",
            "Insurance", "Parts", "Rental", "Support", "Advisory"]
TERMS = ["NET14", "NET30", "NET45", "NET60", "EOM"]
DEPARTMENTS = ["Sales", "Operations", "Finance", "Service", "Logistics", "Procurement"]
ENTITIES = ["AU01", "AU02", "NZ01", "SG01", "UK01", "US01", "DE01"]
WORDS = ["monthly", "quarterly", "adjusted", "accrued", "recurring", "one-off", "pro-rata",
         "renewal", "variation", "credit", "fee", "charge", "service", "contract", "term"]


def customers_sql(tier):
    c = "(id + 1)"  # hash on customer_id itself, so invoices can re-derive the region
    return f"""SELECT id + 1 AS customer_id,
    concat('Customer ', lpad(CAST(id + 1 AS STRING), 8, '0')) AS customer_name,
    CASE WHEN {u(c, 1)} < 0.05 THEN 'Enterprise' WHEN {u(c, 1)} < 0.30 THEN 'Mid-market'
         ELSE 'SMB' END AS segment,
    {pick(c, 2, REGIONS)} AS region,
    CAST(round(5000 + {u(c, 3)} * 495000, -2) AS DECIMAL(18,2)) AS credit_limit,
    date_add(DATE '2010-01-01', CAST({u(c, 4)} * 2190 AS INT)) AS onboarded_date,
    CAST(1 + floor({u(c, 5)} * 400) AS INT) AS account_manager_id
FROM range({tier.customers})"""


def _invoice_cte(tier, month, months=BATCH_MONTHS):
    """Invoice headers for `months` months from `month`. Ids are contiguous per month and the
    month is derived from the id, so the rows are identical however the load is batched."""
    start = month * tier.per_month
    end = (month + months) * tier.per_month
    i = "id"
    month_expr = f"CAST(floor(id / {tier.per_month}) AS INT)"
    # Skewed customer sizes: squaring a uniform draw puts most invoices on a few customers.
    cust = f"CAST(1 + floor(pow({u(i, 10)}, 2.0) * {tier.customers}) AS BIGINT)"
    region = pick(cust, 2, REGIONS)  # same hash as customers_sql, so regions agree
    cur_case = " ".join(f"WHEN '{r}' THEN '{c}'" for r, (c, _) in CURRENCY.items())
    fx_case = " ".join(f"WHEN '{r}' THEN {fx}" for r, (_, fx) in CURRENCY.items())
    return f"""inv AS (
    SELECT id + 1 AS invoice_id, {cust} AS customer_id,
        date_add(add_months(DATE '2016-01-01', {month_expr}), CAST({u(i, 11)} * 28 AS INT)) AS invoice_date,
        {region} AS region, {pick(i, 12, PRODUCTS)} AS product_line,
        {pick(i, 13, TERMS)} AS payment_terms,
        CAST(round(40 + exp(3 + 6 * {u(i, 14)}), 2) AS DECIMAL(18,2)) AS amount_local,
        {u(i, 15)} AS paid_draw, {u(i, 16)} AS cc_draw, {u(i, 17)} AS rep_draw
    FROM range({start}, {end})
), inv2 AS (
    SELECT *, CASE region {cur_case} END AS currency,
        CAST(CASE region {fx_case} END * (0.97 + 0.06 * {u('invoice_id', 18)}) AS DECIMAL(12,6)) AS fx_rate
    FROM inv
), inv3 AS (
    SELECT *, CAST(round(amount_local * fx_rate, 2) AS DECIMAL(18,2)) AS amount,
        concat('CC-', lpad(CAST(CAST(floor(cc_draw * 2400) AS INT) AS STRING), 4, '0')) AS cost_centre
    FROM inv2
)"""


def invoices_month_sql(tier, month, months=BATCH_MONTHS):
    return f"""WITH {_invoice_cte(tier, month, months)}
SELECT invoice_id, customer_id, invoice_date,
    date_add(invoice_date, CASE payment_terms WHEN 'NET14' THEN 14 WHEN 'NET30' THEN 30
        WHEN 'NET45' THEN 45 WHEN 'NET60' THEN 60 ELSE 31 - day(invoice_date) END) AS due_date,
    currency, fx_rate, amount_local, amount,
    CAST(CASE WHEN paid_draw < 0.10 THEN 0 WHEN paid_draw < 0.18 THEN round(amount * 0.5, 2)
         ELSE amount END AS DECIMAL(18,2)) AS paid_amount,
    payment_terms, cost_centre, product_line,
    CAST(1 + floor(rep_draw * 900) AS INT) AS sales_rep_id,
    concat('INV-', year(invoice_date), '-', lpad(CAST(invoice_id AS STRING), 11, '0')) AS reference,
    CASE WHEN paid_draw < 0.10 THEN 'open' WHEN paid_draw < 0.18 THEN 'partial' ELSE 'paid' END AS status
FROM inv3"""


def journal_month_sql(tier, month, months=BATCH_MONTHS):
    """Balanced postings: invoice (dr receivable / cr revenue), receipt (dr cash / cr receivable)."""
    w = "line_seed"
    return f"""WITH {_invoice_cte(tier, month, months)},
paid AS (
    SELECT *, CAST(CASE WHEN paid_draw < 0.10 THEN 0 WHEN paid_draw < 0.18 THEN round(amount * 0.5, 2)
        ELSE amount END AS DECIMAL(18,2)) AS paid_amount
    FROM inv3
), lines AS (
    SELECT p.*, l.n,
        CASE WHEN l.n < 2 THEN amount ELSE paid_amount END AS value,
        CASE WHEN l.n < 2 THEN amount_local ELSE round(paid_amount / fx_rate, 2) END AS value_local,
        invoice_id * 4 + l.n AS line_seed
    FROM paid p CROSS JOIN (SELECT explode(array(0, 1, 2, 3)) AS n) l
    WHERE l.n < 2 OR paid_amount > 0
)
SELECT invoice_id * 4 + n AS line_id,
    CASE WHEN n < 2 THEN 'invoice' ELSE 'receipt' END AS source_kind,
    invoice_id AS source_id, customer_id,
    CASE WHEN n < 2 THEN invoice_date
         ELSE date_add(invoice_date, CAST(5 + {u(w, 20)} * 40 AS INT)) END AS posted_date,
    to_timestamp(concat(CAST(invoice_date AS STRING), ' ', lpad(CAST(CAST({u(w, 21)} * 24 AS INT) AS STRING), 2, '0'),
        ':', lpad(CAST(CAST({u(w, 22)} * 60 AS INT) AS STRING), 2, '0'), ':00')) AS posted_ts,
    {pick(w, 23, ENTITIES)} AS entity,
    element_at(array('receivable', 'revenue', 'cash', 'receivable'), n + 1) AS account,
    element_at(array(1200, 4000, 1000, 1200), n + 1) AS account_code,
    cost_centre, {pick(w, 24, DEPARTMENTS)} AS department,
    concat('PRJ-', lpad(CAST(CAST(floor({u(w, 25)} * 5000) AS INT) AS STRING), 5, '0')) AS project_code,
    currency, fx_rate,
    CAST(CASE WHEN n IN (0, 2) THEN value ELSE 0 END AS DECIMAL(18,2)) AS debit,
    CAST(CASE WHEN n IN (1, 3) THEN value ELSE 0 END AS DECIMAL(18,2)) AS credit,
    CAST(CASE WHEN n IN (0, 2) THEN value_local ELSE 0 END AS DECIMAL(18,2)) AS debit_local,
    CAST(CASE WHEN n IN (1, 3) THEN value_local ELSE 0 END AS DECIMAL(18,2)) AS credit_local,
    concat(CASE WHEN n < 2 THEN 'INV-' ELSE 'RCT-' END, year(invoice_date), '-',
        lpad(CAST(invoice_id AS STRING), 11, '0')) AS reference,
    concat_ws(' ', {pick(w, 26, WORDS)}, lower(product_line), {pick(w, 27, WORDS)},
        CASE WHEN n < 2 THEN 'billing' ELSE 'settlement' END, date_format(invoice_date, 'MMM yyyy'),
        concat('#', CAST(pmod(xxhash64(line_seed, 28), 100000) AS STRING))) AS description,
    CAST(floor(invoice_id / {tier.per_month}) AS INT) * 1000
        + CAST(floor({u(w, 29)} * 20) AS INT) AS batch_id
FROM lines"""


def gold_sql(ns):
    """One row per customer x month: what a BI tile would read instead of the raw ledger."""
    return f"""SELECT j.customer_id, CAST(date_trunc('month', j.posted_date) AS DATE) AS period,
    c.region, c.segment,
    SUM(CASE WHEN j.account = 'revenue' THEN j.credit ELSE 0 END) AS revenue,
    SUM(CASE WHEN j.account = 'cash' THEN j.debit ELSE 0 END) AS receipts,
    SUM(CASE WHEN j.account = 'receivable' THEN j.debit - j.credit ELSE 0 END) AS receivable_change,
    COUNT(DISTINCT CASE WHEN j.source_kind = 'invoice' THEN j.source_id END) AS invoices,
    COUNT(*) AS posting_lines
FROM {ns}.journal j JOIN {ns}.customers c USING (customer_id)
GROUP BY j.customer_id, CAST(date_trunc('month', j.posted_date) AS DATE), c.region, c.segment"""
