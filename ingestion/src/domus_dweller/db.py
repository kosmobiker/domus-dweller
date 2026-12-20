from __future__ import annotations

import os
import sys
from pathlib import Path

import duckdb
from dotenv import load_dotenv


def is_local_duckdb_target(database: str | Path, *, token: str | None) -> bool:
    """Return True when the target should open a local DuckDB file rather than MotherDuck."""
    database_str = str(database)
    return (
        not token
        or token.lower() == "local"
        or database_str.endswith((".duckdb", ".db"))
        or Path(database_str).exists()
    )


def connect_duckdb(
    database: str | Path = "my_db",
    *,
    token: str | None = None,
    read_only: bool = False,
) -> duckdb.DuckDBPyConnection:
    """Open a local DuckDB file or a MotherDuck connection without leaking token in the URI."""
    load_dotenv()
    resolved_token = token or os.getenv("MOTHERDUCK_TOKEN")
    database_str = str(database)

    if is_local_duckdb_target(database_str, token=resolved_token):
        if read_only:
            return duckdb.connect(database_str, read_only=True)
        return duckdb.connect(database_str)

    assert resolved_token is not None
    config: dict[str, str] = {"motherduck_token": resolved_token}
    if read_only:
        config["access_mode"] = "read_only"

    try:
        return duckdb.connect(f"md:{database_str}", config=config)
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
