import logging
import os
import socket
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Literal

import uvicorn
from engine import DASHBOARD_LANES
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from provenance import observed_inventory
from pydantic import BaseModel, ConfigDict, Field, model_validator
from store import Busy, Conflict, Store
from telemetry import DashboardDiagnostics, Timeline
from workloads import DASHBOARD, QUERIES

logger = logging.getLogger(__name__)


class Config(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    query: str
    key: int = Field(ge=1, le=100)
    mode: Literal["single", "batch", "sustained", "staircase", "dashboard"]
    concurrency: int = Field(ge=1, le=500)
    sql_concurrency: int | None = Field(default=None, ge=1, le=DASHBOARD_LANES)
    seconds: int = Field(ge=0, le=120)

    @model_validator(mode="after")
    def check_request(self):
        if self.query == "inventory" and (self.mode != "single" or self.key != 1):
            raise ValueError("Inventory only supports the latest snapshot")
        if self.mode == "dashboard":
            if self.query != "dashboard" or self.seconds:
                raise ValueError("Choose one to 500 dashboard users and no timer")
            return self
        if self.concurrency > 100 or self.sql_concurrency is not None:
            raise ValueError("Only dashboards support SQL caps and more than 100 users")
        if self.query not in QUERIES:
            raise ValueError("Unknown query")
        if (self.mode in ("sustained", "staircase")) != (self.seconds > 0):
            raise ValueError("Only sustained and staircase modes require a duration")
        if self.mode == "staircase" and (self.seconds > 30 or self.concurrency < 2):
            raise ValueError("Choose 2–100 lanes and 1–30 seconds per step")
        if self.mode == "single" and self.concurrency != 1:
            raise ValueError("Single runs require one session per target")
        return self


def describe_query(key, local):
    namespace = "main" if local else f"{os.environ['LAB_CATALOG']}.{os.environ['LAB_SCHEMA']}"
    query = QUERIES[key]
    return {**query, "id": key, "sql": query["sql"].format(ns=namespace)}


def warehouse_details(raw):
    kind = raw.get("warehouse_type") or "Unknown"
    if kind == "REALTIME":
        kind = "Lakehouse//RT"
    elif raw.get("enable_serverless_compute") and kind == "PRO":
        kind = "Serverless SQL"
    return {
        "id": raw["id"],
        "name": raw.get("name"),
        "type": kind,
        "size": raw.get("cluster_size"),
        "state": raw.get("state"),
        "min": raw.get("min_num_clusters"),
        "max": raw.get("max_num_clusters"),
    }


def refresh_targets(store, shutdown):
    from databricks.sdk import WorkspaceClient

    while not shutdown.is_set():
        try:
            client = WorkspaceClient()
            targets = []
            for side in ("A", "B"):
                warehouse = os.environ[f"LAB_{side}_ID"]
                raw = client.api_client.do("GET", f"/api/2.0/sql/warehouses/{warehouse}")
                targets.append(warehouse_details(raw))
            store.publish_targets(targets)
        except Exception:
            logger.exception("Could not refresh warehouse metadata")
        shutdown.wait(60)


def target_info(store):
    if store.local:
        return [{"name": f"Local {side}", "type": "DuckDB", "id": None} for side in ("A", "B")]
    ids = [os.environ["LAB_A_ID"], os.environ["LAB_B_ID"]]
    try:
        observed, targets = store.target_snapshot()
        if observed and time.time() - observed < 150 and [row["id"] for row in targets] == ids:
            return [{**row, "observed": observed} for row in targets]
    except Exception:
        logger.exception("Warehouse metadata unavailable")
    return [{"name": None, "id": identifier, "type": "Unverified"} for identifier in ids]


def describe_run(config, local):
    ids = DASHBOARD if config.query == "dashboard" else [config.query]
    return {
        "timing_version": "fetch-v2",
        "dashboard_pool": min(
            len(DASHBOARD) * config.concurrency, config.sql_concurrency or DASHBOARD_LANES
        )
        if config.mode == "dashboard"
        else None,
        "result_cache_requested": False,
        "cache_observed": None,
        "queries": [describe_query(key, local) for key in ids],
        "local": bool(local),
        "warehouses": None if local else [os.environ["LAB_A_ID"], os.environ["LAB_B_ID"]],
    }


def process(store, run, shutdown):
    import driver
    import engine

    run_id = run["id"]
    request = Config.model_validate(run["config"])
    snapshot = dict(run["context"] or {})
    snapshot.pop("last_observed_inventory", None)
    snapshot.pop("target_details", None)
    if snapshot != describe_run(request, store.local):
        store.finish(
            run_id, "failed", {}, "Worker configuration differs from console. Redeploy both Apps."
        )
        return
    config = request.model_dump(exclude_none=True)
    timeline = Timeline()
    diagnostics = DashboardDiagnostics() if request.mode == "dashboard" else None
    cancel = Event()
    pending = deque(maxlen=None if request.mode == "dashboard" else 200)
    lock = Lock()

    def stopped():
        if shutdown.is_set() or not store.admitted(run_id):
            cancel.set()
        return cancel.is_set()

    def emit(event):
        if event["error"]:
            event = {**event, "error": "Session or query failed. Check worker and warehouse logs."}
        with lock:
            timeline.record(event)
            pending.append(event)

    def flush():
        with lock:
            if not pending:
                return
            series = timeline.snapshot()
            batch = list(pending)
            pending.clear()
        if diagnostics:
            diagnostics.observe(batch)
        store.append(run_id, batch, series)

    def connect(target):
        return driver.connect(target, run_id)

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(engine.run, config, connect, emit, stopped)
        try:
            while not future.done():
                if store.stopped(run_id) or shutdown.is_set():
                    cancel.set()
                if not store.admitted(run_id):
                    cancel.set()
                    break
                store.heartbeat()
                flush()
                time.sleep(0.15 if request.mode == "dashboard" else 0.35)
            summary = future.result()
            if not store.admitted(run_id):
                return
            flush()
            for stats in summary.values():
                if stats["success"] < 20:
                    stats["p95_ms"] = None
            if all(stats["success"] == 0 for stats in summary.values()) and not stopped():
                store.finish(
                    run_id,
                    "failed",
                    {**summary, "_series": timeline.snapshot()},
                    "No successful queries",
                )
                return
            status = "cancelled" if stopped() else "completed"
            if diagnostics:
                summary["_diagnostics"] = diagnostics.snapshot()
            store.finish(run_id, status, {**summary, "_series": timeline.snapshot()})
        finally:
            cancel.set()


def work(store, shutdown):
    while not shutdown.is_set():
        try:
            store.heartbeat()
            run = store.claim()
            if run:
                try:
                    process(store, run, shutdown)
                except Exception as error:
                    logger.exception("Run %s failed", run["id"])
                    store.finish(run["id"], "failed", {}, type(error).__name__)
        except Exception:
            logger.exception("Worker coordination failed")
            shutdown.wait(3)
        shutdown.wait(0.75)


def create_app(role):
    store = Store()
    if role not in ("worker", "console", "local") or bool(store.local) != (role == "local"):
        raise ValueError("Set LAB_ROLE and specify LAB_LOCAL_DIR only for local mode")
    if not store.local and os.environ["LAB_A_ID"] == os.environ["LAB_B_ID"]:
        raise ValueError("Specify two distinct warehouses")

    @asynccontextmanager
    async def lifespan(app):
        shutdown = Event()
        if role == "worker":
            Thread(target=refresh_targets, args=(store, shutdown), daemon=True).start()
        if role != "console":
            worker = Thread(target=work, args=(store, shutdown), daemon=True)
            worker.start()
        yield
        shutdown.set()
        if role != "console":
            worker.join(timeout=5)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.get("/health")
    def health():
        return {"role": role}

    if role == "worker":
        app.get("/")(health)
        return app

    @app.get("/api/info")
    def info():
        details = target_info(store)
        targets = [row["name"] or row["id"] for row in details]
        return {
            "local": bool(store.local),
            "targets": targets,
            "target_details": details,
            "dashboard_limit": DASHBOARD_LANES,
            "worker_online": store.online(),
            "queries": [describe_query(key, store.local) for key in QUERIES],
            "dashboard": DASHBOARD,
        }

    @app.post("/api/runs", status_code=202)
    def create(
        config: Config,
        idempotency_key: str | None = Header(
            None, pattern=r"(?i)^([a-f0-9]{32}|[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12})$"
        ),
    ):
        run_id = uuid.UUID(idempotency_key).hex if idempotency_key else None
        params = config.model_dump(exclude_none=True)
        try:
            if run_id and (existing := store.replay(run_id, params)):
                return existing
            if not store.online():
                raise HTTPException(503, "Load generator offline")
            context = describe_run(config, store.local)
            context["target_details"] = target_info(store)
            if config.query != "inventory":
                context["last_observed_inventory"] = observed_inventory(
                    store.last_inventory(),
                    describe_query("inventory", store.local),
                    context["warehouses"],
                )
            return store.create(params, context, run_id)
        except Conflict as error:
            raise HTTPException(409, "Idempotency key already used for another config") from error
        except Busy as error:
            raise HTTPException(409, "Another benchmark is active") from error

    @app.get("/api/runs")
    def recent():
        return store.recent()

    @app.get("/api/runs/{run_id}")
    def get(
        run_id: str,
        after: int | None = Query(None, ge=0, le=8000),
        user: int | None = Query(None, ge=0, le=499),
    ):
        if user is not None and after is not None:
            raise HTTPException(422, "Choose a page or a user, not both")
        if after is not None:
            result = store.get(run_id, after=after, limit=512)
        elif user is not None:
            result = store.get(run_id, user=user)
        else:
            result = store.get(run_id)
        if not result:
            raise HTTPException(404, "Run not found")
        config = result["config"]
        if user is not None and (config["mode"] != "dashboard" or user >= config["concurrency"]):
            raise HTTPException(404, "Dashboard user not found")
        if after is not None and config["mode"] == "dashboard" and config["concurrency"] >= 5:
            fields = ["target", "seq", "key", "finish_ms", "error"]
            if config["concurrency"] <= 20:
                fields.extend(["preview", "query", "duration_ms"])
            result["events"] = [
                {field: event.get(field) for field in fields} for event in result["events"]
            ]
        return result

    @app.post("/api/runs/{run_id}/stop")
    def stop(run_id: str):
        result = store.stop(run_id)
        if not result:
            raise HTTPException(404, "Run not found")
        return result

    app.mount(
        "/", StaticFiles(directory=Path(__file__).with_name("static"), html=True, check_dir=False)
    )
    return app


def local_socket(preferred=8787):
    listener = socket.socket()
    try:
        listener.bind(("127.0.0.1", preferred))
    except OSError:
        listener.bind(("127.0.0.1", 0))
    return listener


if __name__ == "__main__":
    role = os.environ["LAB_ROLE"]
    if role == "local":
        with local_socket(int(os.getenv("DATABRICKS_APP_PORT", "8787"))) as listener:
            print(f"Local console: http://127.0.0.1:{listener.getsockname()[1]}", flush=True)
            uvicorn.Server(uvicorn.Config(create_app(role))).run(sockets=[listener])
    else:
        uvicorn.run(create_app(role), host="0.0.0.0", port=int(os.environ["DATABRICKS_APP_PORT"]))
