import json

from domus_dweller.sources.olx.parser import (
    SearchPageMetadata,
    _extract_area_sqm,
    _extract_building_floors,
    _extract_floor_from_text,
    _extract_price_fields,
    _extract_price_per_sqm,
    _extract_rooms,
    _extract_rooms_from_text,
    _extract_yes_no,
    _seller_segment_from_text,
    extract_search_metadata_from_tree,
    parse_detail_page,
    parse_search_metadata,
    parse_search_results,
)
from selectolax.lexbor import LexborHTMLParser as HTMLParser


def test_given_olx_seller_labels_when_parsing_then_segments_are_normalized() -> None:
    # Given
    raw_html = """
    <section>
      <article data-cy="l-card" data-id="olx-1">
        <a href="https://www.olx.pl/d/oferta/1/">Oferta 1</a>
        <p>Firma</p>
      </article>
      <article data-cy="l-card" data-id="olx-2">
        <a href="https://www.olx.pl/d/oferta/2/">Oferta 2</a>
        <p>Osoba prywatna</p>
      </article>
      <article data-cy="l-card" data-id="olx-3">
        <a href="https://www.olx.pl/d/oferta/3/">Oferta 3</a>
        <p>Sprzedawca</p>
      </article>
    </section>
    """

    # When
    listings = parse_search_results(raw_html)

    # Then
    segments = [listing["seller_segment"] for listing in listings]
    assert segments == ["professional", "private", "unknown"]


def test_given_duplicate_cards_when_parsing_then_results_are_deduplicated() -> None:
    # Given
    raw_html = """
    <section>
      <article data-cy="l-card" data-id="olx-1">
        <a href="https://www.olx.pl/d/oferta/1/">Oferta 1</a>
        <p>Firma</p>
      </article>
      <article data-cy="l-card" data-id="olx-1">
        <a href="https://www.olx.pl/d/oferta/1/">Oferta 1 duplicate</a>
        <p>Firma</p>
      </article>
      <article data-cy="l-card" data-id="olx-2">
        <a href="https://www.olx.pl/d/oferta/2/">Oferta 2</a>
        <p>Osoba prywatna</p>
      </article>
    </section>
    """

    # When
    listings = parse_search_results(raw_html)

    # Then
    assert [listing["source_listing_id"] for listing in listings] == ["olx-1", "olx-2"]


def test_given_olx_jsonld_offers_when_parsing_then_listings_are_extracted() -> None:
    # Given
    raw_html = """
    <html><body>
      <script type="application/ld+json">
        {
          "@type": "WebPage",
          "contentLocation": {"@type": "City", "name": "Kraków"}
        }
      </script>
      <script type="application/ld+json">
        {
          "@type": "Product",
          "offers": {
            "@type": "AggregateOffer",
            "offers": [
              {
                "@type": "Offer",
                "name": "Kawalerka prywatna",
                "url": "https://www.olx.pl/d/oferta/kawalerka-CID3-ID19ShY0.html",
                "price": 2000,
                "priceCurrency": "PLN",
                "priceValidUntil": "2026-04-19T17:28:39+02:00",
                "areaServed": {"@type": "AdministrativeArea", "name": "Stare Miasto"},
                "image": ["https://cdn.example/1.jpg", "https://cdn.example/2.jpg"]
              },
              {
                "@type": "Offer",
                "name": "Mieszkanie od firmy",
                "url": "https://www.olx.pl/d/oferta/mieszkanie-CID3-ID19SDJ0.html",
                "price": 2500,
                "priceCurrency": "PLN"
              }
            ]
          }
        }
      </script>
    </body></html>
    """

    # When
    listings = parse_search_results(raw_html)

    # Then
    assert [listing["source_listing_id"] for listing in listings] == ["olx-19ShY0", "olx-19SDJ0"]
    assert [listing["source_url"] for listing in listings] == [
        "https://www.olx.pl/d/oferta/kawalerka-CID3-ID19ShY0.html",
        "https://www.olx.pl/d/oferta/mieszkanie-CID3-ID19SDJ0.html",
    ]
    assert [listing["title"] for listing in listings] == [
        "Kawalerka prywatna",
        "Mieszkanie od firmy",
    ]
    assert listings[0]["price_total"] == 2000.0
    assert listings[0]["currency"] == "PLN"
    assert listings[0]["district"] == "Stare Miasto"
    assert listings[0]["city"] == "Kraków"
    assert listings[0]["municipality"] == "Kraków"
    assert listings[0]["location_approx"] == "Kraków, Stare Miasto"
    assert listings[0]["images"] == ["https://cdn.example/1.jpg", "https://cdn.example/2.jpg"]
    assert listings[0]["price_valid_until"] == "2026-04-19T17:28:39+02:00"


def test_given_offsite_promo_urls_when_parsing_then_only_olx_listings_are_returned() -> None:
    # Given: OLX search pages can contain cross-site promo cards/offers (e.g. Otodom)
    # whose URLs also end with an "-ID..." marker.
    raw_html = """
    <html><body>
      <article data-cy="l-card" data-id="olx-1AbC">
        <a href="https://www.olx.pl/d/oferta/flat-CID3-ID1AbC.html">OLX flat</a>
      </article>
      <article data-cy="l-card">
        <a href="https://www.otodom.pl/oferta/dom-160-m-ID4E40p">Otodom promo</a>
      </article>
      <script type="application/ld+json">
        {
          "offers": {
            "offers": [
              {
                "name": "OLX house",
                "url": "https://www.olx.pl/d/oferta/house-CID3-ID2AbC.html",
                "price": 1000,
                "priceCurrency": "PLN"
              },
              {
                "name": "Otodom other",
                "url": "https://www.otodom.pl/oferta/other-ID4E4lR",
                "price": 2000,
                "priceCurrency": "PLN"
              }
            ]
          }
        }
      </script>
    </body></html>
    """

    # When
    listings = parse_search_results(raw_html)

    # Then
    assert [listing["source_listing_id"] for listing in listings] == ["olx-1AbC", "olx-2AbC"]
    assert [listing["source_url"] for listing in listings] == [
        "https://www.olx.pl/d/oferta/flat-CID3-ID1AbC.html",
        "https://www.olx.pl/d/oferta/house-CID3-ID2AbC.html",
    ]


def test_given_olx_cards_and_jsonld_when_parsing_then_rows_are_enriched_by_id() -> None:
    # Given
    raw_html = """
    <html><body>
      <section>
        <article data-cy="l-card" data-id="olx-19ShY0">
          <a href="https://www.olx.pl/d/oferta/mieszkanie-kawalerka-CID3-ID19ShY0.html">
            Placeholder title
          </a>
          <p>Firma</p>
        </article>
      </section>
      <script type="application/ld+json">
        {
          "@type": "WebPage",
          "contentLocation": {"@type": "City", "name": "Kraków"}
        }
      </script>
      <script type="application/ld+json">
        {
          "@type": "Product",
          "offers": {
            "@type": "AggregateOffer",
            "offers": [
              {
                "@type": "Offer",
                "name": "Final title",
                "url": "https://www.olx.pl/d/oferta/mieszkanie-kawalerka-CID3-ID19ShY0.html",
                "price": 2100,
                "priceCurrency": "PLN",
                "priceValidUntil": "2026-04-20T10:00:00+02:00",
                "areaServed": {"name": "Stare Miasto"},
                "image": ["https://cdn.example/1.jpg"]
              }
            ]
          }
        }
      </script>
    </body></html>
    """

    # When
    listings = parse_search_results(raw_html)

    # Then
    assert len(listings) == 1
    assert listings[0]["title"] == "Final title"
    assert listings[0]["price_total"] == 2100.0
    assert listings[0]["district"] == "Stare Miasto"
    assert listings[0]["location_approx"] == "Kraków, Stare Miasto"
    assert listings[0]["images"] == ["https://cdn.example/1.jpg"]


def test_extractor_edge_cases() -> None:
    assert _extract_area_sqm(None) is None
    assert _extract_area_sqm("") is None
    assert _extract_area_sqm("invalid text") is None

    assert _extract_rooms(None) is None
    assert _extract_rooms("") is None

    assert _extract_rooms_from_text(None) is None
    assert _extract_rooms_from_text("") is None
    assert _extract_rooms_from_text("no rooms here") is None

    assert _extract_floor_from_text(None) is None
    assert _extract_floor_from_text("") is None
    assert _extract_floor_from_text("no floor") is None

    assert _extract_yes_no(None) is None
    assert _extract_yes_no("") is None
    assert _extract_yes_no("unknown") is None
    assert _extract_yes_no("tak") is True
    assert _extract_yes_no("nie") is False

    assert _extract_building_floors(None) is None
    assert _extract_building_floors("") is None
    assert _extract_building_floors("dwupiętrowy") == 2
    assert _extract_building_floors("jednopiętrowy") == 1
    assert _extract_building_floors("parterowy z użytkowym poddaszem") == 1
    assert _extract_building_floors("parterowy") == 0
    assert _extract_building_floors("unknown") is None

    assert _extract_price_per_sqm(None) is None
    assert _extract_price_per_sqm("") is None
    assert _extract_price_per_sqm("no price") is None

    assert _seller_segment_from_text("") == "unknown"


def test_given_olx_prerendered_state_when_parsing_then_rows_are_enriched() -> None:
    state_dict = {
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": "19ShY0",
                        "title": "Title from state",
                        "description": "Desc from state<br />newline",
                        "params": [
                            {"name": "Powierzchnia", "value": "50 m²"},
                            {"name": "Liczba pokoi", "value": "2 pokoje"},
                            {"name": "Poziom", "value": "3"},
                            {"name": "Cena za m²", "value": "100 zł/m²"},
                        ],
                    }
                ]
            }
        }
    }
    # Escape quotes for the JS string literal
    state_json = json.dumps(state_dict).replace('"', '\\"')
    raw_html = f'''
    <html><body>
      <section>
        <article data-cy="l-card" data-id="olx-19ShY0">
          <a href="https://www.olx.pl/d/oferta/mieszkanie-kawalerka-CID3-ID19ShY0.html"></a>
          <p>Firma</p>
        </article>
      </section>
      <script>
        window.__PRERENDERED_STATE__ = "{state_json}";
      </script>
    </body></html>
    '''

    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["title"] == "Title from state"
    assert listings[0]["description"] == "Desc from state\nnewline"


def test_given_bad_jsonld_when_parsing_then_ignores() -> None:
    raw_html = """
    <html><body>
        <script type='application/ld+json'></script>
        <script type='application/ld+json'>{bad json}</script>
        <script type='application/ld+json'>{"offers": "not a dict"}</script>
        <script type='application/ld+json'>{"offers": {"offers": "not a list"}}</script>
        <script type='application/ld+json'>{"offers": {"offers": ["not a dict"]}}</script>
    </body></html>
    """
    listings = parse_search_results(raw_html)
    assert len(listings) == 0


def test_given_modern_div_cards_and_numeric_id_state_when_parsing_then_enriched() -> None:
    state_dict = {
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": 1082650130,
                        "url": "https://www.olx.pl/d/oferta/mieszkanie-krakow-CID3-ID1bgGKS.html",
                        "title": "Modern Title",
                        "description": "Modern Description",
                        "isBusiness": False,
                        "params": [
                            {"name": "Powierzchnia", "value": "45 m²"},
                            {"name": "Liczba pokoi", "value": "2 pokoje"},
                            {"name": "Poziom", "value": "2"},
                        ],
                    }
                ]
            }
        }
    }
    state_json = json.dumps(state_dict).replace('"', '\\"')
    raw_html = f"""
    <html><body>
      <div data-cy="l-card" id="1082650130">
        <div data-testid="ad-card-title">
          <a data-testid="card-title-link" href="/d/oferta/mieszkanie-krakow-CID3-ID1bgGKS.html">
            <style>.css-fake {{ color: red; }}</style>
            <h4>Modern Title</h4>
          </a>
        </div>
        <p data-testid="ad-price">2 500 zł</p>
      </div>
      <script>
        window.__PRERENDERED_STATE__ = "{state_json}";
      </script>
    </body></html>
    """

    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["source_listing_id"] == "olx-1bgGKS"
    assert listings[0]["title"] == "Modern Title"
    assert listings[0]["price_total"] == 2500.0
    assert listings[0]["area_sqm"] == 45.0
    assert listings[0]["rooms"] == 2.0
    assert listings[0]["seller_segment"] == "private"
    assert "source_numeric_id" not in listings[0]


def test_extract_price_fields_with_decimals_and_unit_prices() -> None:
    # Standard formats
    assert _extract_price_fields("639 000 zł") == (639000.0, "PLN")
    assert _extract_price_fields("620 000 zl") == (620000.0, "PLN")
    assert _extract_price_fields("1 099 000 zł") == (1099000.0, "PLN")
    assert _extract_price_fields("500 PLN") == (500.0, "PLN")

    # In sale ads, price per sqm often precedes total price
    # Crucially, 13040.82 zł/m² must NOT split at the decimal into 82.0 zł
    assert _extract_price_fields("49 m² - 13040.82 zł/m² 639 000 zł") == (639000.0, "PLN")
    assert _extract_price_fields("73,50 m² - 14952.38 zł/m² 1 099 000 zł") == (1099000.0, "PLN")
    assert _extract_price_fields("54 m² - 12500 zł/m² 675 000 zł") == (675000.0, "PLN")

    # Pure unit prices without total price must not be treated as total price
    assert _extract_price_fields("13040.82 zł/m²") == (None, None)
    assert _extract_price_fields("12500 zł/m2") == (None, None)
    assert _extract_price_fields("15000 zł za m²") == (None, None)


def test_extract_price_per_sqm_distinguishes_unit_and_total_price() -> None:
    # Must NOT extract total price as price per sqm
    assert _extract_price_per_sqm("639 000 zł") is None
    assert _extract_price_per_sqm("1 099 000 zł do negocjacji") is None

    # Must extract unit price when combined with total price
    assert _extract_price_per_sqm("49 m² - 13040.82 zł/m² 639 000 zł") == 13040.82
    assert _extract_price_per_sqm("639 000 zł 49 m² - 13040.82 zł/m²") == 13040.82
    assert _extract_price_per_sqm("54 m² - 12500 zł/m² 675 000 zł") == 12500.0

    # Explicit unit price strings from params
    assert _extract_price_per_sqm("16966.02 zł/m²") == 16966.02
    assert _extract_price_per_sqm("100 zł/m²") == 100.0
    assert _extract_price_per_sqm("12 500 zł/m²") == 12500.0
    assert _extract_price_per_sqm("16966.02") == 16966.02


def test_given_sale_card_with_price_per_sqm_when_parsing_then_extracted_accurately() -> None:
    raw_html = """
    <html><body>
      <div data-cy="l-card" id="1064509351">
        <a data-testid="card-title-link" href="/d/oferta/krakow-bronowice-CID3-ID1a2zwF.html">
          <h4>Kraków Bronowice sprzedaż mieszkania</h4>
        </a>
        <p data-testid="ad-price">639 000 zł</p>
        <span class="css-h59g4b">49 m² - 13040.82 zł/m²</span>
      </div>
    </body></html>
    """
    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["price_total"] == 639000.0
    assert listings[0]["currency"] == "PLN"
    assert listings[0]["price_per_sqm_source"] == 13040.82
    assert listings[0]["area_sqm"] == 49.0


def test_given_prerendered_state_with_price_when_parsing_then_enriched() -> None:
    state_dict = {
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": 1064310626,
                        "url": "https://www.olx.pl/d/oferta/okazja-CID3-ID4AKsb.html",
                        "title": "OKAZJA gotowe",
                        "price": {
                            "regularPrice": {
                                "value": 699000,
                                "currencyCode": "PLN",
                            },
                            "displayValue": "699 000 zł",
                        },
                        "params": [
                            {"name": "Powierzchnia", "value": "41.2 m²"},
                            {"name": "Cena za m²", "value": "16966.02 zł/m²"},
                        ],
                    }
                ]
            }
        }
    }
    state_json = json.dumps(state_dict).replace('"', '\\"')
    raw_html = f"""
    <html><body>
      <div data-cy="l-card" id="1064310626">
        <a data-testid="card-title-link" href="/d/oferta/okazja-CID3-ID4AKsb.html">
          <h4>OKAZJA gotowe</h4>
        </a>
        <p data-testid="ad-price">699 000 zł</p>
        <span>41,20 m² - 16966.02 zł/m²</span>
      </div>
      <script>
        window.__PRERENDERED_STATE__ = "{state_json}";
      </script>
    </body></html>
    """
    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["price_total"] == 699000.0
    assert listings[0]["currency"] == "PLN"
    assert listings[0]["price_per_sqm_source"] == 16966.02


def test_given_prerendered_display_value_when_card_has_no_price_then_fills_price() -> None:
    state_dict = {
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": 12345,
                        "url": "https://www.olx.pl/d/oferta/test-CID3-ID12345.html",
                        "price": {
                            "displayValue": "550 000 zł",
                        },
                    }
                ]
            }
        }
    }
    state_json = json.dumps(state_dict).replace('"', '\\"')
    raw_html = f"""
    <html><body>
      <div data-cy="l-card" id="12345">
        <a data-testid="card-title-link" href="/d/oferta/test-CID3-ID12345.html">
          <h4>Title</h4>
        </a>
      </div>
      <script>
        window.__PRERENDERED_STATE__ = "{state_json}";
      </script>
    </body></html>
    """
    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["price_total"] == 550000.0
    assert listings[0]["currency"] == "PLN"


def test_given_prerendered_state_with_location_and_map_when_parsing_then_enriched() -> None:
    state_dict = {
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": 88888,
                        "url": "https://www.olx.pl/d/oferta/geo-CID3-ID88888.html",
                        "location": {
                            "cityName": "Kraków",
                            "districtName": "Krowodrza",
                            "pathName": "Małopolskie, Kraków, Krowodrza",
                        },
                        "map": {
                            "lat": 50.075,
                            "lon": 19.925,
                        },
                    }
                ]
            }
        }
    }
    state_json = json.dumps(state_dict).replace('"', '\\"')
    raw_html = f"""
    <html><body>
      <div data-cy="l-card" id="88888">
        <a data-testid="card-title-link" href="/d/oferta/geo-CID3-ID88888.html">
          <h4>Mieszkanie Krowodrza</h4>
        </a>
      </div>
      <script>
        window.__PRERENDERED_STATE__ = "{state_json}";
      </script>
    </body></html>
    """
    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["city"] == "Kraków"
    assert listings[0]["district"] == "Krowodrza"
    assert listings[0]["location_approx"] == "Małopolskie, Kraków, Krowodrza"
    assert listings[0]["latitude"] == 50.075
    assert listings[0]["longitude"] == 19.925


def test_given_year_in_card_title_and_kawalerka_in_params_when_parsing_then_rooms_is_one() -> None:
    state_dict = {
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": 191919,
                        "url": "https://www.olx.pl/d/oferta/pokoj-CID3-ID191919.html",
                        "params": [
                            {"name": "Liczba pokoi", "value": "Kawalerka"},
                            {"name": "Powierzchnia", "value": "12 m²"},
                        ],
                    }
                ]
            }
        }
    }
    state_json = json.dumps(state_dict).replace('"', '\\"')
    raw_html = f"""
    <html><body>
      <div data-cy="l-card" id="191919">
        <a data-testid="card-title-link" href="/d/oferta/pokoj-CID3-ID191919.html">
          <h4>Pokój do wynajęcia</h4>
        </a>
        <p>Kraków - 12 marca 2026 Pokój do wynajęcia</p>
      </div>
      <script>
        window.__PRERENDERED_STATE__ = "{state_json}";
      </script>
    </body></html>
    """
    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["rooms"] == 1.0


def test_given_breadcrumb_when_content_location_missing_then_city_extracted() -> None:
    breadcrumb_data = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Strona główna"},
            {"@type": "ListItem", "position": 2, "name": "Nieruchomości"},
            {"@type": "ListItem", "position": 3, "name": "Mieszkania"},
            {"@type": "ListItem", "position": 4, "name": "Wynajem"},
            {"@type": "ListItem", "position": 5, "name": "Wynajem - Małopolskie"},
            {"@type": "ListItem", "position": 6, "name": "Wynajem - Kraków"},
        ],
    }
    offers_data = {
        "@context": "https://schema.org",
        "@type": "Product",
        "offers": {
            "@type": "AggregateOffer",
            "offers": [
                {
                    "@type": "Offer",
                    "url": "https://www.olx.pl/d/oferta/mieszkanie-krakow-CID3-ID999.html",
                    "name": "Mieszkanie w centrum",
                    "price": 2500,
                    "priceCurrency": "PLN",
                }
            ],
        },
    }
    raw_html = f"""
    <html><body>
      <script type="application/ld+json">
        {json.dumps(breadcrumb_data)}
      </script>
      <script type="application/ld+json">
        {json.dumps(offers_data)}
      </script>
    </body></html>
    """
    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["city"] == "Kraków"


def test_given_missing_district_when_title_has_district_then_extracted_safely() -> None:
    test_titles = [
        ("Słoneczne 3 pokoje z zabudowaną loggią | Krowodrza", "Krowodrza", "Kraków"),
        ("47 m² na Krowodrzy | Od osoby prywatnej | Cena do negocjacji", "Krowodrza", "Kraków"),
        ("2 pokoje Prądnik Czerwony", "Prądnik Czerwony", "Kraków"),
        ("Lux! Zabłocie! Klimeckiego, Salsa", "Podgórze", "Kraków"),
        ("Os. Piastów | kawalerka | od zaraz | 16,88m2!", "Mistrzejowice", "Kraków"),
        ("Nowoczesny segment Wieliczka", "Wieliczka", "Wieliczka"),
    ]
    for idx, (title, expected_district, expected_city) in enumerate(test_titles):
        raw_html = f"""
        <html><body>
          <div data-cy="l-card" id="card-{idx}">
            <a data-testid="card-title-link" href="/d/oferta/listing-{idx}-CID3-ID{idx}.html">
              <h4>{title}</h4>
            </a>
            <p data-testid="ad-price">500 000 zł</p>
          </div>
        </body></html>
        """
        listings = parse_search_results(raw_html)
        assert len(listings) == 1
        assert listings[0]["district"] == expected_district, f"Failed for title: {title}"
        assert listings[0]["city"] == expected_city, f"Failed city for title: {title}"
        assert expected_district in listings[0]["location_approx"]


def test_given_street_name_or_ambiguous_text_when_parsing_then_district_remains_none() -> None:
    raw_html = """
    <html><body>
      <div data-cy="l-card" id="card-street">
        <a data-testid="card-title-link" href="/d/oferta/centrum-CID3-ID123.html">
          <h4>Centrum/Krowoderska55/mieszkanie/lokal</h4>
        </a>
        <p data-testid="ad-price">500 000 zł</p>
      </div>
    </body></html>
    """
    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["district"] is None


def test_given_thousands_separator_in_area_when_extracting_then_parsed_as_integer_area() -> None:
    assert _extract_area_sqm("1.200 m²") == 1200.0
    assert _extract_area_sqm("1 200 m²") == 1200.0
    assert _extract_area_sqm("45,50 m²") == 45.5
    assert _extract_area_sqm("50 m²") == 50.0


def test_given_parking_param_when_parsing_detail_then_yes_no_is_respected() -> None:
    def _detail_html(parking_value: str) -> str:
        return f"""
        <html><body>
          <div data-cy="ad_description">Opis</div>
          <p data-nx-name="P3">Parking: {parking_value}</p>
        </body></html>
        """

    assert parse_detail_page(_detail_html("nie"))["parking"] is False
    assert parse_detail_page(_detail_html("Nie"))["parking"] is False
    assert parse_detail_page(_detail_html("brak"))["parking"] is False
    assert parse_detail_page(_detail_html("tak"))["parking"] is True
    assert parse_detail_page(_detail_html("w garażu"))["parking"] is True
    assert parse_detail_page("<html><body></body></html>")["parking"] is None


def test_given_prerendered_isbusiness_when_card_text_is_private_then_seller_wins() -> None:
    state_dict = {
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": 424242,
                        "url": "https://www.olx.pl/d/oferta/mieszkanie-CID3-ID424242.html",
                        "title": "Mieszkanie",
                        "isBusiness": True,
                    }
                ]
            }
        }
    }
    state_json = json.dumps(state_dict).replace('"', '\\"')
    raw_html = f"""
    <html><body>
      <div data-cy="l-card" id="424242">
        <a data-testid="card-title-link" href="/d/oferta/mieszkanie-CID3-ID424242.html">
          <h4>Mieszkanie prywatne</h4>
        </a>
        <p>Osoba prywatna</p>
      </div>
      <script>
        window.__PRERENDERED_STATE__ = "{state_json}";
      </script>
    </body></html>
    """

    listings = parse_search_results(raw_html)

    assert len(listings) == 1
    assert listings[0]["seller_segment"] == "professional"


def test_given_page_city_and_listing_location_when_parsing_then_listing_location_wins() -> None:
    breadcrumb = {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"name": "Wynajem - Małopolskie"},
            {"name": "Wynajem - Wieliczka"},
        ],
    }
    state_dict = {
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": 515151,
                        "url": "https://www.olx.pl/d/oferta/mieszkanie-CID3-ID515151.html",
                        "location": {
                            "cityName": "Kraków",
                            "districtName": "Podgórze",
                            "pathName": "Małopolskie, Kraków, Podgórze",
                        },
                    }
                ]
            }
        }
    }
    state_json = json.dumps(state_dict).replace('"', '\\"')
    raw_html = f"""
    <html><body>
      <script type="application/ld+json">{json.dumps(breadcrumb)}</script>
      <div data-cy="l-card" id="515151">
        <a data-testid="card-title-link" href="/d/oferta/mieszkanie-CID3-ID515151.html">
          <h4>Mieszkanie</h4>
        </a>
      </div>
      <script>
        window.__PRERENDERED_STATE__ = "{state_json}";
      </script>
    </body></html>
    """

    listings = parse_search_results(raw_html)

    assert len(listings) == 1
    assert listings[0]["city"] == "Kraków"
    assert listings[0]["district"] == "Podgórze"


def test_given_malformed_prerendered_state_when_parsing_then_no_crash() -> None:
    for state in ('{"listing": ["odd"]}', '{"listing": {"listing": {"ads": "odd"}}}'):
        escaped = state.replace('"', '\\"')
        raw_html = f"""
        <html><body>
          <div data-cy="l-card" id="777">
            <a data-testid="card-title-link" href="/d/oferta/x-CID3-ID777.html">
              <h4>Mieszkanie</h4>
            </a>
          </div>
          <script>window.__PRERENDERED_STATE__ = "{escaped}";</script>
        </body></html>
        """
        listings = parse_search_results(raw_html)
        assert len(listings) == 1
        assert listings[0]["source_listing_id"] == "olx-777"


def test_given_escaped_quotes_and_polish_utf8_in_prerendered_state_when_parsing_then_intact() -> (
    None
):
    state_dict = {
        "ad": {
            "ad": {
                "isBusiness": False,
                "description": 'Mieszkanie "jak nowe"; żółty kolor, Kraków łódź',
                "location": {
                    "cityName": "Kraków",
                    "districtName": "Dębniki",
                    "pathName": "Małopolskie, Kraków, Dębniki",
                },
                "map": {"lat": 50.03, "lon": 19.91},
            }
        }
    }
    state_json = json.dumps(json.dumps(state_dict, ensure_ascii=False))
    raw_html = f"""
    <html><body>
      <script type="application/ld+json">
        {{"@type": "Product", "description": "Mieszkanie \\"jak nowe\\"; żółty kolor"}}
      </script>
      <script>window.__PRERENDERED_STATE__ = {state_json}</script>
    </body></html>
    """

    details = parse_detail_page(raw_html)

    assert details["city"] == "Kraków"
    assert details["district"] == "Dębniki"
    assert details["latitude"] == 50.03
    assert details["longitude"] == 19.91
    assert details["seller_segment"] == "private"


def test_given_js_single_quote_escape_and_utf8_in_prerendered_state_then_no_mojibake() -> None:
    payload = (
        '{\\"ad\\": {\\"ad\\": {\\"location\\": '
        '{\\"cityName\\": \\"Kraków\\", \\"districtName\\": \\"Łagiewniki-Borek Fałęcki\\"}, '
        '\\"note\\": \\"olx\\\'s\\"}}}'
    )
    raw_html = f"""
    <html><body>
      <script>
        window.__PRERENDERED_STATE__ = "{payload}"
      </script>
    </body></html>
    """
    details = parse_detail_page(raw_html)
    assert details["city"] == "Kraków"
    assert details["district"] == "Łagiewniki-Borek Fałęcki"


def test_given_parking_and_area_edge_cases_when_parsing_then_normalized_safely() -> None:
    assert _extract_area_sqm("1.200,50 m²") == 1200.5
    assert _extract_area_sqm("1 200 000 m²") == 1200000.0
    assert _extract_yes_no(" tak ") is True
    assert _extract_yes_no("   ") is None
    assert _extract_yes_no("niezadaszony") is None

    def _parking_html(val: str) -> str:
        return f"<html><body><p data-nx-name='P3'>Parking: {val}</p></body></html>"

    assert parse_detail_page(_parking_html("   "))["parking"] is None
    assert parse_detail_page(_parking_html("niezadaszony"))["parking"] is True
    assert parse_detail_page(_parking_html("brak miejsca"))["parking"] is False


def test_given_jsonld_page_city_and_prerendered_city_then_listing_city_wins() -> None:
    breadcrumb = {
        "@type": "BreadcrumbList",
        "itemListElement": [{"name": "Wynajem - Wieliczka"}],
    }
    offers = {
        "@type": "Product",
        "offers": {
            "@type": "AggregateOffer",
            "offers": [
                {
                    "@type": "Offer",
                    "name": "Mieszkanie",
                    "url": "https://www.olx.pl/d/oferta/mieszkanie-CID3-ID616161.html",
                    "price": 2800,
                    "priceCurrency": "PLN",
                }
            ],
        },
    }
    state_dict = {
        "listing": {
            "listing": {
                "ads": [
                    {
                        "id": 616161,
                        "url": "https://www.olx.pl/d/oferta/mieszkanie-CID3-ID616161.html",
                        "location": {
                            "cityName": "Kraków",
                            "districtName": "Bieżanów-Prokocim",
                            "pathName": "Małopolskie, Kraków, Bieżanów-Prokocim",
                        },
                        "map": {"lat": True, "lon": 19.99},
                    }
                ]
            }
        }
    }
    state_json = json.dumps(json.dumps(state_dict))
    raw_html = f"""
    <html><body>
      <script type="application/ld+json">{json.dumps(breadcrumb)}</script>
      <script type="application/ld+json">{json.dumps(offers)}</script>
      <div data-cy="l-card" id="616161">
        <a data-testid="card-title-link" href="/d/oferta/mieszkanie-CID3-ID616161.html">
          <h4>Mieszkanie</h4>
        </a>
      </div>
      <script>window.__PRERENDERED_STATE__ = {state_json};</script>
    </body></html>
    """

    listings = parse_search_results(raw_html)
    assert len(listings) == 1
    assert listings[0]["city"] == "Kraków"
    assert listings[0]["municipality"] == "Kraków"
    assert listings[0]["district"] == "Bieżanów-Prokocim"
    assert listings[0]["latitude"] is None
    assert listings[0]["longitude"] == 19.99


def test_given_two_listing_grids_when_parsing_then_only_primary_grid_is_returned() -> None:
    raw_html = """
    <html><body>
      <div data-testid="listing-grid">
        <div data-cy="l-card" id="1001">
          <a data-testid="card-title-link" href="/d/oferta/real-krakow-CID3-ID1Real1.html">
            <h4>Real Krakow Listing</h4>
          </a>
          <p data-testid="ad-price">520 000 zł</p>
          <span>Osoba prywatna</span>
        </div>
      </div>
      <div data-testid="listing-grid">
        <div data-cy="l-card" id="2001">
          <a data-testid="card-title-link" href="/d/oferta/opole-exp-CID3-ID2Exp01.html">
            <h4>Expansion Opole 1</h4>
          </a>
          <p data-testid="ad-price">300 000 zł</p>
        </div>
        <div data-cy="l-card" id="2002">
          <a data-testid="card-title-link" href="/d/oferta/rybnik-exp-CID3-ID2Exp02.html">
            <h4>Expansion Rybnik 2</h4>
          </a>
          <p data-testid="ad-price">250 000 zł</p>
        </div>
        <article data-cy="l-card" id="2003">
          <a data-testid="card-title-link" href="/d/oferta/mielec-exp-CID3-ID2Exp03.html">
            <h4>Expansion Mielec 3</h4>
          </a>
          <p data-testid="ad-price">280 000 zł</p>
        </article>
      </div>
    </body></html>
    """

    listings = parse_search_results(raw_html)

    assert [listing["source_listing_id"] for listing in listings] == ["olx-1Real1"]
    assert listings[0]["title"] == "Real Krakow Listing"
    assert "source_numeric_id" not in listings[0]


def test_given_zero_total_elements_or_empty_ads_with_expansion_grid_then_returns_empty() -> None:
    def _build_html(state_dict: dict) -> str:
        state_json = json.dumps(json.dumps(state_dict))
        return f"""
        <html><body>
          <div data-testid="listing-grid"></div>
          <div data-testid="listing-grid">
            <div data-cy="l-card" id="3001">
              <a data-testid="card-title-link" href="/d/oferta/opole-CID3-ID3Exp01.html">
                <h4>Expansion Offer Opole</h4>
              </a>
              <p data-testid="ad-price">400 000 zł</p>
            </div>
            <div data-cy="l-card" id="3002">
              <a data-testid="card-title-link" href="/d/oferta/mielec-CID3-ID3Exp02.html">
                <h4>Expansion Offer Mielec</h4>
              </a>
              <p data-testid="ad-price">450 000 zł</p>
            </div>
          </div>
          <script>window.__PRERENDERED_STATE__ = {state_json};</script>
        </body></html>
        """

    zero_total_html = _build_html(
        {
            "listing": {
                "listing": {
                    "totalElements": 0,
                    "visibleElements": 0,
                    "totalPages": 0,
                    "pageNumber": 0,
                    "ads": [],
                    "expansionListing": {
                        "ads": [{"id": 3001}, {"id": 3002}],
                    },
                }
            }
        }
    )
    empty_page_html = _build_html(
        {
            "listing": {
                "listing": {
                    "totalElements": 15,
                    "visibleElements": 15,
                    "totalPages": 1,
                    "pageNumber": 2,
                    "ads": [],
                    "expansionListing": {
                        "ads": [{"id": 3001}, {"id": 3002}],
                    },
                }
            }
        }
    )

    assert parse_search_results(zero_total_html) == []
    assert parse_search_results(empty_page_html) == []


def test_given_otodom_syndicated_cards_when_prerendered_has_olx_url_then_captured() -> None:
    state_dict = {
        "listing": {
            "listing": {
                "totalElements": 3,
                "visibleElements": 3,
                "totalPages": 1,
                "pageNumber": 0,
                "ads": [
                    {
                        "id": 999001,
                        "url": "https://www.olx.pl/d/oferta/flat-CID3-ID1bMxUJ.html",
                        "externalUrl": "https://www.otodom.pl/pl/oferta/flat-ID4AKsb.html",
                        "title": "Przestronne mieszkanie Grzegórzki",
                        "description": "Opis syndykowany<br />Druga linia",
                        "isBusiness": True,
                        "isPromoted": True,
                        "promotion": {"highlighted": True, "top_ad": True},
                        "user": {"name": "Agencja Wawel"},
                        "price": {
                            "regularPrice": {"value": 817500, "currencyCode": "PLN"},
                            "displayValue": "817 500 zł",
                        },
                        "location": {
                            "cityName": "Kraków",
                            "districtName": "Grzegórzki",
                            "pathName": "Małopolskie, Kraków, Grzegórzki",
                        },
                        "map": {"lat": 50.061, "lon": 19.937},
                        "params": [
                            {"name": "Powierzchnia", "value": "54,50 m²"},
                            {"name": "Liczba pokoi", "value": "3 pokoje"},
                            {"name": "Poziom", "value": "4"},
                            {"name": "Cena za m²", "value": "15000 zł/m²"},
                            {"name": "Rodzaj zabudowy", "value": "Apartamentowiec"},
                            {"name": "Rynek", "value": "Pierwotny"},
                            {"name": "Umeblowane", "value": "Nie"},
                            {"name": "Czynsz (dodatkowo)", "value": "550 zł"},
                        ],
                    },
                    {
                        "id": 999002,
                        "url": "/d/oferta/relative-CID3-ID1bMxUK.html",
                        "externalUrl": "https://www.otodom.pl/pl/oferta/rel-ID4AKsc.html",
                        "title": "Kawalerka Nowa Huta",
                        "isBusiness": False,
                        "isPromoted": False,
                        "promotion": {"highlighted": False, "top_ad": True},
                        "user": {"name": "Jan Nowak"},
                        "price": {"regularPrice": {"value": 420000, "currencyCode": "PLN"}},
                        "location": {"cityName": "Kraków", "districtName": "Nowa Huta"},
                        "map": {"lat": 50.072, "lon": 20.037},
                        "params": [
                            {"name": "Rodzaj zabudowy", "value": "Blok"},
                            {"name": "Rynek", "value": "Wtórny"},
                            {"name": "Umeblowane", "value": "Tak"},
                        ],
                    },
                    {
                        "id": 999003,
                        "url": "https://www.olx.pl/d/oferta/organic-CID3-ID1bMxUL.html",
                        "title": "Mieszkanie bez promocji",
                        "isBusiness": False,
                        "isPromoted": False,
                        "promotion": {"highlighted": False, "top_ad": False},
                        "price": {"regularPrice": {"value": 2400, "currencyCode": "PLN"}},
                    },
                ],
            }
        }
    }
    state_json = json.dumps(json.dumps(state_dict, ensure_ascii=False), ensure_ascii=False)
    raw_html = f"""
    <html><body>
      <div data-testid="listing-grid">
        <div data-cy="l-card" id="999001">
          <a data-testid="card-title-link" href="https://www.otodom.pl/pl/oferta/flat-ID4AKsb.html">
            <h4>Przestronne mieszkanie Grzegórzki</h4>
          </a>
        </div>
        <div data-cy="l-card" id="999002">
          <a data-testid="card-title-link" href="https://www.otodom.pl/pl/oferta/rel-ID4AKsc.html">
            <h4>Kawalerka Nowa Huta</h4>
          </a>
        </div>
        <div data-cy="l-card" id="999003">
          <a data-testid="card-title-link" href="/d/oferta/organic-CID3-ID1bMxUL.html">
            <h4>Mieszkanie bez promocji</h4>
          </a>
        </div>
      </div>
      <script>window.__PRERENDERED_STATE__ = {state_json};</script>
    </body></html>
    """

    listings = parse_search_results(raw_html)

    assert [item["source_listing_id"] for item in listings] == [
        "olx-1bMxUL",
        "olx-1bMxUJ",
        "olx-1bMxUK",
    ]

    organic = listings[0]
    assert organic["is_promoted"] is False
    assert "source_numeric_id" not in organic

    syndicated = listings[1]
    assert syndicated["source"] == "olx"
    assert syndicated["source_listing_id"] == "olx-1bMxUJ"
    assert syndicated["source_url"] == "https://www.olx.pl/d/oferta/flat-CID3-ID1bMxUJ.html"
    assert syndicated["title"] == "Przestronne mieszkanie Grzegórzki"
    assert syndicated["description"] == "Opis syndykowany\nDruga linia"
    assert syndicated["price_total"] == 817500.0
    assert syndicated["currency"] == "PLN"
    assert syndicated["area_sqm"] == 54.5
    assert syndicated["rooms"] == 3.0
    assert syndicated["floor"] == "4"
    assert syndicated["price_per_sqm_source"] == 15000.0
    assert syndicated["latitude"] == 50.061
    assert syndicated["longitude"] == 19.937
    assert syndicated["city"] == "Kraków"
    assert syndicated["district"] == "Grzegórzki"
    assert syndicated["building_type"] == "Apartamentowiec"
    assert syndicated["market_type"] == "Pierwotny"
    assert syndicated["furnished"] is False
    assert syndicated["rent_additional"] == 550.0
    assert syndicated["rent_additional_currency"] == "PLN"
    assert syndicated["seller_segment"] == "professional"
    assert syndicated["seller_name"] == "Agencja Wawel"
    assert syndicated["is_promoted"] is True
    assert "source_numeric_id" not in syndicated

    rel_syndicated = listings[2]
    assert rel_syndicated["source_listing_id"] == "olx-1bMxUK"
    assert rel_syndicated["source_url"] == "https://www.olx.pl/d/oferta/relative-CID3-ID1bMxUK.html"
    assert rel_syndicated["building_type"] == "Blok"
    assert rel_syndicated["market_type"] == "Wtórny"
    assert rel_syndicated["furnished"] is True
    assert rel_syndicated["seller_name"] == "Jan Nowak"
    assert rel_syndicated["is_promoted"] is True
    assert "source_numeric_id" not in rel_syndicated


def test_given_search_html_when_parsing_metadata_then_pagination_and_counts_extracted() -> None:
    def _wrap_state(state_dict: dict) -> str:
        state_json = json.dumps(json.dumps(state_dict))
        return (
            f"<html><body><script>window.__PRERENDERED_STATE__ = {state_json};</script>"
            "</body></html>"
        )

    normal_html = _wrap_state(
        {
            "listing": {
                "listing": {
                    "totalElements": 1000,
                    "visibleElements": 3287,
                    "totalPages": 25,
                    "pageNumber": 0,
                    "links": {
                        "first": "https://www.olx.pl/api/v1/offers?offset=0",
                        "next": "https://www.olx.pl/api/v1/offers?offset=40",
                    },
                    "ads": [{"id": 1}, {"id": 2}],
                    "expansionListing": None,
                }
            }
        }
    )
    assert parse_search_metadata(normal_html) == SearchPageMetadata(
        total_elements=1000,
        visible_elements=3287,
        total_pages=25,
        page_number=0,
        has_next=True,
        ads_count=2,
        expansion_ads_count=None,
    )
    assert extract_search_metadata_from_tree(HTMLParser(normal_html)) == SearchPageMetadata(
        total_elements=1000,
        visible_elements=3287,
        total_pages=25,
        page_number=0,
        has_next=True,
        ads_count=2,
        expansion_ads_count=None,
    )

    last_page_html = _wrap_state(
        {
            "listing": {
                "listing": {
                    "totalElements": 82,
                    "visibleElements": 82,
                    "totalPages": 3,
                    "pageNumber": 2,
                    "links": {
                        "first": "https://www.olx.pl/api/v1/offers?offset=0",
                        "previous": "https://www.olx.pl/api/v1/offers?offset=40",
                    },
                    "ads": [{"id": 81}, {"id": 82}],
                }
            }
        }
    )
    last_meta = parse_search_metadata(last_page_html)
    assert last_meta.has_next is False
    assert last_meta.page_number == 2
    assert last_meta.total_pages == 3

    expansion_html = _wrap_state(
        {
            "listing": {
                "listing": {
                    "totalElements": 0,
                    "visibleElements": 0,
                    "totalPages": 0,
                    "pageNumber": 0,
                    "links": {},
                    "ads": [],
                    "expansionListing": {"ads": [{"id": 901}, {"id": 902}]},
                }
            }
        }
    )
    exp_meta = parse_search_metadata(expansion_html)
    assert exp_meta.total_elements == 0
    assert exp_meta.ads_count == 0
    assert exp_meta.expansion_ads_count == 2
    assert exp_meta.has_next is False

    no_state_meta = parse_search_metadata("<html><body><div>no state</div></body></html>")
    assert no_state_meta == SearchPageMetadata(
        total_elements=None,
        visible_elements=None,
        total_pages=None,
        page_number=None,
        has_next=None,
        ads_count=None,
        expansion_ads_count=None,
    )


def test_given_prerendered_ads_with_non_olx_url_or_missing_url_then_handled_safely() -> None:
    state_dict = {
        "listing": {
            "listing": {
                "totalElements": 2,
                "ads": [
                    {
                        "id": "19ShY0",
                        "title": "Enriched Card Without Url",
                        "user": {"name": "   "},
                        "isPromoted": False,
                        "params": [
                            {"name": "Rodzaj zabudowy", "value": "Kamienica"},
                            {"name": "Czynsz (dodatkowo)", "value": "700 zł"},
                        ],
                    },
                    {
                        "id": 888999,
                        "url": "https://www.otodom.pl/pl/oferta/offsite-ID4XYZ.html",
                        "title": "Offsite ad",
                    },
                ],
            }
        }
    }
    state_json = json.dumps(json.dumps(state_dict))
    raw_html = f"""
    <html><body>
      <div data-testid="listing-grid">
        <article data-cy="l-card" data-id="olx-19ShY0">
          <a href="https://www.olx.pl/d/oferta/card-CID3-ID19ShY0.html">Card Title</a>
          <p>2 500 zł</p>
        </article>
      </div>
      <script>window.__PRERENDERED_STATE__ = {state_json};</script>
    </body></html>
    """

    listings = parse_search_results(raw_html)

    assert len(listings) == 1
    assert listings[0]["source_listing_id"] == "olx-19ShY0"
    assert listings[0]["building_type"] == "Kamienica"
    assert listings[0]["rent_additional"] == 700.0
    assert listings[0]["rent_additional_currency"] == "PLN"
    assert "seller_name" not in listings[0]
    assert listings[0]["is_promoted"] is False


def test_given_audit_parser_regressions_when_parsing_then_edge_cases_handled_safely() -> None:
    from domus_dweller.sources.olx.parser import (
        _apply_prerendered_data,
        _extract_olx_listing_id,
        _extract_price_fields,
        _is_olx_url,
        _normalize_olx_url,
        extract_district_from_text,
    )

    # Protocol-relative off-site URLs must not be accepted or rewritten to olx.pl
    assert _is_olx_url("//www.otodom.pl/pl/oferta/x-ID1.html") is False
    assert _is_olx_url("//www.olx.pl/d/oferta/x-ID1.html") is True
    assert _normalize_olx_url("//www.olx.pl/d/oferta/x-ID1.html") == (
        "https://www.olx.pl/d/oferta/x-ID1.html"
    )

    # Listing ID extraction must use last -ID marker and drop query/fragment
    assert (
        _extract_olx_listing_id(
            "https://www.olx.pl/d/oferta/mieszkanie-IDEALNE-CID3-IDabc123.html?reason=top#x"
        )
        == "olx-abc123"
    )
    assert (
        _extract_olx_listing_id("https://www.olx.pl/d/oferta/flat-IDxyz99?reason=top#frag")
        == "olx-xyz99"
    )

    # Dot thousands separators must not shrink prices by 1000x
    assert _extract_price_fields("450.000 zł") == (450000.0, "PLN")
    assert _extract_price_fields("1.200.000 zł") == (1200000.0, "PLN")
    assert _extract_price_fields("2500.50 zł") == (2500.5, "PLN")

    # Word-boundary seller heuristic must not misfire on "biurowiec"
    assert _seller_segment_from_text("Biurowiec w centrum miasta") == "unknown"
    assert _seller_segment_from_text("Biuro nieruchomości Kraków") == "professional"

    # Typo regression: "osiedle Piastów" must match Mistrzejowice
    assert extract_district_from_text("Mieszkanie osiedle Piastów") == "Mistrzejowice"
    assert extract_district_from_text("Mieszkanie os. Piastów") == "Mistrzejowice"

    # Ambiguous/negative parking strings must not default to True
    def _parking_html(val: str) -> str:
        return f'<html><body><p data-nx-name="P3">Parking: {val}</p></body></html>'

    assert parse_detail_page(_parking_html("do ustalenia"))["parking"] is None
    assert parse_detail_page(_parking_html("bez parkingu"))["parking"] is False

    # Authoritative prerendered price must override bogus card price >= 100
    card_item = {"price_total": 600.0, "currency": "PLN"}
    _apply_prerendered_data(card_item, {"price_total": 3200.0, "currency": "PLN"})
    assert card_item["price_total"] == 3200.0

    # Card with explicit non-numeric price node ("Za darmo") must not scrape description text
    free_card_html = """
    <html><body>
      <div data-testid="listing-grid">
        <article data-cy="l-card" data-id="999">
          <a data-testid="card-title-link" href="/d/oferta/test-ID999.html">
            <h4>Mieszkanie</h4>
          </a>
          <p data-testid="ad-price">Za darmo</p>
          <p>Kaucja 3000 zł</p>
        </article>
      </div>
    </body></html>
    """
    free_listings = parse_search_results(free_card_html)
    assert len(free_listings) == 1
    assert free_listings[0]["price_total"] is None
