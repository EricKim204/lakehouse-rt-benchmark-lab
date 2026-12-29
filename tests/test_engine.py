import ast
from pathlib import Path
from threading import Barrier, Event, get_ident

import engine
import pytest
import telemetry
import workloads

CONFIG = {"query": "invoice", "key": 99, "mode": "single", "concurrency": 1, "seconds": 0}


class Session:
    def __init__(self, target):
        self.target = target
        self.owner = get_ident()
        self.closed = False

    def execute(self, query, key):
        assert self.owner == get_ident() and not self.closed
        assert query == "invoice"
        return {"rows": 1, "preview": [{"id": key}], "digest": str(key), "statement_id": None}

    def close(self):
        assert self.owner == get_ident() and not self.closed
        self.closed = True


@pytest.mark.parametrize("mode,count", [("single", 1), ("batch", 5)])
def test_fixed_overlap_and_keys(mode, count):
    events, sessions = [], []
    overlap = Barrier(2 * count, timeout=3)

    class Concurrent(Session):
        def execute(self, query, key):
            sessions.append(self)
            overlap.wait()
            return super().execute(query, key)

    config = dict(CONFIG, mode=mode, concurrency=count)
    summary = engine.run(config, Concurrent, events.append, Event().is_set)
    assert len(set(sessions)) == 2 * count and all(session.closed for session in sessions)
    assert len(events) == 2 * count
    assert max(row["start_ms"] for row in events) <= min(
        row["start_ms"] + row["duration_ms"] for row in events
    )
    for target in ("a", "b"):
        rows = sorted(
            (row for row in events if row["target"] == target), key=lambda row: row["seq"]
        )
        assert [row["seq"] for row in rows] == list(range(1, count + 1))
        assert all(row["query"] == "invoice" and row["stage"] == count for row in rows)
        assert [row["key"] for row in rows] == [99, 100, 1, 2, 3][:count]
        assert all(row["digest"] == str(row["key"]) and row["error"] is None for row in rows)
        assert summary[target]["success"] == count
        assert summary[target]["qps"] == pytest.approx(
            count * 1000 / max(row["start_ms"] + row["duration_ms"] for row in rows)
        )


def test_sustained_shared_deadline_driver_latency_and_reuse(monkeypatch):
    clock = 9_000_000_000
    events, sessions = [], set()

    def advance():
        nonlocal clock
        clock += 250_000_000

    monkeypatch.setattr(engine, "monotonic_ns", lambda: clock)
    tick = Barrier(2, action=advance, timeout=3)

    class Timed(Session):
        def execute(self, query, key):
            sessions.add(self)
            start = clock + 5_000_000
            tick.wait()
            finish = start if key == 99 else start + 12_000_000
            return dict(super().execute(query, key), start_ns=start, finish_ns=finish)

    config = dict(CONFIG, mode="sustained", seconds=1)
    summary = engine.run(config, Timed, events.append, Event().is_set)
    assert len(sessions) == 2 and all(session.closed for session in sessions)
    for target in ("a", "b"):
        rows = [row for row in events if row["target"] == target]
        assert [row["dispatch_ms"] for row in rows] == [0, 250, 500, 750]
        assert [row["start_ms"] for row in rows] == [5, 255, 505, 755]
        assert all("start_ns" not in row and "finish_ns" not in row for row in rows)
        assert [row["duration_ms"] for row in rows] == [0, 12, 12, 12]
        assert [row["finish_ms"] for row in rows] == [5, 267, 517, 767]
        assert [row["key"] for row in rows] == [99, 100, 1, 2]
        assert summary[target] == {
            "attempted": 4,
            "success": 4,
            "failed": 0,
            "p95_ms": 12,
            "qps": pytest.approx(4000 / 767),
        }


@pytest.mark.parametrize("on_connect", [True, False])
def test_failure_isolated_without_retry(on_connect):
    events = []

    class Broken(Session):
        def __init__(self, target):
            if target == "a" and on_connect:
                raise OSError("offline")
            super().__init__(target)

        def execute(self, query, key):
            if self.target == "a":
                raise OSError("offline")
            return super().execute(query, key)

    summary = engine.run(CONFIG, Broken, events.append, Event().is_set)
    assert len(events) == 2
    failure = next(row for row in events if row["target"] == "a")
    assert failure["error"] == "offline" and failure["key"] == 99
    assert all(failure[field] is None for field in ("rows", "preview", "digest", "statement_id"))
    assert summary["a"] == {"attempted": 1, "success": 0, "failed": 1, "p95_ms": None, "qps": 0}
    assert summary["b"]["success"] == 1


def test_cancellation_drains_inflight_and_skips_pre_cancelled():
    stop = Event()
    events = []
    overlap = Barrier(2, action=stop.set, timeout=3)

    class Cancel(Session):
        def execute(self, query, key):
            overlap.wait()
            return super().execute(query, key)

    config = dict(CONFIG, mode="sustained", seconds=1)
    summary = engine.run(config, Cancel, events.append, stop.is_set)
    assert len(events) == 2 and all(stats["success"] == 1 for stats in summary.values())
    skipped = engine.run(config, pytest.fail, pytest.fail, stop.is_set)
    assert all(stats["attempted"] == 0 for stats in skipped.values())


def test_emit_failure_propagates_and_closes_sessions():
    closed = []

    class Tracked(Session):
        def close(self):
            super().close()
            closed.append(self.target)

    def reject(event):
        raise RuntimeError("store unavailable")

    with pytest.raises(RuntimeError, match="store unavailable"):
        engine.run(CONFIG, Tracked, reject, Event().is_set)
    assert sorted(closed) == ["a", "b"]


def test_bounded_p95_preserves_totals():
    stats = engine._Metrics()
    for index in range(10000):
        stats.reserve(0, 0)
        stats.record(index, index, True)
    assert len(stats.latencies) == 4096
    assert stats.summary()["p95_ms"] == 9795
    assert stats.summary()["success"] == 10000


@pytest.fixture
def dashboard(monkeypatch):
    tiles = (
        "sales_kpi",
        "expense_kpi",
        "margin_kpi",
        "receivable_kpi",
        "revenue",
        "spend",
        "variance",
        "aging",
    )
    monkeypatch.setattr(workloads, "DASHBOARD", tiles, raising=False)
    return tiles


@pytest.mark.parametrize("users,cap", [(6, None), (10, 7), (20, 1), (500, 40)])
def test_wall_lane_budget_and_exact_coverage(users, cap, dashboard):
    opened = []
    events = []

    class Reader(Session):
        def __init__(self, target):
            super().__init__(target)
            opened.append(self)

        def execute(self, query, key):
            return super().execute("invoice", key)

    config = dict(CONFIG, mode="dashboard", query="dashboard", concurrency=users)
    if cap is not None:
        config["sql_concurrency"] = cap
    summary = engine.run(config, Reader, events.append, Event().is_set)
    for side in ("a", "b"):
        assert sum(session.target == side for session in opened) == (cap or 40)
        rows = [row for row in events if row["target"] == side]
        assert len(rows) == summary[side]["success"] == users * 8
        assert all(row["dispatch_ms"] <= row["start_ms"] <= row["finish_ms"] for row in rows)
        if cap == 1:
            assert [row["seq"] for row in rows] == [
                user * 8 + tile + 1 for tile in range(8) for user in range(users)
            ]
        for index, row in enumerate(sorted(rows, key=lambda row: row["seq"])):
            user, tile = divmod(index, 8)
            assert row["seq"] == row["stage_seq"] == index + 1
            assert (row["stage"], row["key"], row["query"]) == (
                users,
                (98 + user) % 100 + 1,
                dashboard[tile],
            )
    assert all(session.closed for session in opened)


@pytest.mark.parametrize("users,cap", [(0, 1), (501, 1), (1, 0), (1, 41), (1, True), (1, 1.5)])
def test_dashboard_invalid_budget_never_connects(users, cap):
    config = dict(CONFIG, mode="dashboard", concurrency=users, sql_concurrency=cap)
    with pytest.raises(ValueError, match="concurrency"):
        engine.run(config, pytest.fail, pytest.fail, Event().is_set)


def test_dashboard_cancel_drains_only_first_wave(dashboard):
    stop = Event()
    overlap = Barrier(6, action=stop.set, timeout=3)
    events = []

    class Reader(Session):
        def execute(self, query, key):
            overlap.wait()
            return super().execute("invoice", key)

    config = dict(CONFIG, mode="dashboard", concurrency=500, sql_concurrency=3)
    summary = engine.run(config, Reader, events.append, stop.is_set)
    for side in ("a", "b"):
        rows = [row for row in events if row["target"] == side]
        assert sorted(row["seq"] for row in rows) == [1, 9, 17]
        assert all(row["query"] == dashboard[0] for row in rows)
        assert summary[side]["success"] == 3


@pytest.mark.parametrize("cap", [1, 2])
@pytest.mark.parametrize("on_connect", [False, True])
def test_dashboard_broken_lane_retires_without_retry(cap, on_connect):
    events, sessions = [], []
    failures = iter([True])

    class Reader(Session):
        def __init__(self, target):
            if on_connect and target == "a" and next(failures, False):
                raise OSError("offline")
            super().__init__(target)
            sessions.append(self)

        def execute(self, query, key):
            if not on_connect and self.target == "a" and key == 99 and query == "sales_kpi":
                raise OSError("broken")
            return super().execute("invoice", key)

    config = dict(CONFIG, mode="dashboard", concurrency=6, sql_concurrency=cap)
    summary = engine.run(config, Reader, events.append, Event().is_set)
    assert len(sessions) == cap * 2 - int(on_connect)
    assert all(session.closed for session in sessions)
    assert summary["b"]["success"] == 48
    assert summary["a"]["attempted"] == (1 if cap == 1 else 48)
    assert summary["a"]["failed"] == 1
    expected_error = "offline" if on_connect else "broken"
    assert [row["error"] for row in events if row["error"]] == [expected_error]
    assert len({(row["target"], row["seq"]) for row in events}) == len(events)


@pytest.mark.parametrize("users", [1, 5])
def test_dashboard_parallel_tiles_and_isolated_failure(dashboard, users):
    events, sessions = [], []
    overlap = Barrier(16 * users, timeout=5)

    class Tile(Session):
        def execute(self, query, key):
            sessions.append(self)
            overlap.wait()
            if self.target == "a" and query == "margin_kpi" and key == 99:
                raise OSError("unavailable")
            return dict(super().execute("invoice", key), digest=f"{query}:{key}")

    config = dict(CONFIG, mode="dashboard", query="dashboard", concurrency=users)
    summary = engine.run(config, Tile, events.append, Event().is_set)
    assert len(set(sessions)) == len(sessions) == len(events) == 16 * users
    assert all(session.closed for session in sessions)
    assert set(summary) == {"a", "b"}
    for target in summary:
        rows = sorted(
            (row for row in events if row["target"] == target), key=lambda row: row["seq"]
        )
        assert len(rows) == summary[target]["attempted"] == 8 * users
        assert summary[target]["failed"] == int(target == "a")
        for index, row in enumerate(rows):
            key = [99, 100, 1, 2, 3][index // 8]
            query = dashboard[index % 8]
            assert (row["seq"], row["stage"], row["key"], row["query"]) == (
                index + 1,
                users,
                key,
                query,
            )
            if target == "a" and index == 2:
                assert row["error"] == "unavailable" and row["digest"] is None
            else:
                assert row["digest"] == f"{query}:{key}"


def test_staircase_paired_windows_after_setup(monkeypatch):
    clock = 0
    events, sessions = [], []
    stages = [1, 5, 6]
    assert engine._stages("staircase", 100) == [1, 5, 25, 50, 100]
    assert engine._stages("staircase", 2) == [1, 2]

    def setup():
        nonlocal clock
        clock += 2_000_000_000

    def complete():
        nonlocal clock
        clock += 500_000_000

    monkeypatch.setattr(engine, "monotonic_ns", lambda: clock)
    setups = [Barrier(2 * stage, action=setup, timeout=3) for stage in stages]
    ticks = [Barrier(2 * stage, action=complete, timeout=3) for stage in stages]

    class Timed(Session):
        def __init__(self, target):
            super().__init__(target)
            self.index = clock // 3_000_000_000
            sessions.append(self)
            setups[self.index].wait()

        def execute(self, query, key):
            ticks[self.index].wait()
            return super().execute(query, key)

    config = dict(CONFIG, mode="staircase", concurrency=6, seconds=1)

    def stopped():
        return any(barrier.broken for barrier in setups + ticks)

    summary = engine.run(config, Timed, events.append, stopped)
    assert all(session.closed for session in sessions)
    assert set(summary) == {"a", "b"}
    for target in summary:
        rows = sorted(
            (row for row in events if row["target"] == target), key=lambda row: row["seq"]
        )
        assert summary[target]["success"] == len(rows) == 24
        assert [row["seq"] for row in rows] == list(range(1, 25))
        assert [(row["stage"], row["start_ms"]) for row in rows] == [
            (stage, index * 3000 + offset)
            for index, stage in enumerate(stages)
            for offset in (0, 500)
            for _ in range(stage)
        ]


def test_staircase_stop_skips_next_setup():
    stop = Event()
    sessions = []
    overlap = Barrier(2, action=stop.set, timeout=3)

    class Cancel(Session):
        def __init__(self, target):
            super().__init__(target)
            sessions.append(self)

        def execute(self, query, key):
            overlap.wait()
            return super().execute(query, key)

    config = dict(CONFIG, mode="staircase", concurrency=5, seconds=1)
    events = []
    engine.run(config, Cancel, events.append, stop.is_set)
    assert len(sessions) == len(events) == 2
    assert all(row["stage"] == 1 and not row["error"] for row in events)


def test_stage_reset_after_unequal_throughput_and_sql_failure(monkeypatch):
    clock = 0
    monkeypatch.setattr(engine, "monotonic_ns", lambda: clock)
    events = []
    first = Barrier(2, timeout=2)
    second = Barrier(4, timeout=2)
    failed_lane_closed = Event()

    class Unequal(Session):
        def close(self):
            super().close()
            if self.target == "a":
                failed_lane_closed.set()

        def execute(self, query, key):
            nonlocal clock
            if clock == 0:
                if key == 99:
                    first.wait()
                    if self.target == "a":
                        raise OSError("broken")
                else:
                    assert self.target == "b" and failed_lane_closed.wait(1)
                    clock = 1_000_000_000
            else:
                second.wait()
                clock = 2_000_000_000
            return super().execute(query, key)

    config = dict(CONFIG, mode="staircase", concurrency=2, seconds=1)
    summary = engine.run(config, Unequal, events.append, lambda: len(events) > 10)
    assert all(stats["qps"] is None for stats in summary.values())
    for target, count in (("a", 1), ("b", 2)):
        rows = sorted(
            (row for row in events if row["target"] == target), key=lambda row: row["seq"]
        )
        assert [row["seq"] for row in rows] == list(range(1, count + 3))
        assert [row["stage_seq"] for row in rows[count:]] == [1, 2]
        assert [row["key"] for row in rows[count:]] == [99, 100]


@pytest.mark.parametrize("cancel", [False, True])
def test_blocked_setup_never_dispatches_and_closes_late(monkeypatch, cancel):
    blocked, release, closed = Event(), Event(), Event()
    monkeypatch.setattr(engine, "SETUP_TIMEOUT_SECONDS", 0.1)
    events = []

    class Blocked(Session):
        def __init__(self, target):
            super().__init__(target)
            if target == "a":
                blocked.set()
                assert release.wait(2)

        def close(self):
            super().close()
            if self.target == "a":
                closed.set()

    try:
        if cancel:
            summary = engine.run(CONFIG, Blocked, events.append, blocked.is_set)
            assert all(not stats["attempted"] for stats in summary.values())
        else:
            with pytest.raises(TimeoutError, match="setup"):
                engine.run(CONFIG, Blocked, events.append, Event().is_set)
    finally:
        release.set()
    assert closed.wait(1) and not events


def test_timeline_uses_measured_finish_at_boundary():
    timeline = telemetry.Timeline()
    timeline.record(
        {
            "stage": 1,
            "target": "a",
            "start_ms": 999.9,
            "duration_ms": 0.0999999999999,
            "finish_ms": 1000,
            "error": None,
        }
    )
    assert timeline.snapshot()[0]["second"] == 1


def test_engine_regression_lint():
    tree = ast.parse(Path(engine.__file__).read_text())
    calls = [ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert not {"time", "time.time", "datetime.now", "random.randint", "random.choice"} & set(calls)
    assert calls.count("session.execute") == 1, "Do not retry failed attempts"
    assert calls.count("connect") == 1, "Do not reconnect failed lanes"
    assert calls.count("Thread") == 1, "Launch only the shared lane pool"
    assert not any(
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.FloorDiv)
        and ast.unparse(node.left) == "DASHBOARD_LANES"
        for node in ast.walk(tree)
    ), "Dividing lanes by logical users starves dashboards larger than the pool"
    assert not any(
        isinstance(node, ast.ImportFrom) and node.module == "workloads" for node in tree.body
    ), "Non-dashboard modes must not require DASHBOARD at import time"
    assert "sleep" not in calls and "time.sleep" not in calls, "Synchronize without sleeps"
    assert "future.result" in calls, "Worker exceptions must reach the caller"
    assert "ThreadPoolExecutor" not in calls, "Pool shutdown can block forever on setup"
    worker = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "worker"
    )
    for handler in (node for node in ast.walk(worker) if isinstance(node, ast.ExceptHandler)):
        assert not any(ast.unparse(stmt) == "ready.abort()" for stmt in handler.body), (
            "Unconditional abort can mask callback failures with BrokenBarrierError"
        )
