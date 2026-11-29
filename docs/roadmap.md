# Roadmap

## Phase 1: OLX Bronze Stability (Done)

- finalize OLX parsing quality and daily stability
- run daily GitHub Actions parse/sink jobs
- monitor null rates and parser drift
- keep Bronze append-only in MotherDuck (DuckDB)

Success: Daily ingestion is stable and monitored.

## Phase 2: Silver Foundations (Done)

- define Silver contracts (identity + versions + current)
- implement dedup and SCD from Bronze
- add data-quality tests for versioning behavior

Success: Stable `listing_current`, `listing_identity`, and `listing_versions` history for OLX listings in MotherDuck.

## Phase 3: Gold + Notebook Analytics (Blocked on prod coverage)

- **Completed on live `my_db` (2026-11-29):**
  - cleaned up all 5 historical Bronze duplicate days via `cleanup_duplicates.py` (`7,395` rent + `6,648` sale duplicates removed; `--dry-run` verified `0` remaining)
- **Implemented in current branch (awaiting deploy + first post-deploy `silver-sync` + `make enrich-local` run):**
  - `bronze.listing_details` + resumable `make enrich-local` (`--from-db --only-new --stale-days 14`, batch flushes of `50`, `max_consecutive_403=8` soft-stop breaker)
  - `property_type` stamping, historical title backfill, and Silver snapshot tracking (`check_cols` expanded to 13 fields including detail/geo/seller attributes)
  - transactional `(source, snapshot_date)` Bronze idempotency
  - per-mode `≥60%` trailing 7-day median partial-day gate, 2-day `is_active` window, `delisted_at`, generic `'Kraków'` district non-leak, and Kraków bbox coordinate guard
  - per-seed outcomes (`SeedOutcome`), `saturation_ratio` reporting, and Kraków sale price-band slicing
  - 4 singular `severity='warn'` dbt bounds tests (`price`, `area`, `rooms`, `coords`) on `listing_current`
- **Remaining Phase 3 blockers before Gold/H3:**
  - deploy branch changes, run first post-deploy `silver-sync`, and run `make enrich-local` to populate `bronze.listing_details` (0 rows in live `my_db` as of 2026-11-29)
  - raise live coverage in `my_db` from pre-deploy levels (`2026-11-28`: rent coords 37.7%, district 49.5%, `rent_additional` 1.6%, `building_type` 3.2%; sale coords 21.4%, district 24.8%; `2026-11-22` baseline: `rent_additional` 0.8%, `building_type` 1.1%) to ≥85% coordinates and ≥80% district of active listings
  - decide `pokoje` Gold inclusion/exclusion and add Gold-layer exclusion filtering
- **Planned Phase 3 Gold deliverables (once gates pass):**
  - add rent/sale aggregates with rolling 30/90-day medians
  - add city/district/municipality views
  - add initial H3 aggregates where coordinates allow
  - EDA notebook exists: `notebooks/eda_motherduck_raw.ipynb`

Success: useful weekly notebook analysis without manual data wrangling.

## Phase 4: Source Expansion (Deferred)

- add second source after OLX is stable
- reuse Bronze contract and sink path
- keep source-specific parsing isolated

Success: second source lands in Bronze without breaking OLX pipeline.

## Phase 5: Web Frontend (Planned)

- Next.js app on Vercel free tier
- map visualization with MapLibre + OpenStreetMap tiles
- listing search, filters, price trend charts
- area comparison views

Success: public-facing analytics dashboard with zero recurring cost.

## Phase 6: Operations & Monitoring (Planned)

- freshness monitoring and failure alerting
- data quality dashboard
- null-rate and parser-drift tracking

Success: self-healing pipeline with proactive issue detection.
