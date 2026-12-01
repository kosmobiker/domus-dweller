import argparse
import os
import sys

import duckdb
from dotenv import load_dotenv

from domus_dweller.geo.h3_index import ensure_h3_tables


def bootstrap_motherduck(*, database: str = "my_db", token: str | None = None) -> None:
    """
    Bootstrap MotherDuck or Local DuckDB with Bronze (Raw) schema and tables.
    """
    load_dotenv()
    token = token or os.getenv("MOTHERDUCK_TOKEN")

    if not token or token.lower() == "local":
        print(f"Connecting to local DuckDB file: {database}")
        con = duckdb.connect(database)
    else:
        print(f"Connecting to MotherDuck database: {database}")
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

    print(f"Connected to MotherDuck database: {database}")

    try:
        # Create schemas
        con.execute("CREATE SCHEMA IF NOT EXISTS bronze;")
        print("Schema ensured: bronze")

        # --- Bronze Layer ---

        for mode in ["rent", "sale"]:
            table_name = f"bronze.{mode}_bronze"
            con.execute(f"""
                CREATE TABLE IF NOT EXISTS {table_name} (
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
            """)
            print(f"Bronze table ensured: {table_name}")

        con.execute("""
            CREATE TABLE IF NOT EXISTS bronze.listing_details (
                source VARCHAR,
                source_listing_id VARCHAR,
                mode VARCHAR,
                detail_json JSON,
                fetched_at TIMESTAMP,
                fetch_status VARCHAR,
                PRIMARY KEY (source, source_listing_id, fetched_at)
            );
        """)
        print("Bronze table ensured: bronze.listing_details")

        ensure_h3_tables(con)
        print("Bronze H3 tables ensured: bronze.coord_h3_index, bronze.h3_cell_geometry")

        print("Bronze tables ensured.")
    finally:
        con.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Bootstrap MotherDuck or Local DuckDB with Bronze schema and tables."
    )
    parser.add_argument(
        "--database",
        default=os.getenv("MD_DATABASE", "my_db"),
        help="MotherDuck database name. Defaults to $MD_DATABASE or `my_db`.",
    )
    args = parser.parse_args(argv)
    bootstrap_motherduck(database=args.database)


if __name__ == "__main__":
    main()
