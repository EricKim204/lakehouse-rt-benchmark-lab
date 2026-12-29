import inspect
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import engine
import main
import pytest
import store
from fastapi.testclient import TestClient

CONFIG = {"query": "invoice", "key": 1, "mode": "single", "concurrency": 1, "seconds": 0}


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("LAB_LOCAL_DIR", str(tmp_path))
    return store.Store()


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(wall=500, elapsed=0)
    monkeypatch.setattr(
        store, "time", SimpleNamespace(time=lambda: now.wall, monotonic=lambda: now.elapsed)
    )
    return now


def test_admission_expires_during_blocked_renewal(state, clock, monkeypatch):
    state.create(CONFIG, main.describe_run(main.Config(**CONFIG), state.local))
    run = state.claim()
    renewing = Event()
    checked = Event()
    observations = []

    def stall(sql):
        if sql.startswith("UPDATE lab_runs SET updated="):
            renewing.set()
            checked.wait(3)

    def execute(config, connect, emit, stopped):
        assert renewing.wait(3)
        try:
            observations.append(stopped())
            clock.elapsed = store.LEASE_SECONDS
            observations.append(stopped())
        finally:
            checked.set()
        return {}

    state.db.set_trace_callback(stall)
    monkeypatch.setattr(engine, "run", execute)
    clock.wall += 2
    main.process(state, run, Event())
    assert observations == [False, True]
    assert state.get(run["id"]) == run
    assert state.stopped(run["id"])
    state.finish(run["id"], "completed", {})
    assert state.get(run["id"]) == run


def test_expired_before_reaper(state, clock):
    state.create(CONFIG)
    run = state.claim()
    clock.wall += store.LEASE_SECONDS
    state.append(run["id"], [1])
    state.finish(run["id"], "completed", {})
    assert state.stopped(run["id"])
    assert state.get(run["id"]) == run
    assert state.claim() is None
    assert state.get(run["id"])["status"] == "failed"


def test_renewal_extends_admission(state, clock):
    state.create(CONFIG)
    run_id = state.claim()["id"]
    clock.elapsed = 30
    clock.wall += 30
    assert store.Store().stopped(run_id)
    assert state.get(run_id)["updated"] == 500
    assert not state.stopped(run_id)
    clock.elapsed = 50
    assert state.admitted(run_id)
    clock.elapsed = 75
    assert not state.admitted(run_id)


def test_failed_append_preserves_committed_telemetry(state):
    state.create(CONFIG)
    run_id = state.claim()["id"]
    series = [{"target": "a", "success": 1}]
    state.append(run_id, [1], series)
    with pytest.raises(ValueError):
        state.append(run_id, [2], [float("nan")])
    state.finish(run_id, "failed", {}, "ValueError")
    result = state.get(run_id)
    assert result["status"] == "failed"
    assert result["events"] == [1]
    assert result["series"] == series


def test_idempotency_header(state, monkeypatch):
    state.heartbeat()
    client = TestClient(main.create_app("local"))
    key = uuid.uuid4().hex

    def submit(token, config=CONFIG):
        return client.post("/api/runs", json=config, headers={"Idempotency-Key": token})

    for invalid in ("", key[:-1], "z" * 32, key + "-"):
        assert submit(invalid).status_code == 422
    original = submit(key.upper())
    assert original.status_code == 202 and original.json()["id"] == key
    assert submit(key).json() == original.json()
    assert submit(str(uuid.UUID(key))).json() == original.json()
    assert submit(uuid.uuid4().hex).status_code == 409
    cancelled = state.stop(key)
    monkeypatch.setattr(store.Store, "online", lambda self: False)
    assert submit(key).json() == cancelled
    assert submit(key, CONFIG | {"key": 2}).status_code == 409
    assert submit(uuid.uuid4().hex).status_code == 503
    assert len(state.recent()) == 1


def test_concurrent_duplicate_insert(state):
    key = uuid.uuid4().hex
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda db: db.create(CONFIG, run_id=key), [state, store.Store()]))
    assert results[0] == results[1]
    with pytest.raises(store.Conflict):
        state.create(CONFIG | {"key": 2}, run_id=key)


def test_reliability_regression_lint():
    assert "stopped() or store.stopped" not in inspect.getsource(main.process)
    assert "connect, emit, stopped" in inspect.getsource(main.process)
    assert "time.monotonic()" in inspect.getsource(store.Store.admitted)
    for method in (store.Store.stopped, store.Store.append, store.Store.finish):
        assert "updated>?" in inspect.getsource(method)
    assert "REPLACE INTO" not in inspect.getsource(store.Store.create).upper()


def test_cancel_renews_while_draining(state, clock, monkeypatch):
    state.create(CONFIG, main.describe_run(main.Config(**CONFIG), state.local))
    run = state.claim()
    state.stop(run["id"])
    release = Event()

    def drain(config, connect, emit, stopped):
        assert release.wait(3) and stopped()
        return {"a": {"success": 1}, "b": {"success": 1}}

    def advance(seconds):
        clock.wall += 24
        clock.elapsed += 24
        if clock.elapsed >= 48:
            assert store.Store().claim() is None
            assert state.get(run["id"])["status"] == "running"
            release.set()
            Event().wait(0.01)

    monkeypatch.setattr(engine, "run", drain)
    monkeypatch.setattr(main, "time", SimpleNamespace(sleep=advance))
    main.process(state, run, Event())
    assert state.get(run["id"])["status"] == "cancelled"
