# Open Questions

## Ingestion Scope

1. Keep `pokoje` in rent track or restrict to flats/houses only?
   - *Current behavior:* `pokoje` is included in the rent track via the Makefile
     `PROPERTY_TYPES_RENT` variable. `property_type` (`flat`, `house`, `room`, `unknown`)
     and `property_type_source` are now stamped at ingest and persisted/backfilled in Silver.
   - *Recommendation (still open):* keep ingesting it and keep it flagged in Silver,
     while deciding whether to exclude `room` (`pokoje`) from Gold v1 metrics.
2. What is the final page cap per seed for daily runs (`30`, `50`, or dynamic stop)?
   - *Current default:* 30 pages per seed, configurable via `PAGES`.
   - *Resolved in branch:* `orchestrator.py` now distinguishes `ok`, `empty`, `page_cap`,
     `wrap`, and `fetch_error` via `SeedOutcome`, logs `saturation_ratio`, and dynamically
     slices capped `krakow` `sale` seeds into price bands (`<350k`, `350k-550k`,
     `550k-800k`, `800k-1.2M`, `1.2M+`) when `max_pages >= 20` (or `slice_on_cap=True`).
   - *Follow-up:* observe post-deploy saturation in GHA summary to see if 30 pages +
     price-band slicing captures Kraków sale without hitting band caps.

## Data Quality

3. Which `detail_params` keys should be promoted to first-class columns next?
   - *Status:* `bronze.listing_details` and `stg_bronze_listings.sql` now promote
     `rent_additional`, `rent_additional_currency`, `building_type`, `market_type`,
     `seller_name`, `latitude`, and `longitude` in the current branch (awaiting deploy +
     local `make enrich-local` run in `my_db`). Additional parsed keys (`furnished`,
     `elevator`, `pets_allowed`, `room_type`, `preferred_tenants`, `land_area_sqm`) remain
     in `detail_json` / `raw_json` and are not yet promoted in staging.
4. Should we enforce minimum required fields in Bronze beyond current mandatory keys?
   - *Recommendation:* no hard rejects in Bronze; add warn-level coverage SLIs.
5. What is the authoritative source for coordinates when the detail page is unavailable?
   - *Options:* detail-page embedded map JSON (primary), search-page
     `__PRERENDERED_STATE__` (fallback), district centroid (last resort, never presented
     as a listing location).
6. How do we map `CID` token → property type?
   - Detail URLs are `/d/oferta/...-CID3-...`; the seed path is gone. In the current branch,
     `orchestrator.py` stamps `property_type` from the seed URL and `stg_bronze_listings.sql`
     backfills historical rows via word-boundary title heuristics; unresolved rows stay
     `unknown` (empirical `CID` mapping remains unbuilt/optional).
7. Should delisted listings keep their last known price in the map, and for how long?
   - *Recommendation:* show them in supply counts but exclude from price medians.

## Silver Design

8. Which fields define `change_hash` for SCD versioning?
   - *Resolved in code:* snapshot `check_cols` in `transform/snapshots/listing_versions.sql`
     now covers `property_type`, `price_total`, `rent_additional`, `area_sqm`, `rooms`,
     `floor`, `district`, `city`, `latitude`, `longitude`, `building_type`, `market_type`,
     and `seller_segment`.
9. How should listing inactivity be detected?
   - *Resolved in code:* `stg_bronze_listings.sql` and `silver.listing_identity` now
     enforce a declarative per-mode `≥60%` trailing 7-day median healthy-snapshot gate
     (`prior_days < 3` bootstrap grace), and `listing_identity` computes `is_active`
     across the last 2 healthy snapshot days (`DENSE_RANK() <= 2`) plus `delisted_at`.
10. Is Bronze a true append-only fact store if a re-run appends duplicates?
    - *Resolved:* `motherduck.py` deletes `(source, snapshot_date)` before inserting
      inside a transaction, `stg_bronze_listings.sql` breaks same-day duplicates
      deterministically, and `cleanup_duplicates.py` cleaned all 5 historical duplicate
      days in live `my_db` on 2026-11-29 (`7,395` rent + `6,648` sale duplicates removed;
      `--dry-run` verified `0` remaining).

## Enrichment

11. Where should detail enrichment run?
    - *Constraints:* GitHub Actions IPs are blocked; paid proxies are out of scope.
    - *Resolved in branch:* `make enrich-local` queries active listings directly from
      MotherDuck (`--from-db --only-new --stale-days 14`, configurable `STALE_DAYS ?= 14`)
      and writes to `bronze.listing_details` in batches of `50`.
12. Why has enrichment silently stopped, and why did nothing alert?
    - *Partially resolved:* `enrich.py` now records `ok` and `http_403` / `http_404` /
      `http_410` outcomes to `bronze.listing_details` in batches of `50` (plus `finally:`
      flush on mid-run failure, raising DB errors under `--from-db`), and `--only-new`
      re-queues non-`ok` rows as well as `ok` rows older than `--stale-days`. Per user
      decision, `max_consecutive_403=8` remains enabled as a protective soft-stop circuit
      breaker (exits 0 after flushing).
    - *Still open:* no coverage SLI / alert exists yet when detail coverage drops.

## Cost and Operations

13. Keep MotherDuck Bronze as the single append-only store, or add a secondary export
    (compressed artifacts or another warehouse) with tight cost controls later?
14. Do we add a weekly backfill job or stay daily-only?
15. How to handle Otodom and OLX detail page firewalls in GitHub Actions?
    - *Status:* still open; local enrichment is the pragmatic answer for now.
16. Should the pipeline fail or warn when active-listing coverage drops below a
    threshold?
    - *Recommendation:* warn in the job summary, fail the coverage SLI only when it drops
      by more than 20 points week over week.

## Resolved

17. Should we run dbt as a separate GHA job or combine it with the sink job?
    - *Resolution:* separate `silver` job depending on `parse` and `sink`.
18. Is `curl_cffi` TLS impersonation compatible with the stated collection policy?
    - *Open:* `docs/collection-policy.md` rules out anti-bot bypassing while the code
      uses browser impersonation to survive CloudFront. Must be reconciled explicitly.
