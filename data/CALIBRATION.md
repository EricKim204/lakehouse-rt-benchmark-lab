# Finance v2 calibration

Use the manual serverless setup job with a dedicated, empty schema per scale and seed.
Freeze writes throughout setup and measurement. Reruns reuse existing Delta tables, check
them against the requested fixture, optimise Gold and append another measurement. A rerun
is not a fresh generation timing. Never change scale in place.

1. Verify `tiny` and `smoke` first. With approval, calibrate `sf0.01` (10M invoices,
   18M spend transactions), then rehearse `sf0.1` (100M and 180M). Keep the seed fixed.
2. Compare active bytes per row, file counts, average file size, date coverage and elapsed
   time per run. Record actual job cost separately from billing; the manifest does not
   measure cost. Budget for reconciliation shuffles as well as generation and optimisation.
3. Run `sf1` only with separate approval. Remeasure rather than extrapolating compression.
   Before publication require at least 10B source plus journal rows and 100,000,000,000
   active Gold bytes (target 100–150 decimal GB). Setup rejects an SF1 manifest if either
   measured minimum is unmet or active Gold bytes are unavailable.
   If short, revise the business model and recalibrate, not the reported scale or padding.

Filter by the exact `manifest_id` printed by setup. Each successful insert contains nine
rows. For an explorer, select the latest ID by `measured_at DESC, manifest_id DESC LIMIT 1`.

```sql
SELECT layer, table_name, grain, row_count, min_date, max_date,
       active_bytes, num_files, bytes_per_row, active_bytes / num_files AS mean_file_bytes,
       SUM(CASE WHEN layer = 'gold' THEN active_bytes END) OVER () AS gold_bytes,
       SUM(CASE WHEN layer IN ('source', 'journal') THEN row_count END) OVER () AS fact_rows,
       setup_seconds
FROM scale_manifest WHERE manifest_id = :manifest_id ORDER BY layer, table_name
```

`setup_seconds` is the same run duration on every row, through measurement, not a sum.
Spark uses Delta `DESCRIBE DETAIL` active files only. DuckDB has NULL file metrics.
Fingerprints are order-independent sums of row hashes for drift checks within one engine
and version, not cryptographic proofs or cross-engine checksums. Journal lines are not
independent events. `monthly` is a summary, not a separate planning fact.

All Gold retains 2016–2025 in USD. Choose one representation per measure:

- `gold_sales`: one invoice; sum amount, paid amount or outstanding by invoice date.
- `gold_spend`: one spend transaction; sum amount by spend date.
- `gold_cash_flow`: one customer per active cash day; sum receipts less payments.
- `gold_balances`: customer month-end; sum across customers at **one** snapshot only.
  Receipts post on invoice day; spend settles immediately, so payable is always zero.
- `gold_pnl`: customer month; sum revenue, expense, budget, profit (revenue less expense)
  and expense variance (expense less budget). Aggregate before computing margin ratios.
