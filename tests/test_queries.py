import math
import re

import duckdb
import pytest
from workloads import DASHBOARD, QUERIES

from data.local import prepare


@pytest.fixture(scope="module")
def finance(tmp_path_factory):
    location = tmp_path_factory.mktemp("finance")
    prepare(location)
    with duckdb.connect(str(location / "finance.duckdb")) as connection:
        yield connection


def execute(connection, query, key):
    return connection.execute(QUERIES[query]["sql"].format(ns="main"), [key])


def test_catalog_contract():
    assert 25 <= len(QUERIES) <= 30
    assert DASHBOARD == (
        "sales_kpi",
        "expense_kpi",
        "margin_kpi",
        "receivable_kpi",
        "revenue",
        "spend",
        "variance",
        "aging",
    )
    assert set(DASHBOARD) <= QUERIES.keys()
    assert "dashboard" not in QUERIES
    assert len({entry["title"] for entry in QUERIES.values()}) == len(QUERIES)
    for entry in QUERIES.values():
        assert entry.keys() == {"title", "category", "sql"}
        assert all(isinstance(value, str) and value.strip() for value in entry.values())


@pytest.mark.parametrize("query", QUERIES)
def test_sql_lint(finance, query):
    sql = QUERIES[query]["sql"].lower()
    assert sql.count("?") == 1
    assert (
        sql.count("{ns}.")
        == len(
            re.findall(
                r"\{ns\}\.(invoices|spend|monthly|journal|scale_manifest|gold_pnl|gold_sales|gold_spend|gold_balances|gold_cash_flow)\b",
                sql,
            )
        )
        > 0
    )
    assert not re.search(r"::|\b(qualify|group by all|order by all|date_diff|strftime)\b", sql)
    if query == "invoice":
        assert "where invoice_id = ?" in sql
    elif query == "inventory":
        assert "snapshot_rank = ?" in sql
    else:
        assert "customer_id = ?" in sql or "cast(? as bigint) as customer_id" in sql
        assert re.search(r"\border by [\w, ]+$", sql)
    (statement,) = finance.extract_statements(sql.format(ns="main"))
    assert statement.type == duckdb.StatementType.SELECT


@pytest.mark.parametrize("query", QUERIES)
def test_repeatable_results(finance, query):
    if query == "inventory":
        assert len(execute(finance, query, 1).fetchall()) == 9
        return
    result = execute(finance, query, 100)
    columns = [column[0] for column in result.description]
    assert len(columns) == len(set(columns))
    rows = result.fetchall()
    assert rows and rows == execute(finance, query, 100).fetchall()
    if query == "invoice":
        assert len(rows) == 1 and rows[0][0] == 100


@pytest.mark.parametrize("customer", [1, 37, 100, 101])
def test_dashboard_reconciles_to_source_transactions(finance, customer):
    sales, outstanding = finance.execute(
        "SELECT coalesce(sum(amount), 0), coalesce(sum(amount - paid_amount), 0) "
        "FROM invoices WHERE customer_id = ?",
        [customer],
    ).fetchone()
    (expense,) = finance.execute(
        "SELECT coalesce(sum(amount), 0) FROM spend WHERE customer_id = ?",
        [customer],
    ).fetchone()
    margin = 100 * (sales - expense) / sales if sales else 0
    for query, expected in zip(DASHBOARD[:4], (sales, expense, margin, outstanding), strict=True):
        result = execute(finance, query, customer)
        assert [column[0] for column in result.description] == ["value"]
        [(value,)] = result.fetchall()
        assert type(value) in (int, float) and math.isfinite(value)
        assert value == pytest.approx(float(expected), abs=1e-8)
    assert sum(row[1] for row in execute(finance, "revenue", customer).fetchall()) == sales
    assert sum(row[2] for row in execute(finance, "spend", customer).fetchall()) == expense
    assert sum(row[1] for row in execute(finance, "variance", customer).fetchall()) == expense
    assert sum(row[2] for row in execute(finance, "aging", customer).fetchall()) == outstanding


@pytest.mark.parametrize("customer", [1, 100])
def test_profit_and_cash_reconciliation(finance, customer):
    raw = execute(finance, "raw_profit", customer).fetchall()
    assert len(raw) == 120
    assert raw == execute(finance, "gold_profit", customer).fetchall()
    assert raw == [row[:4] for row in execute(finance, "gold_bridge", customer).fetchall()]
    bridge = execute(finance, "cash_bridge", customer).fetchall()
    assert len(bridge) == 10
    assert all(
        profit - unpaid == movement and difference == 0
        for _, profit, unpaid, movement, difference in bridge
    )
    assert (
        sum(row[3] for row in bridge) == execute(finance, "cash_flow", customer).fetchall()[-1][-1]
    )
    assert all(row[-1] == 0 for row in execute(finance, "trial_balance", customer).fetchall())


def test_trailing_margin_uses_complete_weighted_windows(finance):
    monthly = execute(finance, "gold_profit", 37).fetchall()
    rolling = execute(finance, "trailing_margin", 37).fetchall()
    assert len(rolling) == len(monthly) - 11
    for index, (period, sales, costs, margin) in enumerate(rolling):
        window = monthly[index : index + 12]
        assert period == window[-1][0]
        assert sales == sum(row[1] for row in window)
        assert costs == sum(row[2] for row in window)
        assert margin == pytest.approx(float(100 * (sales - costs) / sales))
