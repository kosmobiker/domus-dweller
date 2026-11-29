# ingestion

Python-first ingestion workspace for Phase 1 (`domus_dweller`).

Current contents (`src/domus_dweller/`):

- `sources/olx/`: concurrent search orchestrator (`orchestrator.py`), HTML/JSON parser (`parser.py`), resumable detail-page enrichment (`enrich.py`), and legacy direct/single-page fetch helpers (`fetch.py`, `fetch_search.py`, `ingest_motherduck.py`)
- `sources/otodom/`: deferred placeholder package
- `sinks/`: MotherDuck/DuckDB bootstrap (`motherduck_bootstrap.py`), transactional Bronze sink (`motherduck.py`), historical duplicate cleanup (`cleanup_duplicates.py`), and file-to-MotherDuck loader (`olx_files_to_motherduck.py`)
- CLI helpers (`parse.py`, `merge_pages.py`, `jsonio.py`)
- `tests/functional/`: 14 functional test modules + frozen OLX fixtures

Planned later:

- H3 cell assignment at ingest (Gold phase)
- Additional source adapters

Tooling baseline:

- Python `3.14`
- `uv`
- `ruff`
