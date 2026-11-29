# Architecture

## Goal

Build a personal housing analytics platform for Krakow and nearby suburbs with:

- historical rent and sale prices
- support for flats and houses
- exclusion of commercial listings in v1
- map exploration by H3 hexagon
- area-level analytics
- low operational overhead
- zero recurring infrastructure spend

## Stack By Phase

### Phase 1: Ingestion And Storage

- Language: Python
- Storage: MotherDuck (DuckDB) for Bronze and Silver layers.
- Local artifacts: JSON snapshots under `data/parsed/`
- Scheduled jobs: GitHub Actions cron
- Scraping libs: `curl_cffi`, `selectolax`, `httpx` (legacy direct ingest)
- Data access: SQL-first via DuckDB Python API
- Geospatial index: Python `h3`
- Analysis: Jupyter + SQL + Pandas

### Phase 2: Lightweight Product UI (Planned)

- App framework: Next.js with TypeScript
- Deployment: Vercel free tier
- Map rendering: MapLibre with OpenStreetMap-compatible tiles

## System Shape

There should be five layers.

### 1. Source Adapters

Each source adapter is isolated and returns a common intermediate object.

**Note on Anti-Bot Hurdles:**
- **Search Pages:** Currently fetchable from GitHub Actions (low friction).
- **Detail Pages:** Frequently blocked by CloudFlare/Firewalls on GHA IPs.
- **Otodom:** Highly protected; search-page scraping from GHA is currently unstable or blocked.

### 2. Bronze Layer (Append-Only Facts)

This layer persists parsed facts exactly as observed. Orchestrated via GitHub Actions and the `sink` job.
- **Engine:** MotherDuck.
- **Tables:** `bronze.rent_bronze`, `bronze.sale_bronze`, `bronze.listing_details`.

`rent_bronze` / `sale_bronze` hold search-page facts. `load_rows_to_motherduck` keeps each sink run idempotent per `(source, snapshot_date)` by deleting that day's rows for each source in the batch before inserting inside a `BEGIN TRANSACTION` / `COMMIT` block (`ROLLBACK` on failure). Historical 5-day duplicates were cleaned in live `my_db` on 2026-11-29 via `cleanup_duplicates.py` (`0` duplicates remaining).

`listing_details` is an append-only detail-page store, separate from the search fact tables:
- `(source, source_listing_id, mode, detail_json, fetched_at, fetch_status)`
- populated by `enrich.py` when `--database` is passed: local `make enrich-local` queries active listings directly from MotherDuck (`--from-db --only-new --stale-days 14`) without needing local parsed JSONs, flushes `bronze.listing_details` in batches of `50` (`DETAIL_FLUSH_BATCH_SIZE = 50`) and in `finally:` on mid-run failure, raises DB errors when `--from-db` is active (`raise_on_db_error=True`), and keeps `max_consecutive_403=8` as a protective soft-stop circuit breaker; GHA `daily-olx-enrich` runs best-effort on daily JSONs with `continue-on-error: true` and is commonly blocked
- one row per fetch (monotonic microsecond `fetched_at`); `--only-new` checks `bronze.listing_details` for `fetch_status = 'ok'` (within `--stale-days` when positive) so `http_403` / `http_404` / `http_410` and stale `ok` rows are retried on later runs, and staging selects the latest `ok` row per listing
- keeps detail facts out of the search-page fact rows and makes retry safe

Why local: OLX detail pages are frequently blocked from GitHub Actions IPs, and the
zero-cost constraint rules out paid proxies. Search-page ingestion stays in GHA.

### 3. Silver Layer (Clean + Dedup + SCD)

This layer converts Bronze facts into curated listing history.
- **Engine:** `dbt-core` with MotherDuck SQL.
- **Orchestration:** GitHub Actions `sink` job followed by `silver` job.
- **Identity:** Listings are tracked by `source` + `source_listing_id` + `mode`.

Responsibilities:

- trim and standardize strings
- derive price per square meter
- classify Krakow vs suburb, and avoid leaking generic `'Kraków'` strings into `district` when no sub-district regex matches
- filter coordinates per pair to the Kraków bbox (`49.5–50.5`, `19.3–20.6`, excluding `(0, 0)`)
- normalize room, area, and `property_type` values (stamping + historical title backfill)
- deduplicate repeated same-day observations deterministically in staging (`TRY_CAST(raw_json AS JSON)`)
- guard snapshot advancement in `stg_bronze_listings` and `listing_identity` via a declarative per-mode `≥60%` trailing 7-day median healthy-snapshot gate (`prior_days < 3` bootstrap grace)
- maintain SCD Type 2 history (`dbt_valid_from`, `dbt_valid_to`) natively via `dbt snapshot` (`check_cols` covers `property_type`, `price_total`, `rent_additional`, `area_sqm`, `rooms`, `floor`, `district`, `city`, `latitude`, `longitude`, `building_type`, `market_type`, `seller_segment` so post-snapshot enrichments propagate to `listing_current`)
- maintain listing identity state (`first_seen_at`, `last_seen_at`, `is_active`, `delisted_at`) in `silver.listing_identity`, keeping listings active per `mode` across the last 2 distinct healthy snapshot days (`DENSE_RANK() <= 2`)

### 4. Gold Layer (Read-Optimized Analytics)

This layer stores aggregated and query-ready outputs for notebooks and UI.

Responsibilities:

- daily H3 metrics and rollups
- area-level trends and comparison metrics
- notebook/app-facing read models with stable contracts

### 5. Serving Layer

This layer exposes Gold outputs to notebooks and the web app.

## Historical Price Model

Bronze stores every observation; Silver stores only changed states.

For each changed listing state, keep:

- `listing_id`
- `observed_at`
- `price_total`
- `price_per_sqm`
- `area_sqm`
- `rooms`
- `is_active`
- `status`
- `h3_cell_res8`
- `h3_cell_res9`

Silver gives you:

- price history by listing without duplicate snapshots
- days-on-market estimates
- price drop detection
- supply changes over time

## H3 Strategy

Do H3 indexing in application code instead of relying on database GIS extensions.

Recommended starting resolutions:

- `res8` for metro-level and suburb views
- `res9` for Krakow neighborhood views

Store both cell ids on each observation. Aggregate daily metrics into separate rows per:

- date
- resolution
- cell id
- listing type
- property type

Metrics to precompute:

- listing count
- median total price
- median price per sqm
- p25 and p75 price per sqm
- new listings
- removed listings
- median days on market

## Geographic Scope

Use Krakow as the center and treat the first version as "Krakow plus approximately 30 km radius".

Practical rule for v1:

- keep a reference point for central Krakow
- compute distance from listing coordinates when coordinates exist
- keep municipality and district labels when coordinates do not exist
- allow manual municipality inclusion rules for bordering areas

This avoids paying for geocoding while still making suburb filtering useful.

## Data Quality Gates

The pipeline must measure coverage, not just liveness. Measured on 2026-11-22:

| Field (latest day, active) | Rent | Sale |
|---|---:|---:|
| price | 100% | 100% |
| area | 77.4% | 98.0% |
| rooms | 40.6% | — |
| district | 54.0% | 20.9% |
| coordinates | 41.7% | 13.1% |
| admin rent | 0.8% | — |
| building type | 1.1% | — |

Live check on 2026-11-29 (`my_db`, post-cleanup Bronze: `407,916` rent + `404,003` sale rows with `0` duplicate days remaining; Silver still pre-branch `master` with `0` rows in `bronze.listing_details`): pre-deploy 2026-11-28 coverage was Rent coords 37.7%, district 49.5%, `rent_additional` 1.6%, `building_type` 3.2%; Sale coords 21.4%, district 24.8%.

Rules:
- A successful job does not mean good data. `orchestrator.py` now records per-seed
  outcomes (`ok`, `empty`, `page_cap`, `wrap`, `fetch_error`) plus `saturation_ratio`
  into `olx_<mode>_summary.json` and `$GITHUB_STEP_SUMMARY`, and dynamically slices
  capped `krakow` `sale` seeds by price band; a coverage SLI and null-rate warnings for
  active-listing detail coverage remain planned.
- A partial day must not advance the snapshot or delist listings: `stg_bronze_listings`
  and `listing_identity` now enforce a per-mode `≥60%` trailing 7-day median
  healthy-snapshot gate (`prior_days < 3` grace), and `listing_identity` guards
  `is_active` across the last 2 healthy snapshot days and tracks `delisted_at`.
- `seller_segment` is `COALESCE(..., 'unknown')`. 100% non-null does not mean
  classified; report the distribution, not the null count.
- Gold is blocked until coordinates ≥85% and district ≥80% of active listings.

## Daily Workflow

GitHub Actions should run on a UTC schedule (`daily-olx-motherduck.yml`, using `UV_NO_DEV=1` / `uv sync --no-dev`).

Current flow:

1. `daily-olx-parse`: Scrapes OLX search pages via `orchestrator.py` (`curl_cffi` + `selectolax`) with per-seed outcomes, Kraków sale price-band slicing, and `$GITHUB_STEP_SUMMARY` reporting; exits non-zero if all seeds fail with `fetch_error` (`timeout-minutes: 90`).
2. `daily-olx-enrich`: Best-effort detail enrichment in GHA (`continue-on-error: true`, `timeout-minutes: 60`, frequently blocked). Local `make enrich-local --from-db --only-new --stale-days 14` is the reliable path writing `bronze.listing_details`.
3. `motherduck-bootstrap` + `daily-olx-sink-motherduck`: Ensures Bronze tables (`rent_bronze`, `sale_bronze`, `listing_details`) and loads JSON artifacts transactionally into MotherDuck Bronze (`timeout-minutes: 15`).
4. `silver-sync`: Runs `dbt deps && dbt build --target prod` (staging, `listing_versions` snapshot, `listing_identity`, `listing_current`, schema tests, and 4 singular `severity='warn'` bounds tests; `timeout-minutes: 20`).

Planned future flow:

1. `scrape-source-to-bronze` matrix job per source
2. `build-silver-history`
3. `aggregate-gold-metrics`
4. `smoke-check`

Recommended rules:

- source jobs must be independent
- failures in one source should not block other sources
- every run writes a row into `ingest_runs`
- failed parsers should keep enough raw context to debug
- Bronze remains append-only
- Silver and Gold should be rebuildable from Bronze

## Analysis Shape Before The Website

Before the web app exists, the system should already support:

- notebook queries by rent vs sale
- notebook queries by flat vs house
- daily and weekly price trend analysis
- H3 cell analytics
- municipality and district comparisons
- listing-level price history inspection

## Website Shape (Planned)

The site should stay lightweight and mostly read precomputed data.

Recommended pages:

- home dashboard
- rent map
- sale map
- area comparison
- listing history drill-down
- methodology page

Recommended UX:

- map with hex overlay and color scale by median price per sqm
- filters for rent/sale, flat/house, budget, rooms, area
- sparkline or mini chart for cell history
- compare two areas or two hexes over time

## Zero-Cost Constraints

These constraints affect the design directly:

- no always-on workers
- no paid geocoding
- no paid map tiles
- no big object storage for full raw HTML
- no heavy real-time analytics layer

Because of that:

- schedule batch jobs once or twice daily
- store compact raw JSON instead of full page bodies where possible
- prefer listing-provided coordinates or textual area references
- precompute metrics nightly instead of querying everything live

## Source Risk Policy

Treat sources in tiers.

### Tier 1

Public pages with stable HTML or embedded JSON and no login barrier.

Start here first. OLX is Tier 1.

### Tier 2

Pages needing more browser automation or stronger anti-bot handling.

Add only after Tier 1 works reliably. Otodom is Tier 2.

### Tier 3

Login-gated, auth-heavy, or highly brittle sources.

Do not put these in v1. Facebook Marketplace most likely belongs here.

## v1 Scope

Current status:

- Krakow plus approximately 30 km radius
- rent and sale
- flats and houses
- OLX integrated (Bronze + Silver)
- daily updates active via GHA
- notebook-first analytics in progress
- listing and area history in Silver

Commercial real estate stays out of scope for v1.
