from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import duckdb
import pyarrow as pa
import pytest
from domus_dweller.sinks import olx_files_to_motherduck
from domus_dweller.sinks.motherduck import load_rows_to_motherduck


class _KeepAliveConnection:
    def __init__(self, inner: duckdb.DuckDBPyConnection) -> None:
        self._inner = inner
        self.close_calls = 0
        self.executed_sql: list[str] = []

    def execute(self, sql: str, **kwargs: object) -> duckdb.DuckDBPyConnection:
        self.executed_sql.append(sql)
        return self._inner.execute(sql, **kwargs)

    def close(self) -> None:
        self.close_calls += 1
        return None

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


def _install_in_memory_bronze(monkeypatch) -> _KeepAliveConnection:
    """Point the sink at an in-memory DuckDB with a Bronze rent table."""
    real_connection = duckdb.connect(":memory:")
    connection = _KeepAliveConnection(real_connection)
    monkeypatch.setattr(
        "domus_dweller.sinks.motherduck.duckdb.connect",
        lambda *args, **kwargs: connection,
    )
    connection.execute("CREATE SCHEMA IF NOT EXISTS bronze;")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS bronze.rent_bronze (
            source VARCHAR,
            source_listing_id VARCHAR,
            source_url VARCHAR,
            mode VARCHAR,
            snapshot_date DATE,
            layer VARCHAR,
            ingested_at TIMESTAMP,
            payload_hash VARCHAR,
            raw_json JSON,
            PRIMARY KEY (source, source_listing_id, snapshot_date)
        );
        """
    )

    original_table_cls = pa.Table

    class TableRecorder:
        @staticmethod
        def from_pylist(rows: list[dict[str, object]]) -> pa.Table:
            table = original_table_cls.from_pylist(rows)
            if table.column_names:
                duckdb.register("arrow_table", table, connection=connection._inner)
            return table

    monkeypatch.setattr(pa, "Table", TableRecorder)
    return connection


def test_given_rent_json_when_running_sink_cli_then_brief_bronze_row_is_appended(
    monkeypatch,
    tmp_path: Path,
) -> None:
    # Given
    snapshot = date(2026, 4, 4)
    rents = [
        {
            "source": "olx",
            "source_listing_id": "olx-rent-1",
            "source_url": "https://www.olx.pl/d/oferta/rent-1.html",
            "title": "Studio in Krakow",
            "price_total": 1470,
            "currency": "PLN",
        }
    ]
    rent_file = tmp_path / "olx_rent_all.json"
    rent_file.write_text(json.dumps(rents), encoding="utf-8")

    connection = _install_in_memory_bronze(monkeypatch)

    monkeypatch.setenv("MOTHERDUCK_TOKEN", "fake-token")
    monkeypatch.setattr(
        "sys.argv",
        [
            "olx_files_to_motherduck",
            "--mode",
            "rent",
            "--database",
            "test-db",
            "--date",
            snapshot.isoformat(),
            "--input-rent",
            str(rent_file),
        ],
    )

    # When
    olx_files_to_motherduck.main()

    # Then
    rows = connection.execute(
        "SELECT source, source_listing_id, mode, snapshot_date, layer, payload_hash, raw_json "
        "FROM bronze.rent_bronze;"
    ).fetchall()
    assert len(rows) == 1
    source, listing_id, mode, snapshot_date, layer, payload_hash, raw_json = rows[0]
    assert source == "olx"
    assert listing_id == "olx-rent-1"
    assert mode == "rent"
    assert snapshot_date == snapshot
    assert layer == "bronze"
    assert payload_hash is not None and len(payload_hash) > 0
    assert json.loads(raw_json) == rents[0]

    connection._inner.close()


def test_given_same_snapshot_loaded_twice_when_sinking_then_rows_are_not_duplicated(
    monkeypatch,
) -> None:
    connection = _install_in_memory_bronze(monkeypatch)
    rows = [
        {
            "source": "olx",
            "source_listing_id": "olx-rent-1",
            "source_url": "https://www.olx.pl/d/oferta/rent-1.html",
            "title": "Studio in Krakow",
            "price_total": 1470,
            "currency": "PLN",
        },
        {
            "source": "olx",
            "source_listing_id": "olx-rent-2",
            "source_url": "https://www.olx.pl/d/oferta/rent-2.html",
            "title": "Flat in Krakow",
            "price_total": 2500,
            "currency": "PLN",
        },
    ]

    for _ in range(2):
        load_rows_to_motherduck(
            rows,
            mode="rent",
            database="test-db",
            snapshot_date=date(2026, 4, 4),
            token="local",
        )

    count = connection.execute("SELECT COUNT(*) FROM bronze.rent_bronze").fetchone()[0]
    distinct = connection.execute(
        "SELECT COUNT(DISTINCT source_listing_id) FROM bronze.rent_bronze"
    ).fetchone()[0]
    assert count == 2
    assert distinct == 2
    assert connection.close_calls == 2
    connection._inner.close()


def test_given_multi_day_and_multi_source_snapshots_when_reloading_day1_then_only_target_replaced(
    monkeypatch,
) -> None:
    connection = _install_in_memory_bronze(monkeypatch)
    day1 = date(2026, 4, 4)
    day2 = date(2026, 4, 5)

    day1_olx_initial = [
        {
            "source": "olx",
            "source_listing_id": "olx-rent-1",
            "source_url": "https://www.olx.pl/d/oferta/rent-1.html",
            "title": "Studio in Krakow",
            "price_total": 1470,
        },
        {
            "source": "olx",
            "source_listing_id": "olx-rent-2",
            "source_url": "https://www.olx.pl/d/oferta/rent-2.html",
            "title": "Flat in Krakow",
            "price_total": 2500,
        },
    ]
    day1_other_source = [
        {
            "source": "otodom",
            "source_listing_id": "otodom-rent-1",
            "source_url": "https://www.otodom.pl/pl/oferta/rent-1.html",
            "title": "Other source flat",
            "price_total": 3100,
        }
    ]
    day2_olx = [
        {
            "source": "olx",
            "source_listing_id": "olx-rent-1",
            "source_url": "https://www.olx.pl/d/oferta/rent-1.html",
            "title": "Studio in Krakow Day 2",
            "price_total": 1500,
        }
    ]
    day1_olx_reload = [
        {
            "source": "olx",
            "source_listing_id": "olx-rent-1",
            "source_url": "https://www.olx.pl/d/oferta/rent-1.html",
            "title": "Studio in Krakow Updated",
            "price_total": 1600,
        },
        {
            "source": "olx",
            "source_listing_id": "olx-rent-3",
            "source_url": "https://www.olx.pl/d/oferta/rent-3.html",
            "title": "New Studio in Krakow",
            "price_total": 2800,
        },
    ]

    load_rows_to_motherduck(day1_olx_initial, mode="rent", snapshot_date=day1, token="local")
    load_rows_to_motherduck(day1_other_source, mode="rent", snapshot_date=day1, token="local")
    load_rows_to_motherduck(day2_olx, mode="rent", snapshot_date=day2, token="local")
    load_rows_to_motherduck(day1_olx_reload, mode="rent", snapshot_date=day1, token="local")

    stored = connection.execute(
        "SELECT source, source_listing_id, snapshot_date, raw_json "
        "FROM bronze.rent_bronze "
        "ORDER BY snapshot_date, source, source_listing_id;"
    ).fetchall()

    assert len(stored) == 4
    summary = [
        (src, listing_id, snap, json.loads(raw)["price_total"])
        for src, listing_id, snap, raw in stored
    ]
    assert summary == [
        ("olx", "olx-rent-1", day1, 1600),
        ("olx", "olx-rent-3", day1, 2800),
        ("otodom", "otodom-rent-1", day1, 3100),
        ("olx", "olx-rent-1", day2, 1500),
    ]
    assert connection.close_calls == 4
    connection._inner.close()


def test_given_insert_failure_mid_transaction_when_reloading_then_existing_rows_rolled_back(
    monkeypatch,
) -> None:
    connection = _install_in_memory_bronze(monkeypatch)
    day1 = date(2026, 4, 4)
    day2 = date(2026, 4, 5)

    load_rows_to_motherduck(
        [
            {
                "source": "olx",
                "source_listing_id": "olx-rent-1",
                "source_url": "https://www.olx.pl/d/oferta/rent-1.html",
                "price_total": 1470,
            }
        ],
        mode="rent",
        snapshot_date=day1,
        token="local",
    )
    load_rows_to_motherduck(
        [
            {
                "source": "olx",
                "source_listing_id": "olx-rent-2",
                "source_url": "https://www.olx.pl/d/oferta/rent-2.html",
                "price_total": 2500,
            }
        ],
        mode="rent",
        snapshot_date=day2,
        token="local",
    )

    real_execute = connection.execute

    def _failing_insert_execute(sql: str, **kwargs: object) -> duckdb.DuckDBPyConnection:
        if sql.startswith("INSERT INTO bronze.rent_bronze"):
            connection.executed_sql.append(sql)
            raise RuntimeError("simulated insert failure")
        return real_execute(sql, **kwargs)

    monkeypatch.setattr(connection, "execute", _failing_insert_execute)

    with pytest.raises(RuntimeError, match="simulated insert failure"):
        load_rows_to_motherduck(
            [
                {
                    "source": "olx",
                    "source_listing_id": "olx-rent-99",
                    "source_url": "https://www.olx.pl/d/oferta/rent-99.html",
                    "price_total": 9999,
                }
            ],
            mode="rent",
            snapshot_date=day1,
            token="local",
        )

    rows = connection._inner.execute(
        "SELECT source, source_listing_id, snapshot_date "
        "FROM bronze.rent_bronze "
        "ORDER BY snapshot_date, source_listing_id;"
    ).fetchall()
    assert rows == [
        ("olx", "olx-rent-1", day1),
        ("olx", "olx-rent-2", day2),
    ]
    assert "ROLLBACK" in connection.executed_sql
    assert connection.close_calls == 3
    connection._inner.close()


def test_given_pre_transaction_validation_failure_when_sinking_then_connection_is_closed(
    monkeypatch,
) -> None:
    connection = _install_in_memory_bronze(monkeypatch)
    sample_rows = [
        {
            "source": "olx",
            "source_listing_id": "olx-rent-1",
            "source_url": "https://www.olx.pl/d/oferta/rent-1.html",
        }
    ]

    # 1. Missing target table (CatalogException from PRAGMA table_info)
    with pytest.raises(duckdb.CatalogException):
        load_rows_to_motherduck(
            sample_rows, mode="sale", snapshot_date=date(2026, 4, 4), token="local"
        )
    assert connection.close_calls == 1

    # 2. Target table missing required sink columns
    connection.execute(
        """
        CREATE TABLE bronze.sale_bronze (
            source VARCHAR,
            source_listing_id VARCHAR,
            source_url VARCHAR,
            mode VARCHAR,
            snapshot_date DATE
        );
        """
    )
    with pytest.raises(ValueError, match="missing required sink columns"):
        load_rows_to_motherduck(
            sample_rows, mode="sale", snapshot_date=date(2026, 4, 4), token="local"
        )
    assert connection.close_calls == 2

    # 3. Empty table columns metadata
    monkeypatch.setattr("domus_dweller.sinks.motherduck._table_columns", lambda *_: [])
    with pytest.raises(ValueError, match="no columns or does not exist"):
        load_rows_to_motherduck(
            sample_rows, mode="rent", snapshot_date=date(2026, 4, 4), token="local"
        )
    assert connection.close_calls == 3

    # 4. No overlapping columns between table and normalized rows
    monkeypatch.setattr(
        "domus_dweller.sinks.motherduck._table_columns", lambda *_: ["unrelated_column"]
    )
    monkeypatch.setattr("domus_dweller.sinks.motherduck.REQUIRED_SINK_COLUMNS", ())
    with pytest.raises(ValueError, match="No overlapping columns"):
        load_rows_to_motherduck(
            sample_rows, mode="rent", snapshot_date=date(2026, 4, 4), token="local"
        )
    assert connection.close_calls == 4

    connection._inner.close()


def test_given_local_duckdb_file_when_reloading_day_without_mocks_then_idempotent(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "local.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA bronze;")
    con.execute(
        """
        CREATE TABLE bronze.rent_bronze (
            source VARCHAR,
            source_listing_id VARCHAR,
            source_url VARCHAR,
            mode VARCHAR,
            snapshot_date DATE,
            layer VARCHAR,
            ingested_at TIMESTAMP,
            payload_hash VARCHAR,
            raw_json JSON,
            PRIMARY KEY (source, source_listing_id, snapshot_date)
        );
        """
    )
    con.close()

    day1 = date(2026, 4, 4)
    day2 = date(2026, 4, 5)
    row_day1 = [
        {
            "source": "olx",
            "source_listing_id": "olx-1",
            "source_url": "https://www.olx.pl/d/oferta/1.html",
            "price_total": 1000,
        }
    ]
    row_day2 = [
        {
            "source": "olx",
            "source_listing_id": "olx-1",
            "source_url": "https://www.olx.pl/d/oferta/1.html",
            "price_total": 1100,
        }
    ]
    row_day1_reload = [
        {
            "source": "olx",
            "source_listing_id": "olx-1",
            "source_url": "https://www.olx.pl/d/oferta/1.html",
            "price_total": 1200,
        }
    ]

    assert (
        load_rows_to_motherduck(
            row_day1, mode="rent", database=str(db_path), snapshot_date=day1, token="local"
        )
        == 1
    )
    assert (
        load_rows_to_motherduck(
            row_day2, mode="rent", database=str(db_path), snapshot_date=day2, token="local"
        )
        == 1
    )
    assert (
        load_rows_to_motherduck(
            row_day1_reload, mode="rent", database=str(db_path), snapshot_date=day1, token="local"
        )
        == 1
    )

    verify_con = duckdb.connect(str(db_path))
    rows = verify_con.execute(
        "SELECT snapshot_date, raw_json FROM bronze.rent_bronze ORDER BY snapshot_date;"
    ).fetchall()
    verify_con.close()

    assert [(snap, json.loads(raw)["price_total"]) for snap, raw in rows] == [
        (day1, 1200),
        (day2, 1100),
    ]


@pytest.mark.parametrize(
    ("error_message", "expect_auth_diag"),
    [
        ("PERMISSION_DENIED, RPC 'CREATE_SLT'", True),
        ("PERMISSION_DENIED", True),
        ("RPC 'CREATE_SLT' failed", True),
        ("Network timeout while connecting", False),
    ],
)
def test_load_rows_to_motherduck_auth_error_diagnostics(
    monkeypatch,
    capsys,
    error_message: str,
    expect_auth_diag: bool,
) -> None:
    def _mock_connect(*args, **kwargs):
        raise RuntimeError(error_message)

    monkeypatch.setattr("domus_dweller.sinks.motherduck.duckdb.connect", _mock_connect)

    with pytest.raises(RuntimeError, match=error_message):
        load_rows_to_motherduck(
            [{"source": "olx", "source_listing_id": "1", "source_url": "http://x"}],
            mode="rent",
            token="expired_token",
        )

    captured = capsys.readouterr()
    if expect_auth_diag:
        assert "MotherDuck authentication failed" in captured.err
    else:
        assert "MotherDuck authentication failed" not in captured.err


def test_load_rows_to_motherduck_overrides_stale_date_keeps_richest_and_utf8(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "sink_hygiene.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA bronze;")
    con.execute(
        """
        CREATE TABLE bronze.rent_bronze (
            source VARCHAR,
            source_listing_id VARCHAR,
            source_url VARCHAR,
            mode VARCHAR,
            snapshot_date DATE,
            layer VARCHAR,
            ingested_at TIMESTAMP,
            payload_hash VARCHAR,
            raw_json JSON,
            PRIMARY KEY (source, source_listing_id, snapshot_date)
        );
        """
    )
    con.close()

    rows = [
        {
            "source": "olx",
            "source_listing_id": "olx-utf8",
            "source_url": "https://www.olx.pl/d/oferta/1.html",
            "snapshot_date": "1999-01-01",
            "title": "Łódka w Krakowie, Podgórze",
            "price_total": 2500.0,
            "area_sqm": 50.0,
            "district": "Podgórze",
            "seller_segment": "private",
        },
        {
            "source": "olx",
            "source_listing_id": "olx-utf8",
            "source_url": "https://www.olx.pl/d/oferta/1.html",
            "snapshot_date": "1999-01-01",
            "title": "Sparser duplicate",
            "price_total": 2500.0,
            "seller_segment": "unknown",
        },
    ]
    inserted = load_rows_to_motherduck(
        rows,
        mode="rent",
        database=str(db_path),
        snapshot_date=date(2026, 12, 20),
        token="local",
    )
    assert inserted == 1

    verify_con = duckdb.connect(str(db_path))
    stored = verify_con.execute(
        "SELECT snapshot_date, CAST(raw_json AS VARCHAR) FROM bronze.rent_bronze"
    ).fetchall()
    verify_con.close()

    assert len(stored) == 1
    assert stored[0][0] == date(2026, 12, 20)
    assert "Podgórze" in stored[0][1]
    assert json.loads(stored[0][1])["district"] == "Podgórze"
