from __future__ import annotations

import json
import os
import sys
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import Any

import duckdb

REQUIRED_FIELDS = ("source", "source_listing_id", "source_url", "mode", "snapshot_date", "layer")
REQUIRED_SINK_COLUMNS = (
    "source",
    "source_listing_id",
    "source_url",
    "mode",
    "snapshot_date",
    "layer",
    "ingested_at",
    "payload_hash",
    "raw_json",
)


def _canonical_json(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))


def _payload_hash(row: dict[str, Any]) -> str:
    payload_for_hash = {
        key: row[key]
        for key in sorted(row)
        if key not in {"payload_hash", "raw_json", "ingested_at"}
    }
    return sha256(_canonical_json(payload_for_hash).encode("utf-8")).hexdigest()


def _normalize_row(
    row: dict[str, Any],
    *,
    mode: str,
    snapshot_date: date,
    ingested_at: datetime,
) -> dict[str, Any]:
    base = dict(row)
    base["mode"] = mode
    base.setdefault("layer", "bronze")
    base.setdefault("snapshot_date", snapshot_date.isoformat())
    base["ingested_at"] = ingested_at.astimezone(UTC).isoformat()

    # We store the full row in raw_json
    base["raw_json"] = json.dumps(row)
    base["payload_hash"] = _payload_hash(base)

    # Ensure required fields are present
    missing = [field for field in REQUIRED_FIELDS if not base.get(field)]
    if missing:
        raise ValueError(
            f"Missing required fields for row: {', '.join(sorted(missing))}. "
            f"Row keys: {sorted(base.keys())}"
        )

    return base


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _table_columns(con: duckdb.DuckDBPyConnection, table_name: str) -> list[str]:
    pragma_table_name = table_name.replace("'", "''")
    rows = con.execute(f"PRAGMA table_info('{pragma_table_name}')").fetchall()
    return [str(row[1]) for row in rows]


def load_rows_to_motherduck(
    rows: list[dict[str, Any]],
    *,
    mode: str,
    database: str = "my_db",
    snapshot_date: date | None = None,
    ingested_at: datetime | None = None,
    token: str | None = None,
) -> int:
    if not rows:
        return 0

    if mode not in {"rent", "sale"}:
        raise ValueError(f"`mode` must be `rent` or `sale`, got: {mode}")

    from dotenv import load_dotenv

    load_dotenv()
    token = token or os.getenv("MOTHERDUCK_TOKEN")

    effective_snapshot_date = snapshot_date or date.today()
    effective_ingested_at = ingested_at or datetime.now(UTC)

    normalized_rows = [
        _normalize_row(
            row,
            mode=mode,
            snapshot_date=effective_snapshot_date,
            ingested_at=effective_ingested_at,
        )
        for row in rows
    ]

    # Deduplicate normalized rows by primary key (source, source_listing_id, snapshot_date)
    # in case listings appear across multiple search pages.
    deduped_rows: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
    for row in normalized_rows:
        key = (row.get("source"), row.get("source_listing_id"), row.get("snapshot_date"))
        deduped_rows[key] = row
    unique_rows = list(deduped_rows.values())

    import pyarrow as pa

    # Connect to MotherDuck or Local File
    if not token or token.lower() == "local":
        con = duckdb.connect(database)
    else:
        try:
            con = duckdb.connect(f"md:{database}?token={token}")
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

    try:
        table_name = f"bronze.{mode}_bronze"
        table_columns = _table_columns(con, table_name)
        if not table_columns:
            raise ValueError(f"MotherDuck table has no columns or does not exist: {table_name}")

        # Only pass columns that exist in the target table to avoid PyArrow mixed-type crashes
        # for unused fields (e.g., 'floor' being int vs str).
        filtered_rows = [
            {k: v for k, v in row.items() if k in table_columns} for row in unique_rows
        ]

        # Use pyarrow to efficiently load the list of dicts
        arrow_table = pa.Table.from_pylist(filtered_rows)

        source_columns = set(arrow_table.column_names)
        missing_required = [col for col in REQUIRED_SINK_COLUMNS if col not in source_columns]
        if missing_required:
            raise ValueError(
                "Normalized rows are missing required sink columns: "
                + ", ".join(sorted(missing_required))
            )

        insert_columns = [col for col in table_columns if col in source_columns]
        if not insert_columns:
            raise ValueError(
                f"No overlapping columns between normalized rows and table `{table_name}`. "
                f"Table columns: {table_columns}"
            )

        insert_columns_sql = ", ".join(_quote_identifier(col) for col in insert_columns)
        select_columns_sql = ", ".join(
            f"arrow_table.{_quote_identifier(col)}" for col in insert_columns
        )

        # Bronze is append-only across days, but a re-run of the same day must not
        # append a second copy. Delete the day's rows for each source in this batch,
        # then insert, atomically: a failed insert must not leave the day empty.
        delete_keys = sorted(
            {
                (str(row.get("source") or ""), str(row.get("snapshot_date") or ""))
                for row in unique_rows
            }
        )
        con.execute("BEGIN TRANSACTION")
        try:
            for source, snapshot in delete_keys:
                con.execute(
                    f"DELETE FROM {table_name} "
                    "WHERE source = ? AND snapshot_date = CAST(? AS DATE)",
                    parameters=[source, snapshot],
                )
            con.execute(
                f"INSERT INTO {table_name} ({insert_columns_sql}) "
                f"SELECT {select_columns_sql} FROM arrow_table"
            )
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception as rollback_exc:
                print(f"[WARN] Failed to rollback transaction: {rollback_exc}", file=sys.stderr)
            raise

        return len(unique_rows)
    finally:
        con.close()
