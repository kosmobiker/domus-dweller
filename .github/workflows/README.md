# Workflows

GitHub Actions handles CI verification and daily ingestion/transformation:

- [ci.yml](/home/user/domus-dweller/.github/workflows/ci.yml): runs `make verify` (`ruff check` + `pytest` with 90% minimum coverage) on pushes and pull requests to `master` and `dev`.
- [daily-olx-motherduck.yml](/home/user/domus-dweller/.github/workflows/daily-olx-motherduck.yml): runs daily at `20 3 * * *` UTC (and on `workflow_dispatch`) with `UV_NO_DEV: "1"` (`uv sync --no-dev`) across three jobs:
  1. `parse` (`timeout-minutes: 90`): `make daily-olx-parse`, best-effort `make daily-olx-enrich` (`continue-on-error: true`, `timeout-minutes: 60`), crawl & saturation summary written to `$GITHUB_STEP_SUMMARY`, and artifact upload (`data/parsed/<date>`).
  2. `sink` (`timeout-minutes: 15`): downloads parsed artifacts, runs `make motherduck-bootstrap`, and runs `make daily-olx-sink-motherduck` (with retries).
  3. `silver` (`timeout-minutes: 20`): runs `make silver-sync` (`dbt deps && dbt build --target prod`, covering models, snapshots, and tests).
