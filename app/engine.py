"""Closed-loop comparisons with one owned session per concurrent lane."""

from collections import deque
from concurrent.futures import Future, wait
from math import ceil
from threading import Event, Lock, Thread
from time import monotonic, monotonic_ns

SETUP_TIMEOUT_SECONDS = 45
DASHBOARD_LANES = 40


class _Metrics:
    def __init__(self):
        self.lock = Lock()
        self.pending_lanes = 0
        self.attempted = self.success = self.elapsed_ns = 0
        self.latencies = deque(maxlen=4096)

    def reserve(self, epoch, deadline, limit=None, first=False):
        with self.lock:
            if limit is not None:
                # Keep one attempt for each unscheduled lane, including failed connects.
                if first:
                    self.pending_lanes -= 1
                if self.attempted + self.pending_lanes >= limit:
                    return None
            start = monotonic_ns() - epoch
            if deadline and start >= deadline:
                return None
            self.attempted += 1
            return self.attempted, start

    def record(self, end, duration, successful):
        with self.lock:
            self.elapsed_ns = max(self.elapsed_ns, end)
            if successful:
                self.success += 1
                self.latencies.append(duration)

    def summary(self, shared_ns=0):
        """Whole-run successful QPS through last finish; p95 over recent successes."""
        samples = sorted(self.latencies)
        elapsed = max(shared_ns, self.elapsed_ns)
        return {
            "attempted": self.attempted,
            "success": self.success,
            "failed": self.attempted - self.success,
            "p95_ms": samples[ceil(len(samples) * 0.95) - 1] if samples else None,
            "qps": self.success * 1_000_000_000 / elapsed if elapsed else 0.0,
        }


def _stages(mode, maximum):
    if mode != "staircase":
        return [maximum]
    return [step for step in (1, 5, 25, 50, 100) if step < maximum] + [maximum]


def run(config, connect, emit, stopped):
    """Run validated requests. Stop admitting work on cancellation; drain in flight."""
    metrics = {target: _Metrics() for target in ("a", "b")}
    mode = config["mode"]
    queries = (config["query"],)
    if mode == "dashboard":
        from workloads import DASHBOARD

        queries = DASHBOARD

    cancelled = Event()
    epoch = None
    for stage in _stages(mode, config["concurrency"]):
        if cancelled.is_set() or stopped():
            break
        epoch = _run_stage(
            config, stage, queries, metrics, epoch, connect, emit, stopped, cancelled
        )
    window = max(stats.elapsed_ns for stats in metrics.values()) if config["seconds"] else 0
    summaries = {target: stats.summary(window) for target, stats in metrics.items()}
    if config["seconds"] and any(row["failed"] for row in summaries.values()):
        for row in summaries.values():
            row["qps"] = None
    return summaries


def _run_stage(config, stage, queries, metrics, epoch, connect, emit, stopped, cancelled):
    deadline = None
    offsets = {target: stats.attempted for target, stats in metrics.items()}
    wall = config["mode"] == "dashboard"
    limit = None
    pool_size = stage
    if wall:
        cap = config.get("sql_concurrency", DASHBOARD_LANES)
        if type(stage) is not int or not 1 <= stage <= 500:
            raise ValueError("Dashboard concurrency must be an integer from 1 to 500")
        if type(cap) is not int or not 1 <= cap <= DASHBOARD_LANES:
            raise ValueError(f"sql_concurrency must be an integer from 1 to {DASHBOARD_LANES}")
        limit = stage * len(queries)
        pool_size = min(limit, cap)
        for stats in metrics.values():
            stats.pending_lanes = pool_size
    lanes = pool_size * len(metrics)
    ready = Event()
    release = Event()
    lock = Lock()
    remaining = lanes

    def worker(target):
        nonlocal remaining
        session = None
        try:
            connection_error = None
            try:
                session = connect(target)
            except Exception as exc:  # noqa: BLE001 - adapters expose different driver errors
                connection_error = str(exc) or type(exc).__name__
            with lock:
                remaining -= 1
                if not remaining:
                    ready.set()
            release.wait()
            stats = metrics[target]
            first = True
            while not cancelled.is_set():
                if stopped():
                    cancelled.set()
                    break
                attempt = stats.reserve(epoch, deadline, limit, first)
                first = False
                if attempt is None:
                    break
                seq, dispatch = attempt
                stage_seq = seq - offsets[target]
                if wall:
                    # Admit one tile per user in each round, but keep user-major event IDs.
                    tile, user = divmod(stage_seq - 1, stage)
                    seq = stage_seq = user * len(queries) + tile + 1
                else:
                    user, tile = stage_seq - 1, 0
                query = queries[tile]
                key = (config["key"] - 1 + user) % 100 + 1
                error = connection_error
                result = {"rows": None, "preview": None, "digest": None, "statement_id": None}
                start = monotonic_ns()
                if error is None:
                    try:
                        result.update(session.execute(query, key))
                    except Exception as exc:  # noqa: BLE001 - report each driver failure as data
                        result.update(getattr(session, "last_attempt", {}))
                        error = str(exc) or type(exc).__name__
                end = result.pop("finish_ns", monotonic_ns()) - epoch
                start = result.pop("start_ns", start) - epoch
                duration = (end - start) / 1_000_000
                stats.record(end, duration, error is None)
                event = {
                    **result,
                    "target": target,
                    "stage": stage,
                    "query": query,
                    "seq": seq,
                    "stage_seq": stage_seq,
                    "key": key,
                    "dispatch_ms": dispatch / 1_000_000,
                    "start_ms": start / 1_000_000,
                    "duration_ms": duration,
                    "finish_ms": end / 1_000_000,
                    "error": error,
                }
                emit(event)
                if error is not None or (not deadline and not wall):
                    break
        finally:
            if session is not None:
                session.close()

    def lane(target, future):
        try:
            worker(target)
        except BaseException as exc:  # noqa: BLE001 - propagate on the coordinating thread
            cancelled.set()
            future.set_exception(exc)
            ready.set()
        else:
            future.set_result(None)

    # Executor shutdown would join blocked connects. Late lanes only close their own session.
    futures = []
    expires = monotonic() + SETUP_TIMEOUT_SECONDS
    try:
        for _ in range(pool_size):
            for target in metrics:
                future = Future()
                Thread(target=lane, args=(target, future), daemon=True).start()
                futures.append(future)
        while not ready.wait(0.05):
            if stopped():
                cancelled.set()
                return epoch
            if monotonic() >= expires:
                raise TimeoutError("Session setup timed out")
        if cancelled.is_set():
            for future in futures:
                if future.done():
                    future.result()
        now = monotonic_ns()
        if epoch is None:
            epoch = now
        if config["seconds"]:
            deadline = now - epoch + config["seconds"] * 1_000_000_000
    except BaseException:
        cancelled.set()
        raise
    finally:
        release.set()
    wait(futures)
    for future in futures:
        future.result()
    return epoch
