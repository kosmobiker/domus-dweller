from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

from curl_cffi import requests as curl_requests

from domus_dweller.jsonio import write_json_atomic
from domus_dweller.merge_pages import _merge_unique
from domus_dweller.sources.olx.enrich import RateLimiter
from domus_dweller.sources.olx.parser import (
    SearchPageMetadata,
    parse_search_metadata,
    parse_search_results,
)

DEFAULT_CITIES = ["krakow"]
DEFAULT_DIST_KM = 30
PERMANENT_HTTP_STATUSES = frozenset({403, 404, 410})

DEFAULT_RENT_PROPERTIES = ["mieszkania", "domy", "pokoje"]
DEFAULT_SALE_PROPERTIES = ["mieszkania", "domy"]
OLX_BASE_URL = "https://www.olx.pl/nieruchomosci"

DEFAULT_SALE_PRICE_BANDS: tuple[tuple[int | None, int | None], ...] = (
    (None, 350_000),
    (350_000, 550_000),
    (550_000, 675_000),
    (675_000, 800_000),
    (800_000, 1_200_000),
    (1_200_000, None),
)

DEFAULT_RENT_PRICE_BANDS: tuple[tuple[int | None, int | None], ...] = (
    (None, 1_800),
    (1_800, 2_200),
    (2_200, 2_450),
    (2_450, 2_750),
    (2_750, 3_050),
    (3_050, 3_600),
    (3_600, 4_800),
    (4_800, None),
)

# Source category slugs are mapped to canonical values at ingest. The seed path is
# the only place the category is known: detail URLs keep only the `CID` token, so
# losing it at this point makes flats, houses, and rooms indistinguishable.
PROPERTY_TYPE_CANONICAL = {
    "mieszkania": "flat",
    "domy": "house",
    "pokoje": "room",
}


def canonical_property_type(source_property_type: str | None) -> str:
    if not isinstance(source_property_type, str):
        return "unknown"
    return PROPERTY_TYPE_CANONICAL.get(source_property_type.strip().casefold(), "unknown")


@dataclass(frozen=True)
class Seed:
    mode: str
    city: str
    property_type: str
    seed_name: str
    base_url: str


@dataclass(frozen=True)
class SeedOutcome:
    """Outcome and coverage metrics for a single crawled seed."""

    seed_name: str
    mode: str
    city: str
    property_type: str
    outcome: str
    pages_fetched: int
    unique_listings: int
    error_message: str | None = None
    total_elements: int | None = None
    visible_elements: int | None = None


@dataclass
class CrawlSummary:
    """Aggregate run metrics and per-seed outcomes for one crawl mode."""

    mode: str
    seeds_processed: int
    pages_fetched: int
    total_unique_listings: int
    duration_seconds: float
    seed_outcomes: list[SeedOutcome] = field(default_factory=list)
    capped_seeds: int = 0
    saturation_ratio: float = 0.0


def build_seeds(
    *,
    mode: str,
    cities: list[str],
    property_types: list[str] | None = None,
    dist_km: int | None = None,
) -> list[Seed]:
    if property_types is None:
        property_types = DEFAULT_RENT_PROPERTIES if mode == "rent" else DEFAULT_SALE_PROPERTIES

    seeds: list[Seed] = []
    mode_slug = "wynajem" if mode == "rent" else "sprzedaz"
    dist_query = urlencode({"search[dist]": dist_km}) if dist_km is not None and dist_km > 0 else ""

    for city in cities:
        for prop in property_types:
            seed_name = f"{prop}_{city}"
            if prop == "pokoje":
                category_slug = "stancje-pokoje"
                base_url = f"{OLX_BASE_URL}/{category_slug}/{city}/"
            else:
                base_url = f"{OLX_BASE_URL}/{prop}/{mode_slug}/{city}/"
            if dist_query:
                sep = "&" if "?" in base_url else "?"
                base_url = f"{base_url}{sep}{dist_query}"

            seeds.append(
                Seed(
                    mode=mode,
                    city=city,
                    property_type=prop,
                    seed_name=seed_name,
                    base_url=base_url,
                )
            )
    return seeds


def build_price_band_seeds(
    seed: Seed,
    price_bands: Sequence[tuple[int | None, int | None]] | None = None,
) -> list[Seed]:
    """Expand a saturated seed into price-bounded sub-seeds for deeper pagination."""
    if price_bands is None:
        price_bands = DEFAULT_RENT_PRICE_BANDS if seed.mode == "rent" else DEFAULT_SALE_PRICE_BANDS
    band_seeds: list[Seed] = []
    for low, high in price_bands:
        params: dict[str, int] = {}
        if low is not None:
            params["search[filter_float_price:from]"] = low
        if high is not None:
            params["search[filter_float_price:to]"] = high

        query = urlencode(params)
        if query:
            sep = "&" if "?" in seed.base_url else "?"
            band_url = f"{seed.base_url}{sep}{query}"
        else:
            band_url = seed.base_url

        low_label = 0 if low is None else low
        high_label = "plus" if high is None else high
        band_seeds.append(
            Seed(
                mode=seed.mode,
                city=seed.city,
                property_type=seed.property_type,
                seed_name=f"{seed.seed_name}_p_{low_label}_{high_label}",
                base_url=band_url,
            )
        )
    return band_seeds


def fetch_page(
    url: str,
    session: curl_requests.Session | None = None,
    *,
    timeout: int = 45,
    max_retries: int = 3,
    retry_delay: float = 2.0,
    impersonate: str = "chrome120",
) -> str:
    last_error: Exception | None = None

    for attempt in range(1, max_retries + 1):
        try:
            if session is not None:
                response = session.get(url, timeout=timeout)
            else:
                response = curl_requests.get(
                    url,
                    impersonate=impersonate,
                    timeout=timeout,
                )

            if response.status_code == 200:
                return response.text

            msg = (
                f"Failed to fetch {url}: HTTP {response.status_code} "
                f"on attempt {attempt}/{max_retries}"
            )
            last_error = RuntimeError(msg)
            if response.status_code in PERMANENT_HTTP_STATUSES:
                raise last_error
        except RuntimeError as exc:
            if last_error is not None and any(
                f"HTTP {code} " in str(last_error) for code in PERMANENT_HTTP_STATUSES
            ):
                raise
            last_error = RuntimeError(
                f"Network error fetching {url} on attempt {attempt}/{max_retries}: {exc}"
            )
        except Exception as exc:  # noqa: BLE001
            last_error = RuntimeError(
                f"Network error fetching {url} on attempt {attempt}/{max_retries}: {exc}"
            )

        if attempt < max_retries:
            time.sleep(retry_delay * attempt)

    if last_error:
        raise last_error
    raise RuntimeError(f"Failed to fetch {url} after {max_retries} attempts")


def _stamp_property_type(listings: list[dict], source_property_type: str) -> None:
    """Stamp the seed's category on every parsed row, in place.

    The category is only available from the seed URL, so it must be attached
    before the rows are merged into the date's JSON artifact.
    """
    canonical = canonical_property_type(source_property_type)
    for listing in listings:
        listing["property_type"] = canonical
        listing["property_type_source"] = source_property_type


def _has_id_overlap(
    page_ids: list[str], seen_ids: set[str], threshold: float
) -> tuple[int, float, bool]:
    if not page_ids:
        return 0, 0.0, False
    overlap = sum(1 for pid in page_ids if pid in seen_ids)
    ratio = overlap / len(page_ids)
    return overlap, ratio, ratio >= threshold


def _max_optional_int(current: int | None, observed: int | None) -> int | None:
    if observed is None:
        return current
    return observed if current is None else max(current, observed)


def _check_pagination_wrap(
    *,
    seed: Seed,
    page: int,
    meta: SearchPageMetadata,
    all_page_ids: list[str],
    organic_ids: list[str],
    seen_ids: set[str],
    consecutive_organic_wraps: int,
) -> tuple[bool, int]:
    """Return `(should_stop_as_wrap, updated_consecutive_organic_wraps)`."""
    has_metadata = meta.total_pages is not None or meta.has_next is not None
    should_check_raw_wrap = not has_metadata or (
        meta.total_pages is not None and page > meta.total_pages
    )
    if page > 1 and should_check_raw_wrap:
        overlap, overlap_ratio, wrapped = _has_id_overlap(all_page_ids, seen_ids, 0.6)
        if wrapped:
            print(
                f"[OLX {seed.mode}] Pagination loop detected at {seed.seed_name} "
                f"page {page} ({overlap}/{len(all_page_ids)} duplicates, "
                f"{overlap_ratio:.0%}), stopping this seed"
            )
            return True, 0

    if not has_metadata:
        return False, 0

    if page > 1 and len(organic_ids) >= 8:
        overlap, overlap_ratio, high_overlap = _has_id_overlap(organic_ids, seen_ids, 0.85)
        if high_overlap:
            updated = consecutive_organic_wraps + 1
            if updated >= 2:
                print(
                    f"[OLX {seed.mode}] Organic pagination loop detected at "
                    f"{seed.seed_name} page {page} ({overlap}/{len(organic_ids)} "
                    f"organic duplicates, {overlap_ratio:.0%}), stopping this seed"
                )
                return True, updated
            return False, updated

    return False, 0


def _crawl_seed(
    seed: Seed,
    *,
    max_pages: int,
    raw_dir: Path,
    parsed_dir: Path,
    session: curl_requests.Session | None = None,
    rate_limiter: RateLimiter | None = None,
) -> tuple[int, int, list[Path], SeedOutcome]:
    """Crawl a single seed sequentially up to max_pages.

    Returns (pages_fetched, total_items_extracted, parsed_files_written, seed_outcome).
    The written paths are returned so the merge step only reads files produced by
    this run; globbing the date directory would re-merge page files left behind
    by an earlier attempt for the same date.
    """
    seen_ids: set[str] = set()
    pages_fetched = 0
    total_items = 0
    written_paths: list[Path] = []
    outcome = "ok"
    error_message: str | None = None
    max_total_elements: int | None = None
    max_visible_elements: int | None = None
    consecutive_organic_wraps = 0

    print(f"[OLX {seed.mode}] Seed {seed.seed_name}")

    for page in range(1, max_pages + 1):
        sep = "&" if "?" in seed.base_url else "?"
        url = f"{seed.base_url}{sep}page={page}"
        raw_path = raw_dir / f"olx_{seed.mode}_{seed.seed_name}_page_{page}.html"
        parsed_path = parsed_dir / f"olx_{seed.mode}_{seed.seed_name}_page_{page}.json"

        print(f"[OLX {seed.mode}] Fetch {seed.seed_name} page {page}/{max_pages}")
        try:
            if rate_limiter is not None:
                rate_limiter.acquire()
            html = fetch_page(url, session=session)
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path.write_text(html, encoding="utf-8")
        except Exception as exc:
            print(
                f"[OLX {seed.mode}] Fetch failed for {seed.seed_name} page {page}: {exc}, "
                "stopping seed"
            )
            if raw_path.exists():
                raw_path.unlink()
            outcome = "fetch_error"
            error_message = str(exc)
            break

        pages_fetched += 1
        print(f"[OLX {seed.mode}] Parse {seed.seed_name} page {page}/{max_pages}")
        meta = parse_search_metadata(html)
        max_total_elements = _max_optional_int(max_total_elements, meta.total_elements)
        max_visible_elements = _max_optional_int(max_visible_elements, meta.visible_elements)
        listings = parse_search_results(html)
        _stamp_property_type(listings, seed.property_type)

        if not listings:
            print(
                f"[OLX {seed.mode}] Empty parsed page at {seed.seed_name} page {page}, "
                "stopping this seed"
            )
            if raw_path.exists():
                raw_path.unlink()
            outcome = "empty" if page == 1 else "ok"
            break

        # Check for pagination loop / wrapping (e.g. OLX repeating earlier pages)
        all_page_ids = [
            pid for item in listings if (pid := str(item.get("source_listing_id") or "").strip())
        ]
        organic_ids = [
            pid
            for item in listings
            if not item.get("is_promoted")
            and (pid := str(item.get("source_listing_id") or "").strip())
        ]
        has_metadata = meta.total_pages is not None or meta.has_next is not None

        wrapped, consecutive_organic_wraps = _check_pagination_wrap(
            seed=seed,
            page=page,
            meta=meta,
            all_page_ids=all_page_ids,
            organic_ids=organic_ids,
            seen_ids=seen_ids,
            consecutive_organic_wraps=consecutive_organic_wraps,
        )
        if wrapped:
            if raw_path.exists():
                raw_path.unlink()
            outcome = "wrap"
            break

        seen_ids.update(all_page_ids)
        parsed_path.parent.mkdir(parents=True, exist_ok=True)
        parsed_path.write_text(
            json.dumps(listings, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        written_paths.append(parsed_path)
        total_items += len(listings)
        print(f"Wrote {len(listings)} parsed listings to {parsed_path}")

        if has_metadata and (
            meta.has_next is False or (meta.total_pages is not None and page >= meta.total_pages)
        ):
            eff_visible = (
                meta.visible_elements if meta.visible_elements is not None else max_visible_elements
            )
            eff_total = (
                meta.total_elements if meta.total_elements is not None else max_total_elements
            )
            hit_ceiling = (eff_visible is not None and eff_visible > (eff_total or 1000)) or (
                eff_total is not None
                and eff_total >= 1000
                and meta.total_pages is not None
                and page >= meta.total_pages
            )
            outcome = "page_cap" if hit_ceiling else "ok"
            break
    else:
        if max_pages > 0:
            outcome = "page_cap"

    seed_outcome = SeedOutcome(
        seed_name=seed.seed_name,
        mode=seed.mode,
        city=seed.city,
        property_type=seed.property_type,
        outcome=outcome,
        pages_fetched=pages_fetched,
        unique_listings=len(seen_ids),
        error_message=error_message,
        total_elements=max_total_elements,
        visible_elements=max_visible_elements,
    )
    return pages_fetched, total_items, written_paths, seed_outcome


def _crawl_seeds(
    seeds: list[Seed],
    *,
    max_pages: int,
    workers: int,
    raw_dir: Path,
    parsed_dir: Path,
    pause_ms: int = 0,
) -> tuple[int, list[Path], list[SeedOutcome]]:
    """Crawl a batch of seeds sequentially or concurrently, preserving seed order."""
    total_pages_fetched = 0
    written_paths: list[Path] = []
    ordered_outcomes: list[SeedOutcome | None] = [None] * len(seeds)
    rate_limiter = RateLimiter(pause_ms / 1000) if pause_ms > 0 else None

    if workers <= 1:
        with curl_requests.Session(impersonate="chrome120") as session:
            for idx, seed in enumerate(seeds):
                pages, _, paths, outcome = _crawl_seed(
                    seed,
                    max_pages=max_pages,
                    raw_dir=raw_dir,
                    parsed_dir=parsed_dir,
                    session=session,
                    rate_limiter=rate_limiter,
                )
                total_pages_fetched += pages
                written_paths.extend(paths)
                ordered_outcomes[idx] = outcome
    else:

        def _worker_task(seed: Seed) -> tuple[int, list[Path], SeedOutcome]:
            with curl_requests.Session(impersonate="chrome120") as session:
                pages, _, paths, outcome = _crawl_seed(
                    seed,
                    max_pages=max_pages,
                    raw_dir=raw_dir,
                    parsed_dir=parsed_dir,
                    session=session,
                    rate_limiter=rate_limiter,
                )
                return pages, paths, outcome

        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_idx = {
                executor.submit(_worker_task, seed): idx for idx, seed in enumerate(seeds)
            }
            for future in as_completed(future_to_idx):
                idx = future_to_idx[future]
                seed = seeds[idx]
                try:
                    pages, paths, outcome = future.result()
                    total_pages_fetched += pages
                    written_paths.extend(paths)
                    ordered_outcomes[idx] = outcome
                except Exception as exc:
                    print(f"[OLX {seed.mode}] Worker failed for seed {seed.seed_name}: {exc}")
                    ordered_outcomes[idx] = SeedOutcome(
                        seed_name=seed.seed_name,
                        mode=seed.mode,
                        city=seed.city,
                        property_type=seed.property_type,
                        outcome="fetch_error",
                        pages_fetched=0,
                        unique_listings=0,
                        error_message=str(exc),
                    )

    seed_outcomes = [o for o in ordered_outcomes if o is not None]
    return total_pages_fetched, written_paths, seed_outcomes


def run_crawl(
    *,
    mode: str,
    cities: list[str],
    property_types: list[str] | None = None,
    dist_km: int | None = None,
    max_pages: int = 30,
    workers: int = 4,
    pause_ms: int = 150,
    raw_dir: Path,
    parsed_dir: Path,
    snapshot_date: str,
    slice_on_cap: bool | None = None,
) -> CrawlSummary:
    """Crawl OLX search seeds for a mode, slice saturated Krakow seeds, and write outputs."""
    start_time = time.monotonic()
    raw_dir.mkdir(parents=True, exist_ok=True)
    parsed_dir.mkdir(parents=True, exist_ok=True)

    seeds = build_seeds(
        mode=mode,
        cities=cities,
        property_types=property_types,
        dist_km=dist_km,
    )
    dist_info = f", dist_km={dist_km}" if dist_km else ""
    print(
        f"Starting OLX {mode} run for {snapshot_date} "
        f"(pages={max_pages}, cities={len(cities)}, seeds={len(seeds)}, "
        f"workers={workers}{dist_info})"
    )

    total_pages_fetched, written_paths, seed_outcomes = _crawl_seeds(
        seeds,
        max_pages=max_pages,
        workers=workers,
        raw_dir=raw_dir,
        parsed_dir=parsed_dir,
        pause_ms=pause_ms,
    )

    should_slice = slice_on_cap if slice_on_cap is not None else max_pages >= 20
    if should_slice:
        slice_seeds: list[Seed] = []
        triggered_seeds: list[str] = []
        for seed, outcome in zip(seeds, seed_outcomes, strict=True):
            is_capped = outcome.outcome == "page_cap" or (
                outcome.visible_elements is not None
                and outcome.visible_elements > (outcome.total_elements or 1000)
            )
            if seed.city == "krakow" and seed.mode in {"rent", "sale"} and is_capped:
                triggered_seeds.append(seed.seed_name)
                bands = (
                    DEFAULT_RENT_PRICE_BANDS if seed.mode == "rent" else DEFAULT_SALE_PRICE_BANDS
                )
                slice_seeds.extend(build_price_band_seeds(seed, price_bands=bands))
        if slice_seeds:
            print(
                f"[OLX {mode}] Slicing saturated Krakow {mode} seeds "
                f"({', '.join(triggered_seeds)}) into {len(slice_seeds)} price-band seeds"
            )
            slice_pages, slice_paths, slice_outcomes = _crawl_seeds(
                slice_seeds,
                max_pages=max_pages,
                workers=workers,
                raw_dir=raw_dir,
                parsed_dir=parsed_dir,
                pause_ms=pause_ms,
            )
            total_pages_fetched += slice_pages
            written_paths.extend(slice_paths)
            seed_outcomes.extend(slice_outcomes)

    print(f"[OLX {mode}] Merge search pages")
    all_rows: list[dict] = []
    for file_path in sorted(set(written_paths)):
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                all_rows.extend(payload)
        except Exception as exc:
            print(f"Warning: could not read {file_path}: {exc}")

    merged = _merge_unique(all_rows)
    merged_output = parsed_dir / f"olx_{mode}_all.json"
    write_json_atomic(merged_output, merged)
    print(f"Wrote {len(merged)} unique listings to {merged_output}")
    print(f"Finished OLX {mode} run for {snapshot_date}")

    duration = time.monotonic() - start_time
    seeds_processed = len(seed_outcomes)
    capped_seeds = sum(1 for o in seed_outcomes if o.outcome == "page_cap")
    saturation_ratio = (capped_seeds / seeds_processed) if seeds_processed > 0 else 0.0

    summary = CrawlSummary(
        mode=mode,
        seeds_processed=seeds_processed,
        pages_fetched=total_pages_fetched,
        total_unique_listings=len(merged),
        duration_seconds=duration,
        seed_outcomes=seed_outcomes,
        capped_seeds=capped_seeds,
        saturation_ratio=saturation_ratio,
    )
    summary_output = parsed_dir / f"olx_{mode}_summary.json"
    write_json_atomic(summary_output, asdict(summary))
    return summary


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="High-speed concurrent search orchestrator for OLX housing listings."
    )
    parser.add_argument(
        "--mode",
        choices=("rent", "sale", "both"),
        default="both",
        help="Crawl mode: rent, sale, or both (default: both).",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Snapshot date (YYYY-MM-DD). Defaults to UTC today.",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=30,
        help="Max pages per seed (default: 30).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Concurrent seed workers (default: 4).",
    )
    parser.add_argument(
        "--pause-ms",
        type=int,
        default=150,
        help="Global minimum interval between search requests in ms across workers (default: 150).",
    )
    parser.add_argument(
        "--cities",
        default=None,
        help=(
            "Space- or comma-separated list of cities to crawl. "
            "Defaults to krakow (with 30 km search radius)."
        ),
    )
    parser.add_argument(
        "--dist",
        type=int,
        default=None,
        help=(
            f"Search radius in km appended as search[dist]. "
            f"Defaults to {DEFAULT_DIST_KM} when crawling only krakow; set 0 to disable."
        ),
    )
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=None,
        help="Directory to save raw HTML files. Defaults to data/raw/<date>.",
    )
    parser.add_argument(
        "--parsed-dir",
        type=Path,
        default=None,
        help="Directory to save parsed JSON files. Defaults to data/parsed/<date>.",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    snapshot_date = args.date or datetime.now(UTC).date().isoformat()

    if args.cities:
        # Support space or comma separation
        raw_cities = args.cities.replace(",", " ").split()
        cities = [c.strip().lower() for c in raw_cities if c.strip()]
    else:
        cities = DEFAULT_CITIES

    if args.dist is not None:
        dist_km: int | None = args.dist if args.dist > 0 else None
    elif cities == ["krakow"]:
        dist_km = DEFAULT_DIST_KM
    else:
        dist_km = None

    raw_dir = args.raw_dir or Path(f"data/raw/{snapshot_date}")
    parsed_dir = args.parsed_dir or Path(f"data/parsed/{snapshot_date}")

    modes = ["rent", "sale"] if args.mode == "both" else [args.mode]
    summaries: list[CrawlSummary] = []

    for mode in modes:
        summary = run_crawl(
            mode=mode,
            cities=cities,
            dist_km=dist_km,
            max_pages=args.pages,
            workers=args.workers,
            pause_ms=args.pause_ms,
            raw_dir=raw_dir,
            parsed_dir=parsed_dir,
            snapshot_date=snapshot_date,
        )
        summaries.append(summary)

    print("\n================== CRAWL SUMMARY ==================")
    for s in summaries:
        print(
            f"Mode: {s.mode:<5} | Seeds: {s.seeds_processed} | Pages: {s.pages_fetched} | "
            f"Listings: {s.total_unique_listings} | "
            f"Saturation: {s.capped_seeds}/{s.seeds_processed} ({s.saturation_ratio:.1%}) | "
            f"Time: {s.duration_seconds:.1f}s"
        )
        for o in s.seed_outcomes:
            flag = " [WARN]" if o.outcome in {"page_cap", "fetch_error"} else ""
            err = f" | error={o.error_message}" if o.error_message else ""
            print(
                f"  - {o.seed_name}: outcome={o.outcome}{flag} | "
                f"pages={o.pages_fetched} | unique_listings={o.unique_listings}{err}"
            )
    print("===================================================\n")

    failed_modes = [
        s.mode
        for s in summaries
        if s.seed_outcomes and all(o.outcome == "fetch_error" for o in s.seed_outcomes)
    ]
    partial_failed = [
        (s.mode, sum(1 for o in s.seed_outcomes if o.outcome == "fetch_error"), s.seeds_processed)
        for s in summaries
        if s.mode not in failed_modes and any(o.outcome == "fetch_error" for o in s.seed_outcomes)
    ]
    for mode_name, err_cnt, total_cnt in partial_failed:
        print(
            f"[WARN] Partial fetch_error in mode {mode_name}: {err_cnt}/{total_cnt} seeds failed",
            file=sys.stderr,
        )
    if failed_modes:
        modes_str = ", ".join(failed_modes)
        print(
            f"[ERROR] All seeds failed with fetch_error for mode(s): {modes_str}",
            file=sys.stderr,
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
