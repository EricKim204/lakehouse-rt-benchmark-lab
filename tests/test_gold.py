import re
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from data import local
from data.generate import generate
from data.gold import BASE, GOLD, MIN_GOLD_BYTES, _queries, build_manifest
from data.local import prepare


def test_local_interrupted_publication(tmp_path, monkeypatch):
    path = tmp_path / "finance.duckdb"

    def interrupt(*args, **kwargs):
        build_manifest(*args, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(local, "build_manifest", interrupt)
        with pytest.raises(KeyboardInterrupt):
            prepare(tmp_path)
        assert not list(tmp_path.iterdir())
    prepare(tmp_path)
    with duckdb.connect(str(path)) as database:
        database.execute("CREATE INDEX preserved ON invoices(invoice_id)")
        previous = database.execute("SELECT * FROM scale_manifest ORDER BY table_name").fetchall()
    monkeypatch.setattr(local, "build_manifest", interrupt)
    with pytest.raises(KeyboardInterrupt):
        prepare(tmp_path)
    with duckdb.connect(str(path)) as database:
        assert database.execute("SELECT * FROM scale_manifest ORDER BY table_name").fetchall() == previous
        assert database.execute("SELECT index_name FROM duckdb_indexes()").fetchall() == [("preserved",)]


def test_local_recovers_partial_without_replacing_existing_tables(tmp_path):
    path = tmp_path / "finance.duckdb"
    statements = []
    generate(statements.append, "main", "tiny", 42, "duckdb")
    with duckdb.connect(str(path)) as database:
        database.execute(statements[0])
        database.execute("CREATE INDEX preserved ON invoices(invoice_id)")
    prepare(tmp_path)
    with duckdb.connect(str(path)) as database:
        assert database.execute("SELECT index_name FROM duckdb_indexes()").fetchall() == [("preserved",)]
        database.execute("UPDATE monthly SET budget = budget + 1 WHERE customer_id = 1")
    with pytest.raises(ValueError, match="monthly"):
        prepare(tmp_path)
    with duckdb.connect(str(path)) as database:
        assert database.execute("SELECT count(*) FROM scale_manifest").fetchone() == (9,)


@pytest.mark.parametrize("facts, gold_bytes, publish", [
    (9_999_999_999, 100_000_000_000, False),
    (10_000_000_000, 99_999_999_999, False),
    (10_000_000_000, 100_000_000_000, True),
    (10_000_000_000, None, False),
])
def test_sf1_publication_lint(facts, gold_bytes, publish):
    counts = {"invoices": 1_000_000_000, "spend": 1_800_000_000,
              "journal": facts - 2_800_000_000, "monthly": 120_000_000}
    statements = []

    def execute(sql):
        statements.append(sql)
        if sql.startswith("DESCRIBE DETAIL"):
            size = gold_bytes - 4 if sql.endswith("gold_sales") else 1
            row = {"format": "delta", "sizeInBytes": size, "numFiles": 1}
        elif "AS records" in sql:
            table = sql.split()[-3].split(".")[-1]
            row = (counts.get(table, 1), "2016-01-01", "2025-12-31", 123)
        else:
            row = (0,)
        return SimpleNamespace(first=lambda: row, fetchone=lambda: row, collect=list)

    args = ("main", "sf1", 42, "duckdb") if gold_bytes is None else ("lab.finance", "sf1", 42, "spark")
    if publish:
        build_manifest(execute, *args, counts=counts, started=0)
        assert statements[-1].startswith("INSERT INTO lab.finance.scale_manifest")
    else:
        with pytest.raises(ValueError, match="sf1"):
            build_manifest(execute, *args, counts=counts, started=0)
        assert not any("scale_manifest" in sql for sql in statements)


def test_local_measurements_and_rollups(tmp_path):
    counts = prepare(tmp_path)
    assert counts == {"invoices": 12000, "spend": 21600, "journal": 88800, "monthly": 12000}
    assert prepare(tmp_path) == counts
    with duckdb.connect(str(tmp_path / "finance.duckdb")) as database:
        rows = database.execute("""SELECT table_name, min(row_count) FROM scale_manifest
            WHERE active_bytes IS NULL AND num_files IS NULL AND bytes_per_row IS NULL
            AND scale = 'tiny' AND seed = 42 AND generator_version = 'finance-v2'
            AND year(min_date) = 2016 AND year(max_date) = 2025 AND setup_seconds > 0
            GROUP BY table_name HAVING count(DISTINCT manifest_id) = 2
            AND count(DISTINCT fingerprint) = 1 AND count(*) = 2""").fetchall()
        assert dict(rows) == {
            table: database.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in BASE | GOLD
        }
        assert database.execute("""SELECT count(*) FROM gold_pnl
            WHERE profit <> revenue - expense OR variance <> expense - budget""").fetchone() == (0,)
        assert database.execute("""WITH activity AS (
            SELECT customer_id, invoice_date AS dt, paid_amount AS cash FROM invoices
            WHERE paid_amount > 0 UNION ALL SELECT customer_id, spend_date, -amount FROM spend
        ), daily AS (
            SELECT customer_id, dt AS cash_date, sum(cash) AS net_cash
            FROM activity GROUP BY customer_id, dt
        ) SELECT * FROM daily FULL JOIN gold_cash_flow USING (customer_id, cash_date)
            WHERE daily.net_cash IS DISTINCT FROM gold_cash_flow.net_cash""").fetchall() == []
        assert database.execute("""SELECT count(*) FROM gold_balances AS balances
            WHERE payable = 0 AND snapshot_date = last_day(snapshot_date) AND receivable = (
                SELECT sum(amount-paid_amount) FROM invoices AS sales
                WHERE sales.customer_id = balances.customer_id
                AND sales.invoice_date <= balances.snapshot_date)""").fetchone() == (12000,)


@pytest.fixture
def notebook(monkeypatch):
    directory = Path(__file__).resolve().parents[1] / "data"
    monkeypatch.syspath_prepend(str(directory))
    for name in ("generate", "checks", "gold"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    widgets = {"catalog": "lab", "schema": "finance"}
    controls = SimpleNamespace(text=widgets.setdefault, get=widgets.__getitem__)
    with duckdb.connect() as database:
        generate(database.execute, "main", "tiny", 42, "duckdb")
        statements = []
        detail = {"format": "delta", "sizeInBytes": 10000, "numFiles": 2}

        def sql(statement):
            statements.append(statement)
            if statement.startswith("DESCRIBE DETAIL"):
                return SimpleNamespace(first=lambda: detail)
            if statement.startswith("OPTIMIZE"):
                return SimpleNamespace(collect=list)
            target = statement.split()[5] if statement.startswith("CREATE TABLE") else ""
            if target.split(".")[-1] in BASE:
                return None
            local = statement.replace("lab.finance.", "main.").replace(" USING DELTA", "")
            database.execute(local.replace("xxhash64(*)", "hash(records)"))
            return SimpleNamespace(first=database.fetchone)

        def run():
            runpy.run_path(str(directory / "setup.py"), init_globals={
                "spark": SimpleNamespace(sql=sql), "dbutils": SimpleNamespace(widgets=controls),
            })

        yield database, run, statements, detail


def test_setup_measurement_lint(notebook, capsys):
    database, run, statements, detail = notebook
    detail["sizeInBytes"] = MIN_GOLD_BYTES // (len(BASE) + len(GOLD)) + 1
    run()
    assert "'gold_minimum_met': False" in capsys.readouterr().out
    assert database.execute("""SELECT sum(active_bytes), sum(num_files), count(*)
        FROM scale_manifest WHERE layer = 'gold' AND bytes_per_row = active_bytes / row_count
        """).fetchone() == (len(GOLD) * detail["sizeInBytes"], len(GOLD) * 2, len(GOLD))
    assert statements[-1].startswith("INSERT INTO lab.finance.scale_manifest")
    assert sum(sql.startswith("INSERT") for sql in statements) == 1
    for table in BASE | GOLD:
        describe = statements.index(f"DESCRIBE DETAIL lab.finance.{table}")
        if table in GOLD:
            assert statements.index(f"OPTIMIZE lab.finance.{table}") < describe
    for statement in statements:
        forbidden = r"\b(drop|truncate|overwrite|replace|vacuum)\b"
        assert not re.search(forbidden, statement, re.IGNORECASE)
    for query in _queries("lab.finance").values():
        forbidden = r"\b(range|rand|uuid|current_date|double|float|cross join)\b"
        assert not re.search(forbidden, query, re.IGNORECASE)


def test_setup_rejects_stale_gold(notebook):
    database, run, _, _ = notebook
    run()
    database.execute("UPDATE gold_sales SET amount = NULL WHERE invoice_id = 1")
    with pytest.raises(ValueError, match="gold_sales"):
        run()
    assert database.execute("SELECT count(DISTINCT manifest_id) FROM scale_manifest").fetchone() == (1,)


@pytest.mark.parametrize("bad", [{"numFiles": 0}, {"sizeInBytes": None}, {"format": "parquet"}])
def test_invalid_measurement_blocks_insert(notebook, bad):
    _, run, statements, detail = notebook
    detail.update(bad)
    with pytest.raises(ValueError, match="invalid active"):
        run()
    assert not any(sql.startswith("INSERT") for sql in statements)
