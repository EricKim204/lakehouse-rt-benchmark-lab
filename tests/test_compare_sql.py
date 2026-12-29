import importlib.util
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("compare_sql", ROOT / "scripts/compare_sql.py")
compare_sql = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compare_sql)


def test_compares_filtered_and_literal_forms_without_a_workspace():
    db = duckdb.connect()
    db.execute("CREATE TABLE t AS SELECT range AS id, range % 5 AS cc FROM range(100)")
    db.execute("CREATE TABLE allowed AS SELECT 7 AS account, 1 AS cc UNION ALL SELECT 7, 2")
    statements = {
        "with_filter": "SELECT t.id FROM t JOIN allowed USING (cc) WHERE account = ?",
        "literal_ids": "SELECT id FROM t WHERE cc IN (1, 2) AND ? = 7 ORDER BY id DESC",
        "wrong": "SELECT id FROM t WHERE cc = 1 AND ? = 7",
        "broken": "SELECT missing FROM t WHERE ? = 7",
    }
    good = {k: statements[k] for k in ("with_filter", "literal_ids")}
    records = compare_sql.run({"one": db, "two": db}, good, [[7]], 20)
    assert len(records) == 80 and all(r["rows"] == 40 for r in records)
    assert "differ: 0 of 1" in compare_sql.summarise(records)

    records = compare_sql.run({"one": db}, statements, [[7]], 2)
    report = compare_sql.summarise(records)
    assert "differ: 1 of 1" in report
    assert "| one | broken | 2 | 2 | – | – |" in report


def test_only_reads_are_accepted(tmp_path):
    path = tmp_path / "q.sql"
    path.write_text("-- note\nWITH a AS (SELECT 1) SELECT * FROM a;\n")
    assert compare_sql.load_sql(path).endswith("FROM a")
    path.write_text("/* SELECT */ DELETE FROM t")
    with pytest.raises(ValueError, match="only SELECT"):
        compare_sql.load_sql(path)
