import json
import re
from dataclasses import dataclass
from urllib.parse import urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser


@dataclass(frozen=True)
class SearchPageMetadata:
    """Pagination and result-count metadata extracted from OLX search state."""

    total_elements: int | None = None
    visible_elements: int | None = None
    total_pages: int | None = None
    page_number: int | None = None
    has_next: bool | None = None
    ads_count: int | None = None
    expansion_ads_count: int | None = None


def _seller_segment_from_text(seller_text: str) -> str:
    normalized = seller_text.casefold()
    if "osoba prywatna" in normalized or "prywat" in normalized:
        return "private"
    if re.search(r"\b(?:firma|biuro|biura|agencj\w*)\b", normalized):
        return "professional"
    return "unknown"


def _seller_type_from_text(seller_text: str, *, is_business: bool | None = None) -> str:
    if is_business is False:
        return "private"
    normalized = seller_text.casefold()
    if is_business is None and ("osoba prywatna" in normalized or "prywat" in normalized):
        return "private"
    if "deweloper" in normalized:
        return "developer"
    if re.search(r"\b(?:firma|biuro|biura|agencj\w*)\b", normalized):
        return "agency"
    return "unknown"


def extract_search_metadata_from_tree(tree: HTMLParser) -> SearchPageMetadata:
    """Extract search pagination and count metadata from an already-parsed HTML tree."""
    return _extract_search_metadata_from_state(_decode_prerendered_state(tree))


def parse_search_metadata(raw_html: str) -> SearchPageMetadata:
    """Extract search pagination and count metadata from raw OLX search HTML."""
    return extract_search_metadata_from_tree(HTMLParser(raw_html))


def parse_search_results(raw_html: str) -> list[dict]:
    tree = HTMLParser(raw_html)
    for s in tree.css("style"):
        s.decompose()
    raw_state = _decode_prerendered_state(tree)
    if isinstance(_nested_get(raw_state, "listing", "listing"), dict):
        meta = _extract_search_metadata_from_state(raw_state)
        if meta.total_elements == 0 or meta.ads_count == 0:
            return []

    page_city = _extract_page_city(tree)
    prerendered_state, prerendered_ads = _extract_prerendered_ads(raw_state)
    card_listings = _parse_card_listings(tree)
    jsonld_listings = _parse_jsonld_offers(tree, page_city=page_city)
    merged = _merge_card_and_jsonld(card_listings, jsonld_listings)
    merged = _merge_with_prerendered(merged, prerendered_state, prerendered_ads)
    return _enrich_missing_districts(merged, page_city=page_city)


def parse_detail_page(raw_html: str) -> dict:
    tree = HTMLParser(raw_html)
    detail_params, seller_badges = _extract_detail_parameters(tree)
    detail_title = _extract_detail_title(tree)
    seller_name = _extract_seller_name(tree)
    seller_profile_url = _extract_seller_profile_url(tree)
    seller_text = " ".join([*seller_badges, seller_name or ""]).strip()
    description = _extract_detail_description(tree)
    evidence_text = " ".join(part for part in [detail_title, description] if part).strip()
    ad_state = _detail_ad_state(tree)
    location = ad_state.get("location")
    if not isinstance(location, dict):
        location = {}
    map_obj = ad_state.get("map")
    if not isinstance(map_obj, dict):
        map_obj = {}

    city = _clean_text(location.get("cityName")) or _extract_page_city(tree)
    path_name = _clean_text(location.get("pathName"))
    district = _clean_text(location.get("districtName"))
    is_krakow_scope = city is None or city.casefold() in {"kraków", "krakow"}
    if district is None or district == "Kraków":
        # Avoid scanning the full free-text description for districts: ads frequently
        # mention nearby landmarks ("15 min do Starego Miasta" or "blisko Kazimierza").
        inferred_district = extract_district_from_text(path_name) or extract_district_from_text(
            detail_title
        )
        if inferred_district is not None and (
            is_krakow_scope or inferred_district not in KRAKOW_DISTRICTS
        ):
            district = inferred_district
    location_approx = path_name or _build_location_approx(city=city, district=district)

    # `isBusiness` is source data; seller badges and names are text heuristics.
    raw_is_business = ad_state.get("isBusiness")
    is_business = raw_is_business if isinstance(raw_is_business, bool) else None
    seller_type = _seller_type_from_text(seller_text, is_business=is_business)
    if is_business is True:
        seller_segment = "professional"
    elif is_business is False:
        seller_segment = "private"
    else:
        seller_segment = _seller_segment_from_text(seller_text)

    rooms = _extract_rooms(detail_params.get("liczba pokoi"))
    if rooms is None:
        rooms = _extract_rooms_from_room_type(detail_params.get("rodzaj pokoju"))
    if rooms is None:
        rooms = _extract_rooms_from_text(evidence_text)

    floor = detail_params.get("poziom") or detail_params.get("piętro")
    if not floor:
        floor = _extract_floor_from_text(evidence_text)

    rent_additional, rent_additional_currency = _extract_additional_rent(
        detail_params=detail_params,
        evidence_text=evidence_text,
    )

    return {
        "description": description,
        "area_sqm": _extract_area_sqm(detail_params.get("powierzchnia")),
        "rooms": rooms,
        "floor": floor,
        "rent_additional": rent_additional,
        "rent_additional_currency": rent_additional_currency,
        "building_type": detail_params.get("rodzaj zabudowy"),
        "market_type": detail_params.get("rynek"),
        "furnished": _extract_yes_no(detail_params.get("umeblowane")),
        "elevator": _extract_yes_no(detail_params.get("winda")),
        "pets_allowed": _extract_yes_no(detail_params.get("zwierzęta")),
        "room_type": detail_params.get("rodzaj pokoju"),
        "parking": _extract_parking(detail_params.get("parking")),
        "preferred_tenants": detail_params.get("preferowani"),
        "building_floors": _extract_building_floors(detail_params.get("liczba pięter")),
        "land_area_sqm": _extract_area_sqm(detail_params.get("powierzchnia działki")),
        "price_per_sqm_source": _extract_price_per_sqm(detail_params.get("cena za m²")),
        "city": city,
        "district": district,
        "municipality": city,
        "location_approx": location_approx,
        "latitude": _as_float(map_obj.get("lat")),
        "longitude": _as_float(map_obj.get("lon")),
        "seller_segment": seller_segment,
        "seller_type": seller_type,
        "seller_name": seller_name,
        "seller_profile_url": seller_profile_url,
        "detail_params": detail_params,
    }


def _parse_card_listings(tree: HTMLParser) -> list[dict]:
    listings: list[dict] = []
    seen_ids: set[str] = set()

    # OLX search pages render a primary listing-grid and often a second grid for
    # national `expansionListing` recommendations; fall back to the full DOM only
    # for synthetic fixtures that omit `listing-grid`.
    grids = tree.css("[data-testid='listing-grid']")
    cards = (
        grids[0].css("[data-cy='l-card'], article[data-cy='l-card']")
        if grids
        else tree.css("[data-cy='l-card'], article[data-cy='l-card']")
    )

    for card in cards:
        link = card.css_first("a[data-testid='card-title-link']") or card.css_first("a[href]")
        source_url = ""
        title = ""
        if link is not None:
            source_url = _normalize_olx_url(link.attributes.get("href") or "")
            title = link.text(separator=" ", strip=True)

        # OLX search pages may contain cross-site promo cards (e.g. Otodom).
        # They are not OLX listings and their detail pages cannot be enriched here.
        if source_url and not _is_olx_url(source_url):
            continue

        h4 = card.css_first("h4")
        if h4 is not None:
            title = h4.text(strip=True)
        elif link is not None and link.attributes.get("aria-label"):
            title = link.attributes.get("aria-label", "").strip()

        source_listing_id = (card.attributes.get("data-id") or "").strip()
        if not source_listing_id and source_url:
            source_listing_id = _extract_olx_listing_id(source_url)
        if not source_listing_id:
            raw_card_id = (card.attributes.get("id") or "").strip()
            if raw_card_id:
                source_listing_id = f"olx-{raw_card_id}"

        if not source_listing_id or not source_url or source_listing_id in seen_ids:
            continue
        seen_ids.add(source_listing_id)

        raw_id = (card.attributes.get("id") or "").strip()
        source_numeric_id = f"olx-{raw_id}" if raw_id and raw_id.isdigit() else None

        seller_text = " ".join(
            node.text(separator=" ", strip=True) for node in card.css("span, p, div")
        ).strip()
        seller_text = _clean_p3_text(seller_text)
        price_node = card.css_first('[data-testid="ad-price"]')
        if price_node:
            price_total, currency = _extract_price_fields(price_node.text(strip=True))
        else:
            price_total, currency = _extract_price_fields(seller_text)

        area_sqm = _extract_area_sqm(seller_text)
        rooms = _extract_rooms_from_text(seller_text)
        price_per_sqm_source = _extract_price_per_sqm(seller_text)

        item = {
            "source": "olx",
            "source_listing_id": source_listing_id,
            "source_url": source_url,
            "title": title,
            "description": seller_text,
            "price_total": price_total,
            "price_per_sqm_source": price_per_sqm_source,
            "currency": currency,
            "area_sqm": area_sqm,
            "rooms": rooms,
            "district": None,
            "city": None,
            "municipality": None,
            "location_approx": None,
            "latitude": None,
            "longitude": None,
            "images": [],
            "price_valid_until": None,
            "seller_segment": _seller_segment_from_text(seller_text),
        }
        if source_numeric_id:
            item["source_numeric_id"] = source_numeric_id
        listings.append(item)

    return listings


def _parse_jsonld_offers(tree: HTMLParser, *, page_city: str | None) -> list[dict]:
    listings: list[dict] = []
    seen_ids: set[str] = set()

    for script in tree.css("script[type='application/ld+json']"):
        raw_json = (script.text() or "").strip()
        if not raw_json:
            continue
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue

        offers_block = payload.get("offers")
        if not isinstance(offers_block, dict):
            continue
        nested_offers = offers_block.get("offers")
        if not isinstance(nested_offers, list):
            continue

        for offer in nested_offers:
            if not isinstance(offer, dict):
                continue
            source_url = str(offer.get("url", "")).strip()
            if not _is_olx_url(source_url):
                continue
            source_listing_id = _extract_olx_listing_id(source_url)
            if not source_listing_id or source_listing_id in seen_ids:
                continue
            seen_ids.add(source_listing_id)

            evidence = " ".join(
                [
                    str(offer.get("name", "")),
                    str(offer.get("description", "")),
                    str(offer.get("seller", "")),
                ]
            )
            price_value = offer.get("price")
            price_total = float(price_value) if isinstance(price_value, int | float) else None
            price_currency = str(offer.get("priceCurrency", "")).strip() or "PLN"
            district = _extract_district(offer.get("areaServed"))
            location_approx = _build_location_approx(city=page_city, district=district)
            images = _extract_images(offer.get("image"))
            price_valid_until = str(offer.get("priceValidUntil", "")).strip() or None
            area_sqm = _extract_area_sqm(evidence)
            rooms = _extract_rooms_from_text(evidence)
            price_per_sqm_source = _extract_price_per_sqm(evidence)

            listings.append(
                {
                    "source": "olx",
                    "source_listing_id": source_listing_id,
                    "source_url": source_url,
                    "title": str(offer.get("name", "")).strip(),
                    "description": str(offer.get("description", "")).strip(),
                    "price_total": price_total,
                    "price_per_sqm_source": price_per_sqm_source,
                    "currency": price_currency,
                    "area_sqm": area_sqm,
                    "rooms": rooms,
                    "district": district,
                    "city": page_city,
                    "municipality": page_city,
                    "location_approx": location_approx,
                    "latitude": None,
                    "longitude": None,
                    "images": images,
                    "price_valid_until": price_valid_until,
                    "seller_segment": _seller_segment_from_text(evidence),
                }
            )

    return listings


def _normalize_olx_url(url: str) -> str:
    cleaned = url.strip()
    if cleaned.startswith("//"):
        return f"https:{cleaned}"
    if cleaned.startswith("/"):
        return f"https://www.olx.pl{cleaned}"
    return cleaned


def _is_olx_url(url: str) -> bool:
    """Accept absolute olx.pl URLs (any subdomain) and site-relative paths only."""
    if not url:
        return False
    if url.startswith("//"):
        host = (urlparse(f"https:{url}").hostname or "").casefold()
        return host == "olx.pl" or host.endswith(".olx.pl")
    if url.startswith("/"):
        return True
    host = (urlparse(url).hostname or "").casefold()
    return host == "olx.pl" or host.endswith(".olx.pl")


def _extract_olx_listing_id(source_url: str) -> str:
    if not _is_olx_url(source_url):
        return ""
    clean_url = source_url.split("?", 1)[0].split("#", 1)[0]
    marker = "-ID"
    marker_index = clean_url.rfind(marker)
    if marker_index == -1:
        return ""
    suffix = clean_url[marker_index + len(marker) :]
    raw_id = suffix.split(".html", 1)[0].split("/", 1)[0].strip()
    if not raw_id:
        return ""
    return f"olx-{raw_id}"


def _extract_price_fields(text: str) -> tuple[float | None, str | None]:
    if not text:
        return None, None
    normalized = text.replace("\xa0", " ")
    # Collapse Polish dot/space thousands separators ("450.000 zł", "1 200 000 zł")
    # while leaving decimal prices like "2500.50 zł" intact.
    normalized = re.sub(r"(?<=\d)[.\s](?=\d{3}(?!\d))", "", normalized)
    match = re.search(
        r"(\d+(?:[.,]\d+)?)\s*(zł|pln|zl)(?![\s]*(?:/|za\s*)m(?:²|2|\b))",
        normalized,
        flags=re.IGNORECASE,
    )
    if not match:
        return None, None
    raw_num = match.group(1).replace(",", ".")
    try:
        return float(raw_num), "PLN"
    except ValueError:
        return None, None


def _extract_district(area_served: object) -> str | None:
    if isinstance(area_served, dict):
        value = str(area_served.get("name", "")).strip()
        return value or None
    if isinstance(area_served, str):
        value = area_served.strip()
        return value or None
    return None


def _extract_images(image_value: object) -> list[str]:
    if isinstance(image_value, list):
        return [str(item).strip() for item in image_value if str(item).strip()]
    if isinstance(image_value, str):
        value = image_value.strip()
        return [value] if value else []
    return []


def _extract_detail_description(tree: HTMLParser) -> str | None:
    for script in tree.css("script[type='application/ld+json']"):
        raw_json = (script.text() or "").strip()
        if not raw_json:
            continue
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        description = str(payload.get("description", "")).strip()
        if description:
            return description

    description_node = tree.css_first("[data-cy='ad_description']")
    if description_node is None:
        return None
    text = description_node.text(separator=" ", strip=True)
    return text or None


def _extract_detail_parameters(tree: HTMLParser) -> tuple[dict[str, str], list[str]]:
    parameters: dict[str, str] = {}
    seller_badges: list[str] = []

    for node in tree.css("p[data-nx-name='P3']"):
        text = _clean_p3_text(node.text(separator=" ", strip=True))
        if not text:
            continue

        key_value_match = re.match(r"^([^:]{1,80}):\s+(.+)$", text)
        if key_value_match is not None:
            key = key_value_match.group(1).strip()
            value = key_value_match.group(2).strip()
            normalized_key = key.casefold()
            if _is_valid_parameter_key(normalized_key) and value:
                parameters[normalized_key] = value
                continue
        seller_badges.append(text)

    return parameters, seller_badges


def _clean_p3_text(text: str) -> str:
    normalized = re.sub(r"\s+", " ", text).strip()
    normalized = re.sub(r"^\s*\.css-[^{]+\{[^}]*\}\s*", "", normalized)
    return normalized.strip()


def _is_valid_parameter_key(key: str) -> bool:
    if not key or key.startswith(".css"):
        return False
    if len(key) > 80:
        return False
    return bool(re.search(r"[a-ząćęłńóśźż]", key, flags=re.IGNORECASE))


def _extract_area_sqm(area_text: str | None) -> float | None:
    if not area_text:
        return None
    normalized = area_text.replace(",", ".")
    # Polish listings group thousands with a dot or space ("1.200 m²"). Collapse the
    # separator only when it groups exactly three digits, so "45.50" stays a decimal.
    normalized = re.sub(r"(?<=\d)[.\s](?=\d{3}(?!\d))", "", normalized)
    match = re.search(r"(\d{1,8}(?:\.\d{1,2})?)\s*(?:m2|m\^2|m²)", normalized, re.IGNORECASE)
    if match is None:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _extract_price_per_sqm(price_per_sqm_text: str | None) -> float | None:
    if not price_per_sqm_text:
        return None
    normalized = price_per_sqm_text.replace("\xa0", " ")
    match = re.search(
        r"(\d[\d\s]*(?:[.,]\d+)?)\s*(?:zł|pln|zl)?[\s]*(?:/|za\s*)m(?:²|2|\b)",
        normalized,
        flags=re.IGNORECASE,
    )
    if match is None:
        match = re.search(r"^\s*(\d[\d\s]*(?:[.,]\d+)?)\s*$", normalized)
    if match is None:
        return None
    value = match.group(1).replace(" ", "").replace(",", ".")
    try:
        return float(value)
    except ValueError:
        return None


def _extract_rooms(rooms_text: str | None) -> float | None:
    if not rooms_text:
        return None
    normalized = rooms_text.casefold()
    if "kawaler" in normalized:
        return 1.0
    match = re.search(r"(\d+(?:[.,]\d+)?)", normalized)
    if match is None:
        return None
    try:
        return float(match.group(1).replace(",", "."))
    except ValueError:
        return None


def _extract_rooms_from_room_type(room_type_text: str | None) -> float | None:
    if not room_type_text:
        return None
    return 1.0


def _extract_rooms_from_text(text: str | None) -> float | None:
    if not text:
        return None
    normalized = text.replace("\xa0", " ").casefold()
    match = re.search(
        r"\b(\d{1,2}(?:[.,]\d+)?)\s*(?:pok(?:oi|oje|ój|ojowe)?|pok\.)(?=\W|$)",
        normalized,
    )
    if match is not None:
        try:
            val = float(match.group(1).replace(",", "."))
            if 1.0 <= val <= 20.0:
                return val
        except ValueError:
            pass
    if re.search(r"\b(kawalerka|kawalerk[aęi]|garsoniera|garsonier[aęi])\b", normalized):
        return 1.0
    return None


def _extract_floor_from_text(text: str | None) -> str | None:
    if not text:
        return None
    normalized = text.replace("\xa0", " ").casefold()
    match = re.search(r"\b(\d{1,2})\s*pi(?:e|ę)tr(?:ze|o|a)\b", normalized)
    if match is not None:
        return match.group(1)
    if re.search(r"\bna parterze\b", normalized):
        return "0"
    return None


def _extract_additional_rent(
    *, detail_params: dict[str, str], evidence_text: str | None
) -> tuple[float | None, str | None]:
    for key, value in detail_params.items():
        normalized_key = key.casefold()
        is_additional_czynsz = "czynsz" in normalized_key and (
            "dodatk" in normalized_key or "administr" in normalized_key
        )
        if is_additional_czynsz:
            parsed = _extract_price_fields(value)
            if parsed[0] is not None:
                return parsed
        if "opłat" in normalized_key and "administr" in normalized_key:
            parsed = _extract_price_fields(value)
            if parsed[0] is not None:
                return parsed

    # Sale listings have a "rynek" param and should not scrape description text
    # for recurring admin rent ("czynsz administracyjny wliczony ... 625 000 zł").
    if not evidence_text or "rynek" in {k.casefold() for k in detail_params}:
        return None, None

    normalized_text = evidence_text.replace("\xa0", " ")
    match = re.search(
        (
            r"(?:czynsz\s+administracyjny|czynsz\s*\(dodatkowo\)|"
            r"op(?:ł|l)ata\s+administracyjna|op(?:ł|l)aty\s+administracyjne)"
            r"(?!\s*(?:wliczon|zawart|w\s+cenie))"
            r"\s*(?:[:=-]|wynosi|ok\.?|oko(?:ł|l)o|to)?\s*"
            r"(\d[\d\s]{0,6}(?:[.,]\d{1,2})?)\s*(zł|pln)"
        ),
        normalized_text,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None, None
    raw_num = match.group(1).replace(" ", "").replace(",", ".")
    try:
        amount = float(raw_num)
    except ValueError:
        return None, None
    if amount <= 0 or amount > 5000:
        return None, None
    return amount, "PLN"


def _extract_yes_no(text: str | None) -> bool | None:
    if not text:
        return None
    normalized = text.strip().casefold()
    if not normalized:
        return None
    if re.match(r"^tak(?:\b|$)", normalized):
        return True
    if re.match(r"^nie(?:\b|$)", normalized):
        return False
    return None


def _extract_parking(parking_text: str | None) -> bool | None:
    """Parking values are free text ("tak", "nie", "brak", "w garażu", "do ustalenia").

    Presence of the key does not mean a parking spot: explicit negatives return False
    and ambiguous values return None instead of defaulting to True.
    """
    if not parking_text or not parking_text.strip():
        return None
    answer = _extract_yes_no(parking_text)
    if answer is not None:
        return answer
    normalized = parking_text.casefold()
    if re.search(r"\b(?:brak|bez\s+(?:parking\w*|miejsc\w*))\b", normalized):
        return False
    if re.search(r"\b(?:do\s+ustalenia|uzgodnien\w*|inne)\b", normalized):
        return None
    if re.search(
        r"(?:gara[zż]|podziemn|naziemn|niezadaszon|zewn[eę]trzn|parking|miejsc|ulic|prywatn|strze[zż]on)",
        normalized,
    ):
        return True
    return None


def _extract_building_floors(text: str | None) -> int | None:
    if not text:
        return None
    normalized = text.casefold()
    if "dwupiętrowy" in normalized or "dwu piętrowy" in normalized:
        return 2
    if "jednopiętrowy" in normalized or "jedno piętrowy" in normalized:
        return 1
    if "parterowy z użytkowym poddaszem" in normalized:
        return 1
    if "parterowy" in normalized:
        return 0
    return None


def _extract_seller_name(tree: HTMLParser) -> str | None:
    node = tree.css_first("[data-testid='user-profile-user-name']")
    if node is None:
        return None
    value = node.text(separator=" ", strip=True)
    return value or None


def _extract_seller_profile_url(tree: HTMLParser) -> str | None:
    node = tree.css_first("a[data-testid='user-profile-link'][href]")
    if node is None:
        return None
    raw_url = (node.attributes.get("href") or "").strip()
    if not raw_url:
        return None
    if raw_url.startswith("/"):
        return f"https://www.olx.pl{raw_url}"
    return raw_url


def _extract_detail_title(tree: HTMLParser) -> str | None:
    for script in tree.css("script[type='application/ld+json']"):
        raw_json = (script.text() or "").strip()
        if not raw_json:
            continue
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        title = str(payload.get("name", "")).strip()
        if title:
            return title
    return None


def _extract_page_city(tree: HTMLParser) -> str | None:
    breadcrumb_city = None
    for script in tree.css("script[type='application/ld+json']"):
        raw_json = (script.text() or "").strip()
        if not raw_json:
            continue
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        content_location = payload.get("contentLocation")
        if isinstance(content_location, dict):
            city = str(content_location.get("name", "")).strip()
            if city:
                return city

        if payload.get("@type") == "BreadcrumbList":
            items = payload.get("itemListElement", [])
            if not isinstance(items, list):
                continue
            for item in reversed(items):
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if " - " in name:
                    candidate = name.split(" - ")[-1].strip()
                    if candidate and candidate not in {"Małopolskie", "Polska"}:
                        breadcrumb_city = candidate
                        break
                elif name in {
                    "Kraków",
                    "Wieliczka",
                    "Skawina",
                    "Niepołomice",
                    "Zabierzów",
                    "Zielonki",
                    "Świątniki Górne",
                }:
                    breadcrumb_city = name
                    break

    return breadcrumb_city


def _build_location_approx(*, city: str | None, district: str | None) -> str | None:
    if city and district:
        return f"{city}, {district}"
    return city or district


def _merge_card_and_jsonld(card_listings: list[dict], jsonld_listings: list[dict]) -> list[dict]:
    if not card_listings:
        return jsonld_listings
    if not jsonld_listings:
        return card_listings

    by_id = {
        str(item.get("source_listing_id", "")).strip(): item
        for item in jsonld_listings
        if str(item.get("source_listing_id", "")).strip()
    }
    merged: list[dict] = []
    seen: set[str] = set()

    for card in card_listings:
        listing_id = str(card.get("source_listing_id", "")).strip()
        if not listing_id or listing_id in seen:
            continue
        seen.add(listing_id)
        enriched = dict(card)
        if listing_id in by_id:
            jsonld = by_id[listing_id]
            enriched["title"] = jsonld.get("title") or enriched.get("title")
            enriched["description"] = jsonld.get("description") or enriched.get("description")
            # Structured seller data is authoritative over card badge text: a card
            # can say "Osoba prywatna" while the ad itself is a business listing.
            # `unknown` is "no signal", not a classification, so it never wins.
            jsonld_seller = jsonld.get("seller_segment")
            if jsonld_seller and jsonld_seller != "unknown":
                enriched["seller_segment"] = jsonld_seller
            if jsonld.get("seller_type"):
                enriched["seller_type"] = jsonld["seller_type"]
            enriched["price_total"] = jsonld.get("price_total") or enriched.get("price_total")
            enriched["price_per_sqm_source"] = jsonld.get("price_per_sqm_source") or enriched.get(
                "price_per_sqm_source"
            )
            enriched["currency"] = jsonld.get("currency") or enriched.get("currency")
            enriched["area_sqm"] = jsonld.get("area_sqm") or enriched.get("area_sqm")
            enriched["rooms"] = enriched.get("rooms") or jsonld.get("rooms")
            enriched["district"] = jsonld.get("district") or enriched.get("district")
            enriched["city"] = jsonld.get("city") or enriched.get("city")
            enriched["municipality"] = jsonld.get("municipality") or enriched.get("municipality")
            enriched["location_approx"] = jsonld.get("location_approx") or enriched.get(
                "location_approx"
            )
            enriched["latitude"] = (
                jsonld.get("latitude")
                if jsonld.get("latitude") is not None
                else enriched.get("latitude")
            )
            enriched["longitude"] = (
                jsonld.get("longitude")
                if jsonld.get("longitude") is not None
                else enriched.get("longitude")
            )
            enriched["images"] = jsonld.get("images") or []
            enriched["price_valid_until"] = jsonld.get("price_valid_until")
        merged.append(enriched)

    for item in jsonld_listings:
        listing_id = str(item.get("source_listing_id", "")).strip()
        if listing_id and listing_id not in seen:
            seen.add(listing_id)
            merged.append(item)

    return merged


def _nested_get(value: object, *keys: str) -> object:
    """Walk nested dicts without raising on unexpected shapes."""
    current: object = value
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _clean_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def _normalize_js_escapes(match: re.Match[str]) -> str:
    escape = match.group(1)
    if escape == "'":
        return "'"
    if escape.startswith("x") and len(escape) == 3:
        return f"\\u00{escape[1:]}"
    return match.group(0)


def _decode_prerendered_state(tree: HTMLParser) -> dict | None:
    """Decode `window.__PRERENDERED_STATE__` from a search or detail page."""
    decoder = json.JSONDecoder(strict=False)
    for script in tree.css("script"):
        text = script.text()
        if not text or "__PRERENDERED_STATE__" not in text:
            continue
        for match in re.finditer(r"__PRERENDERED_STATE__\s*=\s*", text):
            pos = match.end()
            try:
                decoded, _ = decoder.raw_decode(text, pos)
                if isinstance(decoded, str):
                    decoded = json.loads(decoded, strict=False)
                if isinstance(decoded, dict):
                    return decoded
            except Exception:
                pass

            string_match = re.match(r'"((?:[^"\\]+|\\.)*)"', text[pos:], re.S)
            if not string_match:
                continue
            normalized_raw = re.sub(
                r"\\(x[0-9a-fA-F]{2}|.)",
                _normalize_js_escapes,
                string_match.group(1),
            )
            try:
                decoded_str = json.loads(f'"{normalized_raw}"', strict=False)
                state = json.loads(decoded_str, strict=False)
                if isinstance(state, dict):
                    return state
            except Exception:
                continue
    return None


def _detail_ad_state(tree: HTMLParser) -> dict:
    """Return the ad object from a detail page (or an empty dict)."""
    state = _decode_prerendered_state(tree)
    if not state:
        return {}
    detail_ad = _nested_get(state, "ad", "ad")
    if isinstance(detail_ad, dict) and detail_ad:
        return detail_ad
    # Some page variants reuse the search-page shape.
    ads = _nested_get(state, "listing", "listing", "ads")
    if isinstance(ads, list) and ads and isinstance(ads[0], dict):
        return ads[0]
    return {}


def _extract_search_metadata_from_state(state: dict | None) -> SearchPageMetadata:
    if not isinstance(state, dict):
        return SearchPageMetadata()
    listing_state = _nested_get(state, "listing", "listing")
    if not isinstance(listing_state, dict):
        return SearchPageMetadata()

    links = listing_state.get("links")
    has_next = bool(links.get("next")) if isinstance(links, dict) else None
    ads = listing_state.get("ads")
    ads_count = len(ads) if isinstance(ads, list) else None

    exp = listing_state.get("expansionListing")
    if not isinstance(exp, dict):
        alt_exp = _nested_get(state, "listing", "expansionListing")
        if isinstance(alt_exp, dict):
            exp = alt_exp
    expansion_ads = exp.get("ads") if isinstance(exp, dict) else None
    expansion_ads_count = len(expansion_ads) if isinstance(expansion_ads, list) else None

    return SearchPageMetadata(
        total_elements=_as_int(listing_state.get("totalElements")),
        visible_elements=_as_int(listing_state.get("visibleElements")),
        total_pages=_as_int(listing_state.get("totalPages")),
        page_number=_as_int(listing_state.get("pageNumber")),
        has_next=has_next,
        ads_count=ads_count,
        expansion_ads_count=expansion_ads_count,
    )


def _extract_prerendered_ads(
    state: dict | None,
) -> tuple[dict[str, dict], list[tuple[str, str, dict]]]:
    if not isinstance(state, dict):
        return {}, []

    ads = _nested_get(state, "listing", "listing", "ads")
    if not isinstance(ads, list):
        # Malformed or reshaped state: fall back to the card parser
        # instead of crashing the whole crawl.
        return {}, []

    prerendered_data: dict[str, dict] = {}
    standalone_ads: list[tuple[str, str, dict]] = []
    seen_standalone_ids: set[str] = set()

    for ad in ads:
        if not isinstance(ad, dict):
            continue
        ad_id = str(ad.get("id") or "").strip()
        raw_ad_url = _normalize_olx_url(str(ad.get("url") or ""))
        lookup_url = raw_ad_url or _normalize_olx_url(str(ad.get("urlPath") or ""))
        short_id = _extract_olx_listing_id(lookup_url)
        if not ad_id and not short_id:
            continue

        params_raw = ad.get("params") or []
        params_dict: dict[str, str] = {}
        if isinstance(params_raw, list):
            for p in params_raw:
                if isinstance(p, dict) and "name" in p and "value" in p:
                    params_dict[str(p["name"]).casefold()] = str(p["value"]).strip()

        desc = str(ad.get("description") or "").replace("<br />", "\n").strip()
        title = str(ad.get("title") or "").strip()
        is_business = ad.get("isBusiness")
        seller_segment = None
        if is_business is False:
            seller_segment = "private"
        elif is_business is True:
            seller_segment = "professional"

        promotion = ad.get("promotion")
        is_promoted = bool(
            ad.get("isPromoted") is True
            or (isinstance(promotion, dict) and promotion.get("top_ad") is True)
        )
        seller_name = _clean_text(_nested_get(ad, "user", "name"))

        price_obj = ad.get("price")
        price_total = None
        currency = None
        if isinstance(price_obj, dict):
            regular_price = price_obj.get("regularPrice")
            if isinstance(regular_price, dict):
                val = regular_price.get("value")
                if isinstance(val, int | float) and not isinstance(val, bool):
                    price_total = float(val)
                curr_code = regular_price.get("currencyCode")
                if curr_code:
                    currency = str(curr_code).strip()
            if price_total is None and price_obj.get("displayValue"):
                p_tot, curr = _extract_price_fields(str(price_obj["displayValue"]))
                price_total = p_tot
                currency = curr or currency

        loc = ad.get("location")
        if not isinstance(loc, dict):
            loc = {}
        map_obj = ad.get("map")
        if not isinstance(map_obj, dict):
            map_obj = {}

        evidence_text = " ".join(part for part in [title, desc] if part).strip()
        rent_additional, rent_additional_currency = _extract_additional_rent(
            detail_params=params_dict,
            evidence_text=evidence_text or None,
        )

        entry = {
            "detail_params": params_dict,
            "description": desc,
            "title": title,
            "seller_segment": seller_segment,
            "seller_name": seller_name,
            "is_promoted": is_promoted,
            "price_total": price_total,
            "currency": currency,
            "city": _clean_text(loc.get("cityName")),
            "district": _clean_text(loc.get("districtName")),
            "location_approx": _clean_text(loc.get("pathName")),
            "latitude": _as_float(map_obj.get("lat")),
            "longitude": _as_float(map_obj.get("lon")),
            "building_type": _clean_text(params_dict.get("rodzaj zabudowy")),
            "market_type": _clean_text(params_dict.get("rynek")),
            "furnished": _extract_yes_no(params_dict.get("umeblowane")),
            "rent_additional": rent_additional,
            "rent_additional_currency": rent_additional_currency,
            "images": _extract_images(ad.get("photos")),
            "price_valid_until": _clean_text(ad.get("validToTime")),
        }
        if ad_id:
            prerendered_data.setdefault(f"olx-{ad_id}", entry)
            prerendered_data.setdefault(ad_id, entry)
        if short_id:
            prerendered_data.setdefault(short_id, entry)

        standalone_id = (
            _extract_olx_listing_id(raw_ad_url) if raw_ad_url and _is_olx_url(raw_ad_url) else ""
        )
        if standalone_id and standalone_id not in seen_standalone_ids:
            seen_standalone_ids.add(standalone_id)
            standalone_ads.append((standalone_id, raw_ad_url, entry))

    return prerendered_data, standalone_ads


def _parse_prerendered_state(tree: HTMLParser) -> dict[str, dict]:
    prerendered_data, _ = _extract_prerendered_ads(_decode_prerendered_state(tree))
    return prerendered_data


def _apply_prerendered_data(item: dict, data: dict) -> None:
    if data.get("description"):
        item["description"] = data["description"]
    if data.get("title") and not item.get("title"):
        item["title"] = data["title"]
    # `isBusiness` from the prerendered state is source data, not a text
    # heuristic: it wins over a seller badge parsed from the card.
    if data.get("seller_segment"):
        item["seller_segment"] = data["seller_segment"]
    if data.get("seller_name"):
        item["seller_name"] = data["seller_name"]
    if "is_promoted" in data:
        item["is_promoted"] = data["is_promoted"]

    if data.get("city"):
        item["city"] = data["city"]
        item["municipality"] = data["city"]
    if data.get("district") and (not item.get("district") or item.get("district") == "Kraków"):
        item["district"] = data["district"]
    if data.get("location_approx") and (
        not item.get("location_approx") or item.get("location_approx") == item.get("city")
    ):
        item["location_approx"] = data["location_approx"]
    elif (
        not item.get("location_approx") or item.get("location_approx") == item.get("city")
    ) and item.get("district"):
        item["location_approx"] = _build_location_approx(
            city=item.get("city"), district=item.get("district")
        )
    if data.get("latitude") is not None and item.get("latitude") is None:
        item["latitude"] = data["latitude"]
    if data.get("longitude") is not None and item.get("longitude") is None:
        item["longitude"] = data["longitude"]

    if data.get("price_total") is not None:
        item["price_total"] = data["price_total"]
        if data.get("currency"):
            item["currency"] = data["currency"]

    if data.get("images") and not item.get("images"):
        item["images"] = data["images"]
    if data.get("price_valid_until") and not item.get("price_valid_until"):
        item["price_valid_until"] = data["price_valid_until"]

    # Use parser regexes on detail_params if available!
    params = data.get("detail_params", {})
    if params:
        item["detail_params"] = params
        prerendered_area = _extract_area_sqm(params.get("powierzchnia"))
        if prerendered_area is not None:
            item["area_sqm"] = prerendered_area
        prerendered_rooms = _extract_rooms(params.get("liczba pokoi"))
        if prerendered_rooms is not None:
            item["rooms"] = prerendered_rooms
        prerendered_floor = params.get("poziom") or params.get("piętro")
        if prerendered_floor:
            item["floor"] = prerendered_floor
        prerendered_sqm = _extract_price_per_sqm(
            params.get("cena za m²") or params.get("price_per_m")
        )
        if prerendered_sqm is not None:
            item["price_per_sqm_source"] = prerendered_sqm

    if data.get("building_type") is not None:
        item["building_type"] = data["building_type"]
    if data.get("market_type") is not None:
        item["market_type"] = data["market_type"]
    if data.get("furnished") is not None:
        item["furnished"] = data["furnished"]
    if data.get("rent_additional") is not None:
        item["rent_additional"] = data["rent_additional"]
        if data.get("rent_additional_currency"):
            item["rent_additional_currency"] = data["rent_additional_currency"]


def _merge_with_prerendered(
    merged: list[dict],
    prerendered_state: dict[str, dict],
    prerendered_ads: list[tuple[str, str, dict]] | None = None,
) -> list[dict]:
    seen_ids: set[str] = set()
    matched_entries: set[int] = set()

    for item in merged:
        listing_id = str(item.get("source_listing_id") or "").strip()
        numeric_id = str(item.get("source_numeric_id") or "").strip()
        if listing_id:
            seen_ids.add(listing_id)

        data = prerendered_state.get(listing_id) if listing_id else None
        if not data and numeric_id:
            data = prerendered_state.get(numeric_id)
        if data:
            matched_entries.add(id(data))
            _apply_prerendered_data(item, data)

        item.pop("source_numeric_id", None)

    for standalone_id, source_url, data in prerendered_ads or ():
        if standalone_id in seen_ids or id(data) in matched_entries:
            continue
        seen_ids.add(standalone_id)
        matched_entries.add(id(data))
        item = {
            "source": "olx",
            "source_listing_id": standalone_id,
            "source_url": source_url,
            "title": "",
            "description": "",
            "price_total": None,
            "price_per_sqm_source": None,
            "currency": None,
            "area_sqm": None,
            "rooms": None,
            "district": None,
            "city": None,
            "municipality": None,
            "location_approx": None,
            "latitude": None,
            "longitude": None,
            "images": [],
            "price_valid_until": None,
            "seller_segment": "unknown",
        }
        _apply_prerendered_data(item, data)
        item.pop("source_numeric_id", None)
        merged.append(item)

    return merged


KRAKOW_DISTRICTS: frozenset[str] = frozenset(
    {
        "Stare Miasto",
        "Grzegórzki",
        "Prądnik Czerwony",
        "Prądnik Biały",
        "Krowodrza",
        "Bronowice",
        "Zwierzyniec",
        "Dębniki",
        "Łagiewniki-Borek Fałęcki",
        "Swoszowice",
        "Podgórze Duchackie",
        "Bieżanów-Prokocim",
        "Podgórze",
        "Czyżyny",
        "Mistrzejowice",
        "Bieńczyce",
        "Wzgórza Krzesławickie",
        "Nowa Huta",
    }
)

NEARBY_MUNICIPALITIES: frozenset[str] = frozenset(
    {
        "Wieliczka",
        "Skawina",
        "Niepołomice",
        "Zabierzów",
        "Zielonki",
        "Świątniki Górne",
    }
)

_WORD_BOUNDARY_PREFIX = r"(?i)(?:^|[^a-zA-Z0-9ąćęłńóśźżĄĆĘŁŃÓŚŹŻ])"
_WORD_BOUNDARY_SUFFIX = r"(?:$|[^a-zA-Z0-9ąćęłńóśźżĄĆĘŁŃÓŚŹŻ])"


def _compile_district_rule(core_pattern: str, district: str) -> tuple[re.Pattern[str], str]:
    return (
        re.compile(f"{_WORD_BOUNDARY_PREFIX}{core_pattern}{_WORD_BOUNDARY_SUFFIX}"),
        district,
    )


DISTRICT_EXTRACTION_RULES: list[tuple[re.Pattern[str], str]] = [
    _compile_district_rule(r"pr[aą]dnik(?:u|a|iem)?\s+czerwon(?:y|ym|ego)", "Prądnik Czerwony"),
    _compile_district_rule(r"pr[aą]dnik(?:u|a|iem)?\s+bia[lł](?:y|ym|ego)", "Prądnik Biały"),
    _compile_district_rule(r"podg[oó]rz(?:e|u|a|em)\s+duchack(?:ie|im|iego)", "Podgórze Duchackie"),
    _compile_district_rule(r"wol[aię]?\s+duchack[a-ząćęłńóśźż]*", "Podgórze Duchackie"),
    _compile_district_rule(r"piask(?:i|ach)\s+now(?:e|ych)", "Podgórze Duchackie"),
    _compile_district_rule(r"kurdwan[oó]w(?:ie|a)?", "Podgórze Duchackie"),
    _compile_district_rule(
        r"star(?:e|ego|ym|emu)\s+(?:miast(?:o|a|u|em)|mie[sś]cie)", "Stare Miasto"
    ),
    _compile_district_rule(r"kleparz(?:u|a)?", "Stare Miasto"),
    _compile_district_rule(r"kazimierz(?:u|a)?", "Stare Miasto"),
    _compile_district_rule(r"[lł]agiewnik(?:i|ach|ami|om)?", "Łagiewniki-Borek Fałęcki"),
    _compile_district_rule(
        r"(?:borek|borku|borka)\s+fa[lł][eę]ck(?:i|im|iego)", "Łagiewniki-Borek Fałęcki"
    ),
    _compile_district_rule(r"bie[zż]an[oó]w(?:ie)?", "Bieżanów-Prokocim"),
    _compile_district_rule(r"prokocim(?:iu|ia|iem)?", "Bieżanów-Prokocim"),
    _compile_district_rule(r"koz[lł][oó]w(?:ek|ku)", "Bieżanów-Prokocim"),
    _compile_district_rule(
        r"wzg[oó]rz(?:a|ach|om|ami)?\s+krzes[lł]awick(?:ie|ich|im)", "Wzgórza Krzesławickie"
    ),
    _compile_district_rule(r"now(?:a|ej|ą)\s+hu(?:ta|cie|tę|ty)", "Nowa Huta"),
    _compile_district_rule(r"(?:star[aej]\s+)?krowodrz(?:a|y|ę|ą)", "Krowodrza"),
    _compile_district_rule(r"[lł]obz[oó]w(?:ie)?", "Krowodrza"),
    _compile_district_rule(r"bronowic(?:e|ach|ami|om)?", "Bronowice"),
    _compile_district_rule(r"zwierzyn(?:iec|cu|ca|cem)", "Zwierzyniec"),
    _compile_district_rule(r"wol[aię]?\s+justowsk[a-ząćęłńóśźż]*", "Zwierzyniec"),
    _compile_district_rule(r"salwator(?:ze|a)?", "Zwierzyniec"),
    _compile_district_rule(r"d[eę]bnik(?:i|ach|ami|om)?", "Dębniki"),
    _compile_district_rule(r"ruczaj(?:u|em)?", "Dębniki"),
    _compile_district_rule(r"podwawelskie(?:go|mu)?", "Dębniki"),
    _compile_district_rule(r"(?:star(?:e|ym)\s+)?podg[oó]rz(?:e|u|a|em)", "Podgórze"),
    _compile_district_rule(r"zab[lł]oci(?:e|u|a)", "Podgórze"),
    _compile_district_rule(r"czy[zż]yn(?:y|ach|ami|om)?", "Czyżyny"),
    _compile_district_rule(r"mistrzejowic(?:e|ach|ami|om)?", "Mistrzejowice"),
    _compile_district_rule(r"os(?:\.|iedle)?\s+piast[oó]w", "Mistrzejowice"),
    _compile_district_rule(r"bie[nń]czyc(?:e|ach|ami|om)?", "Bieńczyce"),
    _compile_district_rule(r"swoszowic(?:e|ach|ami|om)?", "Swoszowice"),
    _compile_district_rule(r"grzeg[oó]rz(?:ki|kach|kami|ek|kom)", "Grzegórzki"),
    _compile_district_rule(r"wieliczk(?:a|i|ce|ą)", "Wieliczka"),
    _compile_district_rule(r"skawin(?:a|y|ie|ą)", "Skawina"),
    _compile_district_rule(r"niepo[lł]omic(?:e|ach|ami|om)?", "Niepołomice"),
    _compile_district_rule(r"zabierz[oó]w(?:ie)?", "Zabierzów"),
    _compile_district_rule(r"zielonk(?:i|ach|ami|om)", "Zielonki"),
    _compile_district_rule(r"[sś]wi[aą]tnik(?:i|ach)?\s+g[oó]rn(?:e|ych)", "Świątniki Górne"),
]


def extract_district_from_text(text: str | None) -> str | None:
    if not text:
        return None
    for pattern, district in DISTRICT_EXTRACTION_RULES:
        if pattern.search(text):
            return district
    return None


def _enrich_missing_districts(listings: list[dict], *, page_city: str | None) -> list[dict]:
    for item in listings:
        district = item.get("district")
        # If district is missing or is just the generic city name "Kraków"
        if not district or district == "Kraków":
            text_to_search = " ".join(
                part for part in [item.get("location_approx"), item.get("title")] if part
            )
            inferred = extract_district_from_text(text_to_search)
            if inferred:
                item["district"] = inferred
                if not item.get("city"):
                    if inferred in KRAKOW_DISTRICTS:
                        item["city"] = "Kraków"
                    elif inferred in NEARBY_MUNICIPALITIES:
                        item["city"] = inferred
                    elif page_city:
                        item["city"] = page_city
                if not item.get("municipality"):
                    item["municipality"] = item.get("city")
                loc = item.get("location_approx")
                if not loc or loc == item.get("city"):
                    item["location_approx"] = _build_location_approx(
                        city=item.get("city"), district=inferred
                    )
            elif not district and page_city and not item.get("city"):
                item["city"] = page_city
    return listings
