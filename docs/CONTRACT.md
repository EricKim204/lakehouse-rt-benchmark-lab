# App integration contract

Reference for anyone changing the App. The code and tests are the source of truth.

## Roles and settings

`app/` is the source for both Apps. Each runs `python main.py` with `LAB_ROLE=console` or
`LAB_ROLE=worker`, plus `DATABRICKS_APP_PORT`, `LAB_CATALOG`, `LAB_SCHEMA`, `LAB_A_ID`
(standard warehouse), `LAB_B_ID` (RT warehouse), `PGHOST`, `PGDATABASE` and `PGUSER`.
`LAB_LOCAL_DIR` switches to local mode: real DuckDB connections to `finance.duckdb` and a
SQLite `state.db`. Local targets are labelled Local A and Local B.

## Run modes

| Mode | `concurrency` | `seconds` | Notes |
|---|---|---|---|
| `single` | 1 | 0 | One key |
| `batch` | 1–100 | 0 | Consecutive keys, once each per side |
| `sustained` | 1–100 | 1–120 | Closed loop |
| `staircase` | 2–100 | 1–30 per stage | Steps from 1, 5, 25, 50, 100 up to and including the maximum |
| `dashboard` | 1–500 users per side | 0 | `config.query` is `dashboard`; eight tiles per user |

In dashboard mode, `sql_concurrency` (1–40) caps simultaneous sessions per target. The
worker sends each tile across all users before moving to the next tile. The customer key
advances once per user and wraps at 100. `seq` is `user * 8 + tile + 1`, with zero-based
user and tile indexes. A session failure stops that lane and leaves its remaining tiles
incomplete.

## HTTP API

- `GET /api/info`: targets, `local`, queries (id, title, category, SQL), the ordered
  `dashboard` tile IDs and `worker_online`.
- `POST /api/runs`: `{query, key, mode, concurrency, seconds}`. `key` is an integer from
  1 to 100: an invoice ID for `invoice`, a customer ID otherwise.
- `GET /api/runs/{id}`: the complete export. `?after=0` returns a page in arrival order with
  `next_cursor` and `has_more`. `?user=0` returns the first user's full evidence.
- `POST /api/runs/{id}/stop`: stops new work. Statements in flight finish.

Status is `queued`, `running`, `completed`, `cancelled` or `failed`. Timed modes keep the
latest 200 events. Dashboard runs keep every event. `summary` is keyed by `a` and `b`.
`series` groups completions by target, stage and elapsed second.

## Engine and store

`engine.run(config, connect, emit, stopped)` is synchronous and returns the summary.
`connect(target)` returns a session with `execute(query, key)` and `close()`. Events carry
`target`, `seq`, `start_ms`, `duration_ms`, `error`, `rows`, `preview`, `digest` and
`statement_id`. There are no retries.

`store.Store()` uses SQLite or Postgres depending on the environment. One run is active at a
time. The worker owns the heartbeat and publishes warehouse metadata to `lab_targets`; the
console never infers the warehouse type from its position.

## Queries and data

`workloads.QUERIES` maps a query name to its `title`, `category` and `sql`. SQL uses `{ns}`
for the namespace and exactly one `?` bind. `workloads.DASHBOARD` lists the eight tiles in
order. `data/generate.py` creates the source tables, and `data/gold.py` the Gold tables.
