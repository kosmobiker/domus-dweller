# Data Sources

## Active Source (Now)

1. OLX (Tier 1)

Current implementation is OLX-only. Otodom (Tier 2) and other portals are deferred until the OLX pipeline and Silver sync are robust.

## Scope Rules (v1)

- Geography: Krakow + ~30 km radius.
- Property scope: residential only.
- Exclude commercial real estate.
- Keep rent and sale as separate tracks.

## Collection Policy

Use the safest path in this order:

1. Official APIs/exports with legitimate access.
2. Public listing pages and public embedded data.
3. Browser automation only as a fallback.

Do not rely on login-gated access or anti-bot bypassing.

## Adapter Contract (Bronze)

Each parsed listing should preserve:

- `source`
- `source_listing_id`
- `source_url`
- `title`
- `description`
- `price_total`
- `currency`
- `mode` (`rent` or `sale`)
- `property_type` (`flat`, `house`, `room`, `unknown`) and `property_type_source` (`mieszkania`, `domy`, `pokoje`) — required
- location signals (`city`, `district`, `municipality`, `location_approx`)
- structural fields (`area_sqm`, `rooms`, `floor`)
- seller fields (`seller_segment`, `seller_type`, `seller_name`, `seller_profile_url`)
- `detail_params` (full raw parameter map, when available)
- `images`
- `snapshot_date`
- `layer` (`bronze`)

## OLX Notes

- Search URLs carry the category (`/nieruchomosci/mieszkania/wynajem/<city>/`), but the
  listing `source_url` is a detail URL (`/d/oferta/...-CID3-ID...`). Once row identity
  is captured from the detail URL, the category path is gone, so `property_type` must be
  stamped from the seed at ingest.
- `stg_bronze_listings.sql` backfills historical rows without `property_type` via
  word-boundary title heuristics (leaving unresolved rows `unknown`); an empirical `CID`
  token map from detail URLs (`/d/oferta/...-CID3-...`) has not been built yet.
- Search result sets are capped. A seed that reaches the page cap may be truncated;
  `orchestrator.py` tracks per-seed `page_cap` outcomes (`saturation_ratio`) and
  dynamically splits capped `krakow` `sale` seeds into price-band sub-seeds
  (`DEFAULT_SALE_PRICE_BANDS`) when `max_pages >= 20`.
- Detail pages are frequently blocked from GitHub Actions IPs. Enrichment is reliable
  only from a residential IP (`make enrich-local --from-db`), stored separately in
  `bronze.listing_details`.

## Seller Classification

Mandatory normalized labels:

- `seller_segment`: `private`, `professional`, `unknown`
- `seller_type`: `private`, `agency`, `developer`, `unknown`

When uncertain, keep `unknown` and preserve raw evidence in payload fields.

## Dedup/SCD Policy

- Bronze: append everything, no dedup, no SCD.
- Silver: dedup and SCD Type 2 logic via dbt (`silver.listing_identity` with `is_active` / `delisted_at`, `silver.listing_versions` with `dbt_valid_from` / `dbt_valid_to` checking `property_type`, `price_total`, `rent_additional`, `area_sqm`, `rooms`, `floor`, `district`, `city`, `latitude`, `longitude`, `building_type`, `market_type`, `seller_segment`, and `silver.listing_current`).
