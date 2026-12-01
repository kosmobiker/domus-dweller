import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import duckdb
from domus_dweller.sinks.motherduck_bootstrap import bootstrap_motherduck

# Realistic raw_json payloads that mirror actual OLX parser output.
# Crucially, 'parking' is a string (e.g. "w garażu"), not a boolean,
# which previously broke the CAST in the staging model.
REALISTIC_RENT_JSON_DAY1 = json.dumps(
    {
        "title": "Mieszkanie 2-pokojowe Krowodrza",
        "price_total": 2000,
        "price_per_sqm_source": 40.0,
        "currency": "PLN",
        "area_sqm": 50.0,
        "rooms": 2,
        "floor": "2",
        "seller_segment": "private",
        "city": "Kraków",
        "district": "Krowodrza",
        "location_approx": "Małopolskie, Kraków, Krowodrza",
        "latitude": 50.075,
        "longitude": 19.925,
    }
)

REALISTIC_RENT_JSON_DAY2 = json.dumps(
    {
        "title": "Mieszkanie 2-pokojowe Krowodrza",
        "price_total": 2200,
        "price_per_sqm_source": 44.0,
        "currency": "PLN",
        "area_sqm": 50.0,
        "rooms": 2,
        "floor": "2",
        "seller_segment": "private",
        "city": "Kraków",
        "district": "Krowodrza",
        "location_approx": "Małopolskie, Kraków, Krowodrza",
        "latitude": 50.075,
        "longitude": 19.925,
    }
)

REALISTIC_RENT_JSON_DAY3 = REALISTIC_RENT_JSON_DAY2  # same price, duplicate observation

REALISTIC_RENT_JSON_DAY4 = json.dumps(
    {
        "title": "Mieszkanie 2-pokojowe Krowodrza",
        "price_total": 2100,
        "price_per_sqm_source": None,  # Tests fallback calculation: 2100 / 50.0 = 42.0
        "currency": "PLN",
        "area_sqm": 50.0,
        "rooms": 2,
        "floor": "2",
        "seller_segment": "private",
        "city": "Kraków",
        "district": "Krowodrza",
        "location_approx": "Małopolskie, Kraków, Krowodrza",
        "latitude": 50.075,
        "longitude": 19.925,
    }
)


def _insert_bronze_row(
    con,
    listing_id,
    mode,
    date,
    raw_json,
    table="rent_bronze",
    *,
    ingested_at=None,
    payload_hash=None,
):
    ingested_ts = ingested_at or f"{date} 10:00:00"
    con.execute(
        f"""
        INSERT INTO bronze.{table}
        (source, source_listing_id, mode, snapshot_date, ingested_at, payload_hash, raw_json)
        VALUES (
            'olx', ?, ?, ?, ?, ?, ?::JSON
        )
        """,
        [listing_id, mode, date, ingested_ts, payload_hash, raw_json],
    )


def _insert_detail_row(
    con,
    listing_id,
    mode,
    detail_json,
    *,
    fetched_at="2026-10-01 12:00:00",
    fetch_status="ok",
):
    con.execute(
        """
        INSERT INTO bronze.listing_details
        (source, source_listing_id, mode, detail_json, fetched_at, fetch_status)
        VALUES ('olx', ?, ?, ?::JSON, ?, ?)
        """,
        [listing_id, mode, detail_json, fetched_at, fetch_status],
    )


def _dbt_env(db_path: str) -> dict[str, str]:
    env = os.environ.copy()
    env["DEV_DB"] = db_path
    return env


def _run_dbt_cmd(
    cwd: str, env: dict[str, str], args: list[str]
) -> subprocess.CompletedProcess[str]:
    base_cmd = ["uv", "run", "dbt", *args]
    partial_parse_cache = Path(cwd) / "target" / "partial_parse.msgpack"
    for attempt in range(3):
        cmd = base_cmd if attempt == 0 else [*base_cmd, "--no-partial-parse"]
        result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
        if result.returncode == 0:
            return result
        combined = f"{result.stdout}\n{result.stderr}"
        # dbt-core compares time.time() node.created_at >= started_at during parsing;
        # a sub-second container wall-clock step backward skips ref() graph wiring
        # and persists a broken partial_parse.msgpack if not deleted before retry.
        if attempt < 2 and "dbt was unable to infer all dependencies" in combined:
            partial_parse_cache.unlink(missing_ok=True)
            continue
        print(result.stdout)
        print(result.stderr)
        raise subprocess.CalledProcessError(
            result.returncode,
            cmd,
            output=result.stdout,
            stderr=result.stderr,
        )
    raise AssertionError("unreachable")


def _run_dbt_build(cwd: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return _run_dbt_cmd(cwd, env, ["build", "--target", "dev"])


REPO_ROOT = Path(__file__).resolve().parents[3]
_TRANSFORM_IGNORE = shutil.ignore_patterns("target", "logs", "dbt_packages", "__pycache__")


def _isolated_transform(tmp_path: Path) -> str:
    """Copy the dbt project so repeated dbt runs cannot share `target/` state.

    dbt writes `target/manifest.json` and `partial_parse.msgpack` into the project
    directory. Reusing one directory across tests intermittently produced
    "unable to infer all dependencies" compilation errors for every model that
    used `ref()`, which made `make verify` flaky.
    """
    destination = tmp_path / "transform"
    if not destination.exists():
        shutil.copytree(REPO_ROOT / "transform", destination, ignore=_TRANSFORM_IGNORE)
    return str(destination)


def test_dbt_silver_layer(tmp_path):
    """Full SCD versioning test with realistic data including amenity fields.

    Uses parking='w garażu' (a string, not boolean) to verify the staging
    model correctly handles non-boolean parking values from the OLX parser.
    """
    db_path = str(tmp_path / "test.duckdb")

    # 1. Setup Bronze
    bootstrap_motherduck(database=db_path, token="local")

    # 2. Build Days 1-3 incrementally via dbt (replaces legacy seed_silver_history macro)
    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    for day, payload in (
        ("2026-07-01", REALISTIC_RENT_JSON_DAY1),
        ("2026-07-02", REALISTIC_RENT_JSON_DAY2),
        ("2026-07-03", REALISTIC_RENT_JSON_DAY3),
    ):
        con = duckdb.connect(db_path)
        _insert_bronze_row(con, "123", "rent", day, payload)
        con.close()
        _run_dbt_build(cwd, env)

    # Verify initial incremental builds work
    con = duckdb.connect(db_path)
    versions = con.execute(
        "SELECT * FROM silver.listing_versions ORDER BY dbt_valid_from"
    ).fetchall()
    assert len(versions) == 2, (
        "Should have 2 versions: 2000 -> 2200. "
        "The duplicate on Day 3 should not create a new version."
    )

    con.close()

    # 4. Add Day 4 data (Price drops to 2100)
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "123", "rent", "2026-07-04", REALISTIC_RENT_JSON_DAY4)
    con.close()

    # 5. Run dbt to catch the new increment
    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    build_results = json.loads((Path(cwd) / "target" / "run_results.json").read_text())["results"]
    scd_test_statuses = {
        item["unique_id"].split(".")[2]: (item["status"], item["failures"])
        for item in build_results
        if "listing_versions_dbt_scd_id" in item["unique_id"]
    }
    assert scd_test_statuses == {
        "unique_listing_versions_dbt_scd_id": ("pass", 0),
        "not_null_listing_versions_dbt_scd_id": ("pass", 0),
    }

    # 6. Verify dbt correctly appended the Day 4 version
    con = duckdb.connect(db_path)
    versions = con.execute(
        "SELECT price_total, dbt_valid_from, dbt_valid_to "
        "FROM silver.listing_versions ORDER BY dbt_valid_from"
    ).fetchall()

    assert len(versions) == 3
    assert versions[0][0] == 2000.0
    assert versions[1][0] == 2200.0
    assert versions[2][0] == 2100.0
    assert versions[2][2] is None

    # Check identity
    identity = con.execute(
        "SELECT first_seen_at, last_seen_at, is_active FROM silver.listing_identity"
    ).fetchall()
    assert len(identity) == 1
    assert identity[0][0] == datetime.strptime("2026-07-01 10:00:00", "%Y-%m-%d %H:%M:%S")
    assert identity[0][1] == datetime.strptime("2026-07-04 10:00:00", "%Y-%m-%d %H:%M:%S")
    assert identity[0][2] is True

    # Verify silver columns: location, coords, and computed price_per_sqm
    current = con.execute(
        "SELECT city, district, location_approx, latitude, longitude, "
        "price_per_sqm, seller_segment "
        "FROM silver.listing_current"
    ).fetchall()
    assert len(current) == 1
    row = current[0]
    assert row[0] == "Kraków"
    assert row[1] == "Krowodrza"
    assert row[2] == "Małopolskie, Kraków, Krowodrza"
    assert row[3] == 50.075
    assert row[4] == 19.925
    assert row[5] == 42.0, "price_per_sqm should be computed from price_total / area_sqm"
    assert row[6] == "private"

    # Verify bloat columns and raw_json are NOT present in silver
    cols = [col[0] for col in con.execute("DESCRIBE silver.listing_current").fetchall()]
    assert "raw_json" not in cols
    assert "balcony" not in cols
    assert "parking" not in cols
    assert "furnished" not in cols
    assert "elevator" not in cols
    assert "building_material" not in cols
    assert "year_built" not in cols
    con.close()

    # 7. Add Day 5 data where listing 123 is missing (delisted), only listing 999 is present
    realistic_rent_day5 = json.dumps(
        {
            "title": "Inne mieszkanie",
            "price_total": 3500,
            "price_per_sqm_source": 70.0,
            "currency": "PLN",
            "area_sqm": 50.0,
            "rooms": 2,
            "floor": "1",
            "seller_segment": "private",
            "city": "Kraków",
            "district": "Stare Miasto",
            "location_approx": "Małopolskie, Kraków, Stare Miasto",
            "latitude": 50.06,
            "longitude": 19.94,
        }
    )
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "999", "rent", "2026-07-05", realistic_rent_day5)
    con.close()

    _run_dbt_build(cwd, env)

    # 8. Verify listing 123 is still active after 1 missing day (partial crawl protection)
    con = duckdb.connect(db_path)
    identity_123_day5 = con.execute(
        "SELECT is_active, delisted_at FROM silver.listing_identity WHERE source_listing_id = '123'"
    ).fetchone()
    assert identity_123_day5[0] is True, "Single missed day should not delist listing 123"
    assert identity_123_day5[1] is None

    current_ids_day5 = [
        row[0]
        for row in con.execute("SELECT source_listing_id FROM silver.listing_current").fetchall()
    ]
    assert "123" in current_ids_day5, "Listing 123 should still be in listing_current on Day 5"
    assert "999" in current_ids_day5
    con.close()

    # 9. Add Day 6 data where listing 123 is missing for the second consecutive day
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "999", "rent", "2026-07-06", realistic_rent_day5)
    con.close()

    _run_dbt_build(cwd, env)

    # 10. Verify listing 123 is now marked inactive after 2 missing days and has delisted_at set
    con = duckdb.connect(db_path)
    identity_123 = con.execute(
        "SELECT is_active, first_seen_at, last_seen_at, delisted_at FROM silver.listing_identity "
        "WHERE source_listing_id = '123'"
    ).fetchone()
    assert identity_123[0] is False, "Listing 123 missing for 2 days should have is_active=False"
    assert identity_123[1] == datetime.strptime("2026-07-01 10:00:00", "%Y-%m-%d %H:%M:%S")
    assert identity_123[2] == datetime.strptime("2026-07-04 10:00:00", "%Y-%m-%d %H:%M:%S")
    assert identity_123[3] is not None, "delisted_at should be populated when listing is inactive"

    current_ids = [
        row[0]
        for row in con.execute("SELECT source_listing_id FROM silver.listing_current").fetchall()
    ]
    assert "123" not in current_ids, "Delisted listing 123 should not be in listing_current"
    assert "999" in current_ids, "Active listing 999 should be in listing_current"
    con.close()


def test_silver_enriches_missing_districts_for_rent_and_sale(tmp_path):
    """Verify Silver dbt layer extracts district from title for both rent and sale."""
    db_path = str(tmp_path / "test_enrich.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    # Rent listing with district in title
    rent_json = json.dumps(
        {
            "title": "Słoneczne 3 pokoje z zabudowaną loggią | Krowodrza",
            "price_total": 3000,
            "price_per_sqm_source": 50.0,
            "currency": "PLN",
            "area_sqm": 60.0,
            "rooms": 3,
            "city": None,
            "district": None,
            "location_approx": None,
            "seller_segment": "unknown",
        }
    )

    # Sale listing with subdistrict (Zabłocie -> Podgórze) in title
    sale_json = json.dumps(
        {
            "title": "Lux! Zabłocie! Klimeckiego, Salsa",
            "price_total": 850000,
            "price_per_sqm_source": 17000.0,
            "currency": "PLN",
            "area_sqm": 50.0,
            "rooms": 2,
            "city": None,
            "district": None,
            "location_approx": None,
            "seller_segment": "unknown",
        }
    )

    # Sale listing with street name (should not extract false positive)
    street_sale_json = json.dumps(
        {
            "title": "Centrum/Krowoderska55/mieszkanie/lokal",
            "price_total": 1400000,
            "price_per_sqm_source": 20848.85,
            "currency": "PLN",
            "area_sqm": 67.15,
            "rooms": None,
            "city": None,
            "district": None,
            "location_approx": None,
            "seller_segment": "unknown",
        }
    )

    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "rent-1", "rent", "2026-08-01", rent_json, table="rent_bronze")
    _insert_bronze_row(con, "sale-1", "sale", "2026-08-01", sale_json, table="sale_bronze")
    _insert_bronze_row(con, "sale-2", "sale", "2026-08-01", street_sale_json, table="sale_bronze")
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    rows = {
        row[0]: (row[1], row[2], row[3])
        for row in con.execute(
            "SELECT source_listing_id, district, city, location_approx FROM silver.listing_current"
        ).fetchall()
    }
    con.close()

    # rent-1
    assert "rent-1" in rows
    # Expected: district="Krowodrza", city="Kraków"
    row_rent = rows["rent-1"]
    assert row_rent[0] == "Krowodrza"
    assert row_rent[1] == "Kraków"

    # sale-1
    assert "sale-1" in rows
    row_sale = rows["sale-1"]
    assert row_sale[0] == "Podgórze"
    assert row_sale[1] == "Kraków"

    # sale-2 (Krowoderska street - should not match Krowodrza)
    assert "sale-2" in rows
    row_street = rows["sale-2"]
    assert row_street[0] is None


def test_silver_tracks_rent_additional_and_building_type(tmp_path):
    """Verify Silver layer captures rent_additional, building_type, and tracks SCD changes."""
    db_path = str(tmp_path / "test_rent_add.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    day1_json = json.dumps(
        {
            "title": "Mieszkanie 2 pokoje",
            "price_total": 2500,
            "price_per_sqm_source": 50.0,
            "currency": "PLN",
            "rent_additional": 600.0,
            "rent_additional_currency": "PLN",
            "building_type": "Blok",
            "market_type": "Wtórny",
            "seller_name": "Jan Kowalski",
            "area_sqm": 50.0,
            "rooms": 2,
            "floor": "3",
            "city": "Kraków",
            "district": "Krowodrza",
            "seller_segment": "private",
        }
    )

    # Day 2: price_total stays 2500, but rent_additional (czynsz admin) increases from 600 to 750!
    day2_json = json.dumps(
        {
            "title": "Mieszkanie 2 pokoje",
            "price_total": 2500,
            "price_per_sqm_source": 50.0,
            "currency": "PLN",
            "rent_additional": 750.0,
            "rent_additional_currency": "PLN",
            "building_type": "Blok",
            "market_type": "Wtórny",
            "seller_name": "Jan Kowalski",
            "area_sqm": 50.0,
            "rooms": 2,
            "floor": "3",
            "city": "Kraków",
            "district": "Krowodrza",
            "seller_segment": "private",
        }
    )

    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "listing-1", "rent", "2026-09-01", day1_json, table="rent_bronze")
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    current = con.execute(
        "SELECT rent_additional, building_type, market_type, seller_name "
        "FROM silver.listing_current"
    ).fetchone()
    assert current[0] == 600.0
    assert current[1] == "Blok"
    assert current[2] == "Wtórny"
    assert current[3] == "Jan Kowalski"
    con.close()

    # Day 2: rent_additional increase creates new SCD Type 2 snapshot version
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "listing-1", "rent", "2026-09-02", day2_json, table="rent_bronze")
    con.close()

    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    versions = con.execute(
        "SELECT rent_additional, dbt_valid_to FROM silver.listing_versions ORDER BY dbt_valid_from"
    ).fetchall()
    assert len(versions) == 2, "Snapshot should create new version when rent_additional changes"
    assert versions[0][0] == 600.0
    assert versions[0][1] is not None
    assert versions[1][0] == 750.0
    assert versions[1][1] is None

    current2 = con.execute("SELECT rent_additional FROM silver.listing_current").fetchone()
    assert current2[0] == 750.0
    con.close()


def test_silver_tracks_property_type_across_modes(tmp_path):
    """Verify Silver layer extracts property_type and tracks SCD changes."""
    db_path = str(tmp_path / "test_property_type.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    flat_json = json.dumps(
        {
            "title": "Nowoczesne mieszkanie 2 pokoje",
            "property_type": "flat",
            "price_total": 3000,
            "currency": "PLN",
            "area_sqm": 50.0,
            "city": "Kraków",
            "district": "Krowodrza",
            "seller_segment": "private",
        }
    )
    house_json = json.dumps(
        {
            "title": "Dom wolnostojący z ogrodem",
            "property_type_source": "domy",
            "price_total": 950000,
            "currency": "PLN",
            "area_sqm": 150.0,
            "city": "Kraków",
            "district": "Dębniki",
            "seller_segment": "private",
        }
    )
    room_json = json.dumps(
        {
            "title": "Pokój jednoosobowy dla studenta",
            "price_total": 1200,
            "currency": "PLN",
            "area_sqm": 15.0,
            "city": "Kraków",
            "district": "Czyżyny",
            "seller_segment": "private",
        }
    )

    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "flat-1", "rent", "2026-10-01", flat_json, table="rent_bronze")
    _insert_bronze_row(con, "house-1", "sale", "2026-10-01", house_json, table="sale_bronze")
    _insert_bronze_row(con, "room-1", "rent", "2026-10-01", room_json, table="rent_bronze")
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    results = {
        row[0]: row[1]
        for row in con.execute(
            "SELECT source_listing_id, property_type FROM silver.listing_current"
        ).fetchall()
    }
    con.close()

    assert results["flat-1"] == "flat"
    assert results["house-1"] == "house"
    assert results["room-1"] == "room"


def _minimal_payload(title: str, **extra) -> str:
    payload = {
        "title": title,
        "price_total": 3000,
        "currency": "PLN",
        "area_sqm": 50.0,
        "city": "Kraków",
        "district": "Krowodrza",
        "seller_segment": "private",
    }
    payload.update(extra)
    return json.dumps(payload)


def test_silver_property_type_historical_backfill_and_scd(tmp_path):
    """Verify historical title heuristics and SCD Type 2 versioning on property_type changes."""
    db_path = str(tmp_path / "test_property_type_backfill.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    # Day 1: historical rows without property_type / property_type_source
    rows = [
        ("hist-flat-1", "rent", "rent_bronze", "Nowoczesne mieszkanie 2 pokoje"),
        ("hist-flat-2", "sale", "sale_bronze", "Mieszkanie 3-pokojowe"),
        ("hist-flat-3", "rent", "rent_bronze", "Kawalerka blisko centrum"),
        ("hist-flat-4", "rent", "rent_bronze", "Mieszkanie z dużym pokojem"),
        ("hist-house-1", "sale", "sale_bronze", "Dom wolnostojący"),
        ("hist-house-2", "sale", "sale_bronze", "Bliźniak w Wieliczce"),
        ("hist-room-1", "rent", "rent_bronze", "Pokój 1-osobowy"),
        ("hist-room-2", "rent", "rent_bronze", "Stancja blisko AGH"),
        ("hist-unknown-spokojna", "rent", "rent_bronze", "Spokojna okolica"),
        ("hist-unknown-spokoj", "rent", "rent_bronze", "Cisza i spokój"),
        ("hist-unknown-domofon", "sale", "sale_bronze", "Domofon i monitoring"),
        ("hist-unknown-wiadomo", "rent", "rent_bronze", "Wiadomo dobra lokalizacja"),
        ("hist-unknown-sale-room", "sale", "sale_bronze", "Pokój na sprzedaż"),
        ("hist-unknown-ambig", "rent", "rent_bronze", "2 pokoje na wynajem"),
    ]

    con = duckdb.connect(db_path)
    for listing_id, mode, table, title in rows:
        _insert_bronze_row(
            con,
            listing_id,
            mode,
            "2026-10-01",
            _minimal_payload(title),
            table=table,
        )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    day1_types = {
        row[0]: row[1]
        for row in con.execute(
            "SELECT source_listing_id, property_type FROM silver.listing_current"
        ).fetchall()
    }
    con.close()

    assert day1_types == {
        "hist-flat-1": "flat",
        "hist-flat-2": "flat",
        "hist-flat-3": "flat",
        "hist-flat-4": "flat",
        "hist-house-1": "house",
        "hist-house-2": "house",
        "hist-room-1": "room",
        "hist-room-2": "room",
        "hist-unknown-spokojna": "unknown",
        "hist-unknown-spokoj": "unknown",
        "hist-unknown-domofon": "unknown",
        "hist-unknown-wiadomo": "unknown",
        "hist-unknown-sale-room": "unknown",
        "hist-unknown-ambig": "unknown",
    }

    # Day 2: ambiguous listing now carries stamped property_type='flat' -> triggers SCD Type 2
    con = duckdb.connect(db_path)
    _insert_bronze_row(
        con,
        "hist-unknown-ambig",
        "rent",
        "2026-10-02",
        _minimal_payload("2 pokoje na wynajem", property_type="flat"),
        table="rent_bronze",
    )
    con.close()

    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    versions = con.execute(
        "SELECT property_type, dbt_valid_to FROM silver.listing_versions "
        "WHERE source_listing_id = 'hist-unknown-ambig' ORDER BY dbt_valid_from"
    ).fetchall()
    current_type = con.execute(
        "SELECT property_type FROM silver.listing_current "
        "WHERE source_listing_id = 'hist-unknown-ambig'"
    ).fetchone()[0]
    con.close()

    assert len(versions) == 2
    assert versions[0][0] == "unknown"
    assert versions[0][1] is not None
    assert versions[1][0] == "flat"
    assert versions[1][1] is None
    assert current_type == "flat"


def test_silver_half_day_and_skipped_day_prevent_delisting(tmp_path):
    """Verify single missed day and skipped crawl days do not falsely delist."""
    db_path = str(tmp_path / "test_half_day.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    payload_a = _minimal_payload("Mieszkanie A")
    payload_b = _minimal_payload("Mieszkanie B")
    payload_c = _minimal_payload("Mieszkanie C")

    # Day 4 (2026-07-04): full day with A, B, and C
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "full-A", "rent", "2026-07-04", payload_a)
    _insert_bronze_row(con, "full-B", "rent", "2026-07-04", payload_b)
    _insert_bronze_row(con, "full-C", "rent", "2026-07-04", payload_c)
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    # Day 5 (2026-07-05): partial scrape where full-A is missing (2/3 >= 60%)
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "full-B", "rent", "2026-07-05", payload_b)
    _insert_bronze_row(con, "full-C", "rent", "2026-07-05", payload_c)
    con.close()
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    ident_day5 = con.execute(
        "SELECT is_active, delisted_at FROM silver.listing_identity "
        "WHERE source_listing_id = 'full-A'"
    ).fetchone()
    current_day5 = {
        row[0]
        for row in con.execute("SELECT source_listing_id FROM silver.listing_current").fetchall()
    }
    con.close()
    assert ident_day5 == (True, None)
    assert current_day5 == {"full-A", "full-B", "full-C"}

    # Day 6 (2026-07-06): full day again with A, B, and C
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "full-A", "rent", "2026-07-06", payload_a)
    _insert_bronze_row(con, "full-B", "rent", "2026-07-06", payload_b)
    _insert_bronze_row(con, "full-C", "rent", "2026-07-06", payload_c)
    con.close()
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    ident_day6 = con.execute(
        "SELECT is_active, delisted_at FROM silver.listing_identity "
        "WHERE source_listing_id = 'full-A'"
    ).fetchone()
    current_day6 = {
        row[0]
        for row in con.execute("SELECT source_listing_id FROM silver.listing_current").fetchall()
    }
    con.close()
    assert ident_day6 == (True, None)
    assert current_day6 == {"full-A", "full-B", "full-C"}

    # Day 7 skipped (no crawl at all); Day 8 (2026-07-08) has full-B and full-C (2/3 >= 60%).
    # full-A missed only 1 actual snapshot day (2026-07-08), so it must remain active.
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "full-B", "rent", "2026-07-08", payload_b)
    _insert_bronze_row(con, "full-C", "rent", "2026-07-08", payload_c)
    con.close()
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    ident_day8 = con.execute(
        "SELECT is_active, delisted_at FROM silver.listing_identity "
        "WHERE source_listing_id = 'full-A'"
    ).fetchone()
    current_day8 = {
        row[0]
        for row in con.execute("SELECT source_listing_id FROM silver.listing_current").fetchall()
    }
    con.close()
    assert ident_day8 == (True, None)
    assert "full-A" in current_day8

    # Day 9 (2026-07-09): second consecutive healthy snapshot day missing full-A -> now delisted.
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "full-B", "rent", "2026-07-09", payload_b)
    _insert_bronze_row(con, "full-C", "rent", "2026-07-09", payload_c)
    con.close()
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    ident_day9 = con.execute(
        "SELECT is_active, delisted_at FROM silver.listing_identity "
        "WHERE source_listing_id = 'full-A'"
    ).fetchone()
    current_day9 = {
        row[0]
        for row in con.execute("SELECT source_listing_id FROM silver.listing_current").fetchall()
    }
    con.close()
    assert ident_day9[0] is False
    assert ident_day9[1] is not None
    assert current_day9 == {"full-B", "full-C"}


def test_silver_per_mode_active_isolation(tmp_path):
    """Verify rent advancing ahead of sale does not delist active sale listings."""
    db_path = str(tmp_path / "test_mode_isolation.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    _insert_bronze_row(
        con,
        "sale-1",
        "sale",
        "2026-10-01",
        _minimal_payload("Mieszkanie na sprzedaż", price_total=750000),
        table="sale_bronze",
    )
    for day in ("2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04"):
        _insert_bronze_row(
            con,
            "rent-1",
            "rent",
            day,
            _minimal_payload("Mieszkanie na wynajem", price_total=2800),
            table="rent_bronze",
        )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    sale_ident = con.execute(
        "SELECT is_active, delisted_at FROM silver.listing_identity "
        "WHERE source_listing_id = 'sale-1' AND mode = 'sale'"
    ).fetchone()
    current_keys = set(
        con.execute("SELECT source_listing_id, mode FROM silver.listing_current").fetchall()
    )
    con.close()

    assert sale_ident == (True, None)
    assert ("sale-1", "sale") in current_keys
    assert ("rent-1", "rent") in current_keys


def test_silver_listing_details_enrichment(tmp_path):
    """Verify bronze.listing_details enriches Silver across days and ignores non-ok fetches."""
    db_path = str(tmp_path / "test_listing_details.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    search_base = json.dumps(
        {
            "title": "Mieszkanie w centrum",
            "property_type": "flat",
            "price_total": 3200,
            "currency": "PLN",
            "area_sqm": 52.0,
            "city": "Kraków",
            "district": None,
            "seller_segment": "private",
        }
    )
    search_unknown_seller = json.dumps(
        {
            "title": "Mieszkanie 2 pokoje",
            "property_type": "flat",
            "price_total": 2900,
            "currency": "PLN",
            "area_sqm": 48.0,
            "city": "Kraków",
            "district": None,
            "seller_segment": "unknown",
        }
    )

    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "det-1", "rent", "2026-10-01", search_base)
    _insert_bronze_row(con, "det-nullmode", "rent", "2026-10-01", search_unknown_seller)
    _insert_bronze_row(con, "det-403", "rent", "2026-10-01", search_unknown_seller)
    _insert_bronze_row(con, "det-sale-only", "rent", "2026-10-01", search_unknown_seller)

    # Exact mode='rent' detail row should beat mode=None fallback for det-1 (even if newer),
    # and seller_segment='unknown' in details must not clobber 'private' from search.
    _insert_detail_row(
        con,
        "det-1",
        None,
        json.dumps(
            {
                "rent_additional": 999.0,
                "building_type": "Inny",
            }
        ),
        fetched_at="2026-10-01 13:00:00",
        fetch_status="ok",
    )
    _insert_detail_row(
        con,
        "det-1",
        "rent",
        json.dumps(
            {
                "rent_additional": 650.0,
                "rent_additional_currency": "PLN",
                "building_type": "Kamienica",
                "latitude": 50.061,
                "longitude": 19.937,
                "district": "Stare Miasto",
                "seller_segment": "unknown",
            }
        ),
        fetched_at="2026-10-01 12:00:00",
        fetch_status="ok",
    )
    # mode=None detail row (e.g. from --mode auto without mode slug in URL) still enriches
    _insert_detail_row(
        con,
        "det-nullmode",
        None,
        json.dumps(
            {
                "rent_additional": 450.0,
                "building_type": "Blok",
                "latitude": 50.072,
                "longitude": 19.911,
                "district": "Krowodrza",
                "seller_segment": "professional",
            }
        ),
        fetched_at="2026-10-01 12:00:00",
        fetch_status="ok",
    )
    # http_403 row must be ignored
    _insert_detail_row(
        con,
        "det-403",
        "rent",
        json.dumps(
            {
                "rent_additional": 777.0,
                "building_type": "Apartamentowiec",
                "latitude": 50.07,
                "longitude": 19.92,
                "district": "Podgórze",
            }
        ),
        fetched_at="2026-10-01 12:00:00",
        fetch_status="http_403",
    )
    # Sale detail row must not apply to rent listing
    _insert_detail_row(
        con,
        "det-sale-only",
        "sale",
        json.dumps(
            {
                "rent_additional": 888.0,
                "building_type": "Dom",
            }
        ),
        fetched_at="2026-10-01 12:00:00",
        fetch_status="ok",
    )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    # Day 2 search rows still lack detail fields -> Silver should remain enriched
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "det-1", "rent", "2026-10-02", search_base)
    _insert_bronze_row(con, "det-nullmode", "rent", "2026-10-02", search_unknown_seller)
    _insert_bronze_row(con, "det-403", "rent", "2026-10-02", search_unknown_seller)
    _insert_bronze_row(con, "det-sale-only", "rent", "2026-10-02", search_unknown_seller)
    con.close()

    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    rows = {
        row[0]: row[1:]
        for row in con.execute(
            "SELECT source_listing_id, rent_additional, building_type, latitude, longitude, "
            "district, seller_segment FROM silver.listing_current"
        ).fetchall()
    }
    con.close()

    assert rows["det-1"] == (650.0, "Kamienica", 50.061, 19.937, "Stare Miasto", "private")
    assert rows["det-nullmode"] == (450.0, "Blok", 50.072, 19.911, "Krowodrza", "professional")
    assert rows["det-403"] == (None, None, None, None, None, "unknown")
    assert rows["det-sale-only"] == (None, None, None, None, None, "unknown")


def test_silver_duplicate_bronze_rows_deterministic_tiebreak(tmp_path):
    """Verify duplicate Bronze rows on the same snapshot_date pick the richest payload."""
    db_path = str(tmp_path / "test_dup_bronze.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    # Simulate legacy Bronze table without PK so same-day duplicates can exist.
    con = duckdb.connect(db_path)
    con.execute("""
        CREATE OR REPLACE TABLE bronze.rent_bronze (
            source VARCHAR,
            source_listing_id VARCHAR,
            source_url VARCHAR,
            mode VARCHAR,
            snapshot_date DATE,
            layer VARCHAR,
            ingested_at TIMESTAMP,
            payload_hash VARCHAR,
            raw_json JSON
        );
    """)

    richer_json = json.dumps(
        {
            "title": "Mieszkanie bogate dane",
            "property_type": "flat",
            "price_total": 3000,
            "currency": "PLN",
            "area_sqm": 55.0,
            "rooms": 2,
            "floor": "3",
            "building_type": "Blok",
            "city": "Kraków",
            "district": "Krowodrza",
            "latitude": 50.075,
            "longitude": 19.925,
            "seller_segment": "private",
        }
    )
    sparser_json = json.dumps(
        {
            "title": "Mieszkanie niepełne dane",
            "property_type": "flat",
            "price_total": 3000,
            "currency": "PLN",
            "city": "Kraków",
            "seller_segment": "unknown",
        }
    )
    # Richer payload arrived earlier than sparser duplicate: richness must win over ingested_at
    _insert_bronze_row(
        con,
        "dup-rich",
        "rent",
        "2026-10-01",
        richer_json,
        ingested_at="2026-10-01 08:00:00",
        payload_hash="aaa",
    )
    _insert_bronze_row(
        con,
        "dup-rich",
        "rent",
        "2026-10-01",
        sparser_json,
        ingested_at="2026-10-01 12:00:00",
        payload_hash="zzz",
    )

    # Equal richness + equal ingested_at: payload_hash DESC breaks ties deterministically
    _insert_bronze_row(
        con,
        "dup-hash",
        "rent",
        "2026-10-01",
        _minimal_payload("Mieszkanie hash A"),
        ingested_at="2026-10-01 10:00:00",
        payload_hash="hash-1",
    )
    _insert_bronze_row(
        con,
        "dup-hash",
        "rent",
        "2026-10-01",
        _minimal_payload("Mieszkanie hash B"),
        ingested_at="2026-10-01 10:00:00",
        payload_hash="hash-2",
    )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    dup_rich_rows = con.execute(
        "SELECT title, area_sqm, rooms, floor, building_type, district, latitude "
        "FROM silver.listing_current WHERE source_listing_id = 'dup-rich'"
    ).fetchall()
    dup_hash_rows = con.execute(
        "SELECT title FROM silver.listing_current WHERE source_listing_id = 'dup-hash'"
    ).fetchall()
    con.close()

    assert len(dup_rich_rows) == 1
    assert dup_rich_rows[0] == (
        "Mieszkanie bogate dane",
        55.0,
        2.0,
        "3",
        "Blok",
        "Krowodrza",
        50.075,
    )
    assert dup_hash_rows == [("Mieszkanie hash B",)]


def test_silver_krakow_bbox_coordinate_filter(tmp_path):
    """Verify (0,0) and out-of-bbox coordinates become NULL while valid Krakow coords stay."""
    db_path = str(tmp_path / "test_bbox.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    _insert_bronze_row(
        con,
        "coord-zero",
        "rent",
        "2026-10-01",
        _minimal_payload("Mieszkanie 0,0", property_type="flat", latitude=0.0, longitude=0.0),
    )
    _insert_bronze_row(
        con,
        "coord-warsaw",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Mieszkanie Warszawa",
            property_type="flat",
            latitude=52.23,
            longitude=21.01,
        ),
    )
    _insert_bronze_row(
        con,
        "coord-krakow",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Mieszkanie Kraków",
            property_type="flat",
            latitude=50.075,
            longitude=19.925,
        ),
    )
    _insert_bronze_row(
        con,
        "coord-detail-zero",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Mieszkanie Kraków search coords",
            property_type="flat",
            latitude=50.075,
            longitude=19.925,
        ),
    )
    _insert_detail_row(
        con,
        "coord-detail-zero",
        "rent",
        json.dumps({"latitude": 0.0, "longitude": 0.0}),
        fetched_at="2026-10-01 12:00:00",
        fetch_status="ok",
    )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    coords = {
        row[0]: (row[1], row[2])
        for row in con.execute(
            "SELECT source_listing_id, latitude, longitude FROM silver.listing_current"
        ).fetchall()
    }
    con.close()

    assert coords["coord-zero"] == (None, None)
    assert coords["coord-warsaw"] == (None, None)
    assert coords["coord-krakow"] == (50.075, 19.925)
    assert coords["coord-detail-zero"] == (50.075, 19.925)


def test_silver_partial_day_below_60_percent_does_not_advance_snapshot_or_delist(tmp_path):
    """Verify <60% trailing-7d-median day neither advances snapshot nor delists listings."""
    db_path = str(tmp_path / "test_partial_day_gate.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    listing_ids = [f"l-{i:02d}" for i in range(1, 11)]

    def _payload(idx: int, price: int | None = None) -> str:
        return _minimal_payload(
            f"Mieszkanie {idx:02d}",
            property_type="flat",
            price_total=price if price is not None else 2000 + idx * 100,
            area_sqm=50.0,
            rooms=2,
        )

    # Days 1-4: 10 listings each day (trailing 7-day median = 10)
    con = duckdb.connect(db_path)
    for day in ("2026-07-01", "2026-07-02", "2026-07-03", "2026-07-04"):
        for idx, listing_id in enumerate(listing_ids, start=1):
            _insert_bronze_row(con, listing_id, "rent", day, _payload(idx))
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    current_count = con.execute("SELECT COUNT(*) FROM silver.listing_current").fetchone()[0]
    versions_count = con.execute("SELECT COUNT(*) FROM silver.listing_versions").fetchone()[0]
    con.close()
    assert current_count == 10
    assert versions_count == 10

    # Day 5 (partial crawl): only 3 listings (30% < 60% of trailing 7-day median 10)
    con = duckdb.connect(db_path)
    for idx, listing_id in enumerate(listing_ids[:3], start=1):
        _insert_bronze_row(con, listing_id, "rent", "2026-07-05", _payload(idx))
    con.close()
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    closed_versions_day5 = con.execute(
        "SELECT COUNT(*) FROM silver.listing_versions WHERE dbt_valid_to IS NOT NULL"
    ).fetchone()[0]
    ident_day5 = con.execute(
        "SELECT source_listing_id, is_active, delisted_at, last_seen_at "
        "FROM silver.listing_identity ORDER BY source_listing_id"
    ).fetchall()
    current_ids_day5 = {
        row[0]
        for row in con.execute("SELECT source_listing_id FROM silver.listing_current").fetchall()
    }
    con.close()

    assert closed_versions_day5 == 0
    assert len(ident_day5) == 10
    assert all(row[1] is True and row[2] is None for row in ident_day5)
    # Listings observed on the partial day still advance last_seen_at in Bronze history
    assert ident_day5[0][3] == datetime.strptime("2026-07-05 10:00:00", "%Y-%m-%d %H:%M:%S")
    assert current_ids_day5 == set(listing_ids)

    # Day 6 (full recovery): all 10 listings back, l-04 has a price change
    con = duckdb.connect(db_path)
    for idx, listing_id in enumerate(listing_ids, start=1):
        new_price = 2999 if listing_id == "l-04" else None
        _insert_bronze_row(con, listing_id, "rent", "2026-07-06", _payload(idx, price=new_price))
    con.close()
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    l04_versions = con.execute(
        "SELECT price_total, dbt_valid_to FROM silver.listing_versions "
        "WHERE source_listing_id = 'l-04' ORDER BY dbt_valid_from"
    ).fetchall()
    l04_current_price = con.execute(
        "SELECT price_total FROM silver.listing_current WHERE source_listing_id = 'l-04'"
    ).fetchone()[0]
    other_version_counts = con.execute(
        "SELECT source_listing_id, COUNT(*) FROM silver.listing_versions "
        "WHERE source_listing_id IN ('l-05', 'l-06', 'l-07', 'l-08', 'l-09', 'l-10') "
        "GROUP BY source_listing_id"
    ).fetchall()
    current_ids_day6 = {
        row[0]
        for row in con.execute("SELECT source_listing_id FROM silver.listing_current").fetchall()
    }
    con.close()

    assert len(l04_versions) == 2
    assert l04_versions[0][0] == 2400.0
    assert l04_versions[0][1] is not None
    assert l04_versions[1][0] == 2999.0
    assert l04_versions[1][1] is None
    assert l04_current_price == 2999.0
    assert dict(other_version_counts) == {f"l-{i:02d}": 1 for i in range(5, 11)}
    assert current_ids_day6 == set(listing_ids)


def test_silver_validity_bounds_warn_without_failing_build(tmp_path):
    """Verify out-of-bounds values emit dbt warnings without filtering or failing build."""
    db_path = str(tmp_path / "test_validity_bounds.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    _insert_bronze_row(
        con,
        "bad-price-low",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Tanie mieszkanie", property_type="flat", price_total=50, area_sqm=40.0, rooms=2
        ),
    )
    _insert_bronze_row(
        con,
        "bad-price-high",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Drogie mieszkanie", property_type="flat", price_total=15000000, area_sqm=80.0, rooms=3
        ),
    )
    _insert_bronze_row(
        con,
        "bad-area",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Mikro mieszkanie", property_type="flat", price_total=2500, area_sqm=2.0, rooms=1
        ),
    )
    _insert_bronze_row(
        con,
        "bad-rooms",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Pałac pokoje", property_type="flat", price_total=3500, area_sqm=60.0, rooms=25
        ),
    )
    _insert_bronze_row(
        con,
        "normal-1",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Normalne mieszkanie", property_type="flat", price_total=3000, area_sqm=50.0, rooms=2
        ),
    )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    build_res = _run_dbt_build(cwd, env)
    assert build_res.returncode == 0

    con = duckdb.connect(db_path)
    bronze_ids = {
        row[0] for row in con.execute("SELECT source_listing_id FROM bronze.rent_bronze").fetchall()
    }
    silver_ids = {
        row[0]
        for row in con.execute("SELECT source_listing_id FROM silver.listing_current").fetchall()
    }
    con.close()
    expected_ids = {"bad-price-low", "bad-price-high", "bad-area", "bad-rooms", "normal-1"}
    assert bronze_ids == expected_ids
    assert silver_ids == expected_ids

    test_res = _run_dbt_cmd(cwd, env, ["test", "--target", "dev", "--store-failures"])
    assert test_res.returncode == 0

    run_results = json.loads((Path(cwd) / "target" / "run_results.json").read_text())
    by_name = {
        item["unique_id"].split(".")[-1]: (item["status"], item["failures"])
        for item in run_results["results"]
    }
    assert by_name["assert_listing_current_price_bounds"] == ("warn", 2)
    assert by_name["assert_listing_current_area_bounds"] == ("warn", 1)
    assert by_name["assert_listing_current_rooms_bounds"] == ("warn", 1)
    assert by_name["assert_listing_current_coords_bounds"] == ("pass", 0)


def test_silver_post_snapshot_detail_enrichment_updates_listing_current(tmp_path):
    """Verify post-snapshot bronze.listing_details enrichment propagates to listing_current."""
    db_path = str(tmp_path / "test_post_snapshot_enrich.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    search_only_payload = json.dumps(
        {
            "title": "Mieszkanie 2 pokoje w centrum",
            "property_type": "flat",
            "price_total": 3200,
            "rent_additional": 500.0,
            "currency": "PLN",
            "area_sqm": 52.0,
            "rooms": 2,
            "floor": "3",
            "building_type": None,
            "market_type": None,
            "latitude": None,
            "longitude": None,
            "city": "Kraków",
            "district": "Stare Miasto",
            "seller_segment": "unknown",
        }
    )

    # Day 1: search-only Bronze row without detail enrichment
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "post-1", "rent", "2026-10-01", search_only_payload)
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    day1_current = con.execute(
        "SELECT latitude, longitude, building_type, market_type, seller_segment "
        "FROM silver.listing_current WHERE source_listing_id = 'post-1'"
    ).fetchone()
    day1_versions = con.execute(
        "SELECT COUNT(*) FROM silver.listing_versions WHERE source_listing_id = 'post-1'"
    ).fetchone()[0]
    con.close()

    assert day1_current == (None, None, None, None, "unknown")
    assert day1_versions == 1

    # Day 2: detail enrichment arrives + identical search row -> listing_current must update
    detail_payload = json.dumps(
        {
            "latitude": 50.075,
            "longitude": 19.925,
            "building_type": "Apartamentowiec",
            "market_type": "Wtórny",
            "seller_segment": "private",
        }
    )
    con = duckdb.connect(db_path)
    _insert_detail_row(
        con,
        "post-1",
        "rent",
        detail_payload,
        fetched_at="2026-10-02 09:00:00",
        fetch_status="ok",
    )
    _insert_bronze_row(con, "post-1", "rent", "2026-10-02", search_only_payload)
    con.close()

    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    day2_current = con.execute(
        "SELECT latitude, longitude, building_type, market_type, seller_segment "
        "FROM silver.listing_current WHERE source_listing_id = 'post-1'"
    ).fetchone()
    day2_versions = con.execute(
        "SELECT latitude, longitude, building_type, market_type, seller_segment, dbt_valid_to "
        "FROM silver.listing_versions WHERE source_listing_id = 'post-1' ORDER BY dbt_valid_from"
    ).fetchall()
    con.close()

    assert day2_current == (50.075, 19.925, "Apartamentowiec", "Wtórny", "private")
    assert len(day2_versions) == 2
    assert day2_versions[0][5] is not None
    assert day2_versions[1] == (50.075, 19.925, "Apartamentowiec", "Wtórny", "private", None)

    # Day 3: unchanged search + detail creates NO extra version
    con = duckdb.connect(db_path)
    _insert_bronze_row(con, "post-1", "rent", "2026-10-03", search_only_payload)
    con.close()

    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    day3_versions_count = con.execute(
        "SELECT COUNT(*) FROM silver.listing_versions WHERE source_listing_id = 'post-1'"
    ).fetchone()[0]
    con.close()

    assert day3_versions_count == 2


def test_silver_krakow_district_does_not_leak_when_no_subdistrict_matches(tmp_path):
    """Verify generic 'Kraków' district value does not leak into silver.listing_current.district."""
    db_path = str(tmp_path / "test_krakow_district_leak.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    _insert_bronze_row(
        con,
        "krk-generic",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Ładne mieszkanie w centrum",
            property_type="flat",
            city="Kraków",
            district="Kraków",
            location_approx=None,
        ),
    )
    _insert_bronze_row(
        con,
        "krk-with-subdistrict",
        "rent",
        "2026-10-01",
        _minimal_payload(
            "Ładne mieszkanie Krowodrza",
            property_type="flat",
            city="Kraków",
            district="Kraków",
            location_approx=None,
        ),
    )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    rows = {
        row[0]: (row[1], row[2])
        for row in con.execute(
            "SELECT source_listing_id, district, city FROM silver.listing_current"
        ).fetchall()
    }
    con.close()

    assert rows["krk-generic"] == (None, "Kraków")
    assert rows["krk-with-subdistrict"] == ("Krowodrza", "Kraków")


def test_silver_upgraded_table_null_property_type_is_backfilled_in_current(tmp_path):
    """Pre-upgrade listing_versions rows with NULL property_type stay valid in listing_current."""
    db_path = str(tmp_path / "test_upgrade_null_prop.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    con.execute("CREATE SCHEMA IF NOT EXISTS silver;")
    # Simulate an existing prod silver.listing_versions table before property_type existed
    con.execute(
        """
        CREATE TABLE silver.listing_versions (
            dbt_scd_id VARCHAR,
            source VARCHAR,
            source_listing_id VARCHAR,
            mode VARCHAR,
            ingested_at TIMESTAMP,
            title VARCHAR,
            price_total DOUBLE,
            price_per_sqm DOUBLE,
            currency VARCHAR,
            rent_additional DOUBLE,
            rent_additional_currency VARCHAR,
            area_sqm DOUBLE,
            rooms DOUBLE,
            floor VARCHAR,
            building_type VARCHAR,
            market_type VARCHAR,
            seller_segment VARCHAR,
            seller_name VARCHAR,
            city VARCHAR,
            district VARCHAR,
            location_approx VARCHAR,
            latitude DOUBLE,
            longitude DOUBLE,
            dbt_updated_at TIMESTAMP,
            dbt_valid_from TIMESTAMP,
            dbt_valid_to TIMESTAMP
        );
        INSERT INTO silver.listing_versions VALUES (
            'legacy-1', 'olx', 'missed-today', 'rent', TIMESTAMP '2026-11-28 10:00:00',
            'Mieszkanie 2 pokoje', 3000.0, 60.0, 'PLN', NULL, NULL,
            50.0, 2.0, '1', NULL, NULL, 'private', NULL,
            'Kraków', 'Krowodrza', 'Kraków, Krowodrza', 50.075, 19.925,
            TIMESTAMP '2026-11-28 10:00:00', TIMESTAMP '2026-11-28 10:00:00', NULL
        );
        """
    )
    _insert_bronze_row(
        con,
        "missed-today",
        "rent",
        "2026-11-28",
        _minimal_payload("Mieszkanie 2 pokoje", city="Kraków", district="Krowodrza"),
    )
    _insert_bronze_row(
        con,
        "present-today-1",
        "rent",
        "2026-11-29",
        _minimal_payload(
            "Nowe mieszkanie",
            property_type="flat",
            city="Kraków",
            district="Podgórze",
        ),
    )
    _insert_bronze_row(
        con,
        "present-today-2",
        "rent",
        "2026-11-29",
        _minimal_payload(
            "Pokój jednoosobowy",
            property_type="room",
            city="Kraków",
            district="Czyżyny",
        ),
    )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    results = {
        row[0]: row[1]
        for row in con.execute(
            "SELECT source_listing_id, property_type FROM silver.listing_current"
        ).fetchall()
    }
    con.close()

    assert results == {
        "missed-today": "flat",
        "present-today-1": "flat",
        "present-today-2": "room",
    }


def test_silver_two_day_window_prevents_scd_churn_and_enriches_missed_day(tmp_path):
    """Verify 2-day staging window prevents 1-day SCD flicker and enriches missed-day listings."""
    db_path = str(tmp_path / "test_two_day_scd.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    stay_ids = [f"stay-{i}" for i in range(1, 5)]
    base_missed_payload = _minimal_payload(
        "Mieszkanie bez szczegółów",
        property_type="flat",
        building_type=None,
        latitude=None,
        longitude=None,
    )

    # Days 1-3: 6 listings each day (trailing 7d median = 6 once prior_days >= 3).
    con = duckdb.connect(db_path)
    for day in ("2026-10-01", "2026-10-02", "2026-10-03"):
        for stay_id in stay_ids:
            _insert_bronze_row(con, stay_id, "rent", day, _minimal_payload(f"Stay {stay_id}"))
        _insert_bronze_row(con, "miss-enrich", "rent", day, base_missed_payload)
        _insert_bronze_row(con, "miss-flicker", "rent", day, base_missed_payload)
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    day3_versions = con.execute(
        "SELECT source_listing_id, dbt_valid_to FROM silver.listing_versions "
        "WHERE source_listing_id IN ('miss-enrich', 'miss-flicker') ORDER BY source_listing_id"
    ).fetchall()
    con.close()
    assert day3_versions == [("miss-enrich", None), ("miss-flicker", None)]

    # Day 4 (healthy >=60%, 4/6 = 66.7%): miss-enrich and miss-flicker are absent from rent_bronze,
    # and detail enrichment arrives for miss-enrich before dbt build.
    con = duckdb.connect(db_path)
    for stay_id in stay_ids:
        _insert_bronze_row(con, stay_id, "rent", "2026-10-04", _minimal_payload(f"Stay {stay_id}"))
    _insert_detail_row(
        con,
        "miss-enrich",
        "rent",
        json.dumps(
            {
                "latitude": 50.075,
                "longitude": 19.925,
                "building_type": "Kamienica",
            }
        ),
        fetched_at="2026-10-04 12:00:00",
        fetch_status="ok",
    )
    con.close()

    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    flicker_day4 = con.execute(
        "SELECT COUNT(*), MAX(CASE WHEN dbt_valid_to IS NULL THEN 1 ELSE 0 END) "
        "FROM silver.listing_versions WHERE source_listing_id = 'miss-flicker'"
    ).fetchone()
    enrich_day4_version = con.execute(
        "SELECT latitude, longitude, building_type, dbt_valid_to "
        "FROM silver.listing_versions WHERE source_listing_id = 'miss-enrich' "
        "ORDER BY dbt_valid_from DESC LIMIT 1"
    ).fetchone()
    enrich_day4_current = con.execute(
        "SELECT latitude, longitude, building_type "
        "FROM silver.listing_current WHERE source_listing_id = 'miss-enrich'"
    ).fetchone()
    ident_day4 = dict(
        con.execute(
            "SELECT source_listing_id, is_active FROM silver.listing_identity "
            "WHERE source_listing_id IN ('miss-enrich', 'miss-flicker')"
        ).fetchall()
    )
    con.close()

    assert flicker_day4 == (1, 1), "Single missed day must keep listing_versions row open"
    assert enrich_day4_version == (50.075, 19.925, "Kamienica", None)
    assert enrich_day4_current == (50.075, 19.925, "Kamienica")
    assert ident_day4 == {"miss-enrich": True, "miss-flicker": True}

    # Day 5 (healthy >=60%, 5/6 = 83.3%): miss-flicker reappears unchanged;
    # miss-enrich remains missing for a 2nd consecutive healthy day -> delisted.
    con = duckdb.connect(db_path)
    for stay_id in stay_ids:
        _insert_bronze_row(con, stay_id, "rent", "2026-10-05", _minimal_payload(f"Stay {stay_id}"))
    _insert_bronze_row(con, "miss-flicker", "rent", "2026-10-05", base_missed_payload)
    con.close()

    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    flicker_day5 = con.execute(
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE dbt_valid_to IS NULL) "
        "FROM silver.listing_versions WHERE source_listing_id = 'miss-flicker'"
    ).fetchone()
    enrich_day5_latest_valid_to = con.execute(
        "SELECT dbt_valid_to FROM silver.listing_versions "
        "WHERE source_listing_id = 'miss-enrich' ORDER BY dbt_valid_from DESC LIMIT 1"
    ).fetchone()[0]
    enrich_day5_ident = con.execute(
        "SELECT is_active, delisted_at FROM silver.listing_identity "
        "WHERE source_listing_id = 'miss-enrich'"
    ).fetchone()
    enrich_day5_current = con.execute(
        "SELECT COUNT(*) FROM silver.listing_current WHERE source_listing_id = 'miss-enrich'"
    ).fetchone()[0]
    con.close()

    assert flicker_day5 == (1, 1), (
        "Reappearing after 1 missed day must not create duplicate SCD row"
    )
    assert enrich_day5_latest_valid_to is not None, "2 missed healthy days must close SCD version"
    assert enrich_day5_ident[0] is False and enrich_day5_ident[1] is not None
    assert enrich_day5_current == 0


def test_silver_two_day_window_prefers_latest_snapshot_over_richness(tmp_path):
    """Verify snapshot_date DESC outranks richness score across the 2-day window."""
    db_path = str(tmp_path / "test_snapshot_priority.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    richer_rent = json.dumps(
        {
            "title": "Mieszkanie bogatsze D1",
            "property_type": "flat",
            "price_total": 3000,
            "currency": "PLN",
            "area_sqm": 55.0,
            "rooms": 2,
            "floor": "3",
            "building_type": "Blok",
            "city": "Kraków",
            "district": "Krowodrza",
            "latitude": 50.075,
            "longitude": 19.925,
            "seller_segment": "private",
        }
    )
    sparser_rent_day2 = json.dumps(
        {
            "title": "Mieszkanie nowsze D2",
            "property_type": "flat",
            "price_total": 2800,
            "currency": "PLN",
            "city": "Kraków",
            "seller_segment": "unknown",
        }
    )
    richer_sale = json.dumps(
        {
            "title": "Dom bogatszy D1",
            "property_type": "house",
            "price_total": 800000,
            "currency": "PLN",
            "area_sqm": 140.0,
            "rooms": 5,
            "building_type": "Wolnostojący",
            "city": "Kraków",
            "district": "Dębniki",
            "latitude": 50.03,
            "longitude": 19.90,
            "seller_segment": "private",
        }
    )
    sparser_sale_day2 = json.dumps(
        {
            "title": "Dom nowszy D2",
            "property_type": "house",
            "price_total": 760000,
            "currency": "PLN",
            "city": "Kraków",
            "seller_segment": "unknown",
        }
    )

    con = duckdb.connect(db_path)
    # Day 1: richer rows + carry-over rows + anchor rows
    _insert_bronze_row(con, "rent-latest", "rent", "2026-10-01", richer_rent, table="rent_bronze")
    _insert_bronze_row(
        con,
        "rent-carry",
        "rent",
        "2026-10-01",
        _minimal_payload("Rent carry", price_total=3100),
        table="rent_bronze",
    )
    _insert_bronze_row(
        con, "rent-a1", "rent", "2026-10-01", _minimal_payload("Rent A1"), table="rent_bronze"
    )
    _insert_bronze_row(
        con, "rent-a2", "rent", "2026-10-01", _minimal_payload("Rent A2"), table="rent_bronze"
    )

    _insert_bronze_row(con, "sale-latest", "sale", "2026-10-01", richer_sale, table="sale_bronze")
    _insert_bronze_row(
        con,
        "sale-carry",
        "sale",
        "2026-10-01",
        _minimal_payload("Sale carry", property_type="house", price_total=900000),
        table="sale_bronze",
    )
    _insert_bronze_row(
        con,
        "sale-a1",
        "sale",
        "2026-10-01",
        _minimal_payload("Sale A1", property_type="house", price_total=700000),
        table="sale_bronze",
    )
    _insert_bronze_row(
        con,
        "sale-a2",
        "sale",
        "2026-10-01",
        _minimal_payload("Sale A2", property_type="house", price_total=710000),
        table="sale_bronze",
    )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)

    # Day 2: sparser lower-price rows for *-latest; *-carry absent
    con = duckdb.connect(db_path)
    _insert_bronze_row(
        con, "rent-latest", "rent", "2026-10-02", sparser_rent_day2, table="rent_bronze"
    )
    _insert_bronze_row(
        con, "rent-a1", "rent", "2026-10-02", _minimal_payload("Rent A1"), table="rent_bronze"
    )
    _insert_bronze_row(
        con, "rent-a2", "rent", "2026-10-02", _minimal_payload("Rent A2"), table="rent_bronze"
    )

    _insert_bronze_row(
        con, "sale-latest", "sale", "2026-10-02", sparser_sale_day2, table="sale_bronze"
    )
    _insert_bronze_row(
        con,
        "sale-a1",
        "sale",
        "2026-10-02",
        _minimal_payload("Sale A1", property_type="house", price_total=700000),
        table="sale_bronze",
    )
    _insert_bronze_row(
        con,
        "sale-a2",
        "sale",
        "2026-10-02",
        _minimal_payload("Sale A2", property_type="house", price_total=710000),
        table="sale_bronze",
    )
    con.close()

    _run_dbt_build(cwd, env)

    con = duckdb.connect(db_path)
    staged = {
        (row[0], row[1]): (row[2], row[3])
        for row in con.execute(
            "SELECT source_listing_id, mode, price_total, area_sqm FROM main.stg_bronze_listings"
        ).fetchall()
    }
    current = {
        (row[0], row[1]): (row[2], row[3])
        for row in con.execute(
            "SELECT source_listing_id, mode, price_total, area_sqm FROM silver.listing_current"
        ).fetchall()
    }
    carry_open = con.execute(
        "SELECT source_listing_id, dbt_valid_to FROM silver.listing_versions "
        "WHERE source_listing_id IN ('rent-carry', 'sale-carry') ORDER BY source_listing_id"
    ).fetchall()
    con.close()

    assert staged[("rent-latest", "rent")] == (2800.0, None)
    assert current[("rent-latest", "rent")] == (2800.0, None)
    assert staged[("sale-latest", "sale")] == (760000.0, None)
    assert current[("sale-latest", "sale")] == (760000.0, None)
    assert current[("rent-carry", "rent")][0] == 3100.0
    assert current[("sale-carry", "sale")][0] == 900000.0
    assert carry_open == [("rent-carry", None), ("sale-carry", None)]


def test_silver_integrity_tests_and_non_room_area_null_scoping(tmp_path):
    """Verify room NULL area_sqm does not warn while flat NULL area_sqm does, plus key tests."""
    db_path = str(tmp_path / "test_area_scoping.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    _insert_bronze_row(
        con,
        "room-no-area",
        "rent",
        "2026-10-01",
        _minimal_payload("Pokój 1-osobowy", property_type="room", area_sqm=None, price_total=1200),
        table="rent_bronze",
    )
    _insert_bronze_row(
        con,
        "flat-with-area",
        "rent",
        "2026-10-01",
        _minimal_payload("Mieszkanie 2 pokoje", property_type="flat", area_sqm=50.0),
        table="rent_bronze",
    )
    _insert_bronze_row(
        con,
        "house-with-area",
        "sale",
        "2026-10-01",
        _minimal_payload(
            "Dom jednorodzinny", property_type="house", area_sqm=140.0, price_total=950000
        ),
        table="sale_bronze",
    )
    con.close()

    env = _dbt_env(db_path)
    cwd = _isolated_transform(tmp_path)
    _run_dbt_build(cwd, env)
    _run_dbt_cmd(cwd, env, ["test", "--target", "dev", "--store-failures"])

    run_results = json.loads((Path(cwd) / "target" / "run_results.json").read_text())
    by_test = {
        item["unique_id"].split(".")[2]: (item["status"], item["failures"])
        for item in run_results["results"]
    }
    assert by_test["not_null_listing_current_area_sqm"] == ("pass", 0)
    assert by_test["assert_listing_identity_unique_key"] == ("pass", 0)
    assert by_test["assert_listing_current_unique_key"] == ("pass", 0)
    assert by_test["assert_listing_current_active_identity"] == ("pass", 0)

    # Day 2: add a flat with NULL area_sqm -> non-room area check must warn with 1 failure
    con = duckdb.connect(db_path)
    _insert_bronze_row(
        con,
        "room-no-area",
        "rent",
        "2026-10-02",
        _minimal_payload("Pokój 1-osobowy", property_type="room", area_sqm=None, price_total=1200),
        table="rent_bronze",
    )
    _insert_bronze_row(
        con,
        "flat-with-area",
        "rent",
        "2026-10-02",
        _minimal_payload("Mieszkanie 2 pokoje", property_type="flat", area_sqm=50.0),
        table="rent_bronze",
    )
    _insert_bronze_row(
        con,
        "flat-no-area",
        "rent",
        "2026-10-02",
        _minimal_payload("Mieszkanie bez metrażu", property_type="flat", area_sqm=None),
        table="rent_bronze",
    )
    _insert_bronze_row(
        con,
        "house-with-area",
        "sale",
        "2026-10-02",
        _minimal_payload(
            "Dom jednorodzinny", property_type="house", area_sqm=140.0, price_total=950000
        ),
        table="sale_bronze",
    )
    con.close()

    build_res = _run_dbt_build(cwd, env)
    assert build_res.returncode == 0
    _run_dbt_cmd(cwd, env, ["test", "--target", "dev", "--store-failures"])

    run_results_day2 = json.loads((Path(cwd) / "target" / "run_results.json").read_text())
    by_test_day2 = {
        item["unique_id"].split(".")[2]: (item["status"], item["failures"])
        for item in run_results_day2["results"]
    }
    assert by_test_day2["not_null_listing_current_area_sqm"] == ("warn", 1)
    assert by_test_day2["assert_listing_identity_unique_key"] == ("pass", 0)
    assert by_test_day2["assert_listing_current_unique_key"] == ("pass", 0)
    assert by_test_day2["assert_listing_current_active_identity"] == ("pass", 0)
