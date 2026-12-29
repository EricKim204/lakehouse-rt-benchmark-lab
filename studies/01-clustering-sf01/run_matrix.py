"""Run layout x warehouse x query cells and log every statement for later reconciliation.

Per cell (one layout on one warehouse):
  1. warm   - one pass of every query with throwaway keys (recorded, excluded from stats)
  2. seq    - every query x N keys, one at a time on one session
  3. burst  - B dashboard-style requests from C sessions at once (closed loop)

Cells run in a shuffled order per repetition so neither layout always goes first.
The result cache is off for every session. Disk/metadata caches are not controlled:
the warm pass is there so every cell is measured in the same (warm) state.

Each statement carries a /* lcb ... */ comment and we keep the returned query_id, so
report.py can pull server-side timings and files/bytes read from system.query.history.

Runs locally (LCB_PROFILE=...) or inside a serverless job (no profile, job identity).
Pass --catalog, --serverless and --rt, or set LCB_CATALOG, LCB_SERVERLESS and LCB_RT.
"""

import argparse
import hashlib
import json
import os
import random
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Jobs cannot set environment variables, so accept the config as flags too. This must run
# before importing common, which reads the environment at import time.
for _flag, _var in (("--catalog", "LCB_CATALOG"), ("--serverless", "LCB_SERVERLESS"),
                    ("--rt", "LCB_RT")):
    if _flag in sys.argv:
        os.environ[_var] = sys.argv[sys.argv.index(_flag) + 1]

from common import CATALOG, LAYOUTS, TABLES, WAREHOUSES, check_config
from databricks import sql
from databricks.sdk import WorkspaceClient
from matrix_queries import MATRIX, keys_for, render

# Dashboard-ish mix for the burst phase: customer tiles plus a lookup.
BURST_MIX = ["invoice", "aging", "receivable_kpi", "spend", "pnl", "revenue", "variance"]


def workspace():
    profile = os.environ.get("LCB_PROFILE")
    return WorkspaceClient(profile=profile) if profile else WorkspaceClient()


def connect(w, warehouse):
    # Fresh bearer token per connection; OAuth U2M tokens last about an hour, cells are shorter.
    token = w.config.authenticate()["Authorization"].removeprefix("Bearer ")
    return sql.connect(
        server_hostname=w.config.host.removeprefix("https://").rstrip("/"),
        http_path=f"/sql/1.0/warehouses/{warehouse}",
        access_token=token,
        use_kernel=True,  # Statement Execution API path; RT does not accept legacy Thrift
        session_configuration={"use_cached_result": "false", "statement_timeout": "120"},
        _retry_stop_after_attempts_count=1,  # no hidden retries
    )


class Log:
    def __init__(self, path):
        self.f = open(path, "a")  # noqa: SIM115  held open for the run, closed in main()
        self.lock = threading.Lock()

    def write(self, rec):
        with self.lock:
            self.f.write(json.dumps(rec, default=str) + "\n")
            self.f.flush()


def execute(cursor, log, base, name, ns, key, phase, seq):
    tag = (f"/* lcb run={base['run_id']} rep={base['rep']} layout={base['layout']} "
           f"wh={base['warehouse']} phase={phase} q={name} i={seq} */\n")
    text, values = render(name, ns, key, tag=tag)
    t0 = time.time()
    m0 = time.monotonic_ns()
    error, rows, digest = None, None, None
    try:
        cursor.execute(text, values)
        result = cursor.fetchall()
        rows = len(result)
        # Order-sensitive digest of the result, to check layouts return identical answers.
        digest = hashlib.sha256(repr([tuple(r) for r in result]).encode()).hexdigest()[:16]
    except Exception as err:  # noqa: BLE001  keep failures visible, never retry
        error = f"{type(err).__name__}: {err}"[:500]
    elapsed_ms = (time.monotonic_ns() - m0) / 1e6
    log.write({**base, "phase": phase, "query": name, "i": seq, "key": key,
               "statement_id": getattr(cursor, "query_id", None), "start": t0,
               "client_ms": round(elapsed_ms, 2), "rows": rows, "digest": digest,
               "error": error})
    return error is None


def run_cell(w, log, base, args, measured_keys, warm_keys):
    ns = f"{CATALOG}.{LAYOUTS[base['layout']]}"
    warehouse = WAREHOUSES[base["warehouse"]]
    conn = connect(w, warehouse)
    cur = conn.cursor()
    try:
        # Prewarm: read every column of every table once. Without this the unclustered copy
        # (where any query touches every file) is fully cached after one query, while the
        # clustered copy only has the warm-up customer's file cached, which penalises
        # clustering for a reason that would not exist in steady-state production.
        for table in TABLES:
            t0 = time.monotonic()
            cur.execute(f"/* lcb run={base['run_id']} phase=prewarm */ "
                        f"SELECT max(xxhash64(*)) FROM {ns}.{table}")
            cur.fetchall()
            log.write({**base, "phase": "prewarm", "table": table,
                       "statement_id": cur.query_id, "client_ms": (time.monotonic() - t0) * 1e3})
        for j, name in enumerate(MATRIX):
            execute(cur, log, base, name, ns, warm_keys[j % len(warm_keys)], "warm", j)
        n = 0
        for name in MATRIX:
            for key in measured_keys[: args.seq]:
                execute(cur, log, base, name, ns, key, "seq", n)
                n += 1
    finally:
        cur.close()
        conn.close()

    # Burst: C sessions opened first, then all start together and drain B requests.
    sessions = [connect(w, warehouse) for _ in range(args.conc)]
    work = [(BURST_MIX[i % len(BURST_MIX)], measured_keys[i % len(measured_keys)])
            for i in range(args.burst)]
    nxt = iter(range(len(work)))
    lock = threading.Lock()
    gate = threading.Barrier(args.conc)
    t0 = time.monotonic()

    def lane(conn):
        cur = conn.cursor()
        gate.wait()
        while True:
            with lock:
                i = next(nxt, None)
            if i is None:
                break
            name, key = work[i]
            execute(cur, log, base, name, ns, key, "burst", i)
        cur.close()

    with ThreadPoolExecutor(args.conc) as pool:
        list(pool.map(lane, sessions))
    wall = time.monotonic() - t0
    for c in sessions:
        c.close()
    log.write({**base, "phase": "burst_summary", "wall_s": round(wall, 3),
               "requests": args.burst, "sessions": args.conc})
    print(f"  {base['layout']:>6} on {base['warehouse']:<10} burst {args.burst} in {wall:.1f}s",
          flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--seq", type=int, default=20, help="keys per query in the seq phase")
    ap.add_argument("--conc", type=int, default=16, help="sessions in the burst phase")
    ap.add_argument("--burst", type=int, default=400, help="requests in the burst phase")
    ap.add_argument("--catalog")
    ap.add_argument("--serverless", help="Serverless SQL warehouse ID")
    ap.add_argument("--rt", help="Lakehouse//RT warehouse ID")
    ap.add_argument("--layouts", default=",".join(LAYOUTS))
    ap.add_argument("--warehouses", default=",".join(WAREHOUSES))
    # Job runs pass --out; serverless Python tasks have no __file__.
    ap.add_argument("--out", default="results")
    args = ap.parse_args()
    check_config()

    run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    out = Path(args.out) / run_id
    out.mkdir(parents=True, exist_ok=True)
    (out / "config.json").write_text(json.dumps(vars(args) | {"run_id": run_id}, indent=2))
    # Log to local disk and copy at the end. Per-line appends to a UC volume mount were
    # silently lost in one full run, so the volume only ever receives a finished file.
    import shutil
    import tempfile
    local = Path(tempfile.mkdtemp()) / "events.jsonl"
    log = Log(local)
    w = workspace()

    # Same keys for every cell, so every layout answers exactly the same questions.
    rng = random.Random(20261223)
    measured_keys = keys_for(rng, max(args.seq, 60))
    warm_keys = keys_for(rng, len(MATRIX))
    cells = [(lay, wh) for lay in args.layouts.split(",") for wh in args.warehouses.split(",")]
    print(f"run {run_id}: {len(cells)} cells x {args.reps} reps -> {out}", flush=True)
    for rep in range(args.reps):
        order = cells[:]
        random.Random(rep).shuffle(order)
        for layout, warehouse in order:
            base = {"run_id": run_id, "rep": rep, "layout": layout, "warehouse": warehouse}
            started = time.monotonic()
            run_cell(w, log, base, args, measured_keys, warm_keys)
            print(f"  rep {rep} {layout}/{warehouse} done in {time.monotonic() - started:.0f}s",
                  flush=True)
            shutil.copyfile(local, out / "events.jsonl")  # checkpoint after every cell
    log.f.close()
    shutil.copyfile(local, out / "events.jsonl")
    print(f"done: {out} ({local.stat().st_size:,} bytes of events)")


if __name__ == "__main__":
    main()
