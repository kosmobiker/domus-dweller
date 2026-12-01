# Agent To-Dos

Current objective: make the data map-ready. Gold/H3 is blocked until location, structure,
and detail coverage are fixed.

## Measured Baseline (2026-11-22)

- Range: 2026-04-04 → 2026-11-22 (233 days).
- Bronze: 389,966 rent rows / 23,320 listings; 402,559 sale rows / 17,179 listings.
- Silver: 40,499 identities; 125,687 versions (3.10 per listing); 5,100 current.
- Latest day: 3,887 rent + 1,213 sale active. Current = active in all three Silver tables.

Latest-day coverage:

| Field | Rent | Sale |
|---|---:|---:|
| `price_total` | 100% | 100% |
| `area_sqm` | 77.4% | 98.0% |
| `rooms` | 40.6% | — |
| `district` | 54.0% | 20.9% |
| `latitude` / `longitude` | 41.7% | 13.1% |
| `rent_additional` | 0.8% | — |
| `building_type` | 1.1% | — |
| `seller_segment` non-null | 100%* | 100%* |

\* `seller_segment` is `COALESCE(..., 'unknown')`; the sample rows are all `unknown`, so
100% non-null does not mean classified.

Confirmed duplicate days (re-runs, no delete-before-insert):

| Date | Rent rows / dup | Sale rows / dup |
|---|---|---|
| 2026-09-19 | 12,212 / 6,031 | 11,127 / 5,536 |
| 2026-07-26 | 922 / 743 | 624 / 438 |
| 2026-07-21 | 249 / 101 | 266 / 110 |
| 2026-04-06 | 428 / 252 | 444 / 278 |
| 2026-04-04 | 429 / 268 | 444 / 286 |

## Live MotherDuck Check (2026-11-29)

Post-merge `master` (`silver-sync` + local `make enrich-local` + live `eda_motherduck_raw.ipynb`) warehouse snapshot on `my_db`:

- `bronze.rent_bronze`: `407,916` rows / `24,124` distinct listings (`2026-04-04` → `2026-11-29`); cleaned 5 duplicate days via `cleanup_duplicates.py` (`7,395` duplicates removed; `0` remaining).
- `bronze.sale_bronze`: `404,003` rows / `17,395` distinct listings (`2026-04-04` → `2026-11-29`); cleaned 5 duplicate days via `cleanup_duplicates.py` (`6,648` duplicates removed; `0` remaining).
- `bronze.listing_details`: `4,737` rows / `4,737` active listings fetched via `make enrich-local` (`rent`: `3,467` `ok` `95.43%`, `146` `http_410`, `20` `http_404`; `sale`: `1,065` `ok` `96.47%`, `35` `http_410`, `4` `http_404`; `0` HTTP 403 blocks).
- `silver.listing_identity`: `41,519` rows (`3,633` active rent / `20,491` delisted; `1,104` active sale / `16,291` delisted).
- `silver.listing_versions`: `139,041` rows (legacy `seed_silver_history` rows emit `6,822` `dbt_scd_id` `warn` duplicates).
- `silver.listing_current`: `4,737` active listings (`3,633` rent + `1,104` sale; `dbt build` `PASS=25 WARN=4 ERROR=0`, including `infer_property_type_from_title` fallback for prior-day upgraded rows).
- Active `silver.listing_current` coverage (`2026-11-29`):
  - All active rows: Rent coords `65.02%`, meaningful district `66.14%`, `area_sqm` `76.66%` (`663` of `848` nulls are `room`), `rooms` `85.47%`, `rent_additional` `43.82%`, `building_type` `55.88%`, `seller_segment` (`63.50%` private / `19.57%` professional / `16.93%` unknown). Sale coords `44.11%`, meaningful district `39.13%`, `area_sqm` `100.00%`, `rooms` `64.95%`, `building_type` `94.20%`, `market_type` `94.20%`, `seller_segment` (`68.03%` private / `28.62%` professional / `3.35%` unknown).
  - **Root causes blocking the global ≥85% coord / ≥80% district gate despite 95–96% detail enrichment**:
    1. **OLX slug collision spillover**: `/zabierzow/` and `/zielonki/` search seeds resolve on OLX to non-Kraków centroids, pulling `1,005` active rent (`27.66%`) and `732` active sale (`66.30%`) listings ~100–200 km outside Kraków (Opole, Tarnów, Mielec, Rybnik, Gliwice, etc.). Their raw detail coordinates (`95–97%` present) are intentionally NULLed by the Kraków bounding box (`49.5–50.5`, `19.3–20.6`). Within `city = 'Kraków'`, Silver coords are `94.37%` (rent, `n=2,203`) / `96.86%` (sale, `n=191`) and meaningful district is `100.00%` (rent) / `96.86%` (sale).
    2. **Prior-day staging enrichment gap**: `stg_bronze_listings.sql` joins `bronze.listing_details` only onto `snapshot_date = max_date` (`2026-11-29`), leaving `255` active rent + `6` active sale listings last seen on `2026-11-28` with valid Kraków-bbox detail coords unmerged into `silver.listing_current`.
- `notebooks/eda_motherduck_raw.ipynb`: refreshed and executed live against `my_db` on `2026-11-29`.

## Current Baseline

- Source scope: OLX only.
- Geography: Krakow + nearby municipalities (~30 km).
- Modes: `rent`, `sale`.
- Bronze policy: append-only across days, transactional per-day delete-before-insert (`motherduck.py`), 5 historical duplicate days cleaned (`cleanup_duplicates.py`), no SCD.
- Silver policy: SCD Type 2 with dbt `check_cols` across 13 fields (`property_type`, `price_total`, `rent_additional`, `area_sqm`, `rooms`, `floor`, `district`, `city`, `latitude`, `longitude`, `building_type`, `market_type`, `seller_segment`) + `≥60%` trailing 7-day median healthy-snapshot gate.
- Warehouse: MotherDuck (DuckDB).
- Scheduler: GitHub Actions (`parse` job + `sink` job + `silver` job, `UV_NO_DEV=1` / `uv sync --no-dev`).
- Detail enrichment: `bronze.listing_details` + `make enrich-local --from-db --only-new --stale-days 14` implemented in current branch; GHA `daily-olx-enrich` remains best-effort (`continue-on-error: true`) and prod `my_db` still has 0 rows until local enrichment runs.

## Completed Milestones

1. Silver Sync Hardening.
- [x] Implement initial silver-sync using dbt-core and DuckDB.
- [x] Add functional tests for dbt SCD Type 2 version-window behavior.
- [x] Monitor Silver growth and versioning accuracy via dbt tests.
- [x] Add listing identity handling via dbt incremental window functions.

2. Data quality hardening.
- [x] Expand extraction from `detail_params` into normalized typed fields.
- [x] Add normalization for high-value OLX params per mode (rent vs sale).
- [x] Add parser regression fixtures for known noisy `detail_params` keys.
- [x] Fix parser coverage for `area_sqm`, `rooms`, `floor`, and `price_per_sqm`.
- [x] Safe extraction of missing `district` and `city` from title and location text.

3. Ingestion performance.
- [x] Parallel Python seed orchestrator with pagination wrap detection.
- [x] `curl_cffi` browser TLS impersonation and `--only-new` delta mode.
- [x] Expose `rent_additional`, building type, market type, and seller in Silver models.

4. Audit 2026-11-22.
- [x] Measure warehouse volume, active counts, and latest-day coverage.
- [x] Confirm duplicate rows on re-run days.
- [x] Confirm detail enrichment is not landing (0.8% admin rent, 1.1% building type).
- [x] Identify missing `property_type` and the `CID` token in detail URLs.
- [x] Identify `parse_detail_page` as missing coordinate and district extraction.

## P0 — Data Correctness (blocks Gold)

### Detail enrichment
- [x] Add append-only `bronze.listing_details`
  (`source`, `source_listing_id`, `mode`, `detail_json`, `fetched_at`, `fetch_status`).
- [x] Add `make enrich-local`: run from a residential IP using the shared `RateLimiter`.
- [x] Extend `make enrich-local` / `enrich.py` to query active listings directly from
  MotherDuck (`--from-db`) and support a staleness TTL (`--stale-days`, `STALE_DAYS=14`).
- [x] Change the delta from "ID exists in Silver/Bronze" to "no current detail row".
  `--only-new` checks `bronze.listing_details` for successful (`ok`) fetches (within
  `--stale-days` when set).
- [x] Keep `max_consecutive_403=8` as a protective soft-stop circuit breaker (records
  `http_403`, flushes batches of `50` and in `finally:`, raises DB errors under
  `--from-db`, exits 0 on soft stop, and resumes un-`ok` rows next run).
- [x] Extend `parse_detail_page` for `latitude`, `longitude`, `district`, `city`,
  `municipality`, `area_sqm`, `rooms`, `floor`, `rent_additional`, `building_type`,
  `market_type`, `furnished`, `elevator`, `pets_allowed`, `parking`.
- [x] Fix `parking`: `True if detail_params.get("parking")` makes `"nie"` true.
- [x] Add fixture tests for every new field.

### Property type
- [x] Stamp `seed.property_type` on every row in `_crawl_seed`.
- [x] Add `property_type` to staging, the snapshot `check_cols`, and `schema.yml`.
- [x] Backfill history via title heuristics and category fallback; leave unresolved rows `unknown`.
- [x] Decide `pokoje`: confirmed exclude from Gold v1, keep in Silver flagged.

### Idempotency
- [x] Delete `(source, snapshot_date)` before insert, inside a transaction.
- [x] One-time cleanup of duplicate days, keeping the richest payload (executed on live
  `my_db` 2026-11-29 via `cleanup_duplicates.py`: `7,395` rent + `6,648` sale duplicates
  removed; `--dry-run` verified `0` remaining).
- [x] Deterministic staging tie-break (most populated fields, then `payload_hash`).
- [x] Test: loading the same JSON twice leaves the row count unchanged.

### Delisting / partial days
- [x] Snapshot only when the day has ≥60% of the trailing 7-day median listing count, or
  when the parse job reports all seeds healthy (declarative per-mode `≥60%` trailing
  7-day median gate with `prior_days < 3` grace in `stg_bronze_listings.sql` and
  `listing_identity.sql`).
- [x] `is_active` = seen within the last 2 snapshot days, not "latest row not closed".
- [x] Add `delisted_at`; do not use snapshot `dbt_valid_to` alone for market exit.
- [x] Test: full day → half day → full day produces no delistings.

### Sale coverage
- [x] Orchestrator emits per-seed outcome (`ok`, `empty`, `page_cap`, `wrap`,
  `fetch_error`) with pages and unique IDs.
- [x] If Kraków sale hits the 30-page cap, slice by district or price band
  (`DEFAULT_SALE_PRICE_BANDS`: `<350k`, `350k-550k`, `550k-800k`, `800k-1.2M`, `1.2M+`).
- [x] Add a saturation metric to the run summary (`capped_seeds`, `saturation_ratio`,
  `olx_<mode>_summary.json`, `$GITHUB_STEP_SUMMARY`).

### Validity
- [x] Price, area, room, and coordinate bounds as `severity: warn` dbt tests
  (4 singular tests in `transform/tests/`).
- [x] Filter in Gold, not Bronze (`silver.int_listing_daily_state` applies residential, corridor, TBS/commercial, and outlier bounds strictly downstream of Silver).
- [x] Reject coords outside the Kraków bbox (`49.5–50.5`, `19.3–20.6`) and `(0,0)`.
- [x] Soften `listing_current.price_total` from error to warn, or filter null-price rows.

### Geographic scope & enrichment join
- [x] Eliminate OLX `expansionListing` scraping + `/zabierzow/`/`/zielonki/` slug collisions via `krakow/?search[dist]=30` (`DEFAULT_CITIES = ["krakow"]`, `DEFAULT_DIST_KM = 30`), scoping `parser.py` to the primary `[data-testid='listing-grid']`, and capturing OLX-hosted syndicated ads via `ad["url"]` (`Option 1A + 2A`).
- [x] Join `bronze.listing_details` across the full 2-day healthy `is_active` window in `stg_bronze_listings.sql` (with `snapshot_date DESC` priority before richness tie-breakers) so prior-day active listings pick up local enrichment without SCD flicker.

## P1 — Gold / Analytics

- [x] Compute `h3_cell_res8` / `h3_cell_res9` and hex polygon geometries in Python (`domus_dweller.geo.h3_index` / `make h3-sync`) into `bronze.coord_h3_index` & `bronze.h3_cell_geometry` before `dbt build`.
- [x] `intermediate/int_listing_daily_state`: date spine × listings, contiguous SCD2 version intervals joined to H3 cells with residential/commercial/TBS/outlier filtering.
- [x] `gold/gold_h3_daily_metrics`: date, `h3_resolution`, `h3_cell`, `mode`, `property_type` → counts, median/p25/p75 price & price/m², rolling 30/90-day medians, and `private_share_pct`/`professional_share_pct`.
- [x] `gold/gold_area_trends`: district/city daily and weekly series (active, new, delisted, price_changed, rolling 30/90-day medians).
- [x] Publish rolling 30/90-day medians; daily per-cell samples are too sparse.
- [x] Add `rent_total_monthly = price_total + COALESCE(rent_additional, 0)`.
- [x] Publish Preset-ready Kraków Buy-vs-Rent models (`gold.krakow_buy_vs_rent_h3`, `gold.krakow_buy_vs_rent_district`, `gold.listing_value_opportunities`) + [Preset Starter setup guide](preset-setup.md).
- [ ] `bronze.ingest_runs` per mode: seeds, pages, rows parsed/inserted, duration,
  errors, detail coverage.
- [x] GHA job summary with counts and null rates for price/area/district/coords (`$GITHUB_STEP_SUMMARY` now includes `Parsed Coverage & City Scope` and `Silver Coverage & Freshness`).
- [x] Freshness guard: fail if `MAX(snapshot_date) < current_date - 1` (enforced in `daily-olx-motherduck.yml` `Check Silver freshness & coverage`).
- [x] Coverage SLI: alert when detail coverage on active listings falls below threshold (`::warning::` annotations in `Check Silver freshness & coverage` when non-room rent or sale coords <85% or district <80%).
- [x] Add `timeout-minutes`; make seed failures exit non-zero (`parse: 90`, `sink: 15`,
  `silver: 20` in `daily-olx-motherduck.yml`; `orchestrator.py` exits 1 when all seeds
  in a mode hit `fetch_error`).
- [ ] Replace the four copies of district/city rules with one `geo_areas` dbt seed and
  one Python loader.
- [x] Add `unique` tests on `(source, source_listing_id, mode)` and `dbt_scd_id`;
  relationships between identity, current, and versions (`listing_versions.dbt_scd_id`
  `unique` warn + `not_null` error in `schema.yml`; singular SQL tests in `transform/tests/`
  verify `(source, source_listing_id, mode)` uniqueness on `listing_identity`/`listing_current`
  and active-identity referential integrity).
- [ ] Expose already-collected fields (`furnished`, `elevator`, `pets_allowed`,
  `room_type`, `preferred_tenants`, `land_area_sqm`) in staging.

## P2 — Cleanup

- [x] Remove `transform/macros/seed_silver_history.sql`; retired to prevent overwriting `silver.listing_versions`.
- [ ] Remove legacy `fetch.py` / `fetch_search.py` / `ingest_motherduck.py` duplicate
  fetch paths; keep one fetcher.
- [ ] Add a canonical Pydantic record and a `SourceAdapter` protocol.
- [x] Run CI on `dev` as well as `master`.
- [x] Split notebook dependencies; use `uv sync --no-dev` in GHA jobs
  (`daily-olx-motherduck.yml` uses `UV_NO_DEV: "1"` / `uv sync --no-dev`).
- [ ] Reconcile `docs/collection-policy.md` with the `curl_cffi` TLS-impersonation path.
- [x] Update stale docs: `README.md`, `AGENTS.md`, `apps/web/README.md`,
  `notebooks/README.md`, `docs/testing.md`, and remaining repo markdown docs.

## Source Expansion (Later)

- [ ] Re-introduce a second source after Gold is live and coverage targets are met.
- [ ] Keep the adapter interface source-isolated.
- [ ] Reuse the Bronze contract and sink path for new sources.

## Definition Of Done For Current Phase

- [ ] Active-listing coverage: coordinates ≥85%, district ≥80%, rooms ≥80% rent,
  area ≥90%.
- [ ] Detail fields ≥70% of active rent listings.
- [x] Zero duplicate `(source, source_listing_id, snapshot_date)` rows.
- [x] A simulated half day produces no delistings.
- [x] Per-seed outcomes recorded; sale cap-hit visible.
- [x] Gold H3 and area trends built on rolling medians.
- [x] Docs consistent with the actual pipeline.
