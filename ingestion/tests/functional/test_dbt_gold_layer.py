from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import duckdb
from domus_dweller.geo.h3_index import assign_h3_cells, sync_h3_tables
from domus_dweller.sinks.motherduck_bootstrap import bootstrap_motherduck

REPO_ROOT = Path(__file__).resolve().parents[3]
_TRANSFORM_IGNORE = shutil.ignore_patterns("target", "dbt_packages", "logs")


def _insert_bronze(
    con: duckdb.DuckDBPyConnection,
    *,
    listing_id: str,
    mode: str,
    snapshot_date: str,
    payload: dict[str, object],
) -> None:
    url = str(payload.get("source_url") or f"https://www.olx.pl/d/oferta/{listing_id}-ID1.html")
    ingested_at = datetime.fromisoformat(f"{snapshot_date}T10:00:00+00:00").replace(tzinfo=None)
    con.execute(
        f"""
        INSERT INTO bronze.{mode}_bronze (
            source, source_listing_id, source_url, mode,
            snapshot_date, layer, ingested_at, payload_hash, raw_json
        ) VALUES (?, ?, ?, ?, CAST(? AS DATE), ?, ?, ?, ?)
        """,
        [
            "olx",
            listing_id,
            url,
            mode,
            snapshot_date,
            "bronze",
            ingested_at,
            f"hash-{listing_id}-{snapshot_date}",
            json.dumps(payload),
        ],
    )


def _run_dbt_build(tmp_path: Path, db_path: str) -> None:
    dbt_dir = tmp_path / "transform"
    if not dbt_dir.exists():
        shutil.copytree(REPO_ROOT / "transform", dbt_dir, ignore=_TRANSFORM_IGNORE)
    env = os.environ.copy()
    env["DEV_DB"] = db_path
    res = subprocess.run(
        ["uv", "run", "dbt", "build", "--no-partial-parse"],
        cwd=dbt_dir,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"dbt build failed:\n{res.stdout}\n{res.stderr}"


def _base_payload(
    *,
    listing_id: str,
    mode: str,
    property_type: str,
    title: str,
    price_total: float,
    area_sqm: float | None,
    rooms: int | None,
    city: str,
    district: str | None,
    lat: float | None,
    lon: float | None,
    rent_additional: float | None = None,
    market_type: str | None = None,
    seller_segment: str = "private",
) -> dict[str, object]:
    return {
        "source": "olx",
        "source_listing_id": listing_id,
        "source_url": f"https://www.olx.pl/d/oferta/{listing_id}-ID1.html",
        "mode": mode,
        "property_type": property_type,
        "property_type_source": {"flat": "mieszkania", "house": "domy", "room": "pokoje"}[
            property_type
        ],
        "title": title,
        "price_total": price_total,
        "price_currency": "PLN",
        "rent_additional": rent_additional,
        "rent_additional_currency": "PLN" if rent_additional is not None else None,
        "area_sqm": area_sqm,
        "rooms": rooms,
        "floor": 2 if property_type == "flat" else None,
        "building_type": "blok" if property_type == "flat" else "wolnostojacy",
        "market_type": market_type,
        "seller_segment": seller_segment,
        "city": city,
        "district": district,
        "latitude": lat,
        "longitude": lon,
    }


def test_gold_buy_vs_rent_excludes_rooms_commercial_and_computes_h3_kpis(tmp_path):
    db_path = str(tmp_path / "gold_layer.duckdb")
    bootstrap_motherduck(database=db_path, token="local")

    # Seed Day 1 (2026-11-28), Day 2 (2026-11-30), Day 3 (2026-12-01)
    # Cell A: Stare Miasto (50.052, 19.945) -> 5 rent flats + 5 sale flats (incl. 1 "z garażem")
    # Cell C: Czyżyny (50.088, 20.015) -> 5 rent houses + 5 sale houses (separate property_type)
    # Cell W: Wieliczka (49.987, 20.065) -> 5 rent + 5 sale flats (non-Kraków, 12% yield)
    # Exclusions: 1 room, 1 commercial office ("lokal biurowy"), 1 extreme outlier, 1 Opole listing
    cell_a_lat, cell_a_lon = 50.0520, 19.9450
    cell_b_lat, cell_b_lon = 50.0440, 19.9610
    cell_c_lat, cell_c_lon = 50.0880, 20.0150
    cell_w_lat, cell_w_lon = 49.9870, 20.0650
    cell_a_res8, cell_a_res9 = assign_h3_cells(cell_a_lat, cell_a_lon)
    cell_w_res8, _ = assign_h3_cells(cell_w_lat, cell_w_lon)
    assert cell_a_res8 is not None and cell_a_res9 is not None
    assert cell_w_res8 is not None

    days = ("2026-11-27", "2026-11-28", "2026-11-30", "2026-12-01")

    for day_idx, day in enumerate(days):
        con = duckdb.connect(db_path)
        # 5 Cell A rent flats: 50 m² -> base rent 3000 (one drops from 3200->3000 on final day),
        # +700 czynsz => base 60/m², total 3700 (74/m²)
        for idx in range(5):
            lid = f"ra_{idx}"
            base_price = 3200.0 if (idx == 0 and day_idx < 3) else 3000.0
            _insert_bronze(
                con,
                listing_id=lid,
                mode="rent",
                snapshot_date=day,
                payload=_base_payload(
                    listing_id=lid,
                    mode="rent",
                    property_type="flat",
                    title=f"Mieszkanie Stare Miasto #{idx}",
                    price_total=base_price,
                    area_sqm=50.0,
                    rooms=2,
                    city="Kraków",
                    district="Stare Miasto",
                    lat=cell_a_lat,
                    lon=cell_a_lon,
                    rent_additional=700.0,
                ),
            )

        # 5 Cell A sale flats: median 50 m², median 600,000 PLN => 12,000 PLN/m²
        # Includes a cheaper deal at 500,000 (10,000/m²) and a "z garażem" title that MUST be kept!
        sale_prices_a = [500000.0, 580000.0, 600000.0, 620000.0, 640000.0]
        for idx, s_price in enumerate(sale_prices_a):
            lid = f"sa_{idx}"
            title = (
                "2 pokoje z garażem | Fredry | Stare Miasto"
                if idx == 1
                else f"Mieszkanie sprzedaż #{idx}"
            )
            _insert_bronze(
                con,
                listing_id=lid,
                mode="sale",
                snapshot_date=day,
                payload=_base_payload(
                    listing_id=lid,
                    mode="sale",
                    property_type="flat",
                    title=title,
                    price_total=s_price,
                    area_sqm=50.0,
                    rooms=2,
                    city="Kraków",
                    district="Stare Miasto",
                    lat=cell_a_lat,
                    lon=cell_a_lon,
                    market_type="Wtórny" if idx < 3 else "Pierwotny",
                    seller_segment="professional" if idx >= 2 else "private",
                ),
            )

        # Cell B (Podgórze): 3 rent + 3 sale flats -> tests sample tier (<5, >=3)
        for idx in range(3):
            _insert_bronze(
                con,
                listing_id=f"rb_{idx}",
                mode="rent",
                snapshot_date=day,
                payload=_base_payload(
                    listing_id=f"rb_{idx}",
                    mode="rent",
                    property_type="flat",
                    title=f"Podgórze flat rent #{idx}",
                    price_total=2500.0,
                    area_sqm=50.0,
                    rooms=2,
                    city="Kraków",
                    district="Podgórze",
                    lat=cell_b_lat,
                    lon=cell_b_lon,
                    rent_additional=500.0,
                ),
            )
            _insert_bronze(
                con,
                listing_id=f"sb_{idx}",
                mode="sale",
                snapshot_date=day,
                payload=_base_payload(
                    listing_id=f"sb_{idx}",
                    mode="sale",
                    property_type="flat",
                    title=f"Podgórze flat sale #{idx}",
                    price_total=900000.0,
                    area_sqm=50.0,
                    rooms=2,
                    city="Kraków",
                    district="Podgórze",
                    lat=cell_b_lat,
                    lon=cell_b_lon,
                    market_type="Wtórny",
                ),
            )

        # Cell C (Czyżyny): 5 rent houses + 5 sale houses (kept separate from flat)
        for idx in range(5):
            _insert_bronze(
                con,
                listing_id=f"rh_{idx}",
                mode="rent",
                snapshot_date=day,
                payload=_base_payload(
                    listing_id=f"rh_{idx}",
                    mode="rent",
                    property_type="house",
                    title=f"Dom z działką Czyżyny #{idx}",
                    price_total=6000.0,
                    area_sqm=120.0,
                    rooms=4,
                    city="Kraków",
                    district="Czyżyny",
                    lat=cell_c_lat,
                    lon=cell_c_lon,
                ),
            )
            _insert_bronze(
                con,
                listing_id=f"sh_{idx}",
                mode="sale",
                snapshot_date=day,
                payload=_base_payload(
                    listing_id=f"sh_{idx}",
                    mode="sale",
                    property_type="house",
                    title=f"Dom Czyżyny sprzedaż #{idx}",
                    price_total=1440000.0,
                    area_sqm=120.0,
                    rooms=4,
                    city="Kraków",
                    district="Czyżyny",
                    lat=cell_c_lat,
                    lon=cell_c_lon,
                    market_type="Pierwotny",
                ),
            )

        # Cell W (Wieliczka, non-Kraków, district=NULL): 5 rent + 5 sale flats at 12.0% yield.
        # Must stay in krakow_buy_vs_rent_district and listing_value_opportunities,
        # and MUST NOT contaminate krakow_benchmark_yield_pct!
        for idx in range(5):
            _insert_bronze(
                con,
                listing_id=f"rw_{idx}",
                mode="rent",
                snapshot_date=day,
                payload=_base_payload(
                    listing_id=f"rw_{idx}",
                    mode="rent",
                    property_type="flat",
                    title=f"Wieliczka mieszkanie wynajem #{idx}",
                    price_total=4000.0,
                    area_sqm=50.0,
                    rooms=2,
                    city="Wieliczka",
                    district=None,
                    lat=cell_w_lat,
                    lon=cell_w_lon,
                ),
            )
            _insert_bronze(
                con,
                listing_id=f"sw_{idx}",
                mode="sale",
                snapshot_date=day,
                payload=_base_payload(
                    listing_id=f"sw_{idx}",
                    mode="sale",
                    property_type="flat",
                    title=f"Wieliczka mieszkanie sprzedaż #{idx}",
                    price_total=400000.0,
                    area_sqm=50.0,
                    rooms=2,
                    city="Wieliczka",
                    district=None,
                    lat=cell_w_lat,
                    lon=cell_w_lon,
                    market_type="Pierwotny",
                ),
            )

        # Add one Wieliczka sale flat without coords or district to verify district fallback join
        _insert_bronze(
            con,
            listing_id="sw_nocoord",
            mode="sale",
            snapshot_date=day,
            payload=_base_payload(
                listing_id="sw_nocoord",
                mode="sale",
                property_type="flat",
                title="Wieliczka mieszkanie bez koordynatów",
                price_total=400000.0,
                area_sqm=50.0,
                rooms=2,
                city="Wieliczka",
                district=None,
                lat=None,
                lon=None,
                market_type="Pierwotny",
            ),
        )

        # Edge rows that MUST stay in Silver, MUST be excluded from Gold:
        # 1) room listing
        _insert_bronze(
            con,
            listing_id="room_excl",
            mode="rent",
            snapshot_date=day,
            payload=_base_payload(
                listing_id="room_excl",
                mode="rent",
                property_type="room",
                title="Pokój jednoosobowy Stare Miasto",
                price_total=1200.0,
                area_sqm=None,
                rooms=1,
                city="Kraków",
                district="Stare Miasto",
                lat=cell_a_lat,
                lon=cell_a_lon,
            ),
        )
        # 2) commercial office disguised under mieszkania/sale
        _insert_bronze(
            con,
            listing_id="comm_excl",
            mode="sale",
            snapshot_date=day,
            payload=_base_payload(
                listing_id="comm_excl",
                mode="sale",
                property_type="flat",
                title="Krowodrza | lokal biurowy | 3 pokoje | 48m2",
                price_total=999000.0,
                area_sqm=48.0,
                rooms=3,
                city="Kraków",
                district="Stare Miasto",
                lat=cell_a_lat,
                lon=cell_a_lon,
                market_type="Wtórny",
            ),
        )
        # 3) extreme area outlier
        _insert_bronze(
            con,
            listing_id="outlier_excl",
            mode="rent",
            snapshot_date=day,
            payload=_base_payload(
                listing_id="outlier_excl",
                mode="rent",
                property_type="flat",
                title="Apartament błąd metrażu",
                price_total=2000.0,
                area_sqm=16060.0,
                rooms=2,
                city="Kraków",
                district="Stare Miasto",
                lat=cell_a_lat,
                lon=cell_a_lon,
            ),
        )
        # 4) Out-of-corridor Opole row
        _insert_bronze(
            con,
            listing_id="opole_excl",
            mode="rent",
            snapshot_date=day,
            payload=_base_payload(
                listing_id="opole_excl",
                mode="rent",
                property_type="flat",
                title="Mieszkanie Opole",
                price_total=2200.0,
                area_sqm=45.0,
                rooms=2,
                city="Opole",
                district=None,
                lat=50.675,
                lon=17.921,
            ),
        )

        # 4b) TBS equity-lease / non-residential listing excluded from Gold only
        _insert_bronze(
            con,
            listing_id="tbs_excl",
            mode="sale",
            snapshot_date=day,
            payload=_base_payload(
                listing_id="tbs_excl",
                mode="sale",
                property_type="flat",
                title="2 pokoje, 51 m², Kurdwanów, TBS",
                price_total=339000.0,
                area_sqm=51.0,
                rooms=2,
                city="Kraków",
                district="Stare Miasto",
                lat=cell_a_lat,
                lon=cell_a_lon,
                market_type="Wtórny",
            ),
        )

        # Listing active only on Day 1 (delisted before Day 2/3)
        if day_idx == 0:
            _insert_bronze(
                con,
                listing_id="delisted_soon",
                mode="rent",
                snapshot_date="2026-11-28",
                payload=_base_payload(
                    listing_id="delisted_soon",
                    mode="rent",
                    property_type="flat",
                    title="Szybko wynajęte mieszkanie",
                    price_total=2800.0,
                    area_sqm=40.0,
                    rooms=2,
                    city="Kraków",
                    district="Stare Miasto",
                    lat=cell_a_lat,
                    lon=cell_a_lon,
                    rent_additional=600.0,
                ),
            )
            # Listing in a separate district (Bronowice) active only on Day 1,
            # so its delisting occurs on a day with 0 active Bronowice listings.
            _insert_bronze(
                con,
                listing_id="delisted_solo_district",
                mode="rent",
                snapshot_date="2026-11-28",
                payload=_base_payload(
                    listing_id="delisted_solo_district",
                    mode="rent",
                    property_type="flat",
                    title="Samotne mieszkanie Bronowice",
                    price_total=2600.0,
                    area_sqm=40.0,
                    rooms=2,
                    city="Kraków",
                    district="Bronowice",
                    lat=50.0820,
                    lon=19.8950,
                ),
            )
            # Listing that flips property_type flat->house before delisting (must count once).
            _insert_bronze(
                con,
                listing_id="delisted_pt_flip",
                mode="rent",
                snapshot_date="2026-11-27",
                payload=_base_payload(
                    listing_id="delisted_pt_flip",
                    mode="rent",
                    property_type="flat",
                    title="Dwupoziomowy lokal Zwierzyniec",
                    price_total=4500.0,
                    area_sqm=80.0,
                    rooms=3,
                    city="Kraków",
                    district="Zwierzyniec",
                    lat=50.0560,
                    lon=19.8950,
                ),
            )
        if day_idx == 1:
            _insert_bronze(
                con,
                listing_id="delisted_pt_flip",
                mode="rent",
                snapshot_date="2026-11-28",
                payload=_base_payload(
                    listing_id="delisted_pt_flip",
                    mode="rent",
                    property_type="house",
                    title="Dwupoziomowy lokal Zwierzyniec",
                    price_total=4500.0,
                    area_sqm=80.0,
                    rooms=3,
                    city="Kraków",
                    district="Zwierzyniec",
                    lat=50.0560,
                    lon=19.8950,
                ),
            )

        con.close()
        sync_h3_tables(db_path, token="local")
        _run_dbt_build(tmp_path, db_path)

    con = duckdb.connect(db_path)

    # 1. Silver still keeps excluded rows (Gold-only restriction!)
    silver_cnt = con.execute(
        """
        SELECT COUNT(*) FROM silver.listing_current
        WHERE source_listing_id IN (
            'room_excl', 'comm_excl', 'outlier_excl', 'opole_excl', 'tbs_excl'
        )
        """
    ).fetchone()[0]
    assert silver_cnt == 5

    # 2. Check int_listing_daily_state excluded room, commercial, TBS, outlier, Opole,
    #    while keeping "z garażem" flat and "z działką" house!
    gold_ids = {
        r[0]
        for r in con.execute(
            "SELECT DISTINCT source_listing_id FROM silver.int_listing_daily_state"
        ).fetchall()
    }
    assert "sa_1" in gold_ids  # "2 pokoje z garażem"
    assert "rh_0" in gold_ids  # "Dom z działką Czyżyny"
    assert gold_ids.isdisjoint({"room_excl", "comm_excl", "outlier_excl", "opole_excl", "tbs_excl"})

    # Check rent_total_monthly and price_changed flag for ra_0 on Day 3
    ra0_hist = con.execute(
        """
        SELECT
            snapshot_date,
            price_total,
            rent_additional_clean,
            rent_total_monthly,
            price_changed_flag
        FROM silver.int_listing_daily_state
        WHERE source_listing_id = 'ra_0'
        ORDER BY snapshot_date
        """
    ).fetchall()
    assert len(ra0_hist) >= 3
    assert ra0_hist[-1][1] == 3000.0
    assert ra0_hist[-1][2] == 700.0
    assert ra0_hist[-1][3] == 3700.0
    assert ra0_hist[-1][4] is True

    # 3. Check gold.krakow_buy_vs_rent_h3 for Cell A (flat, res8)
    # Rent base = 60 PLN/m²/mo -> annual 720 PLN/m²; Sale median = 12,000 PLN/m²
    # -> Gross Yield = 100 * 720 / 12000 = 6.00%; P/R = 16.7 years
    cell_a_row = con.execute(
        """
        SELECT
            rent_listing_count,
            sale_listing_count,
            has_reliable_sample_5,
            rent_median_base_per_sqm,
            rent_median_total_monthly,
            rent_median_total_per_sqm,
            sale_median_per_sqm,
            gross_rental_yield_pct,
            price_to_rent_years,
            buy_vs_rent_signal,
            polygon_lonlat_json
        FROM gold.krakow_buy_vs_rent_h3
        WHERE h3_resolution = 8 AND h3_cell = ? AND property_type = 'flat'
        """,
        [cell_a_res8],
    ).fetchone()
    assert cell_a_row is not None
    (
        r_cnt,
        s_cnt,
        reliable5,
        rent_base_sqm,
        rent_tot_mo,
        rent_tot_sqm,
        sale_sqm,
        gross_yield,
        pr_years,
        signal,
        poly_json,
    ) = cell_a_row
    assert r_cnt == 5
    assert s_cnt == 5
    assert reliable5 is True
    assert rent_base_sqm == 60.0
    assert rent_tot_mo == 3700.0
    assert rent_tot_sqm == 74.0
    assert sale_sqm == 12000.0
    assert gross_yield == 6.0
    assert pr_years == 16.7
    assert "Buy" in signal
    assert len(json.loads(poly_json)) == 7

    # Check house stays separate from flat in Cell C (50 rent/m², 12000 sale/m² -> 5.0% yield)
    cell_c_res8, _ = assign_h3_cells(cell_c_lat, cell_c_lon)
    cell_c_house = con.execute(
        """
        SELECT rent_listing_count, sale_listing_count, gross_rental_yield_pct
        FROM gold.krakow_buy_vs_rent_h3
        WHERE h3_resolution = 8 AND h3_cell = ? AND property_type = 'house'
        """,
        [cell_c_res8],
    ).fetchone()
    assert cell_c_house == (5, 5, 5.0)

    # 4. Check Cell B (Podgórze, 3+3 listings) -> Yield = 3.33% -> Rent favors
    cell_b_res8, _ = assign_h3_cells(cell_b_lat, cell_b_lon)
    cell_b_row = con.execute(
        """
        SELECT has_reliable_sample_5, has_min_sample_3, gross_rental_yield_pct, buy_vs_rent_signal
        FROM gold.krakow_buy_vs_rent_h3
        WHERE h3_resolution = 8 AND h3_cell = ? AND property_type = 'flat'
        """,
        [cell_b_res8],
    ).fetchone()
    assert cell_b_row[0] is False
    assert cell_b_row[1] is True
    assert cell_b_row[2] == 3.33
    assert "Rent" in cell_b_row[3]

    # 5. Check gold.krakow_buy_vs_rent_district & gold_area_trends & gold_h3_daily_metrics
    stare_miasto = con.execute(
        """
        SELECT rent_listing_count, sale_listing_count, gross_rental_yield_pct, price_to_rent_years,
               sale_primary_market_share_pct
        FROM gold.krakow_buy_vs_rent_district
        WHERE city = 'Kraków' AND district = 'Stare Miasto' AND property_type = 'flat'
        """
    ).fetchone()
    assert stare_miasto == (5, 5, 6.0, 16.7, 40.0)

    h3_daily_cnt = con.execute(
        """
        SELECT COUNT(*) FROM gold.gold_h3_daily_metrics
        WHERE h3_cell = ? AND snapshot_date = DATE '2026-12-01'
        """,
        [cell_a_res8],
    ).fetchone()[0]
    assert h3_daily_cnt == 2  # rent + sale for flat

    # Verify krakow_benchmark_yield_pct ignores non-Kraków Wieliczka (12% yield).
    krk_bench = con.execute(
        """
        SELECT DISTINCT krakow_benchmark_yield_pct
        FROM gold.krakow_buy_vs_rent_h3
        WHERE h3_resolution = 8 AND property_type = 'flat'
        """
    ).fetchone()[0]
    assert krk_bench == 6.0

    # Verify NULL-district Wieliczka row stays in krakow_buy_vs_rent_district
    wieliczka = con.execute(
        """
        SELECT district, rent_listing_count, sale_listing_count, sale_primary_market_share_pct
        FROM gold.krakow_buy_vs_rent_district
        WHERE city = 'Wieliczka' AND property_type = 'flat'
        """
    ).fetchone()
    assert wieliczka == ("Wieliczka", 5, 6, 100.0)

    # Verify NULL-district Wieliczka listing falls back to coalesced district benchmark
    sw_nocoord = con.execute(
        """
        SELECT benchmark_scope, local_benchmark_price_sqm
        FROM gold.listing_value_opportunities
        WHERE source_listing_id = 'sw_nocoord'
        """
    ).fetchone()
    assert sw_nocoord == ("district", 8000.0)

    # Verify daily and weekly trends count delisted_soon EXACTLY ONCE (no fan-out inflation!)
    area_trend_cnt = con.execute(
        """
        SELECT
            COUNT(*),
            COALESCE(SUM(delisted_listings), 0),
            COALESCE(SUM(price_changed_listings), 0)
        FROM gold.gold_area_trends
        WHERE district = 'Stare Miasto'
          AND mode = 'rent'
          AND property_type = 'flat'
          AND period_grain = 'daily'
        """
    ).fetchone()
    assert area_trend_cnt[0] >= 3
    assert area_trend_cnt[1] == 1
    assert area_trend_cnt[2] == 1

    weekly_delisted = con.execute(
        """
        SELECT COALESCE(SUM(delisted_listings), 0)
        FROM gold.gold_area_trends
        WHERE district = 'Stare Miasto'
          AND mode = 'rent'
          AND property_type = 'flat'
          AND period_grain = 'weekly'
        """
    ).fetchone()[0]
    assert weekly_delisted == 1

    # Solo-district delisting must survive even with 0 active Bronowice listings on delist day
    solo_delisted = con.execute(
        """
        SELECT COALESCE(SUM(delisted_listings), 0)
        FROM gold.gold_area_trends
        WHERE district = 'Bronowice'
          AND mode = 'rent'
          AND property_type = 'flat'
          AND period_grain = 'daily'
        """
    ).fetchone()[0]
    assert solo_delisted == 1

    # Listing flipping flat->house must only be counted ONCE when delisted (in its latest type)
    flip_delisted = con.execute(
        """
        SELECT COALESCE(SUM(delisted_listings), 0)
        FROM gold.gold_area_trends
        WHERE district = 'Zwierzyniec'
          AND mode = 'rent'
          AND period_grain = 'daily'
        """
    ).fetchone()[0]
    assert flip_delisted == 1

    # 6. Check gold.listing_value_opportunities: sa_0 (10,000/m² in 12,000/m² hex with 60/m² rent)
    # -> price_vs_benchmark_pct = -16.7%, estimated_listing_gross_yield_pct = 7.20%
    opp = con.execute(
        """
        SELECT price_per_sqm, local_benchmark_price_sqm, price_vs_benchmark_pct,
               estimated_listing_gross_yield_pct, source_url
        FROM gold.listing_value_opportunities
        WHERE source_listing_id = 'sa_0'
        """
    ).fetchone()
    assert opp is not None
    assert opp[0] == 10000.0
    assert opp[1] == 12000.0
    assert opp[2] == -16.7
    assert opp[3] == 7.2
    assert opp[4] == "https://www.olx.pl/d/oferta/sa_0-ID1.html"

    # Room, commercial, and delisted listings must NOT appear in active listing_value_opportunities
    opp_bad = con.execute(
        """
        SELECT COUNT(*) FROM gold.listing_value_opportunities
        WHERE source_listing_id IN (
            'room_excl', 'comm_excl', 'outlier_excl', 'opole_excl', 'tbs_excl', 'delisted_soon'
        )
        """
    ).fetchone()[0]
    assert opp_bad == 0

    con.close()
