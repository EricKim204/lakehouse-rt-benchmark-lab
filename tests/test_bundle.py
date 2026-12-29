import json
import re
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def bundle():
    config = yaml.safe_load((ROOT / "databricks.yml").read_text())
    resources = config.setdefault("resources", {})
    for pattern in config["include"]:
        for path in ROOT.glob(pattern):
            fragment = yaml.safe_load(path.read_text())
            assert set(fragment) == {"resources"}
            assert resources.keys().isdisjoint(fragment["resources"])
            resources.update(fragment["resources"])
    return config


def test_offline_cli_schema(bundle):
    jsonschema = pytest.importorskip("jsonschema", reason="run with uv run --with jsonschema")
    raw = subprocess.check_output(["databricks", "bundle", "schema"], text=True, cwd=ROOT)
    # Bundle identifiers here are ASCII; Python re lacks Go's Unicode property escapes.
    schema = json.loads(raw.replace(r"\\p{L}", "A-Za-z").replace(r"\\p{N}", "0-9"))
    validator = jsonschema.Draft202012Validator(schema)
    validator.validate(bundle)
    bundle["resources"]["apps"]["worker"]["config"]["env"][0]["valueFrom"] = "bad"
    assert not validator.is_valid(bundle)


def test_bundle_lint(bundle):
    text = json.dumps(bundle)
    assert set(re.findall(r"\$\{var\.(\w+)\}", text)) == set(bundle["variables"])
    assert not re.search(r'"(profile|host|run_as|PGPASSWORD|DATABRICKS_TOKEN|LAB_LOCAL_DIR)"', text)
    assert set(bundle["resources"]) == {"apps", "jobs"}
    assert "app/static/**" in bundle["sync"]["include"]
    assert yaml.safe_load((ROOT / "app/app.yaml").read_text()) == {"command": ["python", "main.py"]}
    apps = bundle["resources"]["apps"]
    assert len(
        {(ROOT / "resources" / app["source_code_path"]).resolve() for app in apps.values()}
    ) == len(apps), "DAB requires distinct source directories per App"
    assert "worker_src/**" in bundle["sync"]["include"]
    assert set(apps) == {"console", "worker"}
    assert not apps["console"].get("resources")
    for role, app in apps.items():
        assert app["name"] == "${var.prefix}-" + role
        assert (ROOT / "resources" / app["source_code_path"]).resolve() == ROOT / (
            "app" if role == "console" else "worker_src"
        )
        assert app["config"]["command"] == ["python", "main.py"]
        warehouses = {item["name"]: item["sql_warehouse"] for item in app.get("resources", [])}
        if role == "worker":
            assert warehouses == {
                "standard": {"id": "${var.a_id}", "permission": "CAN_USE"},
                "realtime": {"id": "${var.b_id}", "permission": "CAN_USE"},
            }
        env = {}
        for entry in app["config"]["env"]:
            name = entry["name"]
            assert name not in env
            assert ("value" in entry) != ("value_from" in entry)
            if "value" in entry:
                value = entry["value"]
                match = re.fullmatch(r"\$\{var\.(\w+)\}", value)
                if match:
                    assert bundle["variables"][match[1]].get("default", "required"), name
                assert value.strip(), name
            env[name] = (
                entry["value"] if "value" in entry else warehouses[entry["value_from"]]["id"]
            )
        assert env == {
            "LAB_ROLE": role,
            "LAB_CATALOG": "${var.catalog}",
            "LAB_SCHEMA": "${var.schema}",
            "LAB_A_ID": "${var.a_id}",
            "LAB_B_ID": "${var.b_id}",
            "LAKEBASE_ENDPOINT": "${var.lakebase_endpoint}",
            "PGHOST": "${var.pghost}",
            "PGDATABASE": "${var.pgdatabase}",
        }


def test_manual_serverless_job(bundle):
    assert set(bundle["resources"]["jobs"]) == {"generate"}
    job = bundle["resources"]["jobs"]["generate"]
    assert not {"schedule", "trigger", "continuous", "job_clusters"}.intersection(job)
    assert job["performance_target"] == "STANDARD"
    assert job["max_concurrent_runs"] == 1
    assert job["queue"] == {"enabled": False}
    assert 0 < job["timeout_seconds"] <= 1800
    assert {item["name"]: item["default"] for item in job["parameters"]} == {
        "scale": "tiny",
        "seed": "42",
    }
    (task,) = job["tasks"]
    assert 0 < task["timeout_seconds"] <= job["timeout_seconds"]
    assert task["max_retries"] == 0
    assert task["retry_on_timeout"] is False
    assert not any("cluster" in key for key in task)
    notebook = task["notebook_task"]
    path = (ROOT / "resources" / notebook["notebook_path"]).resolve()
    assert path == ROOT / "data/setup.py"
    assert path.read_text().startswith("# Databricks notebook source\n")
    assert notebook["base_parameters"] == {
        "catalog": "${var.catalog}",
        "schema": "${var.schema}",
        "scale": "{{job.parameters.scale}}",
        "seed": "{{job.parameters.seed}}",
    }


def test_packaging_lint():
    script = (ROOT / "lab").read_text()
    subprocess.run(["bash", "-n", ROOT / "lab"], check=True)
    staged = re.search(r"cp app/\{([^}]+)\} worker_src/", script)
    assert staged and "provenance.py" in staged[1].split(",")
    assert "preflight) preflight --offline" in script
    assert 'uv sync --locked "$@"' in script
    assert 'npm --prefix web ci "$@"' in script
    assert (
        'setup) databricks bundle run generate "${flags[@]}" --params scale=tiny,seed=42 ;;'
        in script
    )
    assert "bundle destroy" not in script
    assert "uv lock" in (ROOT / "docs/BUNDLE.md").read_text()


@pytest.mark.parametrize("action,operation", [("stop", "stop"), ("status", "get")])
def test_app_controls(action, operation):
    stub = """
        databricks() { echo "$*"; [[ $3 != lab-console ]]; }
        export -f databricks
        exec ./lab "$@"
    """

    def invoke(prefix, *args):
        return subprocess.run(
            ["bash", "-c", stub, "test", action, *args],
            cwd=ROOT,
            env={"PATH": "/bin:/usr/bin", "BUNDLE_VAR_prefix": prefix},
            capture_output=True,
            text=True,
            check=False,
        )

    for result in (
        invoke("lab"),
        invoke("", "--profile", "stub"),
        invoke("-x", "--profile", "stub"),
    ):
        assert result.returncode == 2 and not result.stdout
    result = invoke("lab", "--profile", "stub")
    assert result.returncode == 1
    assert result.stdout.splitlines() == [
        f"apps {operation} lab-{role} --profile stub" for role in ("console", "worker")
    ]


@pytest.mark.parametrize("override", [{}, {"schema": "x.y"}, {"scale": "full"}, {"seed": "1.5"}])
def test_setup_widgets(monkeypatch, override):
    values = {"catalog": "lab", "schema": "finance", "scale": "smoke", "seed": "7"} | override
    widgets = SimpleNamespace(text=values.setdefault, get=values.__getitem__)
    runtime = {"spark": Mock(), "dbutils": SimpleNamespace(widgets=widgets)}
    generate = Mock()
    validate = Mock()
    build_manifest = Mock()
    monkeypatch.setitem(sys.modules, "gold", SimpleNamespace(build_manifest=build_manifest))
    monkeypatch.setitem(sys.modules, "checks", SimpleNamespace(validate=validate))
    monkeypatch.setitem(sys.modules, "generate", SimpleNamespace(generate=generate))
    if override:
        with pytest.raises(ValueError):
            runpy.run_path(str(ROOT / "data/setup.py"), init_globals=runtime)
        generate.assert_not_called()
        validate.assert_not_called()
        build_manifest.assert_not_called()
    else:
        runpy.run_path(str(ROOT / "data/setup.py"), init_globals=runtime)
        generate.assert_called_once_with(runtime["spark"].sql, "lab.finance", "smoke", 7, "spark")
        validate.assert_called_once_with(*generate.call_args.args)
        assert build_manifest.call_args.kwargs["counts"] == validate.return_value
