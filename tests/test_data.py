import re

import duckdb
import pytest

from data.checks import validate
from data.generate import SCALES, generate


@pytest.fixture
def tiny():
    with duckdb.connect() as connection:
        generate(connection.execute, "main", "tiny", 42, "duckdb")
        yield connection


def test_tiny(tiny):
    assert validate(tiny.execute, "main", "tiny", 42, "duckdb") == {
        "invoices": 12_000, "spend": 21_600, "journal": 88_800, "monthly": 12_000,
    }
    assert tiny.execute("""
        SELECT COUNT(DISTINCT invoice_id) FILTER (WHERE invoice_id BETWEEN 1 AND 100),
            COUNT(*) FILTER (WHERE paid_amount = 0),
            COUNT(*) FILTER (WHERE paid_amount BETWEEN 0.01 AND amount - 0.01),
            COUNT(*) FILTER (WHERE paid_amount = amount) FROM invoices
    """).fetchone() == (100, 1200, 1200, 9600)
    assert tiny.execute("""
        SELECT COUNT(*) FROM (
            SELECT customer_id FROM monthly WHERE customer_id BETWEEN 1 AND 100
            GROUP BY customer_id HAVING COUNT(DISTINCT period) = 120
                AND MIN(period) = DATE '2016-01-01' AND MAX(period) = DATE '2025-12-01'
        )""").fetchone() == (100,)
    assert tiny.execute("""
        SELECT COUNT(*) FROM (
            SELECT kind, source_id FROM journal GROUP BY kind, source_id
            HAVING COUNT(*) <> 2 OR SUM(debit) <> SUM(credit)
        )""").fetchone() == (0,)


def test_repeat_setup(tiny):
    def fingerprints():
        return [tiny.execute(f"SELECT sum(hash(t)) FROM {table} t").fetchone()[0]
                for table in ("invoices", "spend", "journal", "monthly")]

    original = fingerprints()
    generate(tiny.execute, "main", "tiny", 42, "duckdb")
    assert fingerprints() == original
    generate(tiny.execute, "main", "tiny", 43, "duckdb")
    assert all(before != after for before, after in zip(original, fingerprints(), strict=True))
    with pytest.raises(ValueError, match="invoices"):
        validate(tiny.execute, "main", "tiny", 42, "duckdb")


def test_seed_collision(tiny):
    with pytest.raises(ValueError, match="invoices"):
        validate(tiny.execute, "main", "tiny", 24_750_042, "duckdb")


def test_smoke():
    with duckdb.connect() as connection:
        args = connection.execute, "main", "smoke", 2_147_483_647, "duckdb"
        generate(*args)
        assert validate(*args) == {
            "invoices": 120_000, "spend": 216_000, "journal": 888_000, "monthly": 120_000,
        }


@pytest.mark.parametrize("mutation", [
    "UPDATE invoices SET paid_amount = NULL WHERE invoice_id = 1",
    "UPDATE invoices SET paid_amount = amount + 1 WHERE invoice_id = 2",
    "UPDATE spend SET spend_id = 2 WHERE spend_id = 1",
    "UPDATE spend SET customer_id = 101 WHERE spend_id = 2",
    "UPDATE journal SET debit = debit + 1 WHERE source_id = 1 AND debit > 0",
    "UPDATE journal SET account = 'cash' WHERE account = 'revenue' AND source_id = 1",
    "UPDATE journal SET customer_id = 3 WHERE source_id = 1",
    "UPDATE monthly SET revenue = expense + 1 WHERE customer_id = 1",
    "UPDATE monthly SET budget = NULL WHERE customer_id = 2",
    "UPDATE monthly SET budget = budget + 1 WHERE customer_id = 2 AND period = '2016-01-01'",
    "DELETE FROM monthly WHERE customer_id = 1",
])
def test_corruption(tiny, mutation):
    tiny.execute(mutation)
    table = mutation.removeprefix("UPDATE ").removeprefix("DELETE FROM ").split()[0]
    with pytest.raises(ValueError, match=table):
        validate(tiny.execute, "main", "tiny", 42, "duckdb")


@pytest.mark.parametrize("args", [
    ("main; DROP TABLE spend", "tiny", 0, "duckdb"),
    ("finance", "tiny", 0, "spark"),
    ("cat.schema\n", "tiny", 0, "spark"),
    ("cat.schema", "tiny", 0, "duckdb"),
    ("main", "large", 0, "duckdb"),
    ("main", "tiny", True, "duckdb"),
    ("main", "tiny", "1;", "duckdb"),
    ("main", "tiny", -1, "duckdb"),
    ("main", "tiny", 2**31, "duckdb"),
    ("main", "tiny", 0, "other"),
])
def test_reject_before_execution(args):
    for operation in (generate, validate):
        with pytest.raises(ValueError):
            operation(pytest.fail, *args)


def test_sf1_excludes_gold():
    size = SCALES["sf1"]
    assert size.journal == 7_400_000_000
    assert size.invoices + size.spend + size.journal == 10_200_000_000


@pytest.mark.parametrize("scale,divisor", [("sf0.01", 100), ("sf0.1", 10)])
def test_calibration_scale_lint(scale, divisor):
    size = SCALES[scale]
    assert tuple(value * divisor for value in size) == SCALES["sf1"]
    assert size.journal * divisor == SCALES["sf1"].journal


@pytest.mark.parametrize("dialect,namespace", [("spark", "lab.finance"), ("duckdb", "main")])
@pytest.mark.parametrize("scale", SCALES)
def test_sql_regression_lint(dialect, namespace, scale):
    statements = []
    generate(statements.append, namespace, scale, 0, dialect)
    for sql, table in zip(statements, ("invoices", "spend", "journal", "monthly"), strict=True):
        ddl = 'CREATE TABLE IF NOT EXISTS' if dialect == 'spark' else 'CREATE OR REPLACE TABLE'
        assert sql.startswith(f"{ddl} {namespace}.{table} ")
        if dialect == 'spark':
            assert not re.search(r'\b(REPLACE|DROP|TRUNCATE|OVERWRITE)\b', sql, re.IGNORECASE)
        forbidden = r"[;{}]|\b(rand|random|current_date|now|uuid|double|float)\b"
        assert not re.search(forbidden, sql, re.IGNORECASE)
        assert ("USING DELTA" in sql) == (dialect == "spark")
    assert f"range({SCALES[scale].invoices})" in statements[0]
    assert f"range({SCALES[scale].spend})" in statements[1]
    assert ("add_months" in statements[0]) == (dialect == "spark")
    assert "UNION ALL" in statements[2] and "CROSS JOIN range(2)" in statements[2]
