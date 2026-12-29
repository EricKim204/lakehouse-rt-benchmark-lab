import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from main import create_app, target_info, warehouse_details
from store import Busy, Store
from workloads import QUERIES

from data.local import prepare


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("LAB_LOCAL_DIR", str(tmp_path))
    return tmp_path


CONFIG = {"query": "invoice", "key": 100, "mode": "batch", "concurrency": 5, "seconds": 0}


def test_warehouse_metadata_never_guesses_from_position_or_stale_records(local, monkeypatch):
    store = Store()
    monkeypatch.setenv("LAB_A_ID", "rt")
    monkeypatch.setenv("LAB_B_ID", "normal")
    rows = [
        warehouse_details(
            {
                "id": identifier,
                "warehouse_type": kind,
                "enable_serverless_compute": True,
                "name": "Example",
                "cluster_size": "Small",
                "state": "STOPPED",
            }
        )
        for identifier, kind in [("rt", "REALTIME"), ("normal", "PRO")]
    ]
    store.publish_targets(rows)
    monkeypatch.setattr(store, "local", False)
    monkeypatch.setattr(store, "target_snapshot", lambda: (time.time(), rows))
    assert [row["type"] for row in target_info(store)] == ["Lakehouse//RT", "Serverless SQL"]
    for sample in [(time.time() - 200, rows), (time.time(), rows[::-1])]:
        monkeypatch.setattr(store, "target_snapshot", lambda value=sample: value)
        assert all(row["type"] == "Unverified" for row in target_info(store))


def test_coordination(local):
    store = Store()
    first = store.create(CONFIG)
    with pytest.raises(Busy):
        store.create(CONFIG)
    assert store.stop(first["id"])["status"] == "cancelled"
    second = store.create(CONFIG)
    workers = [Store(), Store()]
    with ThreadPoolExecutor(2) as pool:
        claimed = list(pool.map(lambda worker: worker.claim(), workers))
    assert [item["id"] for item in claimed if item] == [second["id"]]
    store.append(second["id"], list(range(301)))
    assert store.get(second["id"])["events"] == list(range(101, 301))
    store.stop(second["id"])
    assert store.stopped(second["id"])
    store.finish(second["id"], "completed", {})
    assert store.get(second["id"])["status"] == "cancelled"


def test_lease_expiry(local, monkeypatch):
    store = Store()
    original = store.create(CONFIG)
    store.claim()
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 60)
    assert store.claim() is None
    store.finish(original["id"], "completed", {})
    assert store.get(original["id"])["status"] == "failed"


def wait_until(read, ready):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = read()
        if ready(result):
            return result
        time.sleep(0.05)
    pytest.fail(str(result)[:500])


def test_real_paired_runs(local):
    assert prepare(local) == prepare(local)
    with TestClient(create_app("local")) as client:
        info = wait_until(
            lambda: client.get("/api/info").json(), lambda result: result["worker_online"]
        )
        for query in info["queries"]:
            assert query["sql"] == QUERIES[query["id"]]["sql"].format(ns="main")
        for override in [
            {"key": True},
            {"mode": "single"},
            {"query": "arbitrary"},
            {"concurrency": 101},
            {"seconds": 120},
            {"extra": "x"},
        ]:
            assert client.post("/api/runs", json=CONFIG | override).status_code == 422
        for params in [
            {"mode": "single", "concurrency": 1},
            {},
            {"mode": "sustained", "concurrency": 1, "seconds": 30},
        ]:
            response = client.post("/api/runs", json=CONFIG | params)
            assert response.status_code == 202
            url = "/api/runs/" + response.json()["id"]

            def read(path=url):
                return client.get(path).json()

            if params.get("seconds"):
                wait_until(read, lambda item: item["events"])
                assert client.post(url + "/stop").is_success
                wait_until(read, lambda item: item["status"] == "cancelled")
                continue
            run = wait_until(read, lambda item: item["status"] not in ("queued", "running"))
            assert run["status"] == "completed", run
            expected = params.get("concurrency", 5)
            assert len(run["events"]) == expected * 2
            assert all(stats["p95_ms"] is None for stats in run["summary"].values())
            pairs = {}
            for event in run["events"]:
                assert event["error"] is None and event["rows"] == 1, event
                assert event["statement_id"] is None
                pairs.setdefault(event["seq"], {})[event["target"]] = event["digest"]
            assert all(pair["a"] == pair["b"] for pair in pairs.values())


def test_all_workloads(local):
    from driver import connect

    prepare(local)
    session = connect("a", "example")
    try:
        for query in QUERIES:
            assert session.execute(query, 1)["rows"] > 0
    finally:
        session.close()


def test_phase_two_real_queries_and_history(local):
    prepare(local)
    with TestClient(create_app("local")) as client:
        info = wait_until(
            lambda: client.get("/api/info").json(), lambda item: item["worker_online"]
        )
        for override in (
            {"query": "inventory"},
            {"mode": "dashboard", "query": "dashboard", "concurrency": 501},
            {"mode": "dashboard", "query": "dashboard", "sql_concurrency": 41},
            {"mode": "dashboard", "query": "dashboard", "sql_concurrency": 0},
            {"mode": "batch", "concurrency": 101},
            {"mode": "staircase", "seconds": 31},
            {"mode": "dashboard"},
        ):
            assert client.post("/api/runs", json=CONFIG | override).status_code == 422
        for override in (
            {"mode": "single", "query": "inventory", "key": 1, "concurrency": 1},
            {"mode": "dashboard", "query": "dashboard", "concurrency": 20},
            {"mode": "dashboard", "query": "dashboard", "concurrency": 40, "sql_concurrency": 4},
            {"mode": "staircase", "seconds": 1, "concurrency": 2},
        ):
            config = CONFIG | override
            response = client.post("/api/runs", json=config)
            assert response.status_code == 202
            run_id = response.json()["id"]
            url = "/api/runs/" + run_id
            run = wait_until(
                lambda key=run_id: client.get("/api/runs/" + key).json(),
                lambda item: item["status"] not in ("queued", "running"),
            )
            assert run["status"] == "completed"
            assert run["context"]["local"] is True
            recent = client.get("/api/runs").json()[0]
            assert recent["id"] == run_id and "events" not in recent
            for side in ("a", "b"):
                entries = [entry for entry in run["series"] if entry["target"] == side]
                assert (
                    sum(entry["success"] for entry in entries) == run["summary"][side]["attempted"]
                )
                assert run["summary"][side]["failed"] == 0
            if config["query"] == "inventory":
                assert len(run["events"][0]["preview"]) == 9
            elif config["mode"] == "dashboard":
                inventory = run["context"]["last_observed_inventory"]
                assert inventory["scale"] == "tiny" and len(inventory["fingerprints"]) == 9
                assert run["context"]["timing_version"] == "fetch-v2"
                count = config["concurrency"]
                assert len(run["events"]) == 16 * count
                assert run["context"]["dashboard_pool"] == config.get("sql_concurrency", 40)
                first = client.get(url + "?after=0").json()
                assert first["next_cursor"] == min(512, 16 * count)
                assert first["has_more"] == (16 * count > 512)
                assert ("preview" in first["events"][0]) == (count <= 20)
                assert "digest" not in first["events"][0]
                page = client.get(url + "?after=" + str(first["next_cursor"])).json()
                assert len(page["events"]) + len(first["events"]) == 16 * count
                assert not page["has_more"]
                detail = client.get(url + f"?user={count - 1}").json()
                assert len(detail["events"]) == 16 and all(
                    row["digest"] for row in detail["events"]
                )
                assert client.get(url + f"?user={count}").status_code == 404
                assert client.get(url + "?user=1&after=0").status_code == 422
                for side in ("a", "b"):
                    assert (
                        1
                        <= run["diagnostics"][side]["peak_fetches"]
                        <= run["context"]["dashboard_pool"]
                    )
                    assert {row["seq"] for row in run["events"] if row["target"] == side} == set(
                        range(1, count * 8 + 1)
                    )
                for entry in run["events"]:
                    assert entry["query"] == info["dashboard"][(entry["seq"] - 1) % 8]
            else:
                assert {entry["stage"] for entry in run["series"]} == {1, 2}
                assert len(run["events"]) <= 200


def test_timeline_never_counts_from_preview():
    from telemetry import Timeline

    timeline = Timeline()
    event = {"target": "a", "stage": 5, "start_ms": 995, "duration_ms": 10, "error": None}
    for _ in range(5000):
        timeline.record(event)
    timeline.record({**event, "error": "failed"})
    assert timeline.snapshot() == [
        {"target": "a", "stage": 5, "second": 1, "success": 5000, "failed": 1, "p95_ms": 10}
    ]
