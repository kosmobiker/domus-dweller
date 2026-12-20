from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any

import duckdb
import h3
import pyarrow as pa

from domus_dweller.db import connect_duckdb

H3_RESOLUTIONS: tuple[int, int] = (8, 9)


def _normalize_coord_pair(latitude: float, longitude: float) -> tuple[float, float]:
    lat_r6 = round(float(latitude), 6)
    lon_r6 = round(float(longitude), 6)
    if lat_r6 == 0.0:
        lat_r6 = 0.0
    if lon_r6 == 0.0:
        lon_r6 = 0.0
    return lat_r6, lon_r6


def is_valid_coordinate(latitude: float | None, longitude: float | None) -> bool:
    """Return True when coordinates are finite, non-zero, and within WGS84 bounds."""
    if latitude is None or longitude is None:
        return False
    try:
        lat = float(latitude)
        lon = float(longitude)
    except TypeError, ValueError:
        return False
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return False
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return False
    lat_r6, lon_r6 = _normalize_coord_pair(lat, lon)
    return not (lat_r6 == 0.0 and lon_r6 == 0.0)


def format_coord_key(latitude: float, longitude: float) -> str:
    """Format a deterministic 6-decimal coordinate key matching SQL printf('%.6f,%.6f', ...)."""
    lat_r6, lon_r6 = _normalize_coord_pair(latitude, longitude)
    return f"{lat_r6:.6f},{lon_r6:.6f}"


def assign_h3_cells(
    latitude: float | None,
    longitude: float | None,
) -> tuple[str | None, str | None]:
    """Compute H3 resolution 8 and 9 cell IDs for valid coordinates."""
    if not is_valid_coordinate(latitude, longitude):
        return None, None
    assert latitude is not None and longitude is not None
    lat_r6, lon_r6 = _normalize_coord_pair(latitude, longitude)
    return (
        h3.latlng_to_cell(lat_r6, lon_r6, H3_RESOLUTIONS[0]),
        h3.latlng_to_cell(lat_r6, lon_r6, H3_RESOLUTIONS[1]),
    )


def build_h3_cell_geometry(cell_id: str) -> dict[str, Any]:
    """Build center coordinates and GeoJSON/deck.gl polygon representations for an H3 cell."""
    resolution = int(h3.get_resolution(cell_id))
    parent_res8 = h3.cell_to_parent(cell_id, 8) if resolution >= 8 else cell_id
    center_lat, center_lon = h3.cell_to_latlng(cell_id)
    boundary = h3.cell_to_boundary(cell_id)
    ring_lonlat = [[round(float(lon), 6), round(float(lat), 6)] for lat, lon in boundary]
    ring_lonlat.append(ring_lonlat[0])
    polygon_lonlat_json = json.dumps(ring_lonlat, separators=(",", ":"))
    geojson_geometry = json.dumps(
        {"type": "Polygon", "coordinates": [ring_lonlat]},
        separators=(",", ":"),
    )
    return {
        "h3_cell": cell_id,
        "resolution": resolution,
        "parent_res8": parent_res8,
        "center_lat": round(float(center_lat), 6),
        "center_lon": round(float(center_lon), 6),
        "polygon_lonlat_json": polygon_lonlat_json,
        "geojson_geometry": geojson_geometry,
    }


def ensure_h3_tables(con: duckdb.DuckDBPyConnection) -> None:
    """Create H3 coordinate lookup and cell geometry tables in the bronze schema."""
    con.execute("CREATE SCHEMA IF NOT EXISTS bronze;")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS bronze.coord_h3_index (
            coord_key VARCHAR PRIMARY KEY,
            latitude DOUBLE,
            longitude DOUBLE,
            h3_cell_res8 VARCHAR,
            h3_cell_res9 VARCHAR
        );
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS bronze.h3_cell_geometry (
            h3_cell VARCHAR PRIMARY KEY,
            resolution INTEGER,
            parent_res8 VARCHAR,
            center_lat DOUBLE,
            center_lon DOUBLE,
            polygon_lonlat_json VARCHAR,
            geojson_geometry VARCHAR
        );
        """
    )


def _connect_database(database: str, token: str | None = None) -> duckdb.DuckDBPyConnection:
    return connect_duckdb(database, token=token)


def _table_exists(con: duckdb.DuckDBPyConnection, schema_name: str, table_name: str) -> bool:
    row = con.execute(
        """
        SELECT COUNT(*)
        FROM information_schema.tables
        WHERE table_schema = ? AND table_name = ?
        """,
        [schema_name, table_name],
    ).fetchone()
    return bool(row and row[0] > 0)


def _json_coord_select(table_ref: str, json_col: str, where_clause: str = "") -> str:
    parsed = f"TRY_CAST({json_col} AS JSON)"
    lat_expr = f"ROUND(TRY_CAST(json_extract_string({parsed}, '$.latitude') AS DOUBLE), 6) AS lat"
    lon_expr = f"ROUND(TRY_CAST(json_extract_string({parsed}, '$.longitude') AS DOUBLE), 6) AS lon"
    where_sql = f"\nWHERE {where_clause}" if where_clause else ""
    return f"SELECT\n    {lat_expr},\n    {lon_expr}\nFROM {table_ref}{where_sql}"


def _fetch_missing_coordinates(con: duckdb.DuckDBPyConnection) -> list[tuple[str, float, float]]:
    sources: list[str] = []
    for table_name in ("rent_bronze", "sale_bronze"):
        if _table_exists(con, "bronze", table_name):
            sources.append(_json_coord_select(f"bronze.{table_name}", "raw_json"))
    if _table_exists(con, "bronze", "listing_details"):
        sources.append(
            _json_coord_select(
                "bronze.listing_details",
                "detail_json",
                "fetch_status = 'ok' AND detail_json IS NOT NULL",
            )
        )
    if _table_exists(con, "silver", "listing_versions"):
        sources.append(
            """
            SELECT
                ROUND(CAST(latitude AS DOUBLE), 6) AS lat,
                ROUND(CAST(longitude AS DOUBLE), 6) AS lon
            FROM silver.listing_versions
            WHERE latitude IS NOT NULL AND longitude IS NOT NULL
            """
        )
    if not sources:
        return []

    union_sql = "\nUNION\n".join(sources)
    query = f"""
    WITH all_coords AS (
        {union_sql}
    ),
    keyed_coords AS (
        SELECT DISTINCT
            printf('%.6f,%.6f', CASE WHEN lat = -0.0 THEN 0.0 ELSE lat END,
                                CASE WHEN lon = -0.0 THEN 0.0 ELSE lon END) AS coord_key,
            CASE WHEN lat = -0.0 THEN 0.0 ELSE lat END AS latitude,
            CASE WHEN lon = -0.0 THEN 0.0 ELSE lon END AS longitude
        FROM all_coords
        WHERE lat IS NOT NULL
          AND lon IS NOT NULL
          AND lat BETWEEN -90.0 AND 90.0
          AND lon BETWEEN -180.0 AND 180.0
          AND NOT (lat = 0.0 AND lon = 0.0)
    )
    SELECT k.coord_key, k.latitude, k.longitude
    FROM keyed_coords k
    LEFT JOIN bronze.coord_h3_index existing
      ON existing.coord_key = k.coord_key
    WHERE existing.coord_key IS NULL
    """
    return [
        (str(coord_key), float(lat), float(lon))
        for coord_key, lat, lon in con.execute(query).fetchall()
    ]


def _fetch_missing_h3_cells(con: duckdb.DuckDBPyConnection) -> list[str]:
    query = """
    WITH referenced_cells AS (
        SELECT h3_cell_res8 AS h3_cell FROM bronze.coord_h3_index WHERE h3_cell_res8 IS NOT NULL
        UNION
        SELECT h3_cell_res9 AS h3_cell FROM bronze.coord_h3_index WHERE h3_cell_res9 IS NOT NULL
    )
    SELECT r.h3_cell
    FROM referenced_cells r
    LEFT JOIN bronze.h3_cell_geometry g
      ON g.h3_cell = r.h3_cell
    WHERE g.h3_cell IS NULL
    ORDER BY r.h3_cell
    """
    return [str(row[0]) for row in con.execute(query).fetchall()]


def sync_h3_tables(
    database_or_con: str | duckdb.DuckDBPyConnection,
    *,
    token: str | None = None,
) -> dict[str, int]:
    """Incrementally index distinct coordinates and H3 cell polygons into bronze H3 tables."""
    owns_con = isinstance(database_or_con, str)
    con = _connect_database(database_or_con, token=token) if owns_con else database_or_con

    try:
        ensure_h3_tables(con)

        missing_coords = _fetch_missing_coordinates(con)
        coord_records: list[dict[str, Any]] = []
        for coord_key, lat, lon in missing_coords:
            c8, c9 = assign_h3_cells(lat, lon)
            if c8 is not None and c9 is not None:
                coord_records.append(
                    {
                        "coord_key": coord_key,
                        "latitude": lat,
                        "longitude": lon,
                        "h3_cell_res8": c8,
                        "h3_cell_res9": c9,
                    }
                )

        if coord_records:
            coords_arrow = pa.Table.from_pylist(coord_records)  # noqa: F841
            con.execute("BEGIN TRANSACTION")
            try:
                con.execute(
                    """
                    INSERT INTO bronze.coord_h3_index
                        (coord_key, latitude, longitude, h3_cell_res8, h3_cell_res9)
                    SELECT coord_key, latitude, longitude, h3_cell_res8, h3_cell_res9
                    FROM coords_arrow
                    ON CONFLICT (coord_key) DO NOTHING
                    """
                )
                con.execute("COMMIT")
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception as rollback_exc:
                    print(
                        f"[WARN] Failed to rollback H3 coord transaction: {rollback_exc}",
                        file=sys.stderr,
                    )
                raise

        missing_cells = _fetch_missing_h3_cells(con)
        cell_records = [build_h3_cell_geometry(cell_id) for cell_id in missing_cells]
        if cell_records:
            cells_arrow = pa.Table.from_pylist(cell_records)  # noqa: F841
            cols = (
                "h3_cell, resolution, parent_res8, center_lat, center_lon, "
                "polygon_lonlat_json, geojson_geometry"
            )
            con.execute("BEGIN TRANSACTION")
            try:
                con.execute(
                    f"INSERT INTO bronze.h3_cell_geometry ({cols}) "
                    f"SELECT {cols} FROM cells_arrow "
                    "ON CONFLICT (h3_cell) DO NOTHING"
                )
                con.execute("COMMIT")
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception as rollback_exc:
                    print(
                        f"[WARN] Failed to rollback H3 geometry transaction: {rollback_exc}",
                        file=sys.stderr,
                    )
                raise

        total_coords_row = con.execute("SELECT COUNT(*) FROM bronze.coord_h3_index").fetchone()
        total_cells_row = con.execute("SELECT COUNT(*) FROM bronze.h3_cell_geometry").fetchone()
        return {
            "coords_added": len(coord_records),
            "cells_added": len(cell_records),
            "total_coords": int(total_coords_row[0]) if total_coords_row else 0,
            "total_cells": int(total_cells_row[0]) if total_cells_row else 0,
        }
    finally:
        if owns_con:
            con.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Sync Python H3 res 8/9 lookup & polygon tables in DuckDB/MotherDuck."
    )
    parser.add_argument(
        "--database",
        default=os.getenv("MD_DATABASE", "my_db"),
        help="MotherDuck database name or local DuckDB path. Defaults to $MD_DATABASE or `my_db`.",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Optional MotherDuck token override (pass `local` for local DuckDB paths).",
    )
    args = parser.parse_args(argv)
    stats = sync_h3_tables(args.database, token=args.token)
    print(
        "[h3-sync] "
        f"coords_added={stats['coords_added']} total_coords={stats['total_coords']} "
        f"cells_added={stats['cells_added']} total_cells={stats['total_cells']}"
    )


if __name__ == "__main__":
    main()
