import ast
import hashlib
import json
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import driver
import duckdb
import pytest

SQL = "SELECT * FROM {ns}.invoices WHERE customer_id = ? ORDER BY invoice_id"


@pytest.fixture(autouse=True)
def workloads(monkeypatch):
    queries = {"invoice": {"sql": SQL}}
    monkeypatch.setitem(sys.modules, "workloads", SimpleNamespace(QUERIES=queries))
    return queries


def test_missing_database_does_not_create_or_fall_back(tmp_path, monkeypatch, remote):
    monkeypatch.setenv("LAB_LOCAL_DIR", str(tmp_path))
    with pytest.raises(duckdb.Error):
        driver.connect("a", "run")
    assert not (tmp_path / "finance.duckdb").exists()
    remote.assert_not_called()


def test_local_owned_readers_and_complete_digest(tmp_path, monkeypatch, workloads):
    monkeypatch.setenv("LAB_LOCAL_DIR", str(tmp_path))
    with duckdb.connect(str(tmp_path / "finance.duckdb")) as database:
        database.execute("""
            CREATE TABLE invoices AS
            SELECT id AS invoice_id, 1 AS customer_id, DATE '2026-01-01' AS invoice_date,
                   123.40::DECIMAL(10,2) AS amount, NULL AS paid_amount,
                   repeat('x', 500) AS memo, 'NaN'::DOUBLE AS ratio, 9007199254740993 AS big
            FROM range(8) AS source(id)
        """)
    with (
        closing(driver.connect("a", "run")) as first,
        closing(driver.connect("b", "run")) as second,
    ):
        result = first.execute("invoice", 1)
        json.dumps(result, allow_nan=False)
        assert result["rows"] == 8
        assert result["statement_id"] is None
        assert result["duration_ms"] >= 0
        assert len(result["preview"]) == 5
        assert result["preview"][0] == {
            "invoice_id": 0,
            "customer_id": 1,
            "invoice_date": "2026-01-01",
            "amount": "123.40",
            "paid_amount": None,
            "memo": "x" * 256,
            "ratio": "nan",
            "big": "9007199254740993",
        }
        assert first.execute("invoice", 2)["rows"] == 0
        assert second.execute("invoice", 1)["digest"] == result["digest"]
        workloads["invoice"]["sql"] = SQL + " LIMIT 7"
        shorter = first.execute("invoice", 1)
        assert shorter["preview"] == result["preview"]
        assert shorter["digest"] != result["digest"]
        with pytest.raises(duckdb.Error):
            first.connection.execute("DROP TABLE invoices")
    with pytest.raises(duckdb.Error):
        second.execute("invoice", 1)


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.delenv("LAB_LOCAL_DIR", raising=False)
    for name, value in {
        "LAB_CATALOG": "lab",
        "LAB_SCHEMA": "gold",
        "LAB_A_ID": "standard",
        "LAB_B_ID": "rt",
        "DATABRICKS_HOST": "https://lab.invalid/",
        "DATABRICKS_CLIENT_ID": "app",
        "DATABRICKS_CLIENT_SECRET": "fixture",
    }.items():
        monkeypatch.setenv(name, value)
    sql = Mock()
    monkeypatch.setitem(sys.modules, "databricks", SimpleNamespace(sql=sql))
    return sql.connect


@pytest.mark.parametrize("target,warehouse", [("a", "standard"), ("b", "rt")])
def test_kernel_contract_and_fetch_timing(remote, monkeypatch, target, warehouse):
    connection = remote.return_value
    cursor = connection.cursor.return_value
    cursor.description = [("amount",)]
    cursor.query_id = "initial"
    clock = Mock(return_value=0)
    monkeypatch.setattr(driver, "monotonic_ns", clock)
    fingerprint = hashlib.sha256(SQL.format(ns="lab.gold").encode()).hexdigest()

    def fetch():
        cursor.query_id = "statement-1"
        clock.return_value += 2_500_000
        return [(12,)]

    def digest(*args):
        clock.return_value += 50_000_000
        return original(*args)

    original = driver.hashlib.sha256
    monkeypatch.setattr(driver.hashlib, "sha256", digest)
    cursor.fetchall.side_effect = fetch
    with closing(driver.connect(target, "run")) as session:
        remote.assert_called_once_with(
            server_hostname="lab.invalid",
            http_path=f"/sql/1.0/warehouses/{warehouse}",
            use_kernel=True,
            oauth_client_id="app",
            oauth_client_secret="fixture",
            session_configuration={"use_cached_result": "false", "statement_timeout": "120"},
            _socket_timeout=30,
            _retry_stop_after_attempts_count=1,
        )
        result = session.execute("invoice", 100)
        cursor.execute.assert_called_once_with(
            SQL.format(ns="lab.gold"),
            [100],
            query_tags={
                "run_id": "run",
                "target": target,
                "query": "invoice",
                "bind_key": "100",
                "sql_sha256": fingerprint,
            },
        )
        assert (result["start_ns"], result["finish_ns"]) == (50_000_000, 52_500_000)
        assert result["duration_ms"] == 2.5
        assert result["statement_id"] == "statement-1"
        assert result["rows"] == 1
        cursor.execute.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            session.execute("invoice", 1)
        assert "statement_id" not in session.last_attempt
        assert cursor.execute.call_args.kwargs["query_tags"]["bind_key"] == "1"
        assert cursor.execute.call_count == 2
        cursor.fetchall.assert_called_once()
    cursor.close.assert_called_once()
    connection.close.assert_called_once()


def test_reject_invalid_inputs(remote, monkeypatch):
    with pytest.raises(ValueError):
        driver.connect("other", "run")
    with monkeypatch.context() as scoped:
        scoped.setenv("LAB_SCHEMA", "invalid; SELECT 1")
        with pytest.raises(ValueError):
            driver.connect("a", "run")
    with monkeypatch.context() as scoped:
        scoped.delenv("DATABRICKS_CLIENT_SECRET")
        with pytest.raises(ValueError):
            driver.connect("a", "run")
    remote.assert_not_called()
    with closing(driver.connect("a", "run")) as session:
        for key in (0, 101, True, "1"):
            with pytest.raises(ValueError):
                session.execute("invoice", key)
        with pytest.raises(KeyError):
            session.execute("SELECT 1", 1)
        session.cursor.execute.assert_not_called()


def test_cursor_failure_closes_connection(remote):
    remote.return_value.cursor.side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        driver.connect("a", "run")
    remote.return_value.close.assert_called_once()


def test_lint_no_rowcount_token_fallback_or_interpolated_key():
    tree = ast.parse(Path(driver.__file__).read_text())
    calls = [ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert "monotonic_ns" in calls and "perf_counter_ns" not in calls
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr != "rowcount"
        if isinstance(node, ast.keyword):
            assert node.arg not in {"access_token", "use_sea", "use_inline_params"}
        if isinstance(node, ast.FormattedValue):
            assert not isinstance(node.value, ast.Name) or node.value.id != "key"
