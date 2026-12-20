from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

import duckdb
import pytest
from domus_dweller.sinks.cleanup_duplicates import cleanup_bronze_duplicates, main


def _create_live_like_bronze_tables(db_path: Path) -> None:
    """Create Bronze tables mimicking live MotherDuck `my_db` schema."""
    con = duckdb.connect(str(db_path))
    try:
        con.execute("CREATE SCHEMA IF NOT EXISTS bronze;")
        con.execute(
            """
            CREATE TABLE bronze.rent_bronze (
                source VARCHAR,
                source_listing_id VARCHAR,
                source_url VARCHAR,
                mode VARCHAR,
                snapshot_date DATE,
                layer VARCHAR,
                ingested_at TIMESTAMP WITH TIME ZONE,
                payload_hash VARCHAR,
                raw_json VARCHAR,
                title VARCHAR,
                price_total DOUBLE,
                district VARCHAR,
                city VARCHAR,
                property_type VARCHAR
            );
            """
        )
        con.execute(
            """
            CREATE TABLE bronze.sale_bronze (
                source VARCHAR,
                source_listing_id VARCHAR,
                source_url VARCHAR,
                mode VARCHAR,
                snapshot_date DATE,
                layer VARCHAR,
                ingested_at TIMESTAMP WITH TIME ZONE,
                payload_hash VARCHAR,
                raw_json JSON,
                title VARCHAR,
                price_total DOUBLE,
                district VARCHAR,
                city VARCHAR
            );
            """
        )
    finally:
        con.close()


def _create_bootstrap_like_bronze_tables(db_path: Path) -> None:
    """Create Bronze tables with standard bootstrap columns without PK (legacy state)."""
    con = duckdb.connect(str(db_path))
    try:
        con.execute("CREATE SCHEMA IF NOT EXISTS bronze;")
        for mode in ("rent", "sale"):
            con.execute(
                f"""
                CREATE TABLE bronze.{mode}_bronze (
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
                """
            )
    finally:
        con.close()


def test_cleanup_live_schema_keeps_richest_over_newer_ingested_at_and_preserves_clean_days(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "live_like.duckdb"
    _create_live_like_bronze_tables(db_path)

    # Even if MOTHERDUCK_TOKEN is set, `.duckdb` path must connect locally.
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "should-not-hit-motherduck")

    rich_payload = json.dumps(
        {
            "title": "Mieszkanie bogate",
            "price_total": 3100,
            "area_sqm": 52.0,
            "rooms": 2,
            "floor": "3",
            "district": "Krowodrza",
            "latitude": 50.075,
            "rent_additional": 650,
            "building_type": "Blok",
        }
    )
    sparse_payload = json.dumps(
        {
            "title": "Mieszkanie uboższe",
            "price_total": 3100,
            "area_sqm": None,
            "rooms": None,
            "district": "Krowodrza",
            "city": "Kraków",
            "seller_name": "Biuro",
        }
    )

    con = duckdb.connect(str(db_path))
    try:
        rent_cols_before = [
            row[1] for row in con.execute("PRAGMA table_info('bronze.rent_bronze')").fetchall()
        ]
        # Clean day before (2026-04-03)
        con.execute(
            """
            INSERT INTO bronze.rent_bronze VALUES
            (
                'olx', 'r-clean-1', 'https://olx.pl/1', 'rent', DATE '2026-04-03', 'bronze',
                TIMESTAMPTZ '2026-04-03 08:00:00+00', 'hash-clean-1', ?,
                'Clean day 1', 2500.0, 'Podgórze', 'Kraków', 'flat'
            )
            """,
            [json.dumps({"price_total": 2500, "area_sqm": 40})],
        )
        # Duplicate day (2026-04-04):
        # - 'r-dup': older row is richer (score 8), newer row has higher ts & hash (score 2)
        # - 'r-dup' from source 'otodom' on same day (different source, NOT a duplicate)
        # - 'r-single-on-dup-day': unique listing on the same duplicate day (must be kept)
        con.execute(
            """
            INSERT INTO bronze.rent_bronze VALUES
            (
                'olx', 'r-dup', 'https://olx.pl/dup-rich', 'rent', DATE '2026-04-04', 'bronze',
                TIMESTAMPTZ '2026-04-04 07:00:00+00', 'aaa', ?,
                'Rich title', 3100.0, 'Krowodrza', 'Kraków', 'flat'
            ),
            (
                'olx', 'r-dup', 'https://olx.pl/dup-sparse', 'rent', DATE '2026-04-04', 'bronze',
                TIMESTAMPTZ '2026-04-04 19:00:00+00', 'zzz', ?,
                'Sparse title', 3100.0, 'Krowodrza', 'Kraków', 'flat'
            ),
            (
                'otodom', 'r-dup', 'https://otodom.pl/dup', 'rent', DATE '2026-04-04', 'bronze',
                TIMESTAMPTZ '2026-04-04 10:00:00+00', 'oto-1', ?,
                'Otodom listing', 3200.0, 'Bronowice', 'Kraków', 'flat'
            ),
            (
                'olx', 'r-single-on-dup-day', 'https://olx.pl/single', 'rent', DATE '2026-04-04',
                'bronze', TIMESTAMPTZ '2026-04-04 11:00:00+00', 'single-1', ?,
                'Single on dup day', 2900.0, 'Dębniki', 'Kraków', 'flat'
            )
            """,
            [
                rich_payload,
                sparse_payload,
                json.dumps({"price_total": 3200}),
                json.dumps({"price_total": 2900}),
            ],
        )
        # Clean day after (2026-04-05)
        con.execute(
            """
            INSERT INTO bronze.rent_bronze VALUES
            (
                'olx', 'r-clean-2', 'https://olx.pl/2', 'rent', DATE '2026-04-05', 'bronze',
                TIMESTAMPTZ '2026-04-05 09:00:00+00', 'hash-clean-2', ?,
                'Clean day 3', 2700.0, 'Czyżyny', 'Kraków', 'flat'
            )
            """,
            [json.dumps({"price_total": 2700})],
        )

        # Sale table: 1 duplicate day (2026-07-26) with JSON column + extra columns
        con.execute(
            """
            INSERT INTO bronze.sale_bronze VALUES
            (
                'olx', 's-clean', 'https://olx.pl/s0', 'sale', DATE '2026-07-25', 'bronze',
                TIMESTAMPTZ '2026-07-25 10:00:00+00', 's-h0', ?::JSON,
                'Clean sale', 650000.0, 'Stare Miasto', 'Kraków'
            ),
            (
                'olx', 's-dup', 'https://olx.pl/s1-sparse', 'sale', DATE '2026-07-26', 'bronze',
                TIMESTAMPTZ '2026-07-26 18:00:00+00', 's-zzz', ?::JSON,
                'Sparse sale', 700000.0, NULL, 'Kraków'
            ),
            (
                'olx', 's-dup', 'https://olx.pl/s1-rich', 'sale', DATE '2026-07-26', 'bronze',
                TIMESTAMPTZ '2026-07-26 06:00:00+00', 's-aaa', ?::JSON,
                'Rich sale', 700000.0, 'Zwierzyniec', 'Kraków'
            )
            """,
            [
                json.dumps({"price_total": 650000}),
                json.dumps({"price_total": 700000}),
                json.dumps(
                    {
                        "price_total": 700000,
                        "area_sqm": 65.0,
                        "rooms": 3,
                        "district": "Zwierzyniec",
                        "latitude": 50.06,
                    }
                ),
            ],
        )
    finally:
        con.close()

    summary = cleanup_bronze_duplicates(database=str(db_path))

    assert summary["rent"] == {
        "duplicate_days": 1,
        "rows_before": 6,
        "duplicate_rows_to_remove": 1,
        "rows_removed": 1,
        "rows_after": 5,
    }
    assert summary["sale"] == {
        "duplicate_days": 1,
        "rows_before": 3,
        "duplicate_rows_to_remove": 1,
        "rows_removed": 1,
        "rows_after": 2,
    }

    con = duckdb.connect(str(db_path))
    try:
        rent_cols_after = [
            row[1] for row in con.execute("PRAGMA table_info('bronze.rent_bronze')").fetchall()
        ]
        assert rent_cols_after == rent_cols_before

        rent_rows = con.execute(
            """
            SELECT source, source_listing_id, snapshot_date, payload_hash, title,
                   price_total, district, city, property_type
            FROM bronze.rent_bronze
            ORDER BY snapshot_date, source, source_listing_id
            """
        ).fetchall()
        assert rent_rows == [
            (
                "olx",
                "r-clean-1",
                date(2026, 4, 3),
                "hash-clean-1",
                "Clean day 1",
                2500.0,
                "Podgórze",
                "Kraków",
                "flat",
            ),
            (
                "olx",
                "r-dup",
                date(2026, 4, 4),
                "aaa",
                "Rich title",
                3100.0,
                "Krowodrza",
                "Kraków",
                "flat",
            ),
            (
                "olx",
                "r-single-on-dup-day",
                date(2026, 4, 4),
                "single-1",
                "Single on dup day",
                2900.0,
                "Dębniki",
                "Kraków",
                "flat",
            ),
            (
                "otodom",
                "r-dup",
                date(2026, 4, 4),
                "oto-1",
                "Otodom listing",
                3200.0,
                "Bronowice",
                "Kraków",
                "flat",
            ),
            (
                "olx",
                "r-clean-2",
                date(2026, 4, 5),
                "hash-clean-2",
                "Clean day 3",
                2700.0,
                "Czyżyny",
                "Kraków",
                "flat",
            ),
        ]

        sale_rows = con.execute(
            """
            SELECT source_listing_id, snapshot_date, payload_hash, title, district
            FROM bronze.sale_bronze
            ORDER BY snapshot_date, source_listing_id
            """
        ).fetchall()
        assert sale_rows == [
            ("s-clean", date(2026, 7, 25), "s-h0", "Clean sale", "Stare Miasto"),
            ("s-dup", date(2026, 7, 26), "s-aaa", "Rich sale", "Zwierzyniec"),
        ]
    finally:
        con.close()


def test_cleanup_bootstrap_schema_tiebreakers_and_idempotent_rerun(tmp_path: Path) -> None:
    db_path = tmp_path / "bootstrap_tiebreak.duckdb"
    _create_bootstrap_like_bronze_tables(db_path)

    equal_payload_a = json.dumps({"price_total": 2000, "area_sqm": 40.0})
    equal_payload_b = json.dumps({"price_total": 2100, "area_sqm": 42.0})

    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            """
            INSERT INTO bronze.rent_bronze VALUES
            -- 1. Equal richness, ingested_at DESC wins (with NULL ingested_at losing)
            (
                'olx', 'tie-ts', 'https://olx.pl/ts-null', 'rent', DATE '2026-04-06', 'bronze',
                NULL, 'hash-9', ?::JSON
            ),
            (
                'olx', 'tie-ts', 'https://olx.pl/ts-old', 'rent', DATE '2026-04-06', 'bronze',
                TIMESTAMP '2026-04-06 08:00:00', 'hash-8', ?::JSON
            ),
            (
                'olx', 'tie-ts', 'https://olx.pl/ts-new', 'rent', DATE '2026-04-06', 'bronze',
                TIMESTAMP '2026-04-06 14:00:00', 'hash-1', ?::JSON
            ),
            -- 2. Equal richness & equal ingested_at: payload_hash DESC NULLS LAST wins
            (
                'olx', 'tie-hash', 'https://olx.pl/h-null', 'rent', DATE '2026-04-06', 'bronze',
                TIMESTAMP '2026-04-06 10:00:00', NULL, ?::JSON
            ),
            (
                'olx', 'tie-hash', 'https://olx.pl/h-a', 'rent', DATE '2026-04-06', 'bronze',
                TIMESTAMP '2026-04-06 10:00:00', 'hash-a', ?::JSON
            ),
            (
                'olx', 'tie-hash', 'https://olx.pl/h-b', 'rent', DATE '2026-04-06', 'bronze',
                TIMESTAMP '2026-04-06 10:00:00', 'hash-b', ?::JSON
            ),
            -- 3. Exact identical duplicates collapse to 1
            (
                'olx', 'exact-dup', 'https://olx.pl/exact', 'rent', DATE '2026-04-06', 'bronze',
                TIMESTAMP '2026-04-06 10:00:00', 'hash-same', ?::JSON
            ),
            (
                'olx', 'exact-dup', 'https://olx.pl/exact', 'rent', DATE '2026-04-06', 'bronze',
                TIMESTAMP '2026-04-06 10:00:00', 'hash-same', ?::JSON
            )
            """,
            [
                equal_payload_a,
                equal_payload_a,
                equal_payload_b,
                equal_payload_a,
                equal_payload_a,
                equal_payload_b,
                equal_payload_a,
                equal_payload_a,
            ],
        )
    finally:
        con.close()

    first_run = cleanup_bronze_duplicates(
        database=str(db_path), modes=("rent", "sale"), token="local"
    )
    assert first_run["rent"] == {
        "duplicate_days": 1,
        "rows_before": 8,
        "duplicate_rows_to_remove": 5,
        "rows_removed": 5,
        "rows_after": 3,
    }
    assert first_run["sale"] == {
        "duplicate_days": 0,
        "rows_before": 0,
        "duplicate_rows_to_remove": 0,
        "rows_removed": 0,
        "rows_after": 0,
    }

    con = duckdb.connect(str(db_path))
    try:
        winners = con.execute(
            """
            SELECT source_listing_id, source_url, payload_hash
            FROM bronze.rent_bronze
            ORDER BY source_listing_id
            """
        ).fetchall()
    finally:
        con.close()

    assert winners == [
        ("exact-dup", "https://olx.pl/exact", "hash-same"),
        ("tie-hash", "https://olx.pl/h-b", "hash-b"),
        ("tie-ts", "https://olx.pl/ts-new", "hash-1"),
    ]

    # Re-running cleanup a second time must be a no-op (0 removed)
    second_run = cleanup_bronze_duplicates(
        database=str(db_path), modes=("rent", "sale"), token="local"
    )
    assert second_run["rent"] == {
        "duplicate_days": 0,
        "rows_before": 3,
        "duplicate_rows_to_remove": 0,
        "rows_removed": 0,
        "rows_after": 3,
    }


def test_cleanup_dry_run_and_cli_flags(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "cli_test.duckdb"
    _create_live_like_bronze_tables(db_path)

    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            """
            INSERT INTO bronze.rent_bronze VALUES
            (
                'olx', 'r-1', 'https://olx.pl/r1', 'rent', DATE '2026-09-19', 'bronze',
                TIMESTAMPTZ '2026-09-19 08:00:00+00', 'h1', ?, 'R1', 2000, 'Krowodrza',
                'Kraków', 'flat'
            ),
            (
                'olx', 'r-1', 'https://olx.pl/r1', 'rent', DATE '2026-09-19', 'bronze',
                TIMESTAMPTZ '2026-09-19 09:00:00+00', 'h2', ?, 'R1', 2000, 'Krowodrza',
                'Kraków', 'flat'
            )
            """,
            [
                json.dumps({"price_total": 2000, "area_sqm": 40}),
                json.dumps({"price_total": 2000}),
            ],
        )
        con.execute(
            """
            INSERT INTO bronze.sale_bronze VALUES
            (
                'olx', 's-1', 'https://olx.pl/s1', 'sale', DATE '2026-09-19', 'bronze',
                TIMESTAMPTZ '2026-09-19 08:00:00+00', 'sh1', ?::JSON, 'S1', 500000,
                'Podgórze', 'Kraków'
            ),
            (
                'olx', 's-1', 'https://olx.pl/s1', 'sale', DATE '2026-09-19', 'bronze',
                TIMESTAMPTZ '2026-09-19 09:00:00+00', 'sh2', ?::JSON, 'S1', 500000,
                'Podgórze', 'Kraków'
            )
            """,
            [
                json.dumps({"price_total": 500000, "area_sqm": 55}),
                json.dumps({"price_total": 500000}),
            ],
        )
    finally:
        con.close()

    # 1. --dry-run reports exact counts without modifying rows
    main(["--database", str(db_path), "--mode", "both", "--dry-run"])
    out = capsys.readouterr().out
    assert "dry-run" in out
    assert "duplicate_days=1" in out
    assert "rows_before=2" in out
    assert "duplicate_rows_to_remove=1" in out
    assert "rows_removed=0" in out

    con = duckdb.connect(str(db_path))
    try:
        assert con.execute("SELECT COUNT(*) FROM bronze.rent_bronze").fetchone()[0] == 2
        assert con.execute("SELECT COUNT(*) FROM bronze.sale_bronze").fetchone()[0] == 2
    finally:
        con.close()

    # 2. --mode rent via $MD_DATABASE default cleans only rent, leaving sale untouched
    monkeypatch.setenv("MD_DATABASE", str(db_path))
    main(["--mode", "rent"])
    con = duckdb.connect(str(db_path))
    try:
        assert con.execute("SELECT COUNT(*) FROM bronze.rent_bronze").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM bronze.sale_bronze").fetchone()[0] == 2
    finally:
        con.close()

    # 3. CLI falls back to `my_db` when $MD_DATABASE is unset
    monkeypatch.delenv("MD_DATABASE", raising=False)
    with patch(
        "domus_dweller.sinks.cleanup_duplicates.cleanup_bronze_duplicates",
        return_value={},
    ) as mock_cleanup:
        main(["--dry-run"])
    mock_cleanup.assert_called_once_with(
        database="my_db",
        modes=("rent", "sale"),
        dry_run=True,
    )


class _FailingConnectionProxy:
    """Delegate all DuckDB operations except matching failing SQL, to test ROLLBACK."""

    def __init__(self, inner: duckdb.DuckDBPyConnection, fail_prefix: str) -> None:
        self._inner = inner
        self._fail_prefix = fail_prefix
        self.executed_sql: list[str] = []
        self.close_calls = 0

    def execute(self, sql: str, **kwargs: object) -> duckdb.DuckDBPyConnection:
        self.executed_sql.append(sql)
        if sql.lstrip().startswith(self._fail_prefix):
            raise RuntimeError("simulated mid-transaction failure")
        return self._inner.execute(sql, **kwargs)

    def close(self) -> None:
        self.close_calls += 1
        self._inner.close()


def test_cleanup_rollback_preserves_original_rows_if_insert_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "rollback_test.duckdb"
    _create_live_like_bronze_tables(db_path)

    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            """
            INSERT INTO bronze.rent_bronze VALUES
            (
                'olx', 'dup-1', 'https://olx.pl/1', 'rent', DATE '2026-04-04', 'bronze',
                TIMESTAMPTZ '2026-04-04 08:00:00+00', 'h1', ?, 'T1', 2000, 'Krowodrza',
                'Kraków', 'flat'
            ),
            (
                'olx', 'dup-1', 'https://olx.pl/1', 'rent', DATE '2026-04-04', 'bronze',
                TIMESTAMPTZ '2026-04-04 12:00:00+00', 'h2', ?, 'T1', 2000, 'Krowodrza',
                'Kraków', 'flat'
            ),
            (
                'olx', 'clean-1', 'https://olx.pl/2', 'rent', DATE '2026-04-05', 'bronze',
                TIMESTAMPTZ '2026-04-05 10:00:00+00', 'h3', ?, 'T2', 2500, 'Podgórze',
                'Kraków', 'flat'
            )
            """,
            [
                json.dumps({"price_total": 2000, "area_sqm": 45}),
                json.dumps({"price_total": 2000}),
                json.dumps({"price_total": 2500}),
            ],
        )
    finally:
        con.close()

    real_con = duckdb.connect(str(db_path))
    wrapped_con = _FailingConnectionProxy(real_con, "INSERT INTO bronze.rent_bronze")

    with monkeypatch.context() as ctx:
        ctx.setattr(
            "domus_dweller.sinks.cleanup_duplicates.duckdb.connect",
            lambda *args, **kwargs: wrapped_con,
        )
        with pytest.raises(RuntimeError, match="simulated mid-transaction failure"):
            cleanup_bronze_duplicates(database=str(db_path), modes=("rent",), token="local")

    assert "BEGIN TRANSACTION" in wrapped_con.executed_sql
    assert "ROLLBACK" in wrapped_con.executed_sql
    assert "COMMIT" not in wrapped_con.executed_sql
    assert wrapped_con.close_calls == 1

    verify_con = duckdb.connect(str(db_path))
    try:
        rows = verify_con.execute(
            """
            SELECT source_listing_id, snapshot_date, payload_hash
            FROM bronze.rent_bronze
            ORDER BY snapshot_date, source_listing_id, payload_hash
            """
        ).fetchall()
    finally:
        verify_con.close()

    assert rows == [
        ("dup-1", date(2026, 4, 4), "h1"),
        ("dup-1", date(2026, 4, 4), "h2"),
        ("clean-1", date(2026, 4, 5), "h3"),
    ]


def test_cleanup_rollback_on_winner_count_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "winner_mismatch.duckdb"
    _create_bootstrap_like_bronze_tables(db_path)

    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            """
            INSERT INTO bronze.rent_bronze VALUES
            (
                'olx', 'dup-1', 'https://olx.pl/1', 'rent', DATE '2026-04-04', 'bronze',
                TIMESTAMP '2026-04-04 08:00:00', 'h1', '{}'::JSON
            ),
            (
                'olx', 'dup-1', 'https://olx.pl/1', 'rent', DATE '2026-04-04', 'bronze',
                TIMESTAMP '2026-04-04 09:00:00', 'h2', '{}'::JSON
            )
            """
        )
    finally:
        con.close()

    real_con = duckdb.connect(str(db_path))

    class _BadCountProxy(_FailingConnectionProxy):
        def execute(self, sql: str, **kwargs: object) -> duckdb.DuckDBPyConnection:
            self.executed_sql.append(sql)
            if sql.startswith("SELECT COUNT(*) FROM _dedup_winners_rent"):
                return self._inner.execute("SELECT 999")
            return self._inner.execute(sql, **kwargs)

    wrapped_con = _BadCountProxy(real_con, "never")
    with monkeypatch.context() as ctx:
        ctx.setattr(
            "domus_dweller.sinks.cleanup_duplicates.duckdb.connect",
            lambda *args, **kwargs: wrapped_con,
        )
        with pytest.raises(RuntimeError, match="Dedup winner count mismatch"):
            cleanup_bronze_duplicates(database=str(db_path), modes=("rent",), token="local")

    assert "ROLLBACK" in wrapped_con.executed_sql
    assert not any(sql.startswith("DELETE FROM") for sql in wrapped_con.executed_sql)
    assert wrapped_con.close_calls == 1


def test_cleanup_malformed_raw_json_and_connection_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "malformed_json.duckdb"
    _create_live_like_bronze_tables(db_path)

    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            """
            INSERT INTO bronze.rent_bronze VALUES
            (
                'olx', 'bad-json', 'https://olx.pl/bad', 'rent', DATE '2026-07-21', 'bronze',
                TIMESTAMPTZ '2026-07-21 15:00:00+00', 'z-bad', 'not-valid-json',
                'Bad', 2000, NULL, 'Kraków', 'flat'
            ),
            (
                'olx', 'bad-json', 'https://olx.pl/good', 'rent', DATE '2026-07-21', 'bronze',
                TIMESTAMPTZ '2026-07-21 08:00:00+00', 'a-good', ?,
                'Good', 2000, 'Bronowice', 'Kraków', 'flat'
            )
            """,
            [json.dumps({"price_total": 2000, "district": "Bronowice"})],
        )
    finally:
        con.close()

    summary = cleanup_bronze_duplicates(database=str(db_path), modes=("rent",), token="local")
    assert summary["rent"]["rows_removed"] == 1

    con = duckdb.connect(str(db_path))
    try:
        winner_hash = con.execute(
            "SELECT payload_hash FROM bronze.rent_bronze WHERE source_listing_id = 'bad-json'"
        ).fetchone()[0]
        assert winner_hash == "a-good"
    finally:
        con.close()

    # MotherDuck connection string construction + auth error diagnostics
    connect_calls: list[tuple[str, dict[str, str] | None]] = []

    def _failing_md_connect(
        target: str,
        *,
        config: dict[str, str] | None = None,
    ) -> duckdb.DuckDBPyConnection:
        connect_calls.append((target, config))
        raise RuntimeError("PERMISSION_DENIED, RPC 'CREATE_SLT'")

    with monkeypatch.context() as ctx:
        ctx.setattr(
            "domus_dweller.sinks.cleanup_duplicates.duckdb.connect",
            _failing_md_connect,
        )
        ctx.setenv("MOTHERDUCK_TOKEN", "md-secret-token")
        with pytest.raises(RuntimeError, match="PERMISSION_DENIED"):
            cleanup_bronze_duplicates(database="nonexistent_prod_db")

    assert connect_calls == [
        ("md:nonexistent_prod_db", {"motherduck_token": "md-secret-token"})
    ]
    assert "MotherDuck authentication failed" in capsys.readouterr().err

    with pytest.raises(ValueError, match="rent.*sale"):
        cleanup_bronze_duplicates(database=str(db_path), modes=("commercial",), token="local")

    # Missing table closes connection cleanly in finally
    empty_db = tmp_path / "empty.duckdb"
    real_empty = duckdb.connect(str(empty_db))
    proxy_empty = _FailingConnectionProxy(real_empty, "never")
    with monkeypatch.context() as ctx:
        ctx.setattr(
            "domus_dweller.sinks.cleanup_duplicates.duckdb.connect",
            lambda *args, **kwargs: proxy_empty,
        )
        with pytest.raises(duckdb.CatalogException):
            cleanup_bronze_duplicates(database=str(empty_db), modes=("rent",), token="local")
    assert proxy_empty.close_calls == 1
