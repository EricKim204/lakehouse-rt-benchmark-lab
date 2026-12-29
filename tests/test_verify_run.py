import ast
import json
import subprocess
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import verify_run

ARGS = ["--profile", "explicit", "--warehouse-a", "standard", "--warehouse-b", "rt"]
LARGE_ARGS = [*ARGS, "--allow-large-run"]


def export(mode="batch", users=2):
    dashboard = mode == "dashboard"
    queries = (
        (
            "sales_kpi",
            "expense_kpi",
            "margin_kpi",
            "receivable_kpi",
            "revenue",
            "spend",
            "variance",
            "aging",
        )
        if dashboard
        else ("invoice",)
    )
    run = {
        "context": {
            "local": False,
            "warehouses": ["standard", "rt"],
            "queries": [
                {"id": query, "sql": f"SELECT amount FROM {query} WHERE id = ?"}
                for query in queries
            ],
        },
        "id": "run-1",
        "status": "completed",
        "error": None,
        "config": {
            "mode": mode,
            "query": "dashboard" if dashboard else "invoice",
            "seconds": int(mode in ("staircase", "sustained")),
            "key": 100,
            "concurrency": users,
        },
        "summary": {},
        "events": [],
    }
    total = users * len(queries)
    records = {}
    for side, warehouse in [("a", "standard"), ("b", "rt")]:
        run["summary"][side] = {"attempted": total, "success": total, "failed": 0}
        for seq, query in enumerate(queries * users, 1):
            statement = f"{side}-{seq}"
            stage = seq if mode == "staircase" else users
            key = (99 + (seq - 1) // len(queries)) % 100 + 1
            run["events"].append(
                {
                    "target": side,
                    "seq": seq,
                    "stage": stage,
                    "query": query,
                    "key": key,
                    "statement_id": statement,
                    "rows": 1,
                    "digest": f"digest-{seq}",
                    "error": None,
                    "start_ms": 0,
                    "duration_ms": 1,
                }
            )
            records[statement] = {
                "query_text": f"SELECT amount FROM {query} WHERE id = ?",
                "query_id": statement,
                "warehouse_id": warehouse,
                "status": "FINISHED",
                "is_final": True,
                "query_start_time_ms": 100,
                "query_end_time_ms": 110,
                "query_tags": [
                    {"key": "run_id", "value": "run-1"},
                    {"key": "target", "value": side},
                    {"key": "query", "value": query},
                    {"key": "bind_key", "value": str(key)},
                    {
                        "key": "sql_sha256",
                        "value": sha256(
                            f"SELECT amount FROM {query} WHERE id = ?".encode()
                        ).hexdigest(),
                    },
                ],
            }
    return run, records


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_final_history_lint(flag):
    run, records = export()
    record = records["a-1"]
    if flag is None:
        del record["is_final"]
    else:
        record["is_final"] = flag
    with pytest.raises(ValueError, match="not final"):
        verify_run.interval(record, run["events"][0], run["id"], "standard")


@pytest.fixture
def cli(monkeypatch, tmp_path, capsys):
    process = Mock()
    monkeypatch.setattr(verify_run.subprocess, "run", process)
    path = tmp_path / "run.json"

    def invoke(run, records, args=ARGS):
        def fetch(command, **kwargs):
            statement = command[3].split("/")[-1]
            assert command == [
                "databricks",
                "api",
                "get",
                f"/api/2.0/sql/history/queries/{statement}",
                "--profile",
                "explicit",
                "--output",
                "json",
            ]
            assert kwargs["check"]
            record = records.pop(statement)
            if isinstance(record, Exception):
                raise record
            return subprocess.CompletedProcess(command, 0, json.dumps(record))

        process.side_effect = fetch
        path.write_text(json.dumps(run))
        code = verify_run.main([str(path), *args])
        report = json.loads(capsys.readouterr().out)
        assert code == (0 if report["verified"] else 1)
        return report

    return invoke


@pytest.mark.parametrize(
    "mode,users,pairs",
    [("single", 1, 1), ("batch", 100, 100), ("dashboard", 2, 16), ("dashboard", 20, 160)],
)
def test_full_coverage(cli, mode, users, pairs):
    run, records = export(mode, users)
    run["events"].reverse()
    report = cli(run, records)
    assert report["verified"] and not records
    assert report["digest_pairs"] == pairs
    assert report["peak_overlap"] == {"a": pairs, "b": pairs}
    assert report["combined_peak"] == pairs * 2


def test_large_lookup_guard_lint(cli):
    run, records = export("dashboard", 21)
    report = cli(run, records)
    assert not report["verified"] and len(records) == 336
    assert "336" in report["error"] and "--allow-large-run" in report["error"]
    with pytest.raises(SystemExit, match="2"):
        cli(run, records, [*ARGS, "--allow"])
    assert len(records) == 336


def test_max_dashboard_checks_every_statement(cli):
    run, records = export("dashboard", 500)
    run["events"].reverse()
    for event in run["events"]:
        start = 100 + (event["seq"] - 1) // 40 * 10
        records[event["statement_id"]].update(query_start_time_ms=start, query_end_time_ms=start + 10)
    report = cli(run, records, LARGE_ARGS)
    assert report["verified"] and not records
    assert report["history_records"] == 8000
    assert report["digest_pairs"] == report["fanout_per_target"] == 4000
    assert report["sql_concurrency"] == report["effective_sql_concurrency"] == 40
    assert report["peak_overlap"] == {"a": 40, "b": 40}
    assert report["full_fanout"] == {"a": False, "b": False}


@pytest.mark.parametrize("cap", [1, 40])
def test_dashboard_cap_does_not_change_coverage(cli, cap):
    run, records = export("dashboard", 1)
    run["config"]["sql_concurrency"] = cap
    report = cli(run, records)
    assert report["verified"] and report["fanout_per_target"] == 8
    assert report["sql_concurrency"] == cap
    assert report["effective_sql_concurrency"] == min(8, cap)


@pytest.mark.parametrize("cap", [None, True, 0, 41, 1.5, "40"])
def test_invalid_dashboard_cap(cli, cap):
    run, records = export("dashboard")
    run["config"]["sql_concurrency"] = cap
    assert "invalid sql_concurrency" in cli(run, records)["error"] and len(records) == 32


@pytest.mark.parametrize("users", [0, 501])
def test_invalid_dashboard_users(cli, users):
    run, records = export("dashboard")
    run["config"]["concurrency"] = users
    assert "invalid concurrency" in cli(run, records, LARGE_ARGS)["error"]


def test_large_dashboard_rejects_truncation_and_wrong_tile(cli):
    run, records = export("dashboard", 21)
    run["config"]["sql_concurrency"] = 3
    last = run["events"][-1]
    last["query"] = "sales_kpi"
    assert "unexpected query" in cli(run, records, LARGE_ARGS)["error"]
    run["events"].pop()
    assert "coverage" in cli(run, records, LARGE_ARGS)["error"]
    assert len(records) == 336


def test_server_intervals_and_optional_series(cli):
    run, records = export()
    records["b-2"].update(query_start_time_ms=110, query_end_time_ms=120)
    run["series"] = [
        {"target": side, "second": 0, "stage": 2, "success": 2, "failed": 0, "p95_ms": 1}
        for side in ("a", "b")
    ]
    report = cli(run, records)
    assert report["peak_overlap"] == {"a": 2, "b": 1}
    assert report["full_fanout"] == {"a": True, "b": False}
    assert report["combined_peak"] == 3
    run["series"].pop()
    assert not cli(run, {})["verified"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("query_id", "other"),
        ("query_text", "SELECT 1"),
        ("query_text", None),
        ("query_text", "SELECT amount FROM invoice WHERE id = 99"),
        ("warehouse_id", "rt"),
        ("status", "RUNNING"),
        ("status", "FAILED"),
        ("query_tags", {"run_id": "run-1"}),
        ("query_start_time_ms", None),
        ("query_end_time_ms", 100),
        ("query_end_time_ms", False),
    ],
)
def test_wrong_history(cli, field, value):
    run, records = export()
    records["a-1"][field] = value
    assert not cli(run, records)["verified"]


@pytest.mark.parametrize("index", [0, 1, 2, 3, 4])
@pytest.mark.parametrize("fault", ["missing", "wrong", "duplicate"])
def test_required_tags(cli, index, fault):
    run, records = export()
    tags = records["b-2"]["query_tags"]
    if fault == "missing":
        tags.pop(index)
    elif fault == "wrong":
        tags[index]["value"] = "other"
    else:
        tags.append(tags[index])
    assert not cli(run, records)["verified"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("statement_id", None),
        ("statement_id", "b-1"),
        ("statement_id", "../unsafe"),
        ("seq", 2),
        ("seq", 3),
        ("digest", None),
        ("digest", "wrong"),
        ("rows", 2),
        ("error", "failed"),
        ("stage", 1),
        ("key", 1),
        ("query", "aging"),
    ],
)
def test_bad_event_before_history(cli, field, value):
    run, records = export()
    run["events"][0][field] = value
    assert not cli(run, records)["verified"] and len(records) == 4


def test_missing_evidence(cli):
    run, records = export("dashboard")
    records["a-1"] = subprocess.CalledProcessError(1, "databricks")
    assert not cli(run, records)["verified"]
    run["events"].pop()
    assert "coverage" in cli(run, records)["error"]
    run["summary"]["b"].update(attempted=15, success=15)
    assert "incomplete summary" in cli(run, records)["error"]


@pytest.mark.parametrize("mode", ["staircase", "sustained"])
def test_timed_runs_never_certified(cli, mode):
    run, records = export(mode)
    report = cli(run, records)
    assert not report["verified"] and report["history_records"] == 4
    run["summary"]["a"].update(attempted=300, success=300)
    assert "truncated" in cli(run, {})["error"]


@pytest.mark.parametrize("index", [0, 2, 4])
def test_required_options(cli, index):
    with pytest.raises(SystemExit, match="2"):
        cli(*export(), ARGS[:index] + ARGS[index + 2 :])


def test_evidence_regression_lint():
    tree = ast.parse(Path(verify_run.__file__).read_text())
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    commands = [node for node in calls if ast.unparse(node.func) == "subprocess.run"]
    assert len(commands) == 1
    command = commands[0]
    assert not any(option.arg == "shell" for option in command.keywords)
    assert [ast.literal_eval(arg) for arg in command.args[0].elts[:3]] == [
        "databricks",
        "api",
        "get",
    ]
    assert not any(isinstance(node, ast.Assert) for node in ast.walk(tree)), (
        "Checks must survive -O"
    )
