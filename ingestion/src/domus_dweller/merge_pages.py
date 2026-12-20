from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path

from domus_dweller.jsonio import write_json_atomic


def _build_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Merge paginated parsed JSON files into one deduplicated file."
    )
    parser.add_argument("--pattern", required=True, help="Glob pattern for input JSON files.")
    parser.add_argument("--output", type=Path, required=True, help="Output merged JSON path.")
    return parser.parse_args()


_RICHNESS_FIELDS = (
    "price_total",
    "area_sqm",
    "rooms",
    "floor",
    "district",
    "latitude",
    "longitude",
    "rent_additional",
    "building_type",
    "city",
    "market_type",
    "seller_name",
)


def row_richness_score(row: dict) -> int:
    """Count meaningful populated fields so deduplication favors the richest payload."""
    score = 0
    for field in _RICHNESS_FIELDS:
        value = row.get(field)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        score += 1

    property_type = row.get("property_type")
    if isinstance(property_type, str) and property_type.strip().lower() not in ("", "unknown"):
        score += 1

    seller_segment = row.get("seller_segment")
    if isinstance(seller_segment, str) and seller_segment.strip().lower() not in ("", "unknown"):
        score += 1

    return score


def _merge_unique(records: list[dict]) -> list[dict]:
    index_by_id: dict[str, int] = {}
    score_by_id: dict[str, int] = {}
    merged: list[dict] = []
    for row in records:
        listing_id = str(row.get("source_listing_id", "")).strip()
        if not listing_id:
            continue
        score = row_richness_score(row)
        if listing_id not in index_by_id:
            index_by_id[listing_id] = len(merged)
            score_by_id[listing_id] = score
            merged.append(row)
        elif score > score_by_id[listing_id]:
            score_by_id[listing_id] = score
            merged[index_by_id[listing_id]] = row
    return merged


def main() -> None:
    args = _build_args()
    rows: list[dict] = []
    for file_path in sorted(glob.glob(args.pattern)):
        payload = json.loads(Path(file_path).read_text(encoding="utf-8"))
        if isinstance(payload, list):
            rows.extend(payload)
    merged = _merge_unique(rows)
    write_json_atomic(args.output, merged)
    print(f"Wrote {len(merged)} unique listings to {args.output}")


if __name__ == "__main__":
    main()
