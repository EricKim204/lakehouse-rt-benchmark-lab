import json

import pytest
import store


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    monkeypatch.setenv("LAB_LOCAL_DIR", str(tmp_path))
    state = store.Store()
    state.create({"mode": "dashboard", "concurrency": 500})
    return state, state.claim()["id"]


def events(users):
    return [
        {"seq": seq, "target": target, "preview": [{"raw": "£ ? %"}], "error": None}
        for seq in range(users * 8, 0, -1)
        for target in ("b", "a")
    ]


def test_dashboard_batches_and_restart(dashboard):
    state, run_id = dashboard
    expected = events(500)
    statements = []
    state.db.set_trace_callback(statements.append)
    state.append(run_id, expected[:512])
    first = state.get(run_id, after=0)
    assert first["events"] == expected[:512]
    assert first["next_cursor"] == 512 and not first["has_more"]
    state.append(run_id, expected[512:])
    state.db.set_trace_callback(None)
    assert sum(sql.startswith("INSERT INTO lab_dashboard_events") for sql in statements) == 2
    assert state.db.execute("SELECT events FROM lab_runs").fetchone() == ("[]",)
    state.finish(run_id, "completed", {"a": {"success": 4000}})

    reader = store.Store()
    assert reader.get(run_id)["events"] == expected
    assert reader.get(run_id, user=0)["events"] == expected[-16:]
    assert reader.get(run_id, user=499)["events"] == expected[:16]
    cursor = first["next_cursor"]
    while cursor < len(expected):
        page = reader.get(run_id, after=cursor)
        assert page["events"] == expected[cursor : cursor + 512]
        assert page["next_cursor"] == cursor + len(page["events"])
        cursor = page["next_cursor"]
        assert page["has_more"] == (cursor < len(expected))
    empty = reader.get(run_id, after=cursor)
    assert empty["events"] == [] and not empty["has_more"] and empty["next_cursor"] == 8000


def test_inline_prefix_and_stop(dashboard):
    state, run_id = dashboard
    expected = events(2)
    with state.db:
        state.db.execute("UPDATE lab_runs SET events=?", (json.dumps(expected[:19]),))
    assert state.get(run_id, user=0)["events"] == expected[16:19]
    assert state.get(run_id, after=1, limit=3)["events"] == expected[1:4]
    state.append(run_id, expected[19:])
    page = state.get(run_id, after=17, limit=5)
    assert page["events"] == expected[17:22]
    assert page["next_cursor"] == 22 and page["has_more"]
    assert state.get(run_id, user=0)["events"] == expected[16:]
    statements = []
    state.db.set_trace_callback(statements.append)
    assert state.stop(run_id)["events"] == []
    assert not any("lab_dashboard_events" in sql for sql in statements)
    assert state.stopped(run_id)
    assert state.get(run_id)["events"] == expected


def test_expiry_rolls_back_batch_and_series(dashboard, monkeypatch):
    state, run_id = dashboard
    batch = events(1)
    state.append(run_id, batch[:1], [{"success": 1}])
    committed = state.get(run_id)
    deadline = state._lease[1]

    def expire(sql):
        if sql.startswith("INSERT INTO lab_dashboard_events"):
            monkeypatch.setattr(store.time, "monotonic", lambda: deadline)

    state.db.set_trace_callback(expire)
    state.append(run_id, batch[1:], [{"success": 16}])
    assert state.get(run_id) == committed


def test_database_lease_fence(dashboard, monkeypatch):
    state, run_id = dashboard
    original = state.get(run_id)
    monkeypatch.setattr(store.time, "time", lambda: original["updated"] + store.LEASE_SECONDS)
    state.append(run_id, events(1))
    assert state.get(run_id) == original
