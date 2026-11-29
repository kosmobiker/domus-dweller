# Decisions

## Scope

- v1 geography: Krakow + ~30 km.
- v1 property scope: residential only.
- commercial real estate: excluded.
- cadence: daily ingestion.

## Source Strategy

- current source: OLX only.
- rent and sale are separate ingestion tracks.
- additional sources return later after OLX stability.

## Data Layer Policy

- Bronze: append-only facts, no dedup across days, no SCD.
- Bronze per-day loads are idempotent: delete `(source, snapshot_date)` before insert.
- Silver: cleaning, deduplication, and SCD Type 2 (`listing_versions` with `dbt_valid_from`/`dbt_valid_to`, `listing_identity` with `is_active`/`delisted_at`, and `listing_current`) via dbt-core.
- Gold: aggregated analytics-ready outputs.
- Detail-page facts live in `bronze.listing_details` (append-only), written by a local
  resumable enrichment run, because GHA IPs are blocked.

## Data Quality Gates

- Gold/map work is blocked until active-listing coordinates ≥85% and district ≥80%.
- A partial crawl day must not advance the snapshot or delist listings.
- Coverage is reported every run; job success alone is not evidence of data quality.

## Platform Direction

- scheduler: GitHub Actions.
- Bronze warehouse: MotherDuck (DuckDB).
- Silver/Gold transformations: dbt-core.
- parser/sink code: Python (`uv`, `ruff`, `pytest`).
- Alembic: not used, prefer dbt for modeling.

## Cost Constraint

- keep zero recurring spend by default.
- avoid paid services unless explicitly approved.
