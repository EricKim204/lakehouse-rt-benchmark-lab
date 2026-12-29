# Design decisions

## Separate traffic from rendering

A dedicated worker App controls SQL execution, so browser re-renders can't change the load.
The console reads results and submits bounded commands. The worker runs an allowlist of
parameterised queries. Each App has its own identity, and coordination through Lakebase
stays off the measured path. `tests/test_integration.py` covers a single claim across
concurrent workers, early cancellation and recovery of stale runs.

## Generate data in place

Amounts are derived with integer arithmetic instead of uploaded files, so the same scale and
seed always give the same rows. `tests/test_data.py` checks paired postings and monthly
totals. This is not a TPC benchmark and makes no TPC claim.

## Use existing components

- Apache ECharts draws the time series and execution intervals.
- The Databricks SQL Connector runs the SQL, using its kernel backend.
- A thin, bounded load runner replaces a general load tool, so request counts, cancellation
  and evidence are exact. For load tests at larger scale, use a dedicated tool such as
  Apache JMeter and keep this lab for paired checks.
