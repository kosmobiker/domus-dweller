.PHONY: lint test data verify daily-olx-rent daily-olx-sale daily-olx daily-olx-parse daily-olx-enrich daily-olx-sink-motherduck motherduck-bootstrap h3-sync silver-sync enrich-local

COV_MIN := 90
MD_DATABASE ?= my_db
# Approximate 30 km coverage around Krakow (Option 1A), configurable per run:
# make daily-olx DIST_KM=0 CITIES="krakow wieliczka skawina"
CITIES ?= krakow
DIST_KM ?= 30
PAGES ?= 30
DATE ?= $(shell date -u +%F)
lint:
	uv run ruff check .

test:
	uv run pytest --cov=domus_dweller --cov-report=term-missing --cov-fail-under=$(COV_MIN)

data:
	cd transform && uv run dbt test --target prod

verify: lint test

WORKERS ?= 4
# Detail-page workers share one global request rate (--pause-ms), so raising this
# hides latency without making the crawl more aggressive.
ENRICH_WORKERS ?= 8
STALE_DAYS ?= 14

daily-olx-rent:
	uv run python -m domus_dweller.sources.olx.orchestrator --mode rent --date "$(DATE)" --pages "$(PAGES)" --cities "$(CITIES)" --dist "$(DIST_KM)" --workers "$(WORKERS)"

daily-olx-sale:
	uv run python -m domus_dweller.sources.olx.orchestrator --mode sale --date "$(DATE)" --pages "$(PAGES)" --cities "$(CITIES)" --dist "$(DIST_KM)" --workers "$(WORKERS)"

daily-olx:
	uv run python -m domus_dweller.sources.olx.orchestrator --mode both --date "$(DATE)" --pages "$(PAGES)" --cities "$(CITIES)" --dist "$(DIST_KM)" --workers "$(WORKERS)"

daily-olx-parse: daily-olx

daily-olx-enrich:
	uv run python -m domus_dweller.sources.olx.enrich \
		--input data/parsed/$(DATE)/olx_rent_all.json \
		--output data/parsed/$(DATE)/olx_rent_all.json \
		--mode rent \
		--only-new \
		--workers "$(ENRICH_WORKERS)" \
		--database "$(MD_DATABASE)"
	uv run python -m domus_dweller.sources.olx.enrich \
		--input data/parsed/$(DATE)/olx_sale_all.json \
		--output data/parsed/$(DATE)/olx_sale_all.json \
		--mode sale \
		--only-new \
		--workers "$(ENRICH_WORKERS)" \
		--database "$(MD_DATABASE)"

daily-olx-sink-motherduck:
	@attempt=1; \
	until uv run python -m domus_dweller.sinks.olx_files_to_motherduck --mode both --database "$(MD_DATABASE)" --date "$(DATE)"; do \
		if [ $$attempt -ge 3 ]; then \
			echo "MotherDuck sink failed after $$attempt attempts"; \
			exit 1; \
		fi; \
		delay=$$((attempt * 10)); \
		echo "Retrying sink in $$delay seconds (attempt $$((attempt + 1))/3)"; \
		sleep $$delay; \
		attempt=$$((attempt + 1)); \
	done

motherduck-bootstrap:
	uv run python -m domus_dweller.sinks.motherduck_bootstrap --database "$(MD_DATABASE)"

h3-sync:
	uv run python -m domus_dweller.geo.h3_index --database "$(MD_DATABASE)"

silver-sync: h3-sync
	cd transform && uv run dbt build --target prod

enrich-local:
	uv run python -m domus_dweller.sources.olx.enrich \
		--from-db \
		--mode rent \
		--only-new \
		--stale-days "$(STALE_DAYS)" \
		--workers "$(ENRICH_WORKERS)" \
		--database "$(MD_DATABASE)"
	uv run python -m domus_dweller.sources.olx.enrich \
		--from-db \
		--mode sale \
		--only-new \
		--stale-days "$(STALE_DAYS)" \
		--workers "$(ENRICH_WORKERS)" \
		--database "$(MD_DATABASE)"
