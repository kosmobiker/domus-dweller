# Phase 1 Ingestion

## Goal

Run a reliable daily OLX pipeline that:

1. parses listings from search pages,
2. stores Bronze rows in append mode,
3. keeps rent and sale separated.

No dedup and no SCD in ingestion. Those belong to Silver.

## Stack

- Python 3.14
- `uv` for env/deps
- `ruff` for linting
- `orchestrator.py` (`curl_cffi` browser TLS impersonation + `selectolax` HTML parsing)
- `httpx` available for direct ingestion mode
- MotherDuck (DuckDB) for Bronze storage (`bronze.rent_bronze`, `bronze.sale_bronze`, `bronze.listing_details`)
- GitHub Actions for daily scheduling

## Daily Job Shape

Three jobs in GitHub Actions (`daily-olx-motherduck.yml`, using `UV_NO_DEV: "1"` / `uv sync --no-dev`):

1. `parse` job (`timeout-minutes: 90`):
   - run `make daily-olx-parse` (with Kraków sale price-band slicing, per-seed outcomes, and non-zero exit if all seeds fail)
   - run `make daily-olx-enrich` (best-effort `continue-on-error: true`, `timeout-minutes: 60`; frequently blocked from GHA IPs)
   - write crawl & saturation summary to `$GITHUB_STEP_SUMMARY`
   - upload parsed artifacts for the same snapshot date

2. `sink` job (`timeout-minutes: 15`, depends on `parse`):
   - download artifacts
   - run `make motherduck-bootstrap`
   - run `make daily-olx-sink-motherduck` (with retries)

3. `silver` job (`timeout-minutes: 20`, depends on `parse` + `sink`):
   - run `make silver-sync` (`dbt deps && dbt build --target prod`, executing models, snapshots, and tests)

Reliable detail-page enrichment runs locally via `make enrich-local` (`--from-db --only-new --stale-days 14`) against `bronze.listing_details`; it is not part of the GHA critical path.

## Current Status (2026-11-29)

Phase 1 search ingestion and Silver sync are stable. On 2026-11-29, `cleanup_duplicates.py` removed all historical Bronze duplicates in `my_db` (`rent_bronze`: `415,311 -> 407,916`; `sale_bronze`: `410,651 -> 404,003`; `0` duplicate days remaining on `--dry-run`, including `2026-11-29` crawl rows: `2,934` rent / `1,046` sale). The current branch also implements `bronze.listing_details`, `make enrich-local --from-db --stale-days 14`, `property_type` stamping/backfill, per-seed outcome & Kraków sale price-band slicing, the `≥60%` partial-day Silver gate, expanded snapshot `check_cols`, and singular `severity='warn'` dbt bounds tests. However, prod `my_db` still awaits branch deployment and local enrichment backfill (`bronze.listing_details` has 0 rows as of 2026-11-29; pre-deploy 2026-11-28 `silver.listing_current` coverage was rent coords 37.7% / district 49.5% / `rent_additional` 1.6% / `building_type` 3.2%, sale coords 21.4% / district 24.8%). Coverage gates remain blocked until the branch is deployed and local enrichment runs.

## Local Commands

```bash
make daily-olx-parse DATE=2026-04-04 PAGES=30
make enrich-local MD_DATABASE=my_db STALE_DAYS=14
make motherduck-bootstrap MD_DATABASE=my_db
make daily-olx-sink-motherduck DATE=2026-04-04 MD_DATABASE=my_db
uv run python -m domus_dweller.sinks.cleanup_duplicates --database my_db --dry-run
```

Direct one-step ingestion is also available via the Python module (no Make target):

```bash
uv run python -m domus_dweller.sources.olx.ingest_motherduck --database my_db
```

## Testing Policy

- Prefer functional tests over helper-level unit tests.
- Parser coverage should rely on frozen fixtures.
- Sink tests should verify required fields, mode routing, and load behavior.
- Keep Bronze behavior append-only.

## Success Criteria

Phase 1 is considered stable when:

- at least 3 consecutive daily runs succeed in GitHub Actions,
- both MotherDuck Bronze tables receive rows daily,
- parser + sink tests remain green in CI,
- docs and runbook stay consistent with the actual workflow.
