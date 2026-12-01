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

#### `bronze.coord_h3_index` & `bronze.h3_cell_geometry` (Python-populated via `domus_dweller.geo.h3_index`)
- `bronze.coord_h3_index`: maps deterministic `coord_key` (`ROUND(latitude, 6), ROUND(longitude, 6)`) to `h3_cell_res8` and `h3_cell_res9` (computed via Python `h3` before `dbt build`).
- `bronze.h3_cell_geometry`: precomputed H3 cell metadata (`h3_cell`, `resolution`, `parent_res8`, `center_lat`, `center_lon`, closed deck.gl `[lon, lat]` `polygon_lonlat_json`, `geojson_geometry`).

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

### Intermediate & Gold Layers

#### `silver.int_listing_daily_state`
Daily residential state table reconstructed across contiguous SCD Type 2 version spans (`property_type IN ('flat', 'house')`), enriched with H3 `res8`/`res9` cell IDs, `rent_total_monthly`, `days_on_market`, and daily `price_changed_flag`. Applies Gold-only exclusions (`room`, commercial/non-residential listings, TBS/life-estate/fractional-share caveats, out-of-corridor points, and residential size/price bounds) while leaving Bronze/Silver raw.

#### `gold.gold_h3_daily_metrics`
- grain: `(snapshot_date, h3_resolution, h3_cell, mode, property_type)` (`h3_resolution IN (8, 9)`)
- active/new/price-changed counts, `private_share_pct`, `professional_share_pct`, `median_days_on_market`
- median/p25/p75 `price_total` and `price_per_sqm`, `median_rent_total_monthly`, `median_rent_total_per_sqm`
- rolling 30/90-day medians + precomputed H3 `center_lat`, `center_lon`, and `polygon_lonlat_json`

#### `gold.gold_area_trends`
- grain: `(period_grain, period_date, city, district, mode, property_type)` (`daily` and `weekly`)
- inventory, `new_listings`, `delisted_listings`, `price_changed_listings`, `private_listings`, `professional_listings`, median/p25/p75 prices, rolling 30/90-day medians

#### `gold.krakow_buy_vs_rent_h3` & `gold.krakow_buy_vs_rent_district`
- compares buy vs rent economics per `(h3_resolution, h3_cell, property_type)` and `(city, district, property_type)`
- publishes both base rent (`rent_median_base_per_sqm`) and total monthly rent (`rent_median_total_monthly` = base + `COALESCE(rent_additional, 0)`), `sale_median_per_sqm`, `gross_rental_yield_pct`, `price_to_rent_years`, `total_rent_to_sale_ratio_pct`, `buy_vs_rent_signal`, 50m² size-normalized cost comparisons, active sample reliability tiers (`has_min_sample_3`, `has_reliable_sample_5`), and trailing-30d distinct-listing benchmarks (`r30d_*`)
- includes `polygon_lonlat_json` and `geojson_geometry` on `krakow_buy_vs_rent_h3` for Preset deck.gl maps

#### `gold.listing_value_opportunities`
- active clean Kraków-corridor listings benchmarked against local H3 `res8` (or district fallback) medians
- includes `price_vs_benchmark_pct`, `estimated_listing_gross_yield_pct` (for `sale` listings vs local H3 rent median), `days_on_market`, `price_changes_count`, and clickable `source_url`

## Modeling Notes
- Bronze is the raw historical source of truth
- Silver is the curated listing-history source of truth
- Gold is read-optimized and rebuildable from Silver + Python H3 lookup tables
- store compact normalized payload JSON in Bronze, not full HTML page dumps
- `seller_segment` should be `private`, `professional`, or `unknown`
- `seller_segment` null counts are not a quality signal (`COALESCE(..., 'unknown')`);
  report the distribution instead
- rent economics: expose `rent_total_monthly = price_total + COALESCE(rent_additional, 0)`
- Validity bounds: 4 singular `severity='warn'` dbt tests monitor `silver.listing_current`, while `silver.int_listing_daily_state` enforces residential, corridor, commercial/TBS, and numeric outlier exclusion strictly for Gold models
- unnormalized raw keys (like Polish `powierzchnia` or `liczba pokoi`) remain in `raw_json`
  until they are formally extracted into Silver
