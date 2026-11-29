from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import duckdb
from dotenv import load_dotenv

VALID_MODES = ("rent", "sale")
REQUIRED_DEDUP_COLUMNS = (
    "source",
    "source_listing_id",
    "snapshot_date",
    "ingested_at",
    "payload_hash",
    "raw_json",
)
RICHNESS_FIELDS = (
    "price_total",
    "area_sqm",
    "rooms",
    "floor",
    "district",
    "latitude",
    "rent_additional",
    "building_type",
)


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _table_columns(con: duckdb.DuckDBPyConnection, table_name: str) -> list[str]:
    pragma_table_name = table_name.replace("'", "''")
    rows = con.execute(f"PRAGMA table_info('{pragma_table_name}')").fetchall()
    return [str(row[1]) for row in rows]


def _richness_score_sql() -> str:
    terms = [
        f"CASE WHEN TRY_CAST(raw_json AS JSON)->>'{field}' IS NOT NULL THEN 1 ELSE 0 END"
        for field in RICHNESS_FIELDS
    ]
    return "(\n            " + " +\n            ".join(terms) + "\n        )"


def _connect_duckdb(*, database: str, token: str | None) -> duckdb.DuckDBPyConnection:
    load_dotenv()
    resolved_token = token or os.getenv("MOTHERDUCK_TOKEN")
    is_local = (
        not resolved_token
        or resolved_token.lower() == "local"
        or database.endswith((".duckdb", ".db"))
        or Path(database).exists()
    )
    if is_local:
        return duckdb.connect(database)

    try:
        return duckdb.connect(f"md:{database}?token={resolved_token}")
    except Exception as exc:
        err_msg = str(exc)
        if "PERMISSION_DENIED" in err_msg or "CREATE_SLT" in err_msg:
            print(
                "\n[ERROR] MotherDuck authentication failed "
                "(PERMISSION_DENIED, RPC 'CREATE_SLT').\n"
                "The MOTHERDUCK_TOKEN is missing, revoked, deleted, or expired.\n"
                "Please verify your token in the MotherDuck Web Console "
                "(Settings -> Access Tokens)\n"
                "and update the MOTHERDUCK_TOKEN environment variable / GitHub secret.\n",
                file=sys.stderr,
            )
        raise


def _cleanup_mode(
    con: duckdb.DuckDBPyConnection,
    *,
    mode: str,
    dry_run: bool,
) -> dict[str, int]:
    table_name = f"bronze.{mode}_bronze"
    columns = _table_columns(con, table_name)
    if not columns:
        raise ValueError(f"Bronze table has no columns or does not exist: {table_name}")

    missing_columns = [col for col in REQUIRED_DEDUP_COLUMNS if col not in columns]
    if missing_columns:
        raise ValueError(
            f"Bronze table `{table_name}` is missing required columns: "
            + ", ".join(sorted(missing_columns))
        )

    all_cols = ", ".join(_quote_identifier(col) for col in columns)
    rows_before_row = con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()
    rows_before = int(rows_before_row[0]) if rows_before_row is not None else 0

    duplicate_day_rows = con.execute(
        f"""
        SELECT
            snapshot_date,
            COUNT(*) AS total_rows,
            COUNT(DISTINCT (source, source_listing_id)) AS unique_rows
        FROM {table_name}
        GROUP BY snapshot_date
        HAVING COUNT(*) > COUNT(DISTINCT (source, source_listing_id))
        ORDER BY snapshot_date
        """
    ).fetchall()

    duplicate_days = len(duplicate_day_rows)
    affected_dates = [row[0] for row in duplicate_day_rows]
    if any(day is None for day in affected_dates):
        raise ValueError(f"Found duplicate rows with NULL snapshot_date in {table_name}")

    expected_winners = sum(int(row[2]) for row in duplicate_day_rows)
    duplicate_rows_to_remove = sum(int(row[1]) - int(row[2]) for row in duplicate_day_rows)

    if dry_run or duplicate_days == 0:
        return {
            "duplicate_days": duplicate_days,
            "rows_before": rows_before,
            "duplicate_rows_to_remove": duplicate_rows_to_remove,
            "rows_removed": 0,
            "rows_after": rows_before,
        }

    temp_table = f"_dedup_winners_{mode}"
    date_placeholders = ", ".join("?" for _ in affected_dates)
    richness_sql = _richness_score_sql()

    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(
            f"CREATE OR REPLACE TEMP TABLE {temp_table} AS "
            f"SELECT {all_cols} "
            f"FROM {table_name} "
            f"WHERE snapshot_date IN ({date_placeholders}) "
            "QUALIFY ROW_NUMBER() OVER ("
            "PARTITION BY source, source_listing_id, snapshot_date "
            f"ORDER BY {richness_sql} DESC, "
            "ingested_at DESC NULLS LAST, "
            "payload_hash DESC NULLS LAST"
            ") = 1",
            parameters=affected_dates,
        )

        winner_count_row = con.execute(f"SELECT COUNT(*) FROM {temp_table}").fetchone()
        winner_count = int(winner_count_row[0]) if winner_count_row is not None else 0
        if winner_count != expected_winners:
            raise RuntimeError(
                f"Dedup winner count mismatch for {table_name}: "
                f"expected {expected_winners}, got {winner_count}"
            )

        con.execute(
            f"DELETE FROM {table_name} WHERE snapshot_date IN ({date_placeholders})",
            parameters=affected_dates,
        )
        con.execute(f"INSERT INTO {table_name} ({all_cols}) SELECT {all_cols} FROM {temp_table}")
        con.execute("COMMIT")
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception as rollback_exc:
            print(f"[WARN] Failed to rollback transaction: {rollback_exc}", file=sys.stderr)
        raise

    rows_after_row = con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()
    rows_after = int(rows_after_row[0]) if rows_after_row is not None else 0
    return {
        "duplicate_days": duplicate_days,
        "rows_before": rows_before,
        "duplicate_rows_to_remove": duplicate_rows_to_remove,
        "rows_removed": duplicate_rows_to_remove,
        "rows_after": rows_after,
    }


def cleanup_bronze_duplicates(
    *,
    database: str = "my_db",
    modes: tuple[str, ...] = ("rent", "sale"),
    dry_run: bool = False,
    token: str | None = None,
) -> dict[str, dict[str, int]]:
    """Deduplicate historical `(source, source_listing_id, snapshot_date)` rows in Bronze."""
    invalid_modes = [mode for mode in modes if mode not in VALID_MODES]
    if invalid_modes:
        raise ValueError(
            f"Invalid mode(s): {', '.join(invalid_modes)}. Expected only 'rent' and/or 'sale'."
        )

    con = _connect_duckdb(database=database, token=token)
    try:
        summary: dict[str, dict[str, int]] = {}
        for mode in modes:
            summary[mode] = _cleanup_mode(con, mode=mode, dry_run=dry_run)
        return summary
    finally:
        con.close()


def main(argv: list[str] | None = None) -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Deduplicate historical duplicate Bronze rows in MotherDuck or local DuckDB."
    )
    parser.add_argument(
        "--database",
        default=os.getenv("MD_DATABASE") or "my_db",
        help="MotherDuck database name or local DuckDB path. Defaults to $MD_DATABASE or `my_db`.",
    )
    parser.add_argument(
        "--mode",
        choices=("rent", "sale", "both"),
        default="both",
        help="Which Bronze table(s) to deduplicate. Defaults to `both`.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect and report duplicate counts without modifying any rows.",
    )
    args = parser.parse_args(argv)
    modes: tuple[str, ...] = ("rent", "sale") if args.mode == "both" else (args.mode,)

    summary = cleanup_bronze_duplicates(
        database=args.database,
        modes=modes,
        dry_run=args.dry_run,
    )
    prefix = "[dry-run] " if args.dry_run else ""
    for mode, stats in summary.items():
        print(
            f"{prefix}[cleanup:{mode}] "
            f"duplicate_days={stats['duplicate_days']} "
            f"rows_before={stats['rows_before']} "
            f"duplicate_rows_to_remove={stats['duplicate_rows_to_remove']} "
            f"rows_removed={stats['rows_removed']} "
            f"rows_after={stats['rows_after']}"
        )


if __name__ == "__main__":
    main()
