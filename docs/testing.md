# Testing

## Default Approach

Use TDD for ingestion and data contracts.

Preferred order:

1. write a failing functional test,
2. implement smallest change,
3. refactor safely.

## High-Value Test Layers

1. Parser functional tests
- validate extraction from frozen OLX fixtures
- protect against selector drift
- verify seller classification behavior
- verify `property_type` is stamped on every row
- verify detail-page coordinates and district extraction

2. Ingestion orchestration functional tests
- validate search collection, dedup-in-memory, and sink wiring
- validate mode routing (`rent` vs `sale`) and `property_type` / `property_type_source` stamping
- validate pagination loop detection and stale-page isolation
- validate per-seed outcomes (`ok`, `empty`, `page_cap`, `wrap`, `fetch_error`), `saturation_ratio`, `olx_<mode>_summary.json`, Kraków sale price-band slicing, UTC default `--date`, and non-zero exit when all seeds fail

3. MotherDuck sink & cleanup functional tests
- validate required field enforcement
- validate payload hashing and append behavior
- validate transactional idempotency: reloading the same `(source, snapshot_date)` replaces only that batch and leaves multi-day/multi-source rows untouched; rollback on insert failure and connection cleanup on errors
- validate historical duplicate cleanup (`test_bronze_duplicate_cleanup.py`: 6 tests covering richness-priority dedup, tie-breakers, `--dry-run`, rollback on insert failure or winner-count mismatch, malformed JSON, and connection routing)
- validate load-job error handling

4. Bootstrap functional tests
- validate schema and table creation contract (`bronze.rent_bronze`, `bronze.sale_bronze`, `bronze.listing_details`)
- validate idempotent re-runs on local DuckDB

5. Silver / dbt Layer Tests
- functional testing via `test_dbt_silver_layer.py` (SCD Type 2 versioning, district enrichment + generic `'Kraków'` non-leak, `property_type` historical backfill, `bronze.listing_details` join, post-snapshot detail rollover into `listing_current`, deterministic tie-breaking on duplicate Bronze rows, per-mode active isolation, and `≥60%` trailing-median partial-day gate)
- standard `dbt test` assertions (`not_null` and `accepted_values` on Silver models, `listing_versions.dbt_scd_id` `unique` warn + `not_null` error, with `severity: warn` on `listing_current.price_total`, `area_sqm`, and `city`; `(source, source_listing_id, mode)` `unique` and cross-model `relationships` tests remain TODO)
- partial-day simulation: full day → half day (`<60%` trailing median) / skipped day → full day produces no delistings and does not advance snapshot
- 4 singular `severity='warn'` bounds tests in `transform/tests/` (`assert_listing_current_price_bounds.sql`, `area_bounds`, `rooms_bounds`, `coords_bounds`), plus Kraków bbox coordinate filter test (`49.5–50.5`, `19.3–20.6`, excluding `(0,0)`) in `test_dbt_silver_layer.py`

## Current Focus

- Prefer tests around behavior and contracts, not tiny helpers.
- Keep CI free from live network dependencies.
- Use fixtures and monkeypatched clients for deterministic runs.
- Coverage is necessary but not sufficient: test the measured failure modes
  (non-idempotent re-runs, blocked enrichment, partial crawls).

## Test Files

All 16 functional test modules live in `ingestion/tests/functional/`:

- `test_olx_parser_contract.py` – parser extraction contract against frozen HTML fixture
- `test_olx_parser_quality.py` – parser field quality, seller classification, and coverage edge cases
- `test_olx_detail_enrichment.py` – detail page parsing, `bronze.listing_details` batch persistence (`50` + `finally`), `--from-db`, `--only-new` (`ok`/`404`/`410` skip / `--stale-days` TTL / `403` & transient `429`/`5xx` retry), `raise_on_db_error`, and worker rate limiting
- `test_olx_end_to_end_pipeline.py` – full parse-to-MotherDuck pipeline integration and rollback handling
- `test_olx_orchestrator.py` – parallel seed orchestration, `property_type` stamping, pagination wrap detection, `SeedOutcome` / `saturation_ratio`, Kraków sale/rent price-band slicing, UTC `--date`, rate limiting, and all-error exit
- `test_olx_fetcher.py` – TLS-impersonated `curl_cffi` search fetcher and CLI
- `test_olx_ingest_motherduck.py` – direct ingestion mode (`httpx` + `property_type` stamping)
- `test_motherduck_sink_integration.py` – transactional per-day delete-before-insert idempotency, multi-day isolation, and rollback tests
- `test_bronze_duplicate_cleanup.py` – historical Bronze duplicate cleanup (`cleanup_duplicates.py`, 6 tests)
- `test_motherduck_bootstrap.py` – Bronze schema and table creation (`rent_bronze`, `sale_bronze`, `listing_details`, `coord_h3_index`, `h3_cell_geometry`)
- `test_olx_files_to_motherduck_cli.py` – file-based sink CLI and artifact discovery
- `test_merge_pages_cli.py` – richness-aware page merge CLI
- `test_parse_cli.py` – parse CLI entry point
- `test_h3_index.py` – Python H3 res 8/9 indexing, GeoJSON polygons, and idempotent Bronze sync
- `test_dbt_silver_layer.py` – dbt Silver SCD, `listing_details` join, post-snapshot detail rollover, `property_type` backfill, bbox filter, generic `'Kraków'` district non-leak, `≥60%` partial-day gate, and singular `severity='warn'` bounds tests
- `test_dbt_gold_layer.py` – dbt Gold residential hygiene, H3 buy-vs-rent KPIs, district trends, delisting counts, Polish `market_type` shares, Kraków benchmark isolation, and value opportunities

dbt singular SQL tests live in `transform/tests/`:

- `assert_listing_current_price_bounds.sql` (`severity: warn`)
- `assert_listing_current_area_bounds.sql` (`severity: warn`)
- `assert_listing_current_rooms_bounds.sql` (`severity: warn`)
- `assert_listing_current_coords_bounds.sql` (`severity: warn`)
- `assert_listing_current_unique_key.sql`
- `assert_listing_identity_unique_key.sql`
- `assert_listing_current_active_identity.sql`
- `assert_gold_excludes_rooms.sql`
- `assert_krakow_buy_vs_rent_unique_keys.sql`

Fixtures: `ingestion/tests/fixtures/olx/search_results.html`

## Commands

```bash
make lint                   # ruff check
make test                   # pytest with 90% coverage minimum
make verify                 # lint + test (mirrors CI)
uv run pytest -q            # quick test run
uv run pytest --cov=domus_dweller --cov-report=term-missing -q
```
