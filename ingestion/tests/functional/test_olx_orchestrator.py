from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from domus_dweller.sources.olx import orchestrator


def _sample_page_html(listing_ids: list[str]) -> str:
    cards_html = ""
    jsonld_offers = []
    for lid in listing_ids:
        cards_html += f"""
        <article data-cy="l-card" data-id="olx-{lid}">
          <a data-testid="card-title-link"
             href="https://www.olx.pl/d/oferta/flat-ID{lid}.html">Mieszkanie {lid}</a>
          <span data-testid="ad-price">2500 zł</span>
          <p data-nx-name="P3">Osoba prywatna</p>
        </article>
        """
        jsonld_offers.append(
            {
                "@type": "Offer",
                "name": f"Mieszkanie {lid}",
                "url": f"https://www.olx.pl/d/oferta/flat-ID{lid}.html",
                "price": 2500,
                "priceCurrency": "PLN",
                "areaServed": {"name": "Krowodrza"},
            }
        )

    jsonld_str = json.dumps(
        {
            "@type": "Product",
            "offers": {
                "@type": "AggregateOffer",
                "offers": jsonld_offers,
            },
        }
    )
    return f"""
    <html><body>
      <script type="application/ld+json">
        {{"@type": "WebPage", "contentLocation": {{"@type": "City", "name": "Kraków"}}}}
      </script>
      <section>{cards_html}</section>
      <script type="application/ld+json">{jsonld_str}</script>
    </body></html>
    """


def test_build_seeds_returns_correct_combinations() -> None:
    # Rent seeds
    rent_seeds = orchestrator.build_seeds(
        mode="rent",
        cities=["krakow", "wieliczka"],
        property_types=["mieszkania", "domy", "pokoje"],
    )
    assert len(rent_seeds) == 6
    names = [s.seed_name for s in rent_seeds]
    assert "mieszkania_krakow" in names
    assert "domy_krakow" in names
    assert "pokoje_krakow" in names
    assert "mieszkania_wieliczka" in names

    # pokoje category slug check
    pokoje_seed = next(s for s in rent_seeds if s.seed_name == "pokoje_krakow")
    assert "/stancje-pokoje/krakow/" in pokoje_seed.base_url

    # mieszkania rent category slug check
    mieszkania_seed = next(s for s in rent_seeds if s.seed_name == "mieszkania_krakow")
    assert "/mieszkania/wynajem/krakow/" in mieszkania_seed.base_url

    # Sale seeds
    sale_seeds = orchestrator.build_seeds(
        mode="sale",
        cities=["krakow"],
        property_types=["mieszkania", "domy"],
    )
    assert len(sale_seeds) == 2
    assert "/mieszkania/sprzedaz/krakow/" in sale_seeds[0].base_url


def test_orchestrator_crawls_and_merges_pages(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        if "page=1" in url:
            return _sample_page_html(["ID1", "ID2"])
        if "page=2" in url:
            return _sample_page_html(["ID3"])
        # page 3 is empty
        return "<html><body><section></section></body></html>"

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        summary = orchestrator.run_crawl(
            mode="rent",
            cities=["krakow"],
            property_types=["mieszkania"],
            max_pages=5,
            workers=1,
            raw_dir=raw_dir,
            parsed_dir=parsed_dir,
            snapshot_date="2026-11-11",
        )

    assert summary.total_unique_listings == 3
    assert summary.pages_fetched == 3  # page 1, 2, and 3 (which had 0 items and stopped)

    # Check raw files exist
    assert (raw_dir / "olx_rent_mieszkania_krakow_page_1.html").exists()
    assert (raw_dir / "olx_rent_mieszkania_krakow_page_2.html").exists()

    # Check merged output file
    merged_file = parsed_dir / "olx_rent_all.json"
    assert merged_file.exists()
    merged_data = json.loads(merged_file.read_text(encoding="utf-8"))
    assert len(merged_data) == 3
    ids = {item["source_listing_id"] for item in merged_data}
    assert ids == {"olx-ID1", "olx-ID2", "olx-ID3"}


def test_orchestrator_detects_pagination_loop_and_stops(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    # Simulate OLX returning page 1 items again on page 2 (circular pagination)
    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        return _sample_page_html(["ID100", "ID101", "ID102"])

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        summary = orchestrator.run_crawl(
            mode="sale",
            cities=["wieliczka"],
            property_types=["mieszkania"],
            max_pages=10,
            workers=1,
            raw_dir=raw_dir,
            parsed_dir=parsed_dir,
            snapshot_date="2026-11-11",
        )

    # Should have stopped after page 2 detected the 100% duplicate loop!
    assert summary.pages_fetched == 2
    assert summary.total_unique_listings == 3

    merged_file = parsed_dir / "olx_sale_all.json"
    assert merged_file.exists()
    merged_data = json.loads(merged_file.read_text(encoding="utf-8"))
    assert len(merged_data) == 3


def test_orchestrator_multi_worker_execution(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        if "krakow" in url:
            return _sample_page_html(["KR1"])
        return _sample_page_html(["SK1"])

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        summary = orchestrator.run_crawl(
            mode="rent",
            cities=["krakow", "skawina"],
            property_types=["mieszkania"],
            max_pages=1,
            workers=2,
            raw_dir=raw_dir,
            parsed_dir=parsed_dir,
            snapshot_date="2026-11-11",
        )

    assert summary.seeds_processed == 2
    assert summary.total_unique_listings == 2
    merged_file = parsed_dir / "olx_rent_all.json"
    assert merged_file.exists()


def test_orchestrator_handles_fetch_failure(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        raise RuntimeError("Network boom")

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        summary = orchestrator.run_crawl(
            mode="rent",
            cities=["krakow"],
            property_types=["mieszkania"],
            max_pages=3,
            workers=1,
            raw_dir=raw_dir,
            parsed_dir=parsed_dir,
            snapshot_date="2026-11-11",
        )

    assert summary.pages_fetched == 0
    assert summary.total_unique_listings == 0


@pytest.mark.parametrize(
    ("source_property_type", "expected"),
    [
        ("mieszkania", "flat"),
        ("domy", "house"),
        ("pokoje", "room"),
        ("  Mieszkania ", "flat"),
        ("DOMY", "house"),
        ("lokale", "unknown"),
        ("", "unknown"),
        ("   ", "unknown"),
        (None, "unknown"),
    ],
)
def test_canonical_property_type_maps_known_and_unknown(
    source_property_type: str | None, expected: str
) -> None:
    assert orchestrator.canonical_property_type(source_property_type) == expected


@pytest.mark.parametrize("workers", [1, 2])
def test_orchestrator_stamps_property_type_from_seed(tmp_path: Path, workers: int) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        if "domy" in url:
            return _sample_page_html(["HOUSE1"])
        if "stancje-pokoje" in url:
            return _sample_page_html(["ROOM1"])
        if "lokale" in url:
            return _sample_page_html(["OTHER1"])
        return _sample_page_html(["FLAT1"])

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        orchestrator.run_crawl(
            mode="rent",
            cities=["krakow"],
            property_types=["mieszkania", "domy", "pokoje", "lokale"],
            max_pages=1,
            workers=workers,
            raw_dir=raw_dir,
            parsed_dir=parsed_dir,
            snapshot_date="2026-11-11",
        )

    merged = json.loads((parsed_dir / "olx_rent_all.json").read_text(encoding="utf-8"))
    by_id = {
        row["source_listing_id"]: (row["property_type"], row["property_type_source"])
        for row in merged
    }
    assert by_id == {
        "olx-FLAT1": ("flat", "mieszkania"),
        "olx-HOUSE1": ("house", "domy"),
        "olx-ROOM1": ("room", "pokoje"),
        "olx-OTHER1": ("unknown", "lokale"),
    }


def test_fetch_page_success_and_retries() -> None:
    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.text = "<html>ok</html>"
    mock_session.get.return_value = mock_response

    res = orchestrator.fetch_page("https://example.com", session=mock_session)
    assert res == "<html>ok</html>"

    # Test retry on HTTP error
    fail_response = MagicMock()
    fail_response.status_code = 500
    mock_session.get.side_effect = [fail_response, mock_response]

    res2 = orchestrator.fetch_page("https://example.com", session=mock_session, retry_delay=0.01)
    assert res2 == "<html>ok</html>"

    # Test exhausted retries
    mock_session.get.side_effect = RuntimeError("DNS failure")
    with pytest.raises(RuntimeError, match="Network error fetching"):
        orchestrator.fetch_page(
            "https://example.com", session=mock_session, max_retries=2, retry_delay=0.01
        )


def test_orchestrator_cli_execution_both_modes(monkeypatch, tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        return _sample_page_html(["IDCLI"])

    monkeypatch.setattr(orchestrator, "fetch_page", _fake_fetch)
    monkeypatch.setattr(
        "sys.argv",
        [
            "orchestrator",
            "--mode",
            "both",
            "--date",
            "2026-11-11",
            "--pages",
            "1",
            "--cities",
            "krakow,skawina",
            "--workers",
            "2",
            "--raw-dir",
            str(raw_dir),
            "--parsed-dir",
            str(parsed_dir),
        ],
    )

    # Put a corrupt file in parsed_dir to test graceful handling of bad json
    corrupt_file = parsed_dir / "olx_rent_corrupt_page_99.json"
    corrupt_file.parent.mkdir(parents=True, exist_ok=True)
    corrupt_file.write_text("NOT_JSON", encoding="utf-8")

    orchestrator.main()

    assert (parsed_dir / "olx_rent_all.json").exists()
    assert (parsed_dir / "olx_sale_all.json").exists()


@pytest.mark.parametrize("workers", [1, 2])
def test_orchestrator_ignores_stale_page_files_from_previous_runs(
    tmp_path: Path, workers: int
) -> None:
    # Given: page files left over from an earlier attempt for the same date
    # (including pages and seeds not rewritten by the current run).
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"
    parsed_dir.mkdir(parents=True)
    stale_payload = json.dumps(
        [
            {
                "source": "olx",
                "source_listing_id": "olx-STALE",
                "source_url": "https://www.otodom.pl/oferta/stale-ID1",
            }
        ]
    )
    stale_file = parsed_dir / "olx_rent_mieszkania_krakow_page_1.json"
    stale_file.write_text(stale_payload, encoding="utf-8")
    stale_page2 = parsed_dir / "olx_rent_mieszkania_krakow_page_2.json"
    stale_page2.write_text(
        json.dumps(
            [
                {
                    "source": "olx",
                    "source_listing_id": "olx-STALE-PAGE2",
                    "source_url": "https://www.olx.pl/d/oferta/stale-ID2.html",
                }
            ]
        ),
        encoding="utf-8",
    )
    stale_other_seed = parsed_dir / "olx_rent_domy_krakow_page_1.json"
    stale_other_seed.write_text(
        json.dumps(
            [
                {
                    "source": "olx",
                    "source_listing_id": "olx-STALE-SEED",
                    "source_url": "https://www.olx.pl/d/oferta/stale-ID3.html",
                }
            ]
        ),
        encoding="utf-8",
    )

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        if "page=1" in url:
            return _sample_page_html(["FRESH"])
        return "<html><body><section></section></body></html>"

    # When
    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        summary = orchestrator.run_crawl(
            mode="rent",
            cities=["krakow"],
            property_types=["mieszkania"],
            max_pages=2,
            workers=workers,
            raw_dir=raw_dir,
            parsed_dir=parsed_dir,
            snapshot_date="2026-11-21",
        )

    # Then: only rows parsed during this run are merged.
    merged = json.loads((parsed_dir / "olx_rent_all.json").read_text(encoding="utf-8"))
    assert summary.total_unique_listings == 1
    assert {row["source_listing_id"] for row in merged} == {"olx-FRESH"}
    assert stale_file.exists()
    assert stale_page2.exists()
    assert stale_other_seed.exists()


@pytest.mark.parametrize("workers", [1, 2])
def test_orchestrator_records_all_seed_outcomes_and_summary_json(
    tmp_path: Path, workers: int
) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    # Configure 5 cities so all 5 outcomes occur in a single run:
    # - krakow: page 1 has 2 items, page 2 empty -> "ok"
    # - wieliczka: page 1 empty -> "empty"
    # - skawina: pages 1..3 all have distinct items -> "page_cap"
    # - niepolomice: page 1 has 5 items, page 2 repeats 3 of 5 (60% overlap) -> "wrap"
    # - zabierzow: page 1 succeeds (1 item), page 2 raises -> "fetch_error"
    # - zielonki: page 1 raises -> "fetch_error"
    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        if "/krakow/" in url:
            if "page=1" in url:
                return _sample_page_html(["KR1", "KR2"])
            return "<html><body><section></section></body></html>"
        if "/wieliczka/" in url:
            return "<html><body><section></section></body></html>"
        if "/skawina/" in url:
            page_num = url.rsplit("page=", 1)[-1]
            return _sample_page_html([f"SK{page_num}A", f"SK{page_num}B"])
        if "/niepolomice/" in url:
            if "page=1" in url:
                return _sample_page_html(["NP1", "NP2", "NP3", "NP4", "NP5"])
            return _sample_page_html(["NP1", "NP2", "NP3", "NP6", "NP7"])
        if "/zabierzow/" in url:
            if "page=1" in url:
                return _sample_page_html(["ZB1"])
            raise RuntimeError("HTTP 502 mid-seed")
        if "/zielonki/" in url:
            raise RuntimeError("Network timeout page 1")
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        summary = orchestrator.run_crawl(
            mode="rent",
            cities=[
                "krakow",
                "wieliczka",
                "skawina",
                "niepolomice",
                "zabierzow",
                "zielonki",
            ],
            property_types=["mieszkania"],
            max_pages=3,
            workers=workers,
            raw_dir=raw_dir,
            parsed_dir=parsed_dir,
            snapshot_date="2026-11-29",
        )

    assert summary.mode == "rent"
    assert summary.seeds_processed == 6
    assert summary.capped_seeds == 1
    assert summary.saturation_ratio == pytest.approx(1 / 6)

    outcomes_by_city = {o.city: o for o in summary.seed_outcomes}
    assert set(outcomes_by_city) == {
        "krakow",
        "wieliczka",
        "skawina",
        "niepolomice",
        "zabierzow",
        "zielonki",
    }

    assert outcomes_by_city["krakow"] == orchestrator.SeedOutcome(
        seed_name="mieszkania_krakow",
        mode="rent",
        city="krakow",
        property_type="mieszkania",
        outcome="ok",
        pages_fetched=2,
        unique_listings=2,
        error_message=None,
    )
    assert outcomes_by_city["wieliczka"] == orchestrator.SeedOutcome(
        seed_name="mieszkania_wieliczka",
        mode="rent",
        city="wieliczka",
        property_type="mieszkania",
        outcome="empty",
        pages_fetched=1,
        unique_listings=0,
        error_message=None,
    )
    assert outcomes_by_city["skawina"] == orchestrator.SeedOutcome(
        seed_name="mieszkania_skawina",
        mode="rent",
        city="skawina",
        property_type="mieszkania",
        outcome="page_cap",
        pages_fetched=3,
        unique_listings=6,
        error_message=None,
    )
    assert outcomes_by_city["niepolomice"] == orchestrator.SeedOutcome(
        seed_name="mieszkania_niepolomice",
        mode="rent",
        city="niepolomice",
        property_type="mieszkania",
        outcome="wrap",
        pages_fetched=2,
        unique_listings=5,
        error_message=None,
    )
    assert outcomes_by_city["zabierzow"] == orchestrator.SeedOutcome(
        seed_name="mieszkania_zabierzow",
        mode="rent",
        city="zabierzow",
        property_type="mieszkania",
        outcome="fetch_error",
        pages_fetched=1,
        unique_listings=1,
        error_message="HTTP 502 mid-seed",
    )
    assert outcomes_by_city["zielonki"] == orchestrator.SeedOutcome(
        seed_name="mieszkania_zielonki",
        mode="rent",
        city="zielonki",
        property_type="mieszkania",
        outcome="fetch_error",
        pages_fetched=0,
        unique_listings=0,
        error_message="Network timeout page 1",
    )

    summary_file = parsed_dir / "olx_rent_summary.json"
    assert summary_file.exists()
    summary_payload = json.loads(summary_file.read_text(encoding="utf-8"))
    assert summary_payload["mode"] == "rent"
    assert summary_payload["seeds_processed"] == 6
    assert summary_payload["capped_seeds"] == 1
    assert summary_payload["saturation_ratio"] == pytest.approx(1 / 6)
    assert summary_payload["total_unique_listings"] == summary.total_unique_listings
    assert len(summary_payload["seed_outcomes"]) == 6
    assert {item["outcome"] for item in summary_payload["seed_outcomes"]} == {
        "ok",
        "empty",
        "page_cap",
        "wrap",
        "fetch_error",
    }


def test_crawl_seed_appends_page_param_with_ampersand_when_query_exists(tmp_path: Path) -> None:
    seen_urls: list[str] = []

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        seen_urls.append(url)
        if "page=1" in url:
            return _sample_page_html(["Q1"])
        return "<html><body><section></section></body></html>"

    base_url = (
        "https://www.olx.pl/nieruchomosci/mieszkania/sprzedaz/krakow/"
        "?search%5Bfilter_float_price%3Ato%5D=350000"
    )
    seed = orchestrator.Seed(
        mode="sale",
        city="krakow",
        property_type="mieszkania",
        seed_name="mieszkania_krakow_p_0_350000",
        base_url=base_url,
    )

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        pages, total_items, written_paths, outcome = orchestrator._crawl_seed(
            seed,
            max_pages=3,
            raw_dir=tmp_path / "raw",
            parsed_dir=tmp_path / "parsed",
        )

    assert seen_urls == [
        f"{base_url}&page=1",
        f"{base_url}&page=2",
    ]
    assert pages == 2
    assert total_items == 1
    assert len(written_paths) == 1
    assert outcome.outcome == "ok"
    assert outcome.unique_listings == 1


def test_build_price_band_seeds_generates_expected_urls_and_names() -> None:
    base_seed = orchestrator.Seed(
        mode="sale",
        city="krakow",
        property_type="mieszkania",
        seed_name="mieszkania_krakow",
        base_url="https://www.olx.pl/nieruchomosci/mieszkania/sprzedaz/krakow/",
    )

    bands = orchestrator.build_price_band_seeds(base_seed)
    assert len(bands) == len(orchestrator.DEFAULT_SALE_PRICE_BANDS) == 5
    assert [s.seed_name for s in bands] == [
        "mieszkania_krakow_p_0_350000",
        "mieszkania_krakow_p_350000_550000",
        "mieszkania_krakow_p_550000_800000",
        "mieszkania_krakow_p_800000_1200000",
        "mieszkania_krakow_p_1200000_plus",
    ]
    assert all(s.mode == "sale" for s in bands)
    assert all(s.city == "krakow" for s in bands)
    assert all(s.property_type == "mieszkania" for s in bands)

    assert parse_qs(urlparse(bands[0].base_url).query) == {
        "search[filter_float_price:to]": ["350000"],
    }
    assert parse_qs(urlparse(bands[1].base_url).query) == {
        "search[filter_float_price:from]": ["350000"],
        "search[filter_float_price:to]": ["550000"],
    }
    assert parse_qs(urlparse(bands[4].base_url).query) == {
        "search[filter_float_price:from]": ["1200000"],
    }

    # Existing query string on seed.base_url should join cleanly with '&'
    with_qs = orchestrator.Seed(
        mode="sale",
        city="krakow",
        property_type="domy",
        seed_name="domy_krakow",
        base_url="https://www.olx.pl/nieruchomosci/domy/sprzedaz/krakow/?view=list",
    )
    custom = orchestrator.build_price_band_seeds(with_qs, price_bands=[(100_000, 200_000)])
    assert len(custom) == 1
    assert custom[0].seed_name == "domy_krakow_p_100000_200000"
    assert parse_qs(urlparse(custom[0].base_url).query) == {
        "view": ["list"],
        "search[filter_float_price:from]": ["100000"],
        "search[filter_float_price:to]": ["200000"],
    }


@pytest.mark.parametrize("workers", [1, 2])
def test_orchestrator_slices_capped_krakow_sale_seeds_only(tmp_path: Path, workers: int) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"
    fetched_urls: list[str] = []

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        fetched_urls.append(url)
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        page = qs["page"][0]
        price_from = qs.get("search[filter_float_price:from]", [None])[0]
        price_to = qs.get("search[filter_float_price:to]", [None])[0]

        if "/mieszkania/sprzedaz/krakow/" in parsed.path:
            if price_from is None and price_to is None:
                # Base seed hits page_cap (max_pages=2)
                if page == "1":
                    return _sample_page_html(["BASE_ONLY", "SHARED_1"])
                return _sample_page_html(["BASE_2"])
            if price_from is None and price_to == "350000":
                if page == "1":
                    return _sample_page_html(["SHARED_1", "BAND0_1"])
                return "<html><body><section></section></body></html>"
            if price_from == "350000" and price_to == "550000":
                return (
                    _sample_page_html(["BAND1_1"])
                    if page == "1"
                    else "<html><body><section></section></body></html>"
                )
            if price_from == "550000" and price_to == "800000":
                return (
                    _sample_page_html(["BAND2_1"])
                    if page == "1"
                    else "<html><body><section></section></body></html>"
                )
            if price_from == "800000" and price_to == "1200000":
                return (
                    _sample_page_html(["BAND3_1"])
                    if page == "1"
                    else "<html><body><section></section></body></html>"
                )
            if price_from == "1200000" and price_to is None:
                # Sub-seed also hits page_cap (must NOT recurse)
                return _sample_page_html([f"BAND4_{page}"])
            raise AssertionError(f"Unexpected krakow mieszkania URL: {url}")

        if "/domy/sprzedaz/krakow/" in parsed.path:
            assert price_from is None and price_to is None
            # Finishes cleanly ("ok"), must NOT be sliced
            if page == "1":
                return _sample_page_html(["HOUSE_1"])
            return "<html><body><section></section></body></html>"

        if "/mieszkania/sprzedaz/wieliczka/" in parsed.path:
            assert price_from is None and price_to is None
            # Non-krakow seed hits page_cap, must NOT be sliced
            return _sample_page_html([f"WIEL_{page}"])

        if "/domy/sprzedaz/wieliczka/" in parsed.path:
            assert price_from is None and price_to is None
            return "<html><body><section></section></body></html>"

        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        summary = orchestrator.run_crawl(
            mode="sale",
            cities=["krakow", "wieliczka"],
            property_types=["mieszkania", "domy"],
            max_pages=2,
            workers=workers,
            raw_dir=raw_dir,
            parsed_dir=parsed_dir,
            snapshot_date="2026-11-29",
            slice_on_cap=True,
        )

    # Price-band URLs must join page parameter with '&page=' rather than '?page='
    band_urls = [u for u in fetched_urls if "filter_float_price" in u]
    assert len(band_urls) > 0
    assert all("&page=" in u and "?page=" not in u for u in band_urls)

    # 4 initial seeds + 5 price-band sub-seeds for mieszkania_krakow = 9 seeds
    assert summary.seeds_processed == 9
    # Capped: mieszkania_krakow, mieszkania_wieliczka, mieszkania_krakow_p_1200000_plus
    assert summary.capped_seeds == 3
    assert summary.saturation_ratio == pytest.approx(3 / 9)

    outcomes_by_name = {o.seed_name: o for o in summary.seed_outcomes}
    assert outcomes_by_name["mieszkania_krakow"].outcome == "page_cap"
    assert outcomes_by_name["domy_krakow"].outcome == "ok"
    assert outcomes_by_name["mieszkania_wieliczka"].outcome == "page_cap"
    assert outcomes_by_name["domy_wieliczka"].outcome == "empty"
    assert outcomes_by_name["mieszkania_krakow_p_0_350000"].outcome == "ok"
    assert outcomes_by_name["mieszkania_krakow_p_1200000_plus"].outcome == "page_cap"

    merged = json.loads((parsed_dir / "olx_sale_all.json").read_text(encoding="utf-8"))
    merged_ids = {row["source_listing_id"] for row in merged}
    assert merged_ids == {
        "olx-BASE_ONLY",
        "olx-SHARED_1",
        "olx-BASE_2",
        "olx-BAND0_1",
        "olx-BAND1_1",
        "olx-BAND2_1",
        "olx-BAND3_1",
        "olx-BAND4_1",
        "olx-BAND4_2",
        "olx-HOUSE_1",
        "olx-WIEL_1",
        "olx-WIEL_2",
    }
    assert summary.total_unique_listings == 12


def test_orchestrator_does_not_slice_rent_seeds_even_when_slice_on_cap_true(
    tmp_path: Path,
) -> None:
    fetched_urls: list[str] = []

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        fetched_urls.append(url)
        page = parse_qs(urlparse(url).query)["page"][0]
        return _sample_page_html([f"RENT_{page}"])

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch):
        summary = orchestrator.run_crawl(
            mode="rent",
            cities=["krakow"],
            property_types=["mieszkania"],
            max_pages=2,
            workers=1,
            raw_dir=tmp_path / "raw",
            parsed_dir=tmp_path / "parsed",
            snapshot_date="2026-11-29",
            slice_on_cap=True,
        )

    assert summary.seeds_processed == 1
    assert summary.capped_seeds == 1
    assert not any("filter_float_price" in u for u in fetched_urls)


def test_orchestrator_slice_on_cap_default_threshold_at_20_pages(tmp_path: Path) -> None:
    def _fake_fetch_small(url: str, session: MagicMock | None = None) -> str:
        page = parse_qs(urlparse(url).query)["page"][0]
        return _sample_page_html([f"S_{page}"])

    # Default slice_on_cap=None with max_pages=2 (< 20): no slicing
    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch_small):
        small_summary = orchestrator.run_crawl(
            mode="sale",
            cities=["krakow"],
            property_types=["mieszkania"],
            max_pages=2,
            workers=1,
            raw_dir=tmp_path / "raw_small",
            parsed_dir=tmp_path / "parsed_small",
            snapshot_date="2026-11-29",
        )
    assert small_summary.seeds_processed == 1

    # Default slice_on_cap=None with max_pages=20 (>= 20): slices krakow sale on page_cap
    def _fake_fetch_large(url: str, session: MagicMock | None = None) -> str:
        qs = parse_qs(urlparse(url).query)
        page = qs["page"][0]
        if "search[filter_float_price:from]" in qs or "search[filter_float_price:to]" in qs:
            if page == "1":
                low = qs.get("search[filter_float_price:from]", ["0"])[0]
                return _sample_page_html([f"B_{low}"])
            return "<html><body><section></section></body></html>"
        return _sample_page_html([f"BASE_{page}"])

    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch_large):
        large_summary = orchestrator.run_crawl(
            mode="sale",
            cities=["krakow"],
            property_types=["mieszkania"],
            max_pages=20,
            workers=1,
            raw_dir=tmp_path / "raw_large",
            parsed_dir=tmp_path / "parsed_large",
            snapshot_date="2026-11-29",
        )
    assert large_summary.seeds_processed == 6
    assert large_summary.capped_seeds == 1

    # Explicit slice_on_cap=False suppresses slicing even at max_pages=20
    with patch.object(orchestrator, "fetch_page", side_effect=_fake_fetch_large):
        disabled_summary = orchestrator.run_crawl(
            mode="sale",
            cities=["krakow"],
            property_types=["mieszkania"],
            max_pages=20,
            workers=1,
            raw_dir=tmp_path / "raw_off",
            parsed_dir=tmp_path / "parsed_off",
            snapshot_date="2026-11-29",
            slice_on_cap=False,
        )
    assert disabled_summary.seeds_processed == 1


def test_orchestrator_empty_cities_returns_zero_saturation(tmp_path: Path) -> None:
    summary = orchestrator.run_crawl(
        mode="sale",
        cities=[],
        max_pages=30,
        workers=1,
        raw_dir=tmp_path / "raw",
        parsed_dir=tmp_path / "parsed",
        snapshot_date="2026-11-29",
    )

    assert summary.seeds_processed == 0
    assert summary.capped_seeds == 0
    assert summary.saturation_ratio == 0.0
    assert summary.seed_outcomes == []
    assert (tmp_path / "parsed" / "olx_sale_summary.json").exists()


def test_orchestrator_cli_prints_saturation_and_seed_outcomes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        if "/krakow/" in url:
            page = parse_qs(urlparse(url).query)["page"][0]
            return _sample_page_html([f"CLI_{page}_{'D' if 'domy' in url else 'M'}"])
        raise RuntimeError("CLI boom")

    monkeypatch.setattr(orchestrator, "fetch_page", _fake_fetch)
    monkeypatch.setattr(
        "sys.argv",
        [
            "orchestrator",
            "--mode",
            "sale",
            "--date",
            "2026-11-29",
            "--pages",
            "2",
            "--cities",
            "krakow,wieliczka",
            "--workers",
            "1",
            "--raw-dir",
            str(raw_dir),
            "--parsed-dir",
            str(parsed_dir),
        ],
    )

    orchestrator.main()
    stdout = capsys.readouterr().out

    assert "Saturation: 2/4 (50.0%)" in stdout
    assert "mieszkania_krakow" in stdout
    assert "outcome=page_cap" in stdout
    assert "mieszkania_wieliczka" in stdout
    assert "outcome=fetch_error" in stdout
    assert "[WARN]" in stdout
    assert "CLI boom" in stdout
    assert (parsed_dir / "olx_sale_summary.json").exists()


def test_orchestrator_cli_exits_nonzero_when_all_seeds_fail_with_fetch_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    def _always_fail(url: str, session: MagicMock | None = None) -> str:
        raise RuntimeError("Upstream 403")

    monkeypatch.setattr(orchestrator, "fetch_page", _always_fail)
    monkeypatch.setattr(
        "sys.argv",
        [
            "orchestrator",
            "--mode",
            "both",
            "--date",
            "2026-11-29",
            "--pages",
            "1",
            "--cities",
            "krakow,wieliczka",
            "--workers",
            "1",
            "--raw-dir",
            str(raw_dir),
            "--parsed-dir",
            str(parsed_dir),
        ],
    )

    with pytest.raises(SystemExit) as exc_info:
        orchestrator.main()

    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "CRAWL SUMMARY" in captured.out
    assert "[ERROR]" in captured.err
    assert "rent, sale" in captured.err
    assert (parsed_dir / "olx_rent_summary.json").exists()
    assert (parsed_dir / "olx_sale_summary.json").exists()


def test_orchestrator_cli_exits_nonzero_when_one_mode_has_all_fetch_errors(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    def _rent_fails_sale_ok(url: str, session: MagicMock | None = None) -> str:
        if "/sprzedaz/" in url:
            if "page=1" in url:
                return _sample_page_html(["SALE1"])
            return "<html><body><section></section></body></html>"
        raise RuntimeError("Rent blocked")

    monkeypatch.setattr(orchestrator, "fetch_page", _rent_fails_sale_ok)
    monkeypatch.setattr(
        "sys.argv",
        [
            "orchestrator",
            "--mode",
            "both",
            "--date",
            "2026-11-29",
            "--pages",
            "2",
            "--cities",
            "krakow",
            "--workers",
            "1",
            "--raw-dir",
            str(raw_dir),
            "--parsed-dir",
            str(parsed_dir),
        ],
    )

    with pytest.raises(SystemExit) as exc_info:
        orchestrator.main()

    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "[ERROR]" in captured.err
    assert "rent" in captured.err
    assert "sale" not in captured.err.split("mode(s):")[-1]


@pytest.mark.parametrize("success_outcome", ["ok", "wrap"])
def test_orchestrator_cli_exits_zero_when_at_least_one_seed_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    success_outcome: str,
) -> None:
    raw_dir = tmp_path / "raw"
    parsed_dir = tmp_path / "parsed"

    def _one_seed_succeeds(url: str, session: MagicMock | None = None) -> str:
        if "/mieszkania/sprzedaz/krakow/" in url:
            if success_outcome == "ok":
                if "page=1" in url:
                    return _sample_page_html(["OK1"])
                return "<html><body><section></section></body></html>"
            return _sample_page_html(["WRAP1", "WRAP2"])
        raise RuntimeError("Other seeds failed")

    monkeypatch.setattr(orchestrator, "fetch_page", _one_seed_succeeds)
    monkeypatch.setattr(
        "sys.argv",
        [
            "orchestrator",
            "--mode",
            "sale",
            "--date",
            "2026-11-29",
            "--pages",
            "3",
            "--cities",
            "krakow,wieliczka",
            "--workers",
            "1",
            "--raw-dir",
            str(raw_dir),
            "--parsed-dir",
            str(parsed_dir),
        ],
    )

    orchestrator.main()

    captured = capsys.readouterr()
    assert captured.err == ""
    summary_payload = json.loads((parsed_dir / "olx_sale_summary.json").read_text(encoding="utf-8"))
    outcomes = {item["seed_name"]: item["outcome"] for item in summary_payload["seed_outcomes"]}
    assert outcomes == {
        "mieszkania_krakow": success_outcome,
        "domy_krakow": "fetch_error",
        "mieszkania_wieliczka": "fetch_error",
        "domy_wieliczka": "fetch_error",
    }


def test_orchestrator_cli_defaults_snapshot_date_to_utc_today(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            assert tz is UTC
            return datetime(2026, 12, 1, 0, 30, tzinfo=UTC)

    def _fake_fetch(url: str, session: MagicMock | None = None) -> str:
        if "page=1" in url:
            return _sample_page_html(["UTC1"])
        return "<html><body><section></section></body></html>"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(orchestrator, "datetime", _FakeDateTime)
    monkeypatch.setattr(orchestrator, "fetch_page", _fake_fetch)
    monkeypatch.setattr(
        "sys.argv",
        [
            "orchestrator",
            "--mode",
            "sale",
            "--pages",
            "2",
            "--cities",
            "krakow",
            "--workers",
            "1",
        ],
    )

    orchestrator.main()

    assert (tmp_path / "data" / "parsed" / "2026-12-01" / "olx_sale_all.json").exists()
    assert (tmp_path / "data" / "parsed" / "2026-12-01" / "olx_sale_summary.json").exists()
