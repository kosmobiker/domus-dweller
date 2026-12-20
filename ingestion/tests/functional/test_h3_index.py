from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import duckdb
import h3
from domus_dweller.sinks.motherduck_bootstrap import bootstrap_motherduck


def test_assign_h3_cells_and_geometry_krakow():
    from domus_dweller.geo.h3_index import (
        assign_h3_cells,
        build_h3_cell_geometry,
        format_coord_key,
    )

    lat, lon = 50.06465, 19.94498
    c8, c9 = assign_h3_cells(lat, lon)

    assert c8 is not None and c9 is not None
    assert h3.get_resolution(c8) == 8
    assert h3.get_resolution(c9) == 9
    assert h3.cell_to_parent(c9, 8) == c8
    assert format_coord_key(lat, lon) == "50.064650,19.944980"

    # Reject missing, (0, 0), NaN, and out-of-range coordinates
    assert assign_h3_cells(None, 19.9) == (None, None)
    assert assign_h3_cells(50.0, None) == (None, None)
    assert assign_h3_cells(0.0, 0.0) == (None, None)
    assert assign_h3_cells(float("nan"), 19.9) == (None, None)
    assert assign_h3_cells(95.0, 19.9) == (None, None)
    assert assign_h3_cells(50.0, 181.0) == (None, None)

    geom9 = build_h3_cell_geometry(c9)
    assert geom9["h3_cell"] == c9
    assert geom9["resolution"] == 9
    assert geom9["parent_res8"] == c8
    assert 49.9 < geom9["center_lat"] < 50.2
    assert 19.7 < geom9["center_lon"] < 20.2

    ring = json.loads(geom9["polygon_lonlat_json"])
    assert len(ring) == 7  # 6 hexagon vertices + closing vertex
    assert ring[0] == ring[-1]
    # GeoJSON uses [lon, lat] order
    assert 19.7 < ring[0][0] < 20.2
    assert 49.9 < ring[0][1] < 50.2

    geojson = json.loads(geom9["geojson_geometry"])
    assert geojson["type"] == "Polygon"
    assert geojson["coordinates"] == [ring]


def test_sync_h3_tables_indexes_bronze_details_and_silver_history_idempotently(tmp_path):
    from domus_dweller.geo.h3_index import main as h3_main
    from domus_dweller.geo.h3_index import sync_h3_tables

    db_path = str(tmp_path / "h3_sync.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    now = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC).replace(tzinfo=None)
    con = duckdb.connect(db_path)
    con.execute(
        """
        INSERT INTO bronze.rent_bronze VALUES
            ('olx', 'r1', 'https://www.olx.pl/r1', 'rent', DATE '2026-12-01', 'bronze', ?, 'h1',
             '{"latitude": 50.06465, "longitude": 19.94498}'),
            ('olx', 'r_zero', 'https://www.olx.pl/rz', 'rent', DATE '2026-12-01', 'bronze', ?, 'h2',
             '{"latitude": 0.0, "longitude": 0.0}')
        """,
        [now, now],
    )
    con.execute(
        """
        INSERT INTO bronze.sale_bronze VALUES
            ('olx', 's1', 'https://www.olx.pl/s1', 'sale', DATE '2026-12-01', 'bronze', ?, 'h3',
             '{"latitude": null, "longitude": null}')
        """,
        [now],
    )
    con.execute(
        """
        INSERT INTO bronze.listing_details VALUES
            ('olx', 's1', 'sale', '{"latitude": 50.0481, "longitude": 19.9625}', ?, 'ok'),
            ('olx', 's_err', 'sale', '{"latitude": 50.01, "longitude": 19.91}', ?, 'http_404')
        """,
        [now, now],
    )
    # Also simulate historical coordinates only present in silver.listing_versions
    con.execute("CREATE SCHEMA IF NOT EXISTS silver")
    con.execute(
        """
        CREATE TABLE silver.listing_versions (
            source VARCHAR,
            source_listing_id VARCHAR,
            mode VARCHAR,
            latitude DOUBLE,
            longitude DOUBLE
        )
        """
    )
    con.execute(
        "INSERT INTO silver.listing_versions VALUES ('olx', 'hist_1', 'rent', 50.0721, 19.8984)"
    )
    con.close()

    stats = sync_h3_tables(db_path, token="local")
    assert stats["coords_added"] == 3
    assert stats["total_coords"] == 3
    # 3 points yield <= 3 res8 + <= 3 res9 distinct cells
    assert stats["cells_added"] == stats["total_cells"]
    assert stats["total_cells"] >= 4

    # Verify SQL printf coord_key joins cleanly with bronze.coord_h3_index
    con = duckdb.connect(db_path)
    joined = con.execute(
        """
        SELECT v.source_listing_id, idx.h3_cell_res8, idx.h3_cell_res9, g8.center_lat, g9.resolution
        FROM silver.listing_versions v
        JOIN bronze.coord_h3_index idx
          ON idx.coord_key = printf('%.6f,%.6f', ROUND(v.latitude, 6), ROUND(v.longitude, 6))
        JOIN bronze.h3_cell_geometry g8 ON g8.h3_cell = idx.h3_cell_res8
        JOIN bronze.h3_cell_geometry g9 ON g9.h3_cell = idx.h3_cell_res9
        """
    ).fetchall()
    assert len(joined) == 1
    assert joined[0][0] == "hist_1"
    assert joined[0][4] == 9
    con.close()

    # Re-run should be a pure idempotent no-op
    stats2 = sync_h3_tables(db_path, token="local")
    assert stats2["coords_added"] == 0
    assert stats2["cells_added"] == 0
    assert stats2["total_coords"] == 3

    # CLI entrypoint works cleanly against local DuckDB even when MOTHERDUCK_TOKEN is set
    monkeypatch_env = os.environ.copy()
    monkeypatch_env["MOTHERDUCK_TOKEN"] = "should-not-hit-motherduck"
    from unittest.mock import patch

    with patch.dict(os.environ, monkeypatch_env, clear=True):
        h3_main(["--database", db_path])
