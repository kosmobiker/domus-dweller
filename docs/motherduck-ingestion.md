# MotherDuck Ingestion (DuckDB Bronze)

This project now writes parsed OLX rows directly into MotherDuck (DuckDB) Bronze tables rather than a cloud warehouse. The sink is append-only and stores unchanged facts plus metadata that make downstream Silver work deterministic.

## Bronze Tables

`motherduck-bootstrap` creates three tables under the `bronze` schema:

- `bronze.rent_bronze`
- `bronze.sale_bronze`
- `bronze.listing_details`

`rent_bronze` and `sale_bronze` share the same minimal contract:

- source identity (`source`, `source_listing_id`, `source_url`)
- required metadata (`mode`, `snapshot_date`, `layer`, `ingested_at`)
- debugging aids (`payload_hash`, `raw_json`)

`bronze.listing_details` is append-only for detail-page outcomes (`source`, `source_listing_id`, `mode`, `detail_json`, `fetched_at`, `fetch_status`, PK `(source, source_listing_id, fetched_at)`). In live `my_db`, the table exists via bootstrap with `0` rows as of 2026-11-29.

The `rent_bronze` / `sale_bronze` schema declares a composite primary key on `(source, source_listing_id, snapshot_date)`.
That declaration did **not** prevent duplicate rows in earlier runs on five snapshot days (`2026-09-19`, `2026-07-26`, `2026-07-21`, `2026-04-06`, `2026-04-04`). Two protections are now in place:
- `load_rows_to_motherduck` in `motherduck.py` deletes `(source, snapshot_date)` before inserting inside an explicit `BEGIN TRANSACTION` / `COMMIT` block (with `ROLLBACK` on failure), and `stg_bronze_listings.sql` breaks same-day duplicates deterministically by populated field count, `ingested_at DESC`, and `payload_hash DESC`.
- `cleanup_duplicates.py` deduplicated the 5 historical duplicate days in live `my_db` on 2026-11-29 (`rent_bronze`: `415,311 -> 407,916`, `7,395` duplicates removed; `sale_bronze`: `410,651 -> 404,003`, `6,648` duplicates removed; `--dry-run` verified `duplicate_days=0`, `duplicate_rows_to_remove=0`). Append-only means "never mutate past days", not "allow the same day twice".

## Connection & Secrets

Every sink run expects `MOTHERDUCK_TOKEN` to be set and optionally accepts `MOTHERDUCK_DATABASE`/`MD_DATABASE` via Make vars. The sink code uses the Python `duckdb` client (`md:<database>?token=<token>`) plus PyArrow to stream rows. It validates that required sink columns exist before loading and throws early if any are missing.

## Commands

1. **Parse job** (produce merged JSON per mode):
   ```bash
   make daily-olx-parse DATE=2026-04-04 PAGES=30
   ```
   This step runs `domus_dweller.sources.olx.orchestrator` (`curl_cffi` + `selectolax`, defaulting `--date` to UTC today), stamps `property_type` / `property_type_source`, slices capped `krakow` `sale` seeds by price band, records per-seed outcomes + `saturation_ratio` in `data/parsed/<date>/olx_<mode>_summary.json`, merges page JSONs into `data/parsed/<date>/olx_<mode>_all.json`, and exits non-zero if all seeds in a mode fail with `fetch_error`.

2. **Bootstrap MotherDuck tables** (one-time or when schema changes):
   ```bash
   make motherduck-bootstrap MD_DATABASE=my_db
   ```

3. **Local detail enrichment** (optional locally, run from a residential IP):
   ```bash
   make enrich-local MD_DATABASE=my_db STALE_DAYS=14
   ```
   Queries active OLX listings directly from MotherDuck (`--from-db --only-new --stale-days $(STALE_DAYS)`), skips listings with `fetch_status = 'ok'` newer than `STALE_DAYS` days (`14` by default), flushes outcomes (`ok`, `http_403`, `http_404`, `http_410`) to `bronze.listing_details` in batches of `50` and in `finally:`, raises DB errors under `--from-db`, and keeps `max_consecutive_403=8` as a soft-stop circuit breaker.

4. **Sink job** (load parsed JSON into MotherDuck):
   ```bash
   make daily-olx-sink-motherduck DATE=2026-04-04 MD_DATABASE=my_db
   ```
   The target mode(s) default to both `rent` and `sale` (with `--date` defaulting to UTC today). The command retries up to three times with exponential backoff if the sink fails, and replaces each `(source, snapshot_date)` batch atomically inside a transaction.

5. **Historical duplicate check/cleanup** (optional maintenance):
   ```bash
   uv run python -m domus_dweller.sinks.cleanup_duplicates --database my_db --dry-run
   ```
   Verifies zero duplicate `(source, source_listing_id, snapshot_date)` rows (or cleans them keeping the richest payload inside a transaction).

6. **Direct ingestion mode** (scrape + sink without persisted artifacts, no Make target):
   ```bash
   uv run python -m domus_dweller.sources.olx.ingest_motherduck --database my_db
   ```
   This runs the ingestion pipeline end-to-end per mode, skipping the parse/sink split.

7. **Silver sync** (run after sink to build Silver models):
   ```bash
   make silver-sync
   ```
   Runs `dbt deps` + `dbt build --target prod` against MotherDuck. Also executed automatically by the `silver` job in the GHA workflow.

## Notes

- The sink keeps the original parsed row under `raw_json` and adds `payload_hash`, `ingested_at`, and `layer` so Silver can detect drift without re-parsing.
- The loader uses PyArrow to convert normalized dicts into a single table before issuing `INSERT INTO bronze.<mode>_bronze SELECT ... FROM arrow_table`. This keeps round-trips low and matches DuckDB's in-memory strengths.
- Keep the Bronze layer append-only across days; dedup/SCD still belongs in Silver. Per-day re-runs are the exception: delete then insert that day transactionally.
- Detail-page facts live in `bronze.listing_details` (see `docs/schema-v1.md`), not in the search-page fact rows.
- GitHub Actions detail enrichment (`daily-olx-enrich`) runs best-effort (`continue-on-error: true`) and is frequently blocked. Treat `bronze.listing_details` written from a local `make enrich-local` run as the reliable detail source.
