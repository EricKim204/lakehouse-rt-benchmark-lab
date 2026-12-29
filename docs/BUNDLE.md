# Benchmark lab bundle

Target `dev` owns two Apps (`console`, `worker`) and one manual serverless job
(`generate`). It does not create catalogs, schemas, warehouses or Lakebase.
Build the web client into `app/static/` before deployment. Check that
`app/static/index.html`, `app/main.py`, `app/requirements.txt` and `data/generate.py`
are present. Use `./lab deploy --profile NAME` to stage the worker separately in `worker_src/` and build the console in `app/`.
Run each App through the bundle so its `config.env` overrides select `LAB_ROLE`.
The shared `app.yaml` supplies only `python main.py`, not a default role.

## Local preflight

Use Python 3.12, uv, Node 22.13+ LTS and npm. `./lab preflight` syncs `.venv`
and rebuilds `web/node_modules` from the locked dependencies using offline caches.
It needs no profile and starts neither the server nor generation. `./lab lint`
includes this check. `./lab local` can fetch missing packages before building.

`uv.lock` pins exact package URLs and hashes from public PyPI. Prime caches with `uv sync --locked` and `npm --prefix web ci`. If your
network uses a private mirror, regenerate the lock against it (`uv lock`) and review
the diff before proceeding; changing the index alone does not rewrite locked URLs.
Never copy credentials.
Apps install `app/requirements.txt` separately; local success does not verify
workspace package availability.

## Inputs

Use Databricks CLI 1.25.0 or later. Set `BUNDLE_VAR_<name>` using the lowercase
names below. Keep the same inputs and explicit target and operator-selected
profile for all authorized workspace operations. Never commit credentials.

| Variable | Meaning |
| --- | --- |
| `prefix` | Unique, stable App prefix, e.g. `finance-lab`. Start with a letter, use lowercase letters, digits and internal hyphens, at most 22 characters. Changing it changes deployment state. |
| `catalog`, `schema` | Existing dedicated UC namespace, simple identifiers only. Passed as `LAB_CATALOG`, `LAB_SCHEMA` and notebook widgets. |
| `a_id`, `b_id` | Distinct standard and RT SQL warehouse IDs (`LAB_A_ID`, `LAB_B_ID`), respectively. Only the worker binds both with `CAN_USE`. |
| `lakebase_endpoint` | `LAKEBASE_ENDPOINT`: SDK credential resource path `projects/<project>/branches/<branch>/endpoints/<endpoint>`, not a URL. |
| `pghost`, `pgdatabase` | `PGHOST` (DNS name of that same endpoint) and `PGDATABASE` (existing coordination database). |

## Operator sequence

The dashboard view requires `lab_dashboard_events` and the grants in `docs/bootstrap.sql`. Reapply that script with the existing two roles before upgrading the worker and console. Wait for any active run to finish. Archived inline runs remain readable. Every dashboard run persists its full events and previews until explicitly removed. Restrict operator access and account for storage growth. A 500-user run generates 8,000 event rows; do not use that scale for installation checks.

When upgrading, reapply `docs/bootstrap.sql` using the existing two role names before starting the updated Apps. This adds `lab_targets` for the worker to publish the names, IDs, warehouse types, sizes, state and observation time every minute. The console only reads this table. If metadata is missing, older than 150 seconds or inconsistent with configured IDs, the UI displays the configured IDs with type Unverified. A warehouse state is not a connection test.

Deploy and start the console and worker together. Do not run a new console against an old worker.

1. After approval, validate and deploy the bundle. The deployer needs permission
   to bind the warehouses. Deployment does not run generation.
2. Identify both App service principals. Arrange endpoint access and matching
   PostgreSQL roles named after each App's client ID. Have a database administrator review and apply
   `docs/bootstrap.sql` for those **existing roles** before starting the Apps.
   Both Apps need access to the same coordination tables. The store uses the SDK
   to obtain a short-lived database password for the endpoint. Do not supply a
   static password or set `LAB_LOCAL_DIR`.
3. Give the job identity UC usage, read and table creation rights in the dedicated
   schema. Run `generate` explicitly with `scale=tiny` and `seed=42` (defaults).
   The notebook calls the sibling generator with Spark SQL. Treat regeneration
   as a write to the selected tables. Give the worker UC usage and SELECT on the generated tables.
4. Run `worker`, then `console` through the bundle. Check `/api/info` for
   `local=false` and `worker_online=true` before submitting a query.

## Cost limits and recovery

Before setup, agree on a spend limit, monitoring owner and stop time. Check both
warehouse sizes, scaling limits and auto-stop with their owners. Budget for Apps,
Lakebase, storage and serverless setup as well as SQL. Start with one invoice.
The manual job allows one run, no queue or retries and a 30-minute timeout.
This is not a spending cap. `./lab setup --profile NAME` fixes `tiny`, seed 42.
Restrict job run access: direct parameter overrides can launch larger scales.
Require separate approval and a fresh schema for each new scale or seed;
follow `data/CALIBRATION.md` before increasing scale or extending the timeout.

- **Interrupted setup:** Check Jobs & Pipelines for the exact generate run.
  Disconnecting the CLI does not guarantee cancellation. Cancel there if needed
  and wait for terminal status. Keep benchmarks idle. Correct the failure and
  rerun the same fixture: setup reuses existing tables, validates and appends
  a measurement. Verify the printed manifest ID before starting. If validation
  still fails, isolate the schema; do not drop tables or retry blindly.
- **App outage:** Run `./lab status --profile NAME` with the original exported
  `BUNDLE_VAR_prefix`. This reads both Apps, not job or SQL status. Check logs,
  database roles and endpoint access. Confirm no old worker or SQL remains active.
  Restart with `./lab start --profile NAME` and verify `/api/info`. A live worker
  marks stale runs failed on claim after 45 seconds without updates. Check History
  before resubmitting; recent queued work can still start. Never clear leases by hand.

## Shutdown and teardown

1. Pause submissions. Click Stop in the console and wait for terminal status.
   In-flight statements can finish. Verify both warehouses in Query History
   and check setup separately. Cancel only confirmed lab work if necessary.
2. Verify the profile and exported prefix against `./lab status --profile NAME`.
   `./lab stop --profile NAME` stops console then worker, attempting both even
   on failure. Recheck status for both. This does not stop warehouses, Lakebase
   or the job. Confirm idle shutdown with owners; never stop shared compute.
3. For permanent removal, export evidence first. With separate approval, review
   `databricks bundle destroy --target dev --profile NAME` using the original
   deployer and inputs. Confirm only the two Apps and generate job are in scope.
   Bundle destruction removes deployment state, not external data. Have owners
   separately review lab-only grants, PostgreSQL roles, `lab_runs`, `lab_heartbeat`
   and generated UC tables including `scale_manifest`. Preserve shared resources,
   catalogs, schemas and databases. Local `.local/` history is independent.

## Offline checks

From the repository root with cached dependencies, run
`uv run --offline --locked pytest -q tests/test_bundle.py`.
This validates merged YAML against `databricks bundle schema` and checks role
isolation, warehouse bindings, notebook inputs and invalid parameter rejection.
Without `jsonschema`, pytest skips the schema test. No profile or workspace is
needed. This does not verify remote permissions, deployment or App startup.
