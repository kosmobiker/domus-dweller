from pathlib import Path
from unittest.mock import MagicMock, patch

import duckdb
import pytest
from domus_dweller.sinks.motherduck_bootstrap import bootstrap_motherduck, main


def test_bootstrap_motherduck_executes_expected_sqls() -> None:
    # Given
    mock_con = MagicMock()

    # When
    with (
        patch("duckdb.connect", return_value=mock_con),
        patch("os.getenv", return_value="fake-token"),
    ):
        bootstrap_motherduck(database="test_db")

    # Then
    assert mock_con.execute.called
    calls = [call.args[0] for call in mock_con.execute.call_args_list]

    # Check for bronze schema creation
    assert any("CREATE SCHEMA IF NOT EXISTS bronze" in sql for sql in calls)

    # Check for bronze tables creation
    assert any("CREATE TABLE IF NOT EXISTS bronze.rent_bronze" in sql for sql in calls)
    assert any("CREATE TABLE IF NOT EXISTS bronze.sale_bronze" in sql for sql in calls)
    assert any("CREATE TABLE IF NOT EXISTS bronze.listing_details" in sql for sql in calls)

    # Ensure NO silver or gold
    for sql in calls:
        assert "silver" not in sql.lower()
        assert "gold" not in sql.lower()


def test_main_cli_parses_database_argument() -> None:
    mock_con = MagicMock()
    with (
        patch("duckdb.connect", return_value=mock_con) as mock_connect,
        patch("os.getenv", return_value="fake-token"),
    ):
        main(["--database", "custom_target_db"])

    mock_connect.assert_called_once_with(
        "md:custom_target_db",
        config={"motherduck_token": "fake-token"},
    )


def test_bootstrap_motherduck_auth_error_diagnostics(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch(
            "duckdb.connect",
            side_effect=Exception("PERMISSION_DENIED, RPC 'CREATE_SLT'"),
        ),
        patch("os.getenv", return_value="fake-token"),
        pytest.raises(Exception, match="PERMISSION_DENIED"),
    ):
        bootstrap_motherduck(database="test_db")

    captured = capsys.readouterr()
    assert "MotherDuck authentication failed" in captured.err


def test_bootstrap_local_duckdb_creates_bronze_tables_idempotently(tmp_path: Path) -> None:
    db_path = str(tmp_path / "bootstrap_test.duckdb")

    bootstrap_motherduck(database=db_path, token="local")
    bootstrap_motherduck(database=db_path, token="local")

    con = duckdb.connect(db_path)
    tables = {
        row[0]
        for row in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'bronze'"
        ).fetchall()
    }
    detail_columns = [
        row[1] for row in con.execute("PRAGMA table_info('bronze.listing_details')").fetchall()
    ]
    con.close()

    assert tables == {
        "rent_bronze",
        "sale_bronze",
        "listing_details",
        "coord_h3_index",
        "h3_cell_geometry",
    }
    assert detail_columns == [
        "source",
        "source_listing_id",
        "mode",
        "detail_json",
        "fetched_at",
        "fetch_status",
    ]
