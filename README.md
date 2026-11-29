# domus-dweller

Zero-cost housing analytics for Krakow and nearby suburbs.

The goal is to collect flat and house listings over time, normalize them into a single dataset, and expose price history, map-based exploration, and area-level analytics for Krakow plus roughly a 30 km radius.

## Principles

- Stay on `master`.
- Optimize for zero recurring cost.
- Treat each source as an isolated adapter.
- Store both raw observations and normalized facts.
- Prefer simple analytics and rule-based extraction.

## Current Direction

- ~~Phase 1~~: OLX-only ingestion (rent + sale) from search pages. **Done.** Bronze append-only tables in MotherDuck.
- ~~Phase 2~~: Silver transformations (cleaning, dedup, SCD). **Done.** Identity, versions, and current-state models via dbt.
- **Phase 3 (Blocked on prod coverage)**: Gold aggregates + notebook analytics. Detail-page enrichment (`bronze.listing_details`, `--from-db` + `--stale-days 14` in `make enrich-local`), `property_type` stamping/backfill, transactional Bronze idempotency, historical 5-day Bronze duplicate cleanup (executed on `my_db` 2026-11-29), per-seed saturation + Kraków sale price-band slicing, `≥60%` partial-day snapshot gate, and `severity='warn'` dbt bounds tests are implemented in the current branch; live `my_db` still awaits branch deployment, first post-deploy `silver-sync`, and a `make enrich-local` backfill (`bronze.listing_details` has 0 rows; pre-deploy 2026-11-28 `listing_current` coverage was rent coords 37.7% / district 49.5% / `rent_additional` 1.6% / `building_type` 3.2%, sale coords 21.4% / district 24.8%). See [docs/agent-todos.md](/home/user/domus-dweller/docs/agent-todos.md).
- Phase 4+: source expansion, web app.

Baseline measured 2026-11-22: 792,525 Bronze rows, 40,499 listings, 5,100 active,
233 days of history.
Live check 2026-11-29 (`my_db`, post-cleanup + `2026-11-29` crawl, pre-branch Silver): 811,919 Bronze rows (407,916 rent + 404,003 sale; 0 duplicate days remaining after `cleanup_duplicates`), 131,198 Silver versions (123,811 distinct `dbt_scd_id`s), `bronze.listing_details` exists with 0 rows; pre-deploy 2026-11-28 active Silver counts were 4,357 (3,351 rent + 1,006 sale).

## Data Layers

- Bronze: parse everything in append mode (raw + normalized facts, no dedup across days, no SCD; `bronze.rent_bronze`, `bronze.sale_bronze`, `bronze.listing_details`).
- Silver: cleaning, canonicalization, deduplication, and SCD Type 2 via **dbt** (`silver.listing_identity`, `silver.listing_versions` with `dbt_valid_from`/`dbt_valid_to`, `silver.listing_current`).
- Gold: aggregated, analytics-ready datasets for notebooks and the future app.

## Stack

- Data pipeline: Python (`curl_cffi`, `selectolax`, plus `httpx` in legacy direct ingest)
- Transformation: dbt-core + DuckDB/MotherDuck SQL + notebooks
- Python version: 3.14
- Environment and dependency manager: `uv`
- Linting and formatting: `ruff`
- Local parse artifacts: JSON under `data/parsed/` (used by parse job and sink job)
- Jobs: GitHub Actions scheduled workflows (Ingestion + Sink + Silver Sync)
- Notebook analysis: Jupyter + SQL/Pandas
- Geospatial indexing: H3 via Python `h3`
- Maps later: MapLibre + OpenStreetMap tiles
- Web later: Next.js on Vercel

## Repo Docs

- [AGENTS.md](/home/user/domus-dweller/AGENTS.md)

- [docs/agent-todos.md](/home/user/domus-dweller/docs/agent-todos.md)
- [docs/architecture.md](/home/user/domus-dweller/docs/architecture.md)
- [docs/collection-policy.md](/home/user/domus-dweller/docs/collection-policy.md)
- [docs/decisions.md](/home/user/domus-dweller/docs/decisions.md)
- [docs/data-sources.md](/home/user/domus-dweller/docs/data-sources.md)
- [docs/motherduck-ingestion.md](/home/user/domus-dweller/docs/motherduck-ingestion.md)
- [docs/phase-1-ingestion.md](/home/user/domus-dweller/docs/phase-1-ingestion.md)
- [docs/roadmap.md](/home/user/domus-dweller/docs/roadmap.md)
- [docs/schema-v1.md](/home/user/domus-dweller/docs/schema-v1.md)
- [docs/testing.md](/home/user/domus-dweller/docs/testing.md)
- [docs/open-questions.md](/home/user/domus-dweller/docs/open-questions.md)

## Repo Shape

```text
ingestion/                    Python scraping and normalization pipeline
  src/domus_dweller/          main package
    sources/olx/              OLX orchestrator, parser, enrichment, direct ingest
    sinks/                    MotherDuck sink, bootstrap, duplicate cleanup, file loader
    parse.py                  CLI entry point for parsing
    merge_pages.py            merges per-page JSONs into combined file
  tests/
    functional/               14 functional test modules
    fixtures/olx/             frozen HTML fixtures
transform/                    dbt-core project
  models/staging/             stg_bronze_listings (JSON unpacking + detail join + health gate)
  models/silver/              listing_identity, listing_current
  snapshots/                  listing_versions (SCD Type 2)
  tests/                      4 singular listing_current bounds tests (severity: warn)
notebooks/                    Jupyter analysis (eda_motherduck_raw.ipynb)
data/
  raw/                        fetched HTML pages (per date)
  parsed/                     parsed JSON artifacts (per date)
sql/                          placeholder directory for standalone SQL scripts
apps/web/                     Next.js app on Vercel (placeholder)
packages/                     stub dirs: analytics, db, scrapers, shared
docs/                         architecture and planning
.github/workflows/            ci.yml + daily-olx-motherduck.yml
```

## Local Tooling

```bash
make lint           # ruff check
make test           # pytest with 90% coverage minimum
make data           # run dbt test against prod
make verify         # lint + test (mirrors CI)
make silver-sync    # dbt deps + dbt build against prod
make enrich-local   # local detail enrichment from MotherDuck active listings (--from-db, STALE_DAYS=14)
```

Always run `make verify` before pushing.

## Runbook

Local parse (concurrent `orchestrator.py` via `curl_cffi` + `selectolax`, with per-seed outcomes and Kraków sale price-band slicing):

```bash
make daily-olx-parse DATE=$(date +%F) PAGES=30
```

MotherDuck bootstrap:

```bash
make motherduck-bootstrap MD_DATABASE=my_db
```

Local sink:

```bash
make daily-olx-sink-motherduck DATE=$(date +%F) MD_DATABASE=my_db
```

Silver sync (after sink):

```bash
make silver-sync
```

Local detail enrichment (run from a residential IP; queries active listings directly from MotherDuck via `--from-db --only-new --stale-days $(STALE_DAYS)` with `STALE_DAYS ?= 14`, flushes in batches of 50 into `bronze.listing_details`, and keeps `max_consecutive_403=8` soft stop):

```bash
make enrich-local MD_DATABASE=my_db STALE_DAYS=14
```

Direct ingestion mode (scrape + sink without parse artifacts, no Make target; uses
`httpx` and is known to be blocked from many networks, so prefer the parse + sink path):

```bash
uv run python -m domus_dweller.sources.olx.ingest_motherduck --database my_db
```
