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
- **Phase 3 (Active — Gold live, hygiene fixes in progress)**: Gold aggregates (`gold.gold_h3_daily_metrics`, `gold.gold_area_trends`, `gold.krakow_buy_vs_rent_h3`, `gold.krakow_buy_vs_rent_district`, `gold.listing_value_opportunities`) and Python H3 indexing (`bronze.coord_h3_index`, `bronze.h3_cell_geometry`) are live on `my_db`, with detail-page enrichment (`bronze.listing_details`), `property_type` stamping/backfill, transactional Bronze idempotency, historical 5-day Bronze duplicate cleanup, per-seed saturation + price-band slicing, `≥60%` partial-day snapshot gate, and dbt bounds/integrity tests. See [docs/agent-todos.md](docs/agent-todos.md).
- Phase 4+: source expansion, web app.

Baseline measured 2026-11-22: 792,525 Bronze rows, 40,499 listings, 5,100 active,
233 days of history.
Live check 2026-12-20 (`my_db`): 965,405 Bronze rows (495,864 rent + 469,541 sale; 0 duplicate days remaining), 153,859 Silver versions (146,472 distinct `dbt_scd_id`s; 7,387 excess legacy pre-2026-09-19 rows), 7,797 active Silver listings (100% coordinate coverage across segments), `bronze.listing_details` has 8,247 rent `ok` + 5,777 sale `ok` rows.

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

- [AGENTS.md](AGENTS.md)
- [docs/agent-todos.md](docs/agent-todos.md)
- [docs/architecture.md](docs/architecture.md)
- [docs/collection-policy.md](docs/collection-policy.md)
- [docs/decisions.md](docs/decisions.md)
- [docs/data-sources.md](docs/data-sources.md)
- [docs/motherduck-ingestion.md](docs/motherduck-ingestion.md)
- [docs/phase-1-ingestion.md](docs/phase-1-ingestion.md)
- [docs/preset-setup.md](docs/preset-setup.md)
- [docs/roadmap.md](docs/roadmap.md)
- [docs/schema-v1.md](docs/schema-v1.md)
- [docs/testing.md](docs/testing.md)
- [docs/open-questions.md](docs/open-questions.md)

## Repo Shape

```text
ingestion/                    Python scraping and normalization pipeline
  src/domus_dweller/          main package
    sources/olx/              OLX orchestrator, parser, enrichment, direct ingest
    geo/                      H3 res 8/9 lookup & polygon geometry sync (h3_index.py)
    sinks/                    MotherDuck sink, bootstrap, duplicate cleanup, file loader
    db.py                     shared DuckDB / MotherDuck connection helper
    jsonio.py                 atomic JSON writer
    parse.py                  CLI entry point for parsing
    merge_pages.py            merges per-page JSONs into combined file (richness-aware)
  tests/
    functional/               16 functional test modules
    fixtures/olx/             frozen HTML fixtures
transform/                    dbt-core project
  models/staging/             stg_bronze_listings (JSON unpacking + detail join + health gate)
  models/intermediate/        int_listing_daily_state (Gold hygiene + daily state spine)
  models/silver/              listing_identity, listing_current
  models/gold/                gold_h3_daily_metrics, gold_area_trends, krakow_buy_vs_rent_*, listing_value_opportunities
  snapshots/                  listing_versions (SCD Type 2)
  tests/                      9 singular SQL tests (4 warn bounds + 5 integrity/uniqueness)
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
make silver-sync    # h3-sync + dbt build against prod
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
