# Verify a comparison run

Save the full JSON response from `GET /api/runs/{id}` after completion. Supply the workspace profile and the two warehouse IDs from deployment settings, not from the export. Use Python 3.11+ and an authenticated Databricks CLI with access to both targets’ query history.

```sh
python3 scripts/verify_run.py run.json --profile PROFILE \
  --warehouse-a STANDARD_ID --warehouse-b RT_ID
```

The command reads the file locally, then calls `databricks api get /api/2.0/sql/history/queries/{statement_id}` once per statement until a check fails. It does not submit SQL. For offline tests, run `uv run pytest tests/test_verify_run.py`. The fixtures replace the CLI process.

## Dashboard lookup budget

Each target runs eight queries for each of 1–500 users (`config.concurrency`). Save the full JSON export: both targets together need 16 events per user, up to 8,000. Each target numbers tiles as `seq = user * 8 + tile + 1` with zero-based indexes. Completion order does not matter. The customer key advances once per user and wraps from 100 to 1.

The verifier refuses more than 320 history lookups (20 users per target) before making any calls. For 21–500 users, check the cost and append `--allow-large-run` to the command. This permits one CLI process per statement, not sampling. Missing events or history records still fail verification.

## Read the JSON report

The verifier requires final records, matching warehouse IDs, `query_text` equal to the exported SQL template or the same template with its integer key substituted, and matching `bind_key` and `sql_sha256` tags. A hidden or rewritten statement, or an earlier export without the new tags, fails closed. Tags come from the worker. For parameterised text they do not independently establish the bound value. Verification checks execution records and paired client results, not performance fairness, cache state or dataset immutability.

- Exit `0` means `verified: true` for a completed single, batch or dashboard run. Each target must have one success per expected sequence, no failures and matching summary counts. Dashboard users each issue eight tiles. If `series` is present, its completion counts must agree by target and stage.
- `history_records` counts distinct statements. Each history record must report `FINISHED`, the same query ID, the expected warehouse and exactly one matching tag each for `run_id`, `target` and the actual `query` in the `query_tags` list.
- `digest_pairs` counts matching A/B results by sequence, query, key, stage, row count and digest. The verifier compares exported digests. History does not independently prove result content.
- `fanout_per_target` counts all expected queries per target. Dashboard `sql_concurrency` is the configured per-target limit (`config.sql_concurrency`, integer 1–40, default 40). `effective_sql_concurrency` is the smaller of that limit and fanout. Neither changes the required evidence.
- `peak_overlap` counts simultaneous history intervals per target. `combined_peak` counts both targets together. Intervals include `query_start_time_ms` and exclude `query_end_time_ms`. Touching endpoints do not overlap. These windows can include queue time and do not prove simultaneous compute.
- `full_fanout` means all queries for that target overlapped, not just enough to reach the cap. For 500 users, a peak of 40 out of 4,000 gives `full_fanout: false` even when every statement passes verification.
- Exit `1` means unverified. Check the error or reason. Missing IDs (including local DuckDB runs), duplicate IDs, partial exports and unfinished history cannot pass. If history is pending, rerun the verifier later. Exit `2` indicates incorrect arguments.

Sustained and staircase runs are diagnostic only. The API retains the last 200 events. Aggregates cannot restore missing IDs or digests. Truncated or unpaired exports fail before history lookup, even if their charts cover the whole run.
