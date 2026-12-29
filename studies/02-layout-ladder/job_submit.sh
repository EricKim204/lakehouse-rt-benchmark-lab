#!/usr/bin/env bash
# Submit run_ladder.py as a one-time serverless job run, in the same region as the
# warehouses, so client round trips don't cap the burst numbers.
#
# Needs: LCB_PROFILE, LCB_CATALOG, LCB_SERVERLESS, LCB_RT (see common.py) and
#   LCB_SRC     workspace folder holding the uploaded study files
#               e.g. /Workspace/Users/<you>/layout-study-02
#   LCB_VOLUME  UC volume for results, e.g. /Volumes/<catalog>/lc_bench_base/results
#
# Upload first:  databricks workspace import-dir . "$LCB_SRC" --overwrite --profile "$LCB_PROFILE"
# Usage:         ./job_submit.sh <run name> [run_matrix args, e.g. --tier t10 --reps 2]
set -euo pipefail
NAME="$1"; shift
ARGS=$(printf '%s\n' "$@" --catalog "$LCB_CATALOG" --serverless "$LCB_SERVERLESS" \
  --rt "$LCB_RT" --out "$LCB_VOLUME" | jq -R . | jq -s .)
jq -n --arg name "$NAME" --arg file "$LCB_SRC/run_ladder.py" --argjson args "$ARGS" '{
  run_name: $name,
  tasks: [{
    task_key: "matrix",
    spark_python_task: {python_file: $file, parameters: $args},
    environment_key: "default",
    timeout_seconds: 7200
  }],
  environments: [{
    environment_key: "default",
    spec: {environment_version: "4", dependencies: [
      "databricks-sdk==0.178.0",
      "databricks-sql-connector[kernel]==4.11.0",
      "databricks-sql-kernel==1.7.0"
    ]}
  }]
}' > "${TMPDIR:-/tmp}/lcb_submit.json"
databricks jobs submit --no-wait --json @"${TMPDIR:-/tmp}/lcb_submit.json" \
  --profile "$LCB_PROFILE" -o json | jq -r .run_id
