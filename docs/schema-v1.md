# Schema V1

## Core Tables

### Bronze Layer

#### `bronze.rent_bronze` & `bronze.sale_bronze` (append only)
These tables store the parsed listing data as extracted from the source platforms.

- `source` (e.g., 'olx')
- `source_listing_id`
- `source_url`
- `mode` ('rent' or 'sale')
- `snapshot_date`
- `layer`
- `ingested_at`
- `payload_hash`
- `raw_json` (contains the full JSON structure including `detail_params`)

Bronze rules:
- insert only, no updates or deletes in normal flow
- sink loads are idempotent per `(source, snapshot_date)`: delete the day's rows, then insert
- do not deduplicate across days in ingestion code
- every parsed row is a fact row for auditability
- rent and sale are split into separate tables natively
- keep the full raw parameter map in `raw_json`
- `property_type` (`flat`, `house`, `room`, `unknown`) and `property_type_source` (`mieszkania`, `domy`, `pokoje`) stamped on every row at ingest

#### `bronze.listing_details` (append only)
Detail-page facts, populated by `enrich.py` when `--database` is passed (created by `motherduck_bootstrap.py` and `record_detail_fetches`; reliably populated via local `make enrich-local` using `--from-db --only-new --stale-days 14`, flushing in batches of `50` and in `finally:`, with `0` rows in live `my_db` as of 2026-11-29).

- `source`
- `source_listing_id`
- `mode`
- `detail_json` (extracted detail fields plus raw `detail_params`, or `NULL` on HTTP error status)
- `fetched_at` (monotonic microsecond `TIMESTAMP`; PK `(source, source_listing_id, fetched_at)`)
- `fetch_status` (`ok`, `http_403`, `http_404`, `http_410`)

Rules:
- one row per fetch; staging (`stg_bronze_listings`) selects the latest `fetch_status = 'ok'` row per `(source, source_listing_id, mode)` (falling back to rows where `mode IS NULL`)
- `--only-new` skips only listings with `fetch_status = 'ok'` (and within `--stale-days` when `> 0`, default `STALE_DAYS=14` in `make enrich-local`), so prior `http_403` / `http_404` / `http_410` rows and stale `ok` rows are retried on subsequent runs
- `max_consecutive_403=8` remains enabled as a protective soft-stop circuit breaker (records `http_403`, flushes records, exits 0)
- search-page fact rows are never mutated by enrichment

### Silver Layer

Generated and managed entirely by `dbt-core` (`dbt run`, `dbt snapshot`, and `dbt build`). Primary keys generally involve `(source, source_listing_id, mode)`. (Note: live prod `my_db` still reflects the pre-branch Silver schema until the current branch is deployed; first post-deploy `silver-sync` will `ALTER TABLE ADD COLUMN property_type` and perform a one-time active-catalog version rollover due to expanded `check_cols`.)

#### `silver.listing_identity`
Tracks the active lifecycle of unique listings.

- `source`
- `source_listing_id`
- `mode`
- `first_seen_at`
- `last_seen_at`
- `is_active` (`TRUE` if `last_snapshot_date` is within the last 2 healthy `snapshot_date` values for that `mode`, computed via `DENSE_RANK() <= 2` after filtering to days with `prior_days < 3` or `daily_count >= 0.6 * trailing_7d_median`)
- `delisted_at` (`NULL` when `is_active = TRUE`; otherwise `COALESCE(dbt_valid_to, last_seen_at)`)

#### `silver.listing_versions` (dbt snapshot / SCD Type 2)
Tracks historical changes to core attributes over time (`check_cols`: `property_type`, `price_total`, `rent_additional`, `area_sqm`, `rooms`, `floor`, `district`, `city`, `latitude`, `longitude`, `building_type`, `market_type`, `seller_segment`). Note: `schema.yml` tests `dbt_scd_id` with `not_null` (error) and `unique` (`severity: warn`, accommodating legacy rows seeded by `seed_silver_history`: `131,198` rows / `123,811` distinct `dbt_scd_id`s in `my_db`).

- `dbt_scd_id`
- `source`
- `source_listing_id`
- `mode`
- `ingested_at`
- `property_type`
- `title`
- `price_total`
- `price_per_sqm`
- `currency`
- `rent_additional`
- `rent_additional_currency`
- `area_sqm`
- `rooms`
- `floor`
- `building_type`
- `market_type`
- `seller_segment`
- `seller_name`
- `city`
- `district`
- `location_approx`
- `latitude`
- `longitude`
- `dbt_valid_from`
- `dbt_valid_to`
- `dbt_updated_at`

#### `silver.listing_current`
The latest state of all active tracked listings.

- one current row per active `(source, source_listing_id, mode)`
- derived by joining the latest version per listing from `silver.listing_versions` (`ORDER BY dbt_valid_from DESC, (dbt_valid_to IS NULL) DESC`) with `silver.listing_identity` `WHERE is_active = TRUE`
- contains all structural, location, detail, seller, and pricing fields from `silver.listing_versions` (`property_type`, `price_total`, `price_per_sqm`, `rent_additional`, `rent_additional_currency`, `area_sqm`, `rooms`, `floor`, `building_type`, `market_type`, `seller_segment`, `seller_name`, `city`, `district`, `location_approx`, `latitude`, `longitude`)

Silver rules:
- only one latest row per listing exists in `silver.listing_current`, gated by `listing_identity.is_active = TRUE`
- append a new `silver.listing_versions` row only when tracked `check_cols` change (handled natively by `dbt snapshot`)
- unchanged Bronze observations are ignored via dbt's built-in snapshot checks
- rebuild `listing_identity` (`first_seen_at`, `last_seen_at`, `is_active`, `delisted_at`) via dbt table model from Bronze history + `listing_versions`

### Gold Layer

#### `gold_h3_daily_metrics` (Planned)
- date
- H3 resolution (`res8`, `res9`) and cell id
- listing counts
- median/p25/p75 price metrics, plus rolling 30/90-day medians
- split dimensions (`rent/sale`, `property_type`, `seller_segment`)

#### `gold_area_trends` (Planned)
- date (daily and weekly grain)
- city, municipality, district
- count, median price, median price/m², rolling medians
- `mode`, `property_type`

## Modeling Notes
- Bronze is the raw historical source of truth
- Silver is the curated listing-history source of truth
- Gold is read-optimized and should be rebuildable from Silver
- store compact normalized payload JSON in Bronze, not full HTML page dumps
- `seller_segment` should be `private`, `professional`, or `unknown`
- `seller_segment` null counts are not a quality signal (`COALESCE(..., 'unknown')`);
  report the distribution instead
- rent economics: expose `rent_total_monthly = price_total + COALESCE(rent_additional, 0)`
- Validity bounds: 4 singular `severity='warn'` dbt tests in `transform/tests/` monitor `listing_current` for `price_total` (`100–10M`), `area_sqm` (`5–1000`), `rooms` (`1–20`), and coordinates inside the Kraków bbox (`49.5–50.5`, `19.3–20.6`, never `(0,0)`), where coordinates are already filtered per pair in Silver staging; Gold-layer exclusion filtering remains planned
- unnormalized raw keys (like Polish `powierzchnia` or `liczba pokoi`) remain in `raw_json`
  until they are formally extracted into Silver
