import ast
import re
import subprocess
from pathlib import Path

import pytest
from workloads import QUERIES

ROOT = Path(__file__).resolve().parents[1]


def test_local_port_collision_stays_on_loopback():
    from main import local_socket

    with local_socket(0) as occupied, local_socket(occupied.getsockname()[1]) as actual:
        assert actual.getsockname()[0] == "127.0.0.1"
        assert actual.getsockname() != occupied.getsockname()
    assert "127.0.0.1:8787" in (ROOT / "README.md").read_text()


def test_runtime_imports_are_packaged():
    import sys

    directory = ROOT / "app"
    sources = list(directory.glob("*.py"))
    packaged = {source.stem for source in sources}
    aliases = {"databricks": "databricks-sdk", "pydantic": "fastapi"}
    pins = (directory / "requirements.txt").read_text().splitlines()
    for source in sources:
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.Import):
                names = [item.name for item in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module]
            else:
                continue
            for name in names:
                root = name.split(".")[0]
                if root in sys.stdlib_module_names or root in packaged:
                    continue
                package = aliases.get(root, root)
                if name == "databricks" and isinstance(node, ast.ImportFrom):
                    package = "databricks-sql-connector[kernel]"
                assert any(
                    re.fullmatch(re.escape(package) + r"(?:\[binary\])?==[\d.]+", pin)
                    for pin in pins
                ), (source, package)


@pytest.mark.parametrize("query", QUERIES.values())
def test_read_only_deterministic_queries(query):
    sql = query["sql"].lower()
    assert sql.count("?") == 1 and "{ns}." in sql
    assert sql.startswith(("select ", "with ")) and ";" not in sql
    assert not re.search(r"\b(rand|random|current_timestamp|current_date|uuid)\b", sql)
    assert "order by" in sql or "where invoice_id = ?" in sql


def test_cli_rejects_implicit_profile():
    for action in ("validate", "deploy", "setup", "start"):
        result = subprocess.run(
            [str(ROOT / "lab"), action], capture_output=True, text=True, check=False
        )
        assert result.returncode == 2 and "--profile" in result.stderr


def test_worker_stage_includes_runtime_modules():
    files = re.search(r"cp app/\{([^}]+)\} worker_src/", (ROOT / "lab").read_text())
    assert files
    assert {path.name for path in (ROOT / "app").glob("*.py")} <= set(files[1].split(","))
