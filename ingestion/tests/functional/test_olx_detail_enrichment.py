import json
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from curl_cffi.requests.exceptions import HTTPError as CurlHTTPError
from curl_cffi.requests.models import Response as CurlResponse
from domus_dweller.sources.olx import enrich
from domus_dweller.sources.olx.parser import parse_detail_page


def _curl_http_error(status_code: int) -> CurlHTTPError:
    """Build the same exception shape curl_cffi raises for HTTP error responses."""
    response = CurlResponse()
    response.status_code = status_code
    return CurlHTTPError(f"HTTP Error {status_code}: ", 0, response)


def test_given_olx_detail_html_when_parsing_then_extra_listing_fields_are_extracted() -> None:
    # Given
    raw_html = """
    <html><body>
      <script type="application/ld+json">
        {
          "@type": "Product",
          "description": "Szczegółowy opis mieszkania."
        }
      </script>
      <p data-nx-name="P3">Prywatne</p>
      <p data-nx-name="P3">Powierzchnia: 25,32 m²</p>
      <p data-nx-name="P3">Powierzchnia działki: 410 m²</p>
      <p data-nx-name="P3">Liczba pokoi: Kawalerka</p>
      <p data-nx-name="P3">Poziom: 2</p>
      <p data-nx-name="P3">Liczba pięter: Jednopiętrowy</p>
      <p data-nx-name="P3">Czynsz (dodatkowo): 600 zł</p>
      <p data-nx-name="P3">Rodzaj zabudowy: Blok</p>
      <p data-nx-name="P3">Rynek: Wtórny</p>
      <p data-nx-name="P3">Umeblowane: Nie</p>
      <a data-testid="user-profile-link" href="/oferty/uzytkownik/abc123/"></a>
      <h4 data-testid="user-profile-user-name">Jan Kowalski</h4>
    </body></html>
    """

    # When
    details = parse_detail_page(raw_html)

    # Then
    assert details["description"] == "Szczegółowy opis mieszkania."
    assert details["area_sqm"] == 25.32
    assert details["rooms"] == 1.0
    assert details["floor"] == "2"
    assert details["rent_additional"] == 600.0
    assert details["rent_additional_currency"] == "PLN"
    assert details["building_type"] == "Blok"
    assert details["market_type"] == "Wtórny"
    assert details["furnished"] is False
    assert details["building_floors"] == 1
    assert details["land_area_sqm"] == 410.0
    assert details["seller_segment"] == "private"
    assert details["seller_type"] == "private"
    assert details["seller_name"] == "Jan Kowalski"
    assert details["seller_profile_url"] == "https://www.olx.pl/oferty/uzytkownik/abc123/"


def test_given_snapshot_and_detail_pages_when_running_enrich_cli_then_listings_are_enriched(
    monkeypatch,
    tmp_path: Path,
) -> None:
    # Given
    input_path = tmp_path / "olx_all.json"
    output_path = tmp_path / "olx_all_enriched.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source": "olx",
                    "source_listing_id": "olx-1",
                    "source_url": "https://www.olx.pl/d/oferta/example-CID3-ID1.html",
                    "title": "Oferta",
                    "seller_segment": "unknown",
                }
            ]
        ),
        encoding="utf-8",
    )

    raw_detail_html = """
    <html><body>
      <p data-nx-name="P3">Firma</p>
      <p data-nx-name="P3">Powierzchnia: 52 m²</p>
      <p data-nx-name="P3">Liczba pokoi: 2</p>
      <p data-nx-name="P3">Rodzaj zabudowy: Blok</p>
      <p data-nx-name="P3">Umeblowane: Tak</p>
    </body></html>
    """

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        assert url == "https://www.olx.pl/d/oferta/example-CID3-ID1.html"
        return raw_detail_html

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--mode",
            "rent",
            "--pause-ms",
            "0",
        ],
    )

    # When
    enrich.main()

    # Then
    enriched = json.loads(output_path.read_text(encoding="utf-8"))
    assert len(enriched) == 1
    assert enriched[0]["mode"] == "rent"
    assert enriched[0]["area_sqm"] == 52.0
    assert enriched[0]["rooms"] == 2.0
    assert enriched[0]["building_type"] == "Blok"
    assert enriched[0]["furnished"] is True
    assert enriched[0]["detail_params_common"]["powierzchnia"] == "52 m²"
    assert enriched[0]["detail_params_common"]["rodzaj zabudowy"] == "Blok"
    assert enriched[0]["detail_params_rent"] == {}
    assert enriched[0]["detail_params_sale"] == {}
    assert enriched[0]["seller_segment"] == "professional"


def test_given_room_listing_without_liczba_pokoi_when_parsing_then_rooms_fall_back_to_one() -> None:
    # Given
    raw_html = """
    <html><body>
      <script type="application/ld+json">
        {
          "@type": "Product",
          "name": "Pokój do wynajęcia",
          "description": "Spokojna okolica."
        }
      </script>
      <p data-nx-name="P3">Rodzaj pokoju: Dwuosobowy</p>
      <p data-nx-name="P3">.css-1p85e15{display:block;} Ostatnio online wczoraj o 13:06</p>
    </body></html>
    """

    # When
    details = parse_detail_page(raw_html)

    # Then
    assert details["rooms"] == 1.0
    assert ".css-1p85e15{display" not in details["detail_params"]


def test_given_jsonld_text_when_parsing_then_rooms_floor_and_rent_are_inferred() -> None:
    # Given
    raw_html = """
    <html><body>
      <script type="application/ld+json">
        {
          "@type": "Product",
          "name": "Nowoczesny dom 5 pokoi",
          "description": "Mieszkanie na 2 piętrze. Czynsz administracyjny: 850 zł."
        }
      </script>
      <p data-nx-name="P3">Powierzchnia: 120 m²</p>
    </body></html>
    """

    # When
    details = parse_detail_page(raw_html)

    # Then
    assert details["rooms"] == 5.0
    assert details["floor"] == "2"
    assert details["rent_additional"] == 850.0
    assert details["rent_additional_currency"] == "PLN"


def test_given_only_main_rent_phrase_when_parsing_then_additional_rent_stays_null() -> None:
    # Given
    raw_html = """
    <html><body>
      <script type="application/ld+json">
        {
          "@type": "Product",
          "name": "Mieszkanie 2 pokoje",
          "description": "Czynsz najmu: 3200 zł miesięcznie."
        }
      </script>
    </body></html>
    """

    # When
    details = parse_detail_page(raw_html)

    # Then
    assert details["rent_additional"] is None
    assert details["rent_additional_currency"] is None


def test_given_rent_mode_when_enriching_then_mode_specific_params_are_kept_in_rent_track(
    monkeypatch,
    tmp_path: Path,
) -> None:
    # Given
    input_path = tmp_path / "olx_rent_all.json"
    output_path = tmp_path / "olx_rent_all_enriched.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source": "olx",
                    "source_listing_id": "olx-2",
                    "source_url": "https://www.olx.pl/nieruchomosci/mieszkania/wynajem/krakow/d/oferta/example-CID3-ID2.html",
                    "title": "Oferta",
                    "seller_segment": "unknown",
                }
            ]
        ),
        encoding="utf-8",
    )

    raw_detail_html = """
    <html><body>
      <p data-nx-name="P3">Powierzchnia: 41 m²</p>
      <p data-nx-name="P3">Czynsz (dodatkowo): 700 zł</p>
      <p data-nx-name="P3">Preferowani: Studenci</p>
    </body></html>
    """

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        assert "ID2" in url
        return raw_detail_html

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--mode",
            "rent",
            "--pause-ms",
            "0",
        ],
    )

    # When
    enrich.main()

    # Then
    enriched = json.loads(output_path.read_text(encoding="utf-8"))
    assert len(enriched) == 1
    assert enriched[0]["mode"] == "rent"
    assert enriched[0]["detail_params_common"]["powierzchnia"] == "41 m²"
    assert enriched[0]["detail_params_rent"]["czynsz (dodatkowo)"] == "700 zł"
    assert enriched[0]["detail_params_rent"]["preferowani"] == "Studenci"
    assert enriched[0]["detail_params_sale"] == {}


def test_given_detail_403_when_enriching_then_listing_is_kept_and_processing_continues(
    monkeypatch,
) -> None:
    # Given
    first = {
        "source": "olx",
        "source_listing_id": "olx-403",
        "source_url": "https://www.olx.pl/d/oferta/blocked-CID3-ID403.html",
        "title": "Blocked",
        "seller_segment": "unknown",
    }
    second = {
        "source": "olx",
        "source_listing_id": "olx-ok",
        "source_url": "https://www.olx.pl/d/oferta/ok-CID3-ID200.html",
        "title": "OK",
        "seller_segment": "unknown",
    }

    ok_html = """
    <html><body>
      <p data-nx-name="P3">Powierzchnia: 37 m²</p>
      <p data-nx-name="P3">Liczba pokoi: 2</p>
    </body></html>
    """

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        if "ID403" in url:
            request = httpx.Request("GET", url)
            response = httpx.Response(status_code=403, request=request)
            raise httpx.HTTPStatusError("forbidden", request=request, response=response)
        return ok_html

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    # When
    enriched = enrich.enrich_listings(
        [first, second],
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
    )

    # Then
    assert len(enriched) == 2
    assert enriched[0]["source_listing_id"] == "olx-403"
    assert "area_sqm" not in enriched[0]
    assert enriched[1]["source_listing_id"] == "olx-ok"
    assert enriched[1]["area_sqm"] == 37.0
    assert enriched[1]["rooms"] == 2.0


def test_given_detail_410_when_enriching_then_listing_is_kept_and_processing_continues(
    monkeypatch,
) -> None:
    # Given
    gone_listing = {
        "source": "olx",
        "source_listing_id": "olx-410",
        "source_url": "https://www.olx.pl/d/oferta/gone-CID3-ID410.html",
        "title": "Gone",
        "seller_segment": "unknown",
    }
    second = {
        "source": "olx",
        "source_listing_id": "olx-ok",
        "source_url": "https://www.olx.pl/d/oferta/ok-CID3-ID200.html",
        "title": "OK",
        "seller_segment": "unknown",
    }

    ok_html = """
    <html><body>
      <p data-nx-name="P3">Powierzchnia: 37 m²</p>
      <p data-nx-name="P3">Liczba pokoi: 2</p>
    </body></html>
    """

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        if "ID410" in url:
            raise _curl_http_error(410)
        return ok_html

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    # When
    enriched = enrich.enrich_listings(
        [gone_listing, second],
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
    )

    # Then
    assert len(enriched) == 2
    assert enriched[0] == gone_listing
    assert enriched[1]["source_listing_id"] == "olx-ok"
    assert enriched[1]["area_sqm"] == 37.0
    assert enriched[1]["rooms"] == 2.0


def test_given_permanent_http_error_when_fetching_then_request_is_not_retried() -> None:
    # Given
    attempted_urls: list[str] = []

    class _FakeClient:
        def get(self, url: str, *, timeout: float) -> CurlResponse:
            attempted_urls.append(url)
            raise _curl_http_error(410)

    # When
    try:
        enrich._fetch_html(
            "https://www.olx.pl/d/oferta/gone-CID3-ID410.html",
            _FakeClient(),
            timeout_sec=0.01,
        )
    except CurlHTTPError as exc:
        # Then
        assert exc.response is not None
        assert exc.response.status_code == 410
    else:
        raise AssertionError("Expected HTTP 410 to be raised")

    assert attempted_urls == ["https://www.olx.pl/d/oferta/gone-CID3-ID410.html"]


def test_given_detail_410_in_cli_when_running_then_job_does_not_fail_and_output_is_written(
    monkeypatch,
    tmp_path: Path,
) -> None:
    # Given
    input_path = tmp_path / "olx_rent_all.json"
    output_path = tmp_path / "olx_rent_all_enriched.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source": "olx",
                    "source_listing_id": "olx-410",
                    "source_url": "https://www.olx.pl/d/oferta/gone-CID3-ID410.html",
                    "title": "Gone",
                },
                {
                    "source": "olx",
                    "source_listing_id": "olx-ok",
                    "source_url": "https://www.olx.pl/d/oferta/ok-CID3-ID200.html",
                    "title": "OK",
                },
            ]
        ),
        encoding="utf-8",
    )

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        if "ID410" in url:
            raise _curl_http_error(410)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 41 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--pause-ms",
            "0",
            "--mode",
            "rent",
        ],
    )

    # When
    enrich.main()

    # Then
    enriched = json.loads(output_path.read_text(encoding="utf-8"))
    assert len(enriched) == 2
    assert enriched[0]["source_listing_id"] == "olx-410"
    assert "area_sqm" not in enriched[0]
    assert enriched[1]["source_listing_id"] == "olx-ok"
    assert enriched[1]["area_sqm"] == 41.0


def test_given_detail_403_in_cli_when_running_then_job_does_not_fail_and_output_is_written(
    monkeypatch,
    tmp_path: Path,
) -> None:
    # Given
    input_path = tmp_path / "olx_all.json"
    output_path = tmp_path / "olx_all_enriched.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source": "olx",
                    "source_listing_id": "olx-403",
                    "source_url": "https://www.olx.pl/d/oferta/blocked-CID3-ID403.html",
                    "title": "Blocked",
                },
                {
                    "source": "olx",
                    "source_listing_id": "olx-ok",
                    "source_url": "https://www.olx.pl/d/oferta/ok-CID3-ID200.html",
                    "title": "OK",
                },
            ]
        ),
        encoding="utf-8",
    )

    ok_html = """
    <html><body>
      <p data-nx-name="P3">Powierzchnia: 41 m²</p>
      <p data-nx-name="P3">Liczba pokoi: 2</p>
    </body></html>
    """

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        if "ID403" in url:
            request = httpx.Request("GET", url)
            response = httpx.Response(status_code=403, request=request)
            raise httpx.HTTPStatusError("forbidden", request=request, response=response)
        return ok_html

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--pause-ms",
            "0",
            "--mode",
            "rent",
        ],
    )

    # When
    enrich.main()

    # Then
    enriched = json.loads(output_path.read_text(encoding="utf-8"))
    assert len(enriched) == 2
    assert enriched[0]["source_listing_id"] == "olx-403"
    assert enriched[1]["source_listing_id"] == "olx-ok"
    assert enriched[1]["area_sqm"] == 41.0


def test_given_consecutive_403_wall_when_enriching_then_fail_fast_keeps_tail_rows_unchanged(
    monkeypatch,
) -> None:
    # Given
    listings = [
        {"source_listing_id": "id1", "source_url": "https://www.olx.pl/d/oferta/1.html"},
        {"source_listing_id": "id2", "source_url": "https://www.olx.pl/d/oferta/2.html"},
        {"source_listing_id": "id3", "source_url": "https://www.olx.pl/d/oferta/3.html"},
        {"source_listing_id": "id4", "source_url": "https://www.olx.pl/d/oferta/4.html"},
    ]
    calls: list[str] = []

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        calls.append(url)
        request = httpx.Request("GET", url)
        response = httpx.Response(status_code=403, request=request)
        raise httpx.HTTPStatusError("forbidden", request=request, response=response)

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    # When
    enriched = enrich.enrich_listings(
        listings,
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
        max_consecutive_403=2,
    )

    # Then
    assert len(calls) == 2
    assert len(enriched) == 4
    assert [row["source_listing_id"] for row in enriched] == ["id1", "id2", "id3", "id4"]


def test_given_save_html_dir_and_empty_url_and_sale_mode_when_enriching(
    monkeypatch, tmp_path: Path
) -> None:
    # Given
    listings = [
        {"source_listing_id": "id1", "source_url": ""},
        {
            "source_listing_id": "id2",
            "source_url": "https://www.olx.pl/d/oferta/mieszkania/sprzedaz/2.html",
        },
        {"source_listing_id": "", "source_url": "https://www.olx.pl/d/oferta/3.html"},
        {
            "source_listing_id": "id4",
            "source_url": "https://www.olx.pl/d/oferta/4.html",
            "mode": "rent",
        },
    ]

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        if "3.html" in url:
            request = httpx.Request("GET", url)
            response = httpx.Response(status_code=404, request=request)
            raise httpx.HTTPStatusError("not found", request=request, response=response)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 10 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    # When
    enriched = enrich.enrich_listings(
        listings,
        save_html_dir=tmp_path,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="unknown_mode",
    )

    # Then
    assert len(enriched) == 4
    assert enriched[0]["source_url"] == ""
    assert enriched[1]["mode"] == "sale"
    assert enriched[1]["area_sqm"] == 10.0
    assert enriched[2]["source_listing_id"] == ""
    assert enriched[3]["mode"] == "rent"

    saved_files = list(tmp_path.glob("*.html"))
    assert len(saved_files) == 2


def test_given_only_new_when_listing_already_known_then_fetch_is_skipped(monkeypatch) -> None:
    # Given
    listings = [
        {
            "source_listing_id": "known-1",
            "source_url": "https://www.olx.pl/d/oferta/known-1.html",
            "title": "Known flat",
        },
        {
            "source_listing_id": "new-2",
            "source_url": "https://www.olx.pl/d/oferta/new-2.html",
            "title": "Brand new flat",
        },
    ]

    fetched_urls = []

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        fetched_urls.append(url)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 65 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    # When
    enriched = enrich.enrich_listings(
        listings,
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
        existing_ids={"known-1"},
    )

    # Then
    assert len(enriched) == 2
    assert fetched_urls == ["https://www.olx.pl/d/oferta/new-2.html"]
    # known-1 was skipped and kept unchanged
    assert "area_sqm" not in enriched[0]
    # new-2 was fetched and enriched
    assert enriched[1]["area_sqm"] == 65.0


def test_fetch_existing_listing_ids_from_duckdb(tmp_path: Path) -> None:
    import duckdb

    db_path = str(tmp_path / "test.duckdb")
    con = duckdb.connect(db_path)
    con.execute("CREATE SCHEMA silver;")
    con.execute("CREATE TABLE silver.listing_identity (source VARCHAR, source_listing_id VARCHAR);")
    con.execute("INSERT INTO silver.listing_identity VALUES ('olx', 'id-100'), ('olx', 'id-200');")
    con.execute("CREATE SCHEMA bronze;")
    con.execute("CREATE TABLE bronze.rent_bronze (source VARCHAR, source_listing_id VARCHAR);")
    con.execute("INSERT INTO bronze.rent_bronze VALUES ('olx', 'id-300');")
    con.close()

    ids = enrich.fetch_existing_listing_ids(database=db_path)
    assert ids == {"id-100", "id-200", "id-300"}


def test_given_unreachable_database_when_fetching_existing_ids_then_error_is_raised() -> None:
    # A silent empty set here would turn --only-new into a full re-crawl.
    with pytest.raises(enrich.EnrichmentDatabaseError):
        enrich.fetch_existing_listing_ids(database="/non/existent/path.duckdb")


def test_enrich_cli_with_only_new_flag(monkeypatch, tmp_path: Path) -> None:
    input_path = tmp_path / "input.json"
    output_path = tmp_path / "output.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source_listing_id": "old-1",
                    "source_url": "https://www.olx.pl/d/oferta/old-1.html",
                },
                {
                    "source_listing_id": "new-2",
                    "source_url": "https://www.olx.pl/d/oferta/new-2.html",
                },
            ]
        ),
        encoding="utf-8",
    )

    def _fake_fetch_existing(*args, **kwargs) -> set[str]:
        return {"old-1"}

    def _fake_fetch(url: str, *_args, **_kwargs) -> str:
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 50 m²</p></body></html>"

    monkeypatch.setattr(enrich, "fetch_existing_listing_ids", _fake_fetch_existing)
    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch)
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--only-new",
            "--pause-ms",
            "0",
        ],
    )

    enrich.main()

    res = json.loads(output_path.read_text(encoding="utf-8"))
    assert len(res) == 2
    assert "area_sqm" not in res[0]
    assert res[1]["area_sqm"] == 50.0


def test_given_offsite_url_when_enriching_then_no_request_is_made(monkeypatch) -> None:
    # Given: OLX search pages can contain cross-site promo cards (e.g. Otodom).
    listings = [
        {
            "source_listing_id": "otodom-1",
            "source_url": "https://www.otodom.pl/oferta/room-ID4E54V",
        },
        {
            "source_listing_id": "olx-1",
            "source_url": "https://www.olx.pl/d/oferta/ok-ID1.html",
        },
    ]
    fetched: list[str] = []

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        fetched.append(url)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 30 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    # When
    enriched = enrich.enrich_listings(
        listings,
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
        workers=2,
    )

    # Then
    assert fetched == ["https://www.olx.pl/d/oferta/ok-ID1.html"]
    assert len(enriched) == 2
    assert "area_sqm" not in enriched[0]
    assert enriched[1]["area_sqm"] == 30.0


def test_given_multiple_workers_when_enriching_then_input_order_is_preserved(
    monkeypatch,
) -> None:
    # Given: later listings respond faster, so completion order != input order.
    listings = [
        {
            "source_listing_id": f"id{index}",
            "source_url": f"https://www.olx.pl/d/oferta/{index}.html",
        }
        for index in range(12)
    ]

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        index = int(url.rsplit("/", 1)[-1].split(".")[0])
        time.sleep(0.005 * (12 - index))
        return f"<html><body><p data-nx-name='P3'>Powierzchnia: {index + 10} m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    # When
    enriched = enrich.enrich_listings(
        listings,
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
        workers=6,
    )

    # Then
    assert [row["source_listing_id"] for row in enriched] == [f"id{index}" for index in range(12)]
    assert [row["area_sqm"] for row in enriched] == [float(index + 10) for index in range(12)]


def test_given_pause_ms_when_enriching_then_rate_limit_is_global_across_workers(
    monkeypatch,
) -> None:
    # Given: 4 listings, 4 workers, but one shared 120ms request interval.
    listings = [
        {
            "source_listing_id": f"id{index}",
            "source_url": f"https://www.olx.pl/d/oferta/{index}.html",
        }
        for index in range(4)
    ]

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 10 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    # When
    started = time.monotonic()
    enriched = enrich.enrich_listings(
        listings,
        save_html_dir=None,
        pause_ms=120,
        timeout_sec=5.0,
        default_mode="rent",
        workers=4,
    )
    elapsed = time.monotonic() - started

    # Then: 4 requests need at least 3 intervals of 120ms.
    assert len(enriched) == 4
    assert elapsed >= 0.30


def test_given_same_input_and_output_path_when_enriching_then_file_is_replaced_atomically(
    monkeypatch,
    tmp_path: Path,
) -> None:
    # Given: the daily Makefile target rewrites its own input file in place.
    path = tmp_path / "olx_rent_all.json"
    path.write_text(
        json.dumps(
            [
                {
                    "source_listing_id": "olx-1",
                    "source_url": "https://www.olx.pl/d/oferta/one-ID1.html",
                }
            ]
        ),
        encoding="utf-8",
    )

    def _fake_fetch_html(*_args, **_kwargs) -> str:
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 42 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(path),
            "--output",
            str(path),
            "--mode",
            "rent",
            "--pause-ms",
            "0",
        ],
    )

    # When
    enrich.main()

    # Then
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert rows[0]["area_sqm"] == 42.0
    assert list(tmp_path.iterdir()) == [path]


def test_given_unreachable_database_when_running_only_new_then_job_exits_nonzero(
    monkeypatch,
    tmp_path: Path,
) -> None:
    # Given
    input_path = tmp_path / "olx_rent_all.json"
    input_path.write_text(
        json.dumps([{"source_listing_id": "olx-1", "source_url": "https://www.olx.pl/x"}]),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(tmp_path / "out.json"),
            "--only-new",
            "--database",
            "/non/existent/path.duckdb",
        ],
    )

    # When / Then
    with pytest.raises(SystemExit) as excinfo:
        enrich.main()
    assert excinfo.value.code == 2
    assert not (tmp_path / "out.json").exists()


def test_given_detail_page_with_prerendered_state_when_parsing_then_all_new_fields_extracted() -> (
    None
):
    # Given: OLX detail page using the `ad.ad` prerendered state shape plus P3 params.
    state_dict = {
        "ad": {
            "ad": {
                "id": 998877,
                "isBusiness": True,
                "location": {
                    "cityName": "Kraków",
                    "districtName": "Krowodrza",
                    "pathName": "Małopolskie, Kraków, Krowodrza",
                },
                "map": {
                    "lat": 50.0734,
                    "lon": 19.9142,
                },
            }
        }
    }
    state_json = json.dumps(json.dumps(state_dict))
    raw_html = f"""
    <html><body>
      <script type="application/ld+json">
        {{
          "@type": "Product",
          "name": "Komfortowe mieszkanie z windą",
          "description": "Przestronne 3 pokoje. Czynsz administracyjny: 650 zł."
        }}
      </script>
      <p data-nx-name="P3">Osoba prywatna</p>
      <p data-nx-name="P3">Powierzchnia: 64,50 m²</p>
      <p data-nx-name="P3">Liczba pokoi: 3</p>
      <p data-nx-name="P3">Poziom: 4</p>
      <p data-nx-name="P3">Czynsz (dodatkowo): 650 zł</p>
      <p data-nx-name="P3">Rodzaj zabudowy: Apartamentowiec</p>
      <p data-nx-name="P3">Rynek: Pierwotny</p>
      <p data-nx-name="P3">Umeblowane: Tak</p>
      <p data-nx-name="P3">Winda: Tak</p>
      <p data-nx-name="P3">Zwierzęta: Nie</p>
      <p data-nx-name="P3">Parking: w garażu podziemnym</p>
      <a data-testid="user-profile-link" href="/oferty/uzytkownik/biuro123/"></a>
      <h4 data-testid="user-profile-user-name">Kraków Biuro Nieruchomości</h4>
      <script>
        window.__PRERENDERED_STATE__ = {state_json};
      </script>
    </body></html>
    """

    # When
    details = parse_detail_page(raw_html)

    # Then
    assert details["latitude"] == 50.0734
    assert details["longitude"] == 19.9142
    assert details["city"] == "Kraków"
    assert details["municipality"] == "Kraków"
    assert details["district"] == "Krowodrza"
    assert details["location_approx"] == "Małopolskie, Kraków, Krowodrza"
    assert details["area_sqm"] == 64.5
    assert details["rooms"] == 3.0
    assert details["floor"] == "4"
    assert details["rent_additional"] == 650.0
    assert details["rent_additional_currency"] == "PLN"
    assert details["building_type"] == "Apartamentowiec"
    assert details["market_type"] == "Pierwotny"
    assert details["furnished"] is True
    assert details["elevator"] is True
    assert details["pets_allowed"] is False
    assert details["parking"] is True
    assert details["seller_segment"] == "professional"
    assert details["seller_type"] == "agency"
    assert details["seller_name"] == "Kraków Biuro Nieruchomości"
    assert details["seller_profile_url"] == "https://www.olx.pl/oferty/uzytkownik/biuro123/"


def test_given_detail_with_isbusiness_false_and_ads_fallback_then_private_and_geo() -> None:
    # Given: detail page variant reusing `listing.listing.ads[0]` with `isBusiness: False`
    # and missing `districtName` (falls back to `pathName`).
    state_dict = {
        "ad": {"ad": {}},
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": 112233,
                        "isBusiness": False,
                        "location": {
                            "cityName": "Kraków",
                            "pathName": "Małopolskie, Kraków, Podgórze",
                        },
                        "map": {
                            "lat": "50.0441",
                            "lon": "19.9533",
                        },
                    }
                ]
            }
        },
    }
    state_json = json.dumps(json.dumps(state_dict))
    raw_html = f"""
    <html><body>
      <p data-nx-name="P3">Firma</p>
      <p data-nx-name="P3">Winda: Nie</p>
      <p data-nx-name="P3">Zwierzęta: Tak</p>
      <p data-nx-name="P3">Parking: brak</p>
      <h4 data-testid="user-profile-user-name">Anna Nowak</h4>
      <script>
        window.__PRERENDERED_STATE__ = {state_json};
      </script>
    </body></html>
    """

    # When
    details = parse_detail_page(raw_html)

    # Then
    assert details["latitude"] == 50.0441
    assert details["longitude"] == 19.9533
    assert details["city"] == "Kraków"
    assert details["municipality"] == "Kraków"
    assert details["district"] == "Podgórze"
    assert details["location_approx"] == "Małopolskie, Kraków, Podgórze"
    assert details["elevator"] is False
    assert details["pets_allowed"] is True
    assert details["parking"] is False
    assert details["seller_segment"] == "private"
    assert details["seller_type"] == "private"


def test_given_duckdb_when_recording_ok_and_403_then_only_new_skips_ok_and_retries_403(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import duckdb

    db_path = str(tmp_path / "details.duckdb")
    listings = [
        {
            "source": "olx",
            "source_listing_id": "olx-ok-1",
            "source_url": "https://www.olx.pl/d/oferta/ok-ID1.html",
        },
        {
            "source": "olx",
            "source_listing_id": "olx-retry-2",
            "source_url": "https://www.olx.pl/d/oferta/retry-ID2.html",
        },
    ]

    # Run 1: olx-ok-1 succeeds, olx-retry-2 gets HTTP 403.
    def _run1_fetch(url: str, *_args, **_kwargs) -> str:
        if "ID2" in url:
            raise _curl_http_error(403)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 48 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _run1_fetch)
    run1_enriched = enrich.enrich_listings(
        listings,
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
        database=db_path,
    )
    assert run1_enriched[0]["area_sqm"] == 48.0
    assert "area_sqm" not in run1_enriched[1]

    con = duckdb.connect(db_path)
    rows = con.execute(
        """
        SELECT source_listing_id, mode, detail_json IS NOT NULL, fetch_status, fetched_at
        FROM bronze.listing_details
        ORDER BY source_listing_id, fetched_at
        """
    ).fetchall()
    con.close()
    assert len(rows) == 2
    assert rows[0][:4] == ("olx-ok-1", "rent", True, "ok")
    assert rows[1][:4] == ("olx-retry-2", "rent", False, "http_403")

    # Between runs (even within the same second): ok is known, http_403 is retried.
    existing_after_run1 = enrich.fetch_existing_listing_ids(database=db_path)
    assert existing_after_run1 == {"olx-ok-1"}

    # Run 2: olx-ok-1 skipped, olx-retry-2 retried and succeeds (no PK collision!).
    run2_urls: list[str] = []

    def _run2_fetch(url: str, *_args, **_kwargs) -> str:
        run2_urls.append(url)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 55 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _run2_fetch)
    run2_enriched = enrich.enrich_listings(
        listings,
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
        existing_ids=existing_after_run1,
        database=db_path,
    )
    assert run2_urls == ["https://www.olx.pl/d/oferta/retry-ID2.html"]
    assert "area_sqm" not in run2_enriched[0]
    assert run2_enriched[1]["area_sqm"] == 55.0

    # Run 3: now both listings have fetch_status='ok' and are skipped.
    existing_after_run2 = enrich.fetch_existing_listing_ids(database=db_path)
    assert existing_after_run2 == {"olx-ok-1", "olx-retry-2"}

    con = duckdb.connect(db_path)
    history = con.execute(
        """
        SELECT source_listing_id, fetch_status
        FROM bronze.listing_details
        ORDER BY fetched_at
        """
    ).fetchall()
    con.close()
    assert history == [
        ("olx-ok-1", "ok"),
        ("olx-retry-2", "http_403"),
        ("olx-retry-2", "ok"),
    ]


def test_given_cli_without_database_when_running_then_my_db_is_not_touched(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)

    input_path = tmp_path / "input.json"
    output_path = tmp_path / "output.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source_listing_id": "olx-1",
                    "source_url": "https://www.olx.pl/d/oferta/flat-ID1.html",
                }
            ]
        ),
        encoding="utf-8",
    )

    recorded_calls: list[object] = []
    monkeypatch.setattr(
        enrich,
        "record_detail_fetches",
        lambda *args, **kwargs: recorded_calls.append((args, kwargs)),
    )
    monkeypatch.setattr(
        enrich,
        "_fetch_html",
        lambda *_args, **_kwargs: (
            "<html><body><p data-nx-name='P3'>Powierzchnia: 40 m²</p></body></html>"
        ),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--mode",
            "rent",
            "--pause-ms",
            "0",
        ],
    )

    enrich.main()

    assert recorded_calls == []
    assert not (tmp_path / "my_db").exists()


def test_given_cli_with_only_new_and_database_when_running_twice_then_persists_and_skips(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import duckdb

    db_path = tmp_path / "cli_details.duckdb"
    input_path = tmp_path / "input.json"
    output_path = tmp_path / "output.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source_listing_id": "olx-1",
                    "source_url": "https://www.olx.pl/d/oferta/one-ID1.html",
                },
                {
                    "source_listing_id": "olx-2",
                    "source_url": "https://www.olx.pl/d/oferta/two-ID2.html",
                },
            ]
        ),
        encoding="utf-8",
    )

    calls: list[str] = []

    def _fake_fetch_pass1(url: str, *_args, **_kwargs) -> str:
        calls.append(url)
        if "ID2" in url:
            raise _curl_http_error(403)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 31 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_pass1)
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--mode",
            "sale",
            "--only-new",
            "--pause-ms",
            "0",
            "--database",
            str(db_path),
        ],
    )
    enrich.main()
    assert len(calls) == 2

    calls.clear()

    def _fake_fetch_pass2(url: str, *_args, **_kwargs) -> str:
        calls.append(url)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 72 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_pass2)
    enrich.main()
    assert calls == ["https://www.olx.pl/d/oferta/two-ID2.html"]

    con = duckdb.connect(str(db_path))
    ok_ids = {
        row[0]
        for row in con.execute(
            "SELECT source_listing_id FROM bronze.listing_details WHERE fetch_status = 'ok'"
        ).fetchall()
    }
    con.close()
    assert ok_ids == {"olx-1", "olx-2"}


def test_given_record_detail_fetches_with_path_when_querying_existing_ids_then_only_ok_returned(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "direct_records.duckdb"
    enrich.record_detail_fetches(
        [
            {
                "source": "olx",
                "source_listing_id": "olx-10",
                "mode": "rent",
                "detail_json": {"area_sqm": 42.0},
                "fetched_at": "2026-11-29 12:00:00.000001",
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-11",
                "mode": "rent",
                "detail_json": None,
                "fetched_at": "2026-11-29 12:00:00.000002",
                "fetch_status": "http_403",
            },
        ],
        database=db_path,
    )

    assert enrich.fetch_existing_listing_ids(database=db_path) == {"olx-10"}


def test_given_cli_only_new_without_database_then_lookup_defaults_to_my_db_and_skips_recording(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    input_path = tmp_path / "input.json"
    output_path = tmp_path / "output.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source_listing_id": "olx-1",
                    "source_url": "https://www.olx.pl/d/oferta/flat-ID1.html",
                }
            ]
        ),
        encoding="utf-8",
    )

    lookup_dbs: list[object] = []
    recorded_calls: list[object] = []

    def _fake_lookup(*, database: object = "my_db", token: object = None) -> set[str]:
        lookup_dbs.append(database)
        return set()

    monkeypatch.setattr(enrich, "fetch_existing_listing_ids", _fake_lookup)
    monkeypatch.setattr(
        enrich,
        "record_detail_fetches",
        lambda *args, **kwargs: recorded_calls.append((args, kwargs)),
    )
    monkeypatch.setattr(
        enrich,
        "_fetch_html",
        lambda *_args, **_kwargs: (
            "<html><body><p data-nx-name='P3'>Powierzchnia: 40 m²</p></body></html>"
        ),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--only-new",
            "--pause-ms",
            "0",
        ],
    )

    enrich.main()

    assert lookup_dbs == ["my_db"]
    assert recorded_calls == []
    assert not (tmp_path / "my_db").exists()


def test_given_stale_days_when_fetching_existing_ids_then_stale_ok_rows_are_requeued(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "stale_details.duckdb"
    now = datetime.now(UTC)

    def _ts(days_ago: int) -> str:
        return (now - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S.%f")

    enrich.record_detail_fetches(
        [
            {
                "source": "olx",
                "source_listing_id": "olx-recent",
                "mode": "rent",
                "detail_json": {"area_sqm": 40.0},
                "fetched_at": _ts(2),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-stale",
                "mode": "rent",
                "detail_json": {"area_sqm": 45.0},
                "fetched_at": _ts(20),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-re-enriched",
                "mode": "rent",
                "detail_json": {"area_sqm": 50.0},
                "fetched_at": _ts(20),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-re-enriched",
                "mode": "rent",
                "detail_json": {"area_sqm": 51.0},
                "fetched_at": _ts(1),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-stale-then-403",
                "mode": "rent",
                "detail_json": {"area_sqm": 52.0},
                "fetched_at": _ts(20),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-stale-then-403",
                "mode": "rent",
                "detail_json": None,
                "fetched_at": _ts(1),
                "fetch_status": "http_403",
            },
            {
                "source": "otodom",
                "source_listing_id": "otodom-1",
                "mode": "rent",
                "detail_json": {"area_sqm": 60.0},
                "fetched_at": _ts(1),
                "fetch_status": "ok",
            },
        ],
        database=db_path,
    )

    assert enrich.fetch_existing_listing_ids(database=db_path, stale_days=14) == {
        "olx-recent",
        "olx-re-enriched",
    }
    assert enrich.fetch_existing_listing_ids(database=db_path, stale_days=None) == {
        "olx-recent",
        "olx-stale",
        "olx-re-enriched",
        "olx-stale-then-403",
    }
    assert enrich.fetch_existing_listing_ids(database=db_path, stale_days=0) == {
        "olx-recent",
        "olx-stale",
        "olx-re-enriched",
        "olx-stale-then-403",
    }


def _insert_bronze_listing(
    con: object,
    *,
    table: str,
    source: str,
    listing_id: str,
    source_url: str,
    mode: str,
    snapshot_date: str,
    ingested_at: str | None = None,
    payload_hash: str = "h1",
) -> None:
    con.execute(  # type: ignore[attr-defined]
        f"""
        INSERT INTO bronze.{table} (
            source, source_listing_id, source_url, mode,
            snapshot_date, layer, ingested_at, payload_hash, raw_json
        )
        VALUES (?, ?, ?, ?, ?, 'bronze', ?, ?, '{{}}'::JSON)
        """,
        [
            source,
            listing_id,
            source_url,
            mode,
            snapshot_date,
            ingested_at or f"{snapshot_date} 10:00:00",
            payload_hash,
        ],
    )


def test_fetch_active_listings_from_db_uses_silver_identity_and_latest_source_url(
    tmp_path: Path,
) -> None:
    import duckdb
    from domus_dweller.sinks.motherduck_bootstrap import bootstrap_motherduck

    db_path = str(tmp_path / "active_silver.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    con.execute("CREATE SCHEMA silver;")
    con.execute(
        """
        CREATE TABLE silver.listing_identity (
            source VARCHAR,
            source_listing_id VARCHAR,
            mode VARCHAR,
            is_active BOOLEAN
        );
        """
    )
    con.execute(
        """
        INSERT INTO silver.listing_identity VALUES
            ('olx', 'rent-active', 'rent', TRUE),
            ('olx', 'rent-yesterday', 'rent', TRUE),
            ('olx', 'rent-delisted', 'rent', FALSE),
            ('olx', 'sale-active', 'sale', TRUE),
            ('otodom', 'otodom-active', 'rent', TRUE);
        """
    )
    for table, source, listing_id, url, row_mode, snap_date, h in [
        (
            "rent_bronze",
            "olx",
            "rent-active",
            "https://www.olx.pl/d/oferta/old-ID1.html",
            "rent",
            "2026-11-20",
            "h1",
        ),
        (
            "rent_bronze",
            "olx",
            "rent-active",
            "https://www.olx.pl/d/oferta/new-ID1.html",
            "rent",
            "2026-11-25",
            "h2",
        ),
        (
            "rent_bronze",
            "olx",
            "rent-yesterday",
            "https://www.olx.pl/d/oferta/yest-ID2.html",
            "rent",
            "2026-11-24",
            "h3",
        ),
        (
            "rent_bronze",
            "olx",
            "rent-delisted",
            "https://www.olx.pl/d/oferta/delisted-ID3.html",
            "rent",
            "2026-11-10",
            "h4",
        ),
        (
            "rent_bronze",
            "otodom",
            "otodom-active",
            "https://www.otodom.pl/oferta/1.html",
            "rent",
            "2026-11-25",
            "h5",
        ),
        (
            "sale_bronze",
            "olx",
            "sale-active",
            "https://www.olx.pl/d/oferta/sale-ID4.html",
            "sale",
            "2026-11-25",
            "h6",
        ),
    ]:
        _insert_bronze_listing(
            con,
            table=table,
            source=source,
            listing_id=listing_id,
            source_url=url,
            mode=row_mode,
            snapshot_date=snap_date,
            payload_hash=h,
        )
    con.close()

    rent_rows = enrich.fetch_active_listings_from_db(mode="rent", database=db_path)
    assert rent_rows == [
        {
            "source": "olx",
            "source_listing_id": "rent-active",
            "source_url": "https://www.olx.pl/d/oferta/new-ID1.html",
            "mode": "rent",
        },
        {
            "source": "olx",
            "source_listing_id": "rent-yesterday",
            "source_url": "https://www.olx.pl/d/oferta/yest-ID2.html",
            "mode": "rent",
        },
    ]

    sale_rows = enrich.fetch_active_listings_from_db(mode="sale", database=db_path)
    assert sale_rows == [
        {
            "source": "olx",
            "source_listing_id": "sale-active",
            "source_url": "https://www.olx.pl/d/oferta/sale-ID4.html",
            "mode": "sale",
        }
    ]

    both_rows = enrich.fetch_active_listings_from_db(mode=None, database=db_path)
    assert {row["source_listing_id"] for row in both_rows} == {
        "rent-active",
        "rent-yesterday",
        "sale-active",
    }
    assert enrich.fetch_active_listings_from_db(mode="auto", database=db_path) == both_rows


def test_fetch_active_listings_from_db_falls_back_to_latest_bronze_when_silver_missing(
    tmp_path: Path,
) -> None:
    import duckdb
    from domus_dweller.sinks.motherduck_bootstrap import bootstrap_motherduck

    db_path = str(tmp_path / "bronze_only.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    for table, source, listing_id, url, row_mode, snap_date, h in [
        (
            "rent_bronze",
            "olx",
            "rent-old",
            "https://www.olx.pl/d/oferta/old-ID1.html",
            "rent",
            "2026-11-20",
            "h1",
        ),
        (
            "rent_bronze",
            "olx",
            "rent-new",
            "https://www.olx.pl/d/oferta/new-ID2.html",
            "rent",
            "2026-11-28",
            "h2",
        ),
        (
            "rent_bronze",
            "otodom",
            "otodom-new",
            "https://www.otodom.pl/oferta/new.html",
            "rent",
            "2026-11-28",
            "h3",
        ),
        (
            "sale_bronze",
            "olx",
            "sale-new",
            "https://www.olx.pl/d/oferta/sale-ID3.html",
            "sale",
            "2026-11-27",
            "h4",
        ),
    ]:
        _insert_bronze_listing(
            con,
            table=table,
            source=source,
            listing_id=listing_id,
            source_url=url,
            mode=row_mode,
            snapshot_date=snap_date,
            payload_hash=h,
        )
    con.close()

    assert enrich.fetch_active_listings_from_db(mode="rent", database=db_path) == [
        {
            "source": "olx",
            "source_listing_id": "rent-new",
            "source_url": "https://www.olx.pl/d/oferta/new-ID2.html",
            "mode": "rent",
        }
    ]
    assert {
        row["source_listing_id"]
        for row in enrich.fetch_active_listings_from_db(mode=None, database=db_path)
    } == {"rent-new", "sale-new"}


def test_given_unreachable_database_when_fetching_active_listings_then_error_is_raised() -> None:
    with pytest.raises(enrich.EnrichmentDatabaseError):
        enrich.fetch_active_listings_from_db(database="/non/existent/path.duckdb")


def test_given_from_db_cli_with_stale_days_enriches_active_missing_and_stale(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import duckdb
    from domus_dweller.sinks.motherduck_bootstrap import bootstrap_motherduck

    db_path = str(tmp_path / "cli_from_db.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    now = datetime.now(UTC)

    def _ts(days_ago: int) -> str:
        return (now - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S.%f")

    con = duckdb.connect(db_path)
    con.execute("CREATE SCHEMA silver;")
    con.execute(
        """
        CREATE TABLE silver.listing_identity (
            source VARCHAR,
            source_listing_id VARCHAR,
            mode VARCHAR,
            is_active BOOLEAN
        );
        """
    )
    con.execute(
        """
        INSERT INTO silver.listing_identity VALUES
            ('olx', 'rent-fresh', 'rent', TRUE),
            ('olx', 'rent-stale', 'rent', TRUE),
            ('olx', 'rent-missing', 'rent', TRUE),
            ('olx', 'rent-delisted', 'rent', FALSE),
            ('olx', 'sale-missing', 'sale', TRUE);
        """
    )
    for table, listing_id, url, row_mode, snap_date, h in [
        (
            "rent_bronze",
            "rent-fresh",
            "https://www.olx.pl/d/oferta/fresh-ID1.html",
            "rent",
            "2026-11-28",
            "h1",
        ),
        (
            "rent_bronze",
            "rent-stale",
            "https://www.olx.pl/d/oferta/stale-ID2.html",
            "rent",
            "2026-11-28",
            "h2",
        ),
        (
            "rent_bronze",
            "rent-missing",
            "https://www.olx.pl/d/oferta/missing-ID3.html",
            "rent",
            "2026-11-28",
            "h3",
        ),
        (
            "rent_bronze",
            "rent-delisted",
            "https://www.olx.pl/d/oferta/delisted-ID4.html",
            "rent",
            "2026-11-10",
            "h4",
        ),
        (
            "sale_bronze",
            "sale-missing",
            "https://www.olx.pl/d/oferta/sale-ID5.html",
            "sale",
            "2026-11-28",
            "h5",
        ),
    ]:
        _insert_bronze_listing(
            con,
            table=table,
            source="olx",
            listing_id=listing_id,
            source_url=url,
            mode=row_mode,
            snapshot_date=snap_date,
            payload_hash=h,
        )
    con.close()

    enrich.record_detail_fetches(
        [
            {
                "source": "olx",
                "source_listing_id": "rent-fresh",
                "mode": "rent",
                "detail_json": {"area_sqm": 35.0},
                "fetched_at": _ts(2),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "rent-stale",
                "mode": "rent",
                "detail_json": {"area_sqm": 40.0},
                "fetched_at": _ts(20),
                "fetch_status": "ok",
            },
        ],
        database=db_path,
    )

    fetched_urls: list[str] = []

    def _fake_fetch(url: str, *_args, **_kwargs) -> str:
        fetched_urls.append(url)
        area = "61" if "ID2" in url else "72"
        return f"<html><body><p data-nx-name='P3'>Powierzchnia: {area} m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch)
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--from-db",
            "--mode",
            "rent",
            "--only-new",
            "--stale-days",
            "14",
            "--pause-ms",
            "0",
            "--database",
            db_path,
        ],
    )

    parsed = enrich._build_args()
    assert parsed.max_consecutive_403 == 8

    # Pass 1: fetches stale + missing rent listings, skips fresh/delisted/sale.
    enrich.main()
    assert sorted(fetched_urls) == [
        "https://www.olx.pl/d/oferta/missing-ID3.html",
        "https://www.olx.pl/d/oferta/stale-ID2.html",
    ]

    con = duckdb.connect(db_path)
    recorded = con.execute(
        """
        SELECT source_listing_id, mode, fetch_status, TRY_CAST(detail_json->>'area_sqm' AS DOUBLE)
        FROM bronze.listing_details
        ORDER BY source_listing_id, fetched_at
        """
    ).fetchall()
    con.close()
    assert recorded == [
        ("rent-fresh", "rent", "ok", 35.0),
        ("rent-missing", "rent", "ok", 72.0),
        ("rent-stale", "rent", "ok", 40.0),
        ("rent-stale", "rent", "ok", 61.0),
    ]

    # Pass 2: now all active rent listings have fresh ok rows, so nothing is fetched.
    fetched_urls.clear()
    enrich.main()
    assert fetched_urls == []


def test_given_cli_missing_input_and_from_db_when_running_then_exits_nonzero(
    monkeypatch,
) -> None:
    monkeypatch.setattr("sys.argv", ["enrich_olx", "--mode", "rent"])
    with pytest.raises(SystemExit) as excinfo:
        enrich.main()
    assert excinfo.value.code == 2


def test_given_cli_input_without_output_when_running_then_exits_nonzero(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "sys.argv",
        ["enrich_olx", "--input", str(tmp_path / "in.json")],
    )
    with pytest.raises(SystemExit) as excinfo:
        enrich.main()
    assert excinfo.value.code == 2


def test_given_cli_both_input_and_from_db_when_running_then_exits_nonzero(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "sys.argv",
        ["enrich_olx", "--from-db", "--input", str(tmp_path / "in.json")],
    )
    with pytest.raises(SystemExit) as excinfo:
        enrich.main()
    assert excinfo.value.code == 2


def test_given_from_db_with_empty_db_when_running_then_returns_cleanly(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from domus_dweller.sinks.motherduck_bootstrap import bootstrap_motherduck

    db_path = str(tmp_path / "empty.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    monkeypatch.setattr(
        "sys.argv",
        ["enrich_olx", "--from-db", "--mode", "rent", "--database", db_path],
    )
    enrich.main()


def test_given_from_db_with_unreachable_database_when_running_cli_then_exits_2(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--from-db",
            "--mode",
            "rent",
            "--database",
            "/non/existent/path.duckdb",
        ],
    )
    with pytest.raises(SystemExit) as excinfo:
        enrich.main()
    assert excinfo.value.code == 2


def test_given_mid_run_fetch_error_when_enriching_then_completed_records_are_flushed_before_raising(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import duckdb

    db_path = str(tmp_path / "mid_run_flush.duckdb")
    listings = [
        {
            "source": "olx",
            "source_listing_id": "olx-1",
            "source_url": "https://www.olx.pl/d/oferta/one-ID1.html",
        },
        {
            "source": "olx",
            "source_listing_id": "olx-2",
            "source_url": "https://www.olx.pl/d/oferta/two-ID2.html",
        },
        {
            "source": "olx",
            "source_listing_id": "olx-3",
            "source_url": "https://www.olx.pl/d/oferta/three-ID3.html",
        },
        {
            "source": "olx",
            "source_listing_id": "olx-4",
            "source_url": "https://www.olx.pl/d/oferta/four-ID4.html",
        },
    ]

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        if "ID3" in url:
            raise RuntimeError("mid-run network failure")
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 45 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    with pytest.raises(RuntimeError, match="mid-run network failure"):
        enrich.enrich_listings(
            listings,
            save_html_dir=None,
            pause_ms=0,
            timeout_sec=5.0,
            default_mode="rent",
            workers=1,
            database=db_path,
        )

    con = duckdb.connect(db_path)
    persisted = con.execute(
        """
        SELECT source_listing_id, fetch_status
        FROM bronze.listing_details
        ORDER BY source_listing_id
        """
    ).fetchall()
    con.close()
    assert persisted == [("olx-1", "ok"), ("olx-2", "ok")]


def test_given_mid_run_fetch_error_and_db_flush_failure_when_enriching_then_fetch_error_not_masked(
    monkeypatch,
    tmp_path: Path,
) -> None:
    db_path = str(tmp_path / "mid_run_mask.duckdb")
    listings = [
        {
            "source": "olx",
            "source_listing_id": "olx-1",
            "source_url": "https://www.olx.pl/d/oferta/one-ID1.html",
        },
        {
            "source": "olx",
            "source_listing_id": "olx-2",
            "source_url": "https://www.olx.pl/d/oferta/two-ID2.html",
        },
    ]

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        if "ID2" in url:
            raise RuntimeError("primary fetch error")
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 45 m²</p></body></html>"

    def _failing_record(*_args, **_kwargs) -> None:
        raise RuntimeError("secondary db flush error")

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)
    monkeypatch.setattr(enrich, "record_detail_fetches", _failing_record)

    with pytest.raises(RuntimeError, match="primary fetch error"):
        enrich.enrich_listings(
            listings,
            save_html_dir=None,
            pause_ms=0,
            timeout_sec=5.0,
            default_mode="rent",
            workers=1,
            database=db_path,
            raise_on_db_error=True,
        )


def test_given_more_listings_than_batch_size_when_enriching_then_batches_flush_incrementally(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import duckdb

    db_path = str(tmp_path / "batch_flush.duckdb")
    monkeypatch.setattr(enrich, "DETAIL_FLUSH_BATCH_SIZE", 2)

    listings = [
        {
            "source": "olx",
            "source_listing_id": f"olx-{idx}",
            "source_url": f"https://www.olx.pl/d/oferta/item-ID{idx}.html",
        }
        for idx in range(5)
    ]

    first_flush_done = threading.Event()
    batch_sizes: list[int] = []
    real_record_detail_fetches = enrich.record_detail_fetches

    def _spy_record_detail_fetches(records: list[dict[str, object]], **kwargs) -> None:
        batch_sizes.append(len(records))
        real_record_detail_fetches(records, **kwargs)
        first_flush_done.set()

    def _fake_fetch_html(url: str, *_args, **_kwargs) -> str:
        if "ID2" in url:
            assert first_flush_done.wait(timeout=2.0)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 40 m²</p></body></html>"

    monkeypatch.setattr(enrich, "record_detail_fetches", _spy_record_detail_fetches)
    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch_html)

    enrich.enrich_listings(
        listings,
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
        workers=1,
        database=db_path,
    )

    assert len(batch_sizes) >= 2
    assert sum(batch_sizes) == 5
    assert batch_sizes[0] >= 2

    con = duckdb.connect(db_path)
    persisted_ids = {
        row[0]
        for row in con.execute(
            "SELECT source_listing_id FROM bronze.listing_details WHERE fetch_status = 'ok'"
        ).fetchall()
    }
    con.close()
    assert persisted_ids == {f"olx-{idx}" for idx in range(5)}


def test_given_db_write_failure_when_record_detail_fetches_then_raise_on_error_controls_raising(
    tmp_path: Path,
    capsys,
) -> None:
    import duckdb

    unreachable_db = tmp_path / "missing_dir" / "details.duckdb"
    sample_records = [
        {
            "source": "olx",
            "source_listing_id": "olx-1",
            "mode": "rent",
            "detail_json": {"area_sqm": 42.0},
            "fetched_at": "2026-11-29 12:00:00.000001",
            "fetch_status": "ok",
        }
    ]

    # Default best-effort mode warns and returns cleanly on connection error.
    enrich.record_detail_fetches(sample_records, database=unreachable_db)
    assert "[enrich] Warning:" in capsys.readouterr().out

    # Strict mode logs ERROR and re-raises on connection error.
    with pytest.raises(duckdb.Error):
        enrich.record_detail_fetches(sample_records, database=unreachable_db, raise_on_error=True)
    assert "[enrich] ERROR:" in capsys.readouterr().err

    # SQL/insert failure (duplicate PK inside the same batch).
    db_path = tmp_path / "constraint_fail.duckdb"
    duplicate_records = [sample_records[0], dict(sample_records[0])]

    enrich.record_detail_fetches(duplicate_records, database=db_path)
    assert "[enrich] Warning:" in capsys.readouterr().out

    with pytest.raises(duckdb.ConstraintException):
        enrich.record_detail_fetches(duplicate_records, database=db_path, raise_on_error=True)
    assert "[enrich] ERROR:" in capsys.readouterr().err


def test_given_from_db_cli_when_db_persistence_fails_then_exits_nonzero(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    import duckdb
    from domus_dweller.sinks.motherduck_bootstrap import bootstrap_motherduck

    db_path = str(tmp_path / "from_db_write_fail.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    con.execute("CREATE SCHEMA silver;")
    con.execute(
        """
        CREATE TABLE silver.listing_identity (
            source VARCHAR,
            source_listing_id VARCHAR,
            mode VARCHAR,
            is_active BOOLEAN
        );
        """
    )
    con.execute("INSERT INTO silver.listing_identity VALUES ('olx', 'olx-1', 'rent', TRUE);")
    _insert_bronze_listing(
        con,
        table="rent_bronze",
        source="olx",
        listing_id="olx-1",
        source_url="https://www.olx.pl/d/oferta/flat-ID1.html",
        mode="rent",
        snapshot_date="2026-11-28",
    )
    con.close()

    real_connect = enrich._connect_duckdb
    connect_calls = 0

    def _fail_on_write_connect(*, database=db_path, token=None):
        nonlocal connect_calls
        connect_calls += 1
        if connect_calls >= 2:
            raise RuntimeError("MotherDuck write unavailable")
        return real_connect(database=database, token=token)

    monkeypatch.setattr(enrich, "_connect_duckdb", _fail_on_write_connect)
    monkeypatch.setattr(
        enrich,
        "_fetch_html",
        lambda *_args, **_kwargs: (
            "<html><body><p data-nx-name='P3'>Powierzchnia: 40 m²</p></body></html>"
        ),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--from-db",
            "--mode",
            "rent",
            "--pause-ms",
            "0",
            "--database",
            db_path,
        ],
    )

    with pytest.raises(SystemExit) as excinfo:
        enrich.main()

    assert excinfo.value.code != 0
    assert "[enrich] ERROR:" in capsys.readouterr().err


def test_given_input_cli_when_db_persistence_fails_then_best_effort_still_writes_output(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    input_path = tmp_path / "input.json"
    output_path = tmp_path / "output.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source": "olx",
                    "source_listing_id": "olx-1",
                    "source_url": "https://www.olx.pl/d/oferta/flat-ID1.html",
                }
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        enrich,
        "_fetch_html",
        lambda *_args, **_kwargs: (
            "<html><body><p data-nx-name='P3'>Powierzchnia: 44 m²</p></body></html>"
        ),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--mode",
            "rent",
            "--pause-ms",
            "0",
            "--database",
            str(tmp_path / "missing_dir" / "details.duckdb"),
        ],
    )

    enrich.main()

    assert "[enrich] Warning:" in capsys.readouterr().out
    enriched = json.loads(output_path.read_text(encoding="utf-8"))
    assert len(enriched) == 1
    assert enriched[0]["area_sqm"] == 44.0


def test_fetch_existing_listing_ids_is_mode_scoped(monkeypatch, tmp_path: Path) -> None:
    import duckdb

    db_path = tmp_path / "mode_scoped_details.duckdb"
    now = datetime.now(UTC)

    def _ts(days_ago: int) -> str:
        return (now - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S.%f")

    enrich.record_detail_fetches(
        [
            {
                "source": "olx",
                "source_listing_id": "olx-shared",
                "mode": "rent",
                "detail_json": {"area_sqm": 42.0},
                "fetched_at": _ts(1),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-sale-only",
                "mode": "sale",
                "detail_json": {"area_sqm": 60.0},
                "fetched_at": _ts(1),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-legacy-null",
                "mode": None,
                "detail_json": {"area_sqm": 50.0},
                "fetched_at": _ts(1),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-stale-in-sale",
                "mode": "rent",
                "detail_json": {"area_sqm": 35.0},
                "fetched_at": _ts(1),
                "fetch_status": "ok",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-stale-in-sale",
                "mode": "sale",
                "detail_json": {"area_sqm": 35.0},
                "fetched_at": _ts(20),
                "fetch_status": "ok",
            },
        ],
        database=db_path,
    )

    assert enrich.fetch_existing_listing_ids(database=db_path, mode="rent") == {
        "olx-shared",
        "olx-legacy-null",
        "olx-stale-in-sale",
    }
    assert enrich.fetch_existing_listing_ids(database=db_path, mode="sale") == {
        "olx-sale-only",
        "olx-legacy-null",
        "olx-stale-in-sale",
    }
    assert enrich.fetch_existing_listing_ids(database=db_path, mode="sale", stale_days=14) == {
        "olx-sale-only",
        "olx-legacy-null",
    }
    assert enrich.fetch_existing_listing_ids(database=db_path, mode="rent", stale_days=14) == {
        "olx-shared",
        "olx-legacy-null",
        "olx-stale-in-sale",
    }
    assert enrich.fetch_existing_listing_ids(database=db_path) == {
        "olx-shared",
        "olx-sale-only",
        "olx-legacy-null",
        "olx-stale-in-sale",
    }

    # CLI with --mode sale --only-new must NOT skip olx-shared (only fetched under mode='rent').
    input_path = tmp_path / "sale_input.json"
    output_path = tmp_path / "sale_output.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "source": "olx",
                    "source_listing_id": "olx-shared",
                    "source_url": "https://www.olx.pl/d/oferta/shared-ID1.html",
                },
                {
                    "source": "olx",
                    "source_listing_id": "olx-sale-only",
                    "source_url": "https://www.olx.pl/d/oferta/sale-ID2.html",
                },
            ]
        ),
        encoding="utf-8",
    )

    fetched_urls: list[str] = []

    def _fake_fetch(url: str, *_args, **_kwargs) -> str:
        fetched_urls.append(url)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 43 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch)
    monkeypatch.setattr(
        "sys.argv",
        [
            "enrich_olx",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--mode",
            "sale",
            "--only-new",
            "--pause-ms",
            "0",
            "--database",
            str(db_path),
        ],
    )
    enrich.main()
    assert fetched_urls == ["https://www.olx.pl/d/oferta/shared-ID1.html"]

    # Fallback tables when bronze.listing_details is absent should also respect mode scoping.
    fallback_db = str(tmp_path / "fallback_mode_scoped.duckdb")
    con = duckdb.connect(fallback_db)
    con.execute("CREATE SCHEMA silver;")
    con.execute(
        "CREATE TABLE silver.listing_identity "
        "(source VARCHAR, source_listing_id VARCHAR, mode VARCHAR);"
    )
    con.execute(
        "INSERT INTO silver.listing_identity VALUES "
        "('olx', 'sil-rent', 'rent'), ('olx', 'sil-sale', 'sale');"
    )
    con.execute("CREATE SCHEMA bronze;")
    con.execute("CREATE TABLE bronze.rent_bronze (source VARCHAR, source_listing_id VARCHAR);")
    con.execute("CREATE TABLE bronze.sale_bronze (source VARCHAR, source_listing_id VARCHAR);")
    con.execute("INSERT INTO bronze.rent_bronze VALUES ('olx', 'br-rent');")
    con.execute("INSERT INTO bronze.sale_bronze VALUES ('olx', 'br-sale');")
    con.close()

    assert enrich.fetch_existing_listing_ids(database=fallback_db, mode="rent") == {
        "sil-rent",
        "br-rent",
    }
    assert enrich.fetch_existing_listing_ids(database=fallback_db, mode="sale") == {
        "sil-sale",
        "br-sale",
    }


def test_detail_description_landmarks_and_rent_phrases_have_no_false_positives() -> None:
    from domus_dweller.sources.olx.parser import _extract_additional_rent

    # Non-Kraków listing mentioning Kraków landmark in description must NOT get Stare Miasto
    non_krk_state = json.dumps(
        json.dumps(
            {
                "ad": {
                    "ad": {
                        "location": {
                            "cityName": "Wieliczka",
                            "districtName": None,
                            "pathName": "Małopolskie, Wieliczka",
                        }
                    }
                }
            }
        )
    )
    non_krk_html = f"""
    <html><body>
      <script type="application/ld+json">
        {{
          "@type": "Product",
          "name": "Ładne mieszkanie",
          "description": "15 minut do Starego Miasta i Kazimierza."
        }}
      </script>
      <script>window.__PRERENDERED_STATE__ = {non_krk_state};</script>
    </body></html>
    """
    non_krk = parse_detail_page(non_krk_html)
    assert non_krk["city"] == "Wieliczka"
    assert non_krk["district"] == "Wieliczka"

    # Sale listing mentioning "czynsz administracyjny wliczony ... 625 000 zł"
    assert _extract_additional_rent(
        detail_params={"rynek": "Wtórny"},
        evidence_text="Czynsz administracyjny: 650 zł",
    ) == (None, None)
    assert _extract_additional_rent(
        detail_params={},
        evidence_text="Czynsz administracyjny wliczony w cenę 625 000 zł",
    ) == (None, None)
    assert _extract_additional_rent(
        detail_params={},
        evidence_text="Czynsz administracyjny wynosi 88 520 zł",
    ) == (None, None)
    assert _extract_additional_rent(
        detail_params={},
        evidence_text="Czynsz administracyjny: 650,50 zł",
    ) == (650.5, "PLN")


def test_given_404_410_and_transient_http_errors_when_enriching_then_handled_gracefully(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import duckdb

    db_path = tmp_path / "transient_and_gone.duckdb"
    now = datetime.now(UTC)

    def _ts(days_ago: int) -> str:
        return (now - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S.%f")

    enrich.record_detail_fetches(
        [
            {
                "source": "olx",
                "source_listing_id": "olx-gone-404",
                "mode": "rent",
                "detail_json": None,
                "fetched_at": _ts(1),
                "fetch_status": "http_404",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-gone-410",
                "mode": "rent",
                "detail_json": None,
                "fetched_at": _ts(1),
                "fetch_status": "http_410",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-429",
                "mode": "rent",
                "detail_json": None,
                "fetched_at": _ts(1),
                "fetch_status": "http_429",
            },
            {
                "source": "olx",
                "source_listing_id": "olx-403",
                "mode": "rent",
                "detail_json": None,
                "fetched_at": _ts(1),
                "fetch_status": "http_403",
            },
        ],
        database=db_path,
    )
    assert enrich.fetch_existing_listing_ids(database=db_path, mode="rent", stale_days=14) == {
        "olx-gone-404",
        "olx-gone-410",
    }

    # Transient HTTP 429/503 must be recorded and skipped without aborting the batch.
    listings = [
        {
            "source": "olx",
            "source_listing_id": "olx-t1",
            "source_url": "https://www.olx.pl/d/oferta/t1-ID1.html",
        },
        {
            "source": "olx",
            "source_listing_id": "olx-t2",
            "source_url": "https://www.olx.pl/d/oferta/t2-ID2.html",
        },
        {
            "source": "olx",
            "source_listing_id": "olx-ok",
            "source_url": "https://www.olx.pl/d/oferta/ok-ID3.html",
        },
    ]

    def _fake_fetch(url: str, *_args, **_kwargs) -> str:
        if "ID1" in url:
            raise _curl_http_error(429)
        if "ID2" in url:
            raise _curl_http_error(503)
        return "<html><body><p data-nx-name='P3'>Powierzchnia: 48 m²</p></body></html>"

    monkeypatch.setattr(enrich, "_fetch_html", _fake_fetch)
    enriched = enrich.enrich_listings(
        listings,
        save_html_dir=None,
        pause_ms=0,
        timeout_sec=5.0,
        default_mode="rent",
        workers=1,
        database=db_path,
    )
    assert enriched[2]["area_sqm"] == 48.0

    con = duckdb.connect(str(db_path))
    statuses = dict(
        con.execute(
            """
            SELECT source_listing_id, fetch_status
            FROM bronze.listing_details
            WHERE source_listing_id IN ('olx-t1', 'olx-t2', 'olx-ok')
            """
        ).fetchall()
    )
    con.close()
    assert statuses == {"olx-t1": "http_429", "olx-t2": "http_503", "olx-ok": "ok"}

    # Merge must not overwrite known seller_type or non-generic district with unknown / "Kraków"
    merged = enrich._merge_listing_with_details(
        {"seller_segment": "private", "seller_type": "private", "district": "Krowodrza"},
        {"seller_segment": "unknown", "seller_type": "unknown", "district": "Kraków"},
        mode="rent",
    )
    assert merged["seller_segment"] == "private"
    assert merged["seller_type"] == "private"
    assert merged["district"] == "Krowodrza"
