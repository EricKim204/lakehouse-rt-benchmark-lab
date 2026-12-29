"""Run tier x layout x warehouse cells for the size-ladder study.

Usage (local or as a serverless job, see job_submit.sh):
  python run_ladder.py --tier t10 --catalog C --serverless W1 --rt W2 --out DIR
      [--reps 2] [--seq 10] [--conc 16] [--burst 200] [--cell-budget-s 900]
      [--prewarm-max-gb 20] [--layouts nopo,po,auto] [--warehouses serverless,rt]

Per cell:
  1. prewarm  full scan of each table, only if the tier is small enough (--prewarm-max-gb).
              Caches can't hold 100 GB on a Small warehouse, so the big tier runs warm-pass
              only and the report shows the cache hit rate instead.
  2. warm     one run of each query, excluded from the stats
  3. seq      each query x N keys, one at a time
  4. burst    B mixed requests from C sessions at once; stops dispatching at the budget

Time budget: a cell stops issuing new statements once --cell-budget-s is spent (the
statement in flight finishes). Skipped work is logged as "skipped", never hidden.
Statements time out after 120 s (the RT ceiling) on both warehouses.
"""

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

for _flag, _var in (("--catalog", "LCB_CATALOG"), ("--serverless", "LCB_SERVERLESS"),
                    ("--rt", "LCB_RT")):
    if _flag in sys.argv:
        os.environ[_var] = sys.argv[sys.argv.index(_flag) + 1]

from common import CATALOG, LAYOUTS, TABLES, WAREHOUSES, check_config, schema
from databricks import sql
from databricks.sdk import WorkspaceClient
from gen_wide import TIERS
from queries_wide import BURST_MIX, QUERIES, keys_for, render

TABLE_GB = {"t1": 1.2, "t10": 12, "t100": 120}  # journal + invoices, approximate


def workspace():
    profile = os.environ.get("LCB_PROFILE")
    return WorkspaceClient(profile=profile) if profile else WorkspaceClient()


def connect(w, warehouse):
    token = w.config.authenticate()["Authorization"].removeprefix("Bearer ")
    return sql.connect(
        server_hostname=w.config.host.removeprefix("https://").rstrip("/"),
        http_path=f"/sql/1.0/warehouses/{warehouse}",
        access_token=token,
        use_kernel=True,
        session_configuration={"use_cached_result": "false", "statement_timeout": "120"},
        _retry_stop_after_attempts_count=1,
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
    tag = (f"/* lcb run={base['run_id']} tier={base['tier']} layout={base['layout']} "
           f"wh={base['warehouse']} rep={base['rep']} phase={phase} q={name} i={seq} */\n")
    text, values = render(name, ns, key, tag=tag)
    t0 = time.time()
    m0 = time.monotonic_ns()
    error, rows, digest = None, None, None
    try:
        cursor.execute(text, values)
        result = cursor.fetchall()
        rows = len(result)
        digest = hashlib.sha256(repr([tuple(r) for r in result]).encode()).hexdigest()[:16]
    except Exception as err:  # noqa: BLE001  keep failures visible, never retry
        error = f"{type(err).__name__}: {err}"[:500]
    log.write({**base, "phase": phase, "query": name, "i": seq, "key": key,
               "statement_id": getattr(cursor, "query_id", None), "start": t0,
               "client_ms": round((time.monotonic_ns() - m0) / 1e6, 2), "rows": rows,
               "digest": digest, "error": error})


def run_cell(w, log, base, args, tier, keys, warm_keys):
    ns = f"{CATALOG}.{schema(tier.name, base['layout'])}"
    warehouse = WAREHOUSES[base["warehouse"]]
    deadline = time.monotonic() + args.cell_budget_s
    skipped = 0
    conn = connect(w, warehouse)
    cur = conn.cursor()
    try:
        if TABLE_GB[tier.name] <= args.prewarm_max_gb:
            for table in TABLES:
                t0 = time.monotonic()
                cur.execute(f"/* lcb run={base['run_id']} phase=prewarm */ "
                            f"SELECT max(xxhash64(*)) FROM {ns}.{table}")
                cur.fetchall()
                log.write({**base, "phase": "prewarm", "table": table,
                           "statement_id": cur.query_id,
                           "client_ms": (time.monotonic() - t0) * 1e3})
        for j, name in enumerate(QUERIES):
            execute(cur, log, base, name, ns, warm_keys[j % len(warm_keys)], "warm", j)
        n = 0
        # Interleave queries per key (not per query) so a budget cut leaves every query
        # with a similar number of samples instead of dropping the last queries entirely.
        for key in keys[: args.seq]:
            for name in QUERIES:
                if time.monotonic() > deadline:
                    skipped += 1
                else:
                    execute(cur, log, base, name, ns, key, "seq", n)
                n += 1
    finally:
        cur.close()
        conn.close()

    sessions = [connect(w, warehouse) for _ in range(args.conc)]
    work = [(BURST_MIX[i % len(BURST_MIX)], keys[i % len(keys)]) for i in range(args.burst)]
    nxt = iter(range(len(work)))
    lock = threading.Lock()
    gate = threading.Barrier(args.conc)
    burst_deadline = [0.0]
    cut = [0]

    def lane(c):
        cur = c.cursor()
        gate.wait()
        if not burst_deadline[0]:
            burst_deadline[0] = time.monotonic() + args.burst_budget_s
        while True:
            with lock:
                i = next(nxt, None)
                if i is not None and time.monotonic() > burst_deadline[0]:
                    cut[0] += 1
                    continue
            if i is None:
                break
            name, key = work[i]
            execute(cur, log, base, name, ns, key, "burst", i)
        cur.close()

    t0 = time.monotonic()
    with ThreadPoolExecutor(args.conc) as pool:
        list(pool.map(lane, sessions))
    wall = time.monotonic() - t0
    for c in sessions:
        c.close()
    log.write({**base, "phase": "burst_summary", "wall_s": round(wall, 3),
               "requests": args.burst - cut[0], "not_dispatched": cut[0],
               "sessions": args.conc, "seq_skipped": skipped})
    print(f"  {tier.name} {base['layout']:>4} on {base['warehouse']:<10} seq skipped {skipped}, "
          f"burst {args.burst - cut[0]}/{args.burst} in {wall:.1f}s", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", required=True, choices=["t1", "t10", "t100"])
    ap.add_argument("--catalog")
    ap.add_argument("--serverless")
    ap.add_argument("--rt")
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--seq", type=int, default=10)
    ap.add_argument("--conc", type=int, default=16)
    ap.add_argument("--burst", type=int, default=200)
    ap.add_argument("--cell-budget-s", type=int, default=900, help="seq phase budget per cell")
    ap.add_argument("--burst-budget-s", type=int, default=180)
    ap.add_argument("--prewarm-max-gb", type=float, default=20)
    ap.add_argument("--layouts", default=",".join(LAYOUTS))
    ap.add_argument("--warehouses", default="serverless,rt")
    ap.add_argument("--out", default="results")
    args = ap.parse_args()
    check_config()
    tier = TIERS[args.tier]

    run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    out = Path(args.out) / f"{args.tier}-{run_id}"
    out.mkdir(parents=True, exist_ok=True)
    # Leave workspace-specific values out, so result folders can be shared.
    private = {"catalog", "serverless", "rt", "out"}
    config = {k: v for k, v in vars(args).items() if k not in private} | {"run_id": run_id}
    (out / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    local = Path(tempfile.mkdtemp()) / "events.jsonl"
    log = Log(local)
    w = workspace()
    rng = random.Random(20261224)
    keys = keys_for(rng, max(args.seq, 40), tier)
    warm_keys = keys_for(rng, len(QUERIES), tier)
    cells = [(lay, wh) for lay in args.layouts.split(",") for wh in args.warehouses.split(",")]
    print(f"run {run_id} tier {tier.name}: {len(cells)} cells x {args.reps} reps", flush=True)
    for rep in range(args.reps):
        order = cells[:]
        random.Random(rep).shuffle(order)
        for layout, warehouse in order:
            base = {"run_id": run_id, "tier": tier.name, "rep": rep, "layout": layout,
                    "warehouse": warehouse}
            started = time.monotonic()
            try:
                run_cell(w, log, base, args, tier, keys, warm_keys)
            except Exception as err:  # noqa: BLE001  one broken cell must not lose the run
                log.write({**base, "phase": "cell_error", "error": str(err)[:500]})
                print(f"  cell error {layout}/{warehouse}: {err}", flush=True)
            print(f"  rep {rep} {layout}/{warehouse} done in {time.monotonic() - started:.0f}s",
                  flush=True)
            shutil.copyfile(local, out / "events.jsonl")
    log.f.close()
    shutil.copyfile(local, out / "events.jsonl")
    print(f"done: {out}")


if __name__ == "__main__":
    main()
