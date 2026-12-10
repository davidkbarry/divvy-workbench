
import json
import sys
import keyring
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb


# --------------------------------------------------
# 1. Find the latest saved station status file
# --------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent

STATUS_DIR = PROJECT_ROOT / "data" / "raw" / "gbfs" / "station_status"

if len(sys.argv) > 1:
    status_file = Path(sys.argv[1]).expanduser().resolve()

    if not status_file.is_file():
        raise FileNotFoundError(
            f"Specified status file not found: {status_file}"
        )
else:
    files = sorted(STATUS_DIR.glob("station_status_*.json"))

    if not files:
        raise FileNotFoundError("No station status JSON files found.")

    status_file = files[-1]

print(f"Source file: {status_file.name}")


# --------------------------------------------------
# 2. Read and inspect the feed
# --------------------------------------------------

with status_file.open("r", encoding="utf-8") as file:
    feed = json.load(file)

stations = feed["data"]["stations"]

station_ids = [station["station_id"] for station in stations]

if len(station_ids) != len(set(station_ids)):
    raise ValueError("Duplicate station IDs found in status feed.")

feed_last_updated = datetime.fromtimestamp(
    feed["last_updated"], tz=timezone.utc
)

# Use the file's save time as our collection time.
collected_at = datetime.fromtimestamp(
    status_file.stat().st_mtime, tz=timezone.utc
)

source_file = status_file.relative_to(PROJECT_ROOT).as_posix()

print(f"Stations in feed: {len(stations):,}")
print(f"Collection time: {collected_at}")


# --------------------------------------------------
# 3. Prepare database connection
# --------------------------------------------------

password = keyring.get_password("DivvyWorkbench", "postgres")

if password is None:
    raise RuntimeError(
        "PostgreSQL credentials not found in Windows Credential Manager."
    )

# All database inserts happen in one transaction.
# If something fails, the transaction rolls back.

with psycopg.connect(
    dbname="divvy_workbench",
    user="postgres",
    password=password,
    host="localhost",
    port=5432,
) as conn:

    with conn.cursor() as cur:

        # Prevent accidentally loading the same file twice.
        cur.execute(
            """
            SELECT 1
            FROM station_status_collections
            WHERE source_file = %s
            """,
            (source_file,)
        )

        if cur.fetchone():
            raise ValueError(
                f"This file has already been loaded: {source_file}"
            )

        # --------------------------------------------------
        # 4. Insert collection record
        # --------------------------------------------------

        cur.execute(
            """
            INSERT INTO station_status_collections (
                collected_at,
                feed_last_updated,
                feed_ttl,
                gbfs_version,
                source_file,
                station_count
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING collection_id
            """,
            (
                collected_at,
                feed_last_updated,
                feed.get("ttl"),
                feed["version"],
                source_file,
                len(stations),
            )
        )

        collection_id = cur.fetchone()[0]

        # --------------------------------------------------
        # 5. Insert station status records
        # --------------------------------------------------

        status_rows = []

        for station in stations:

            def to_bool(value):
                return None if value is None else bool(value)

            last_reported = (
                datetime.fromtimestamp(
                    station["last_reported"], tz=timezone.utc
                )
                if station.get("last_reported") is not None
                else None
            )

            status_rows.append((
                collection_id,
                station["station_id"],
                station.get("num_bikes_available"),
                station.get("num_bikes_disabled"),
                station.get("num_docks_available"),
                station.get("num_docks_disabled"),
                to_bool(station.get("is_installed")),
                to_bool(station.get("is_renting")),
                to_bool(station.get("is_returning")),
                last_reported,
                station.get("num_ebikes_available"),
                station.get("num_scooters_available"),
                station.get("num_scooters_unavailable"),
                Jsonb(station),
            ))

        cur.executemany(
            """
            INSERT INTO station_status (
                collection_id,
                station_id,
                num_bikes_available,
                num_bikes_disabled,
                num_docks_available,
                num_docks_disabled,
                is_installed,
                is_renting,
                is_returning,
                last_reported,
                num_ebikes_available,
                num_scooters_available,
                num_scooters_unavailable,
                raw_data
            )
            VALUES (
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s
            )
            """,
            status_rows
        )

        # --------------------------------------------------
        # 6. Insert vehicle-type breakdowns
        # --------------------------------------------------

        vehicle_rows = []

        for station in stations:
            for vehicle in station["vehicle_types_available"]:

                vehicle_rows.append((
                    collection_id,
                    station["station_id"],
                    vehicle["vehicle_type_id"],
                    vehicle["count"],
                ))

        cur.executemany(
            """
            INSERT INTO station_vehicle_status (
                collection_id,
                station_id,
                vehicle_type_id,
                vehicle_count
            )
            VALUES (%s, %s, %s, %s)
            """,
            vehicle_rows
        )


# --------------------------------------------------
# 7. Report successful ingestion
# --------------------------------------------------

print("\nSTATION STATUS INGESTION COMPLETE")
print("=" * 45)
print(f"Collection ID: {collection_id}")
print(f"Stations inserted: {len(status_rows):,}")
print(f"Vehicle records inserted: {len(vehicle_rows):,}")
print(f"Collection time: {collected_at}")
print(f"Source file: {source_file}")
