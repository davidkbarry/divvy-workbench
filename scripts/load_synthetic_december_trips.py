"""
Load three weeks of November ride data into the `trips` table as
stand-in December rides.

Rides starting Nov 3-23 are copied with:
  - started_at / ended_at shifted forward 28 days (exactly 4 weeks), so
    they land on Dec 1-21 and every ride keeps its day of the week
    (Tue Nov 3 -> Tue Dec 1). Ride durations are unchanged.
  - ride_id prefixed with 'syn_' so it can't collide with the real
    November ride, and so the synthetic rows are easy to find and delete.

Usage:
    python load_synthetic_december_trips.py           # load synthetic rides
    python load_synthetic_december_trips.py --delete  # remove them again

Run --delete before loading the real December file.
"""

import argparse
import getpass
from pathlib import Path

import psycopg


csv_path = Path(
    "data/raw/trips/2026-11/202611-divvy-tripdata.csv"
)

SYNTHETIC_PREFIX = "syn_"
SHIFT = "28 days"  # Multiple of 7, so weekdays match.

# Source window in November (end is exclusive): Nov 3-23 -> Dec 1-21.
WINDOW_START = "2026-11-03"
WINDOW_END = "2026-11-24"

columns = [
    "ride_id",
    "rideable_type",
    "started_at",
    "ended_at",
    "start_station_name",
    "start_station_id",
    "end_station_name",
    "end_station_id",
    "start_lat",
    "start_lng",
    "end_lat",
    "end_lng",
    "member_casual",
]

column_list = ",\n    ".join(columns)

# Same columns, with ride_id and timestamps transformed.
transformed = {
    "ride_id": f"'{SYNTHETIC_PREFIX}' || ride_id",
    "started_at": f"started_at + INTERVAL '{SHIFT}'",
    "ended_at": f"ended_at + INTERVAL '{SHIFT}'",
}
select_list = ",\n    ".join(transformed.get(c, c) for c in columns)

SYNTHETIC_LIKE = SYNTHETIC_PREFIX.replace("_", r"\_") + "%"

parser = argparse.ArgumentParser()
parser.add_argument(
    "--delete",
    action="store_true",
    help="Delete previously loaded synthetic rides instead of loading.",
)
args = parser.parse_args()

password = getpass.getpass("PostgreSQL password: ")


def connect():
    return psycopg.connect(
        dbname="divvy_workbench",
        user="postgres",
        password=password,
        host="localhost",
        port=5432,
    )


# --------------------------------------------------
# --delete: remove synthetic rides
# --------------------------------------------------
# The connection block ends normally, so psycopg commits the DELETE.
# (An earlier version exited from inside the block, which rolled the
# DELETE back even though it printed a count.)

if args.delete:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM trips WHERE ride_id LIKE %s",
                        (SYNTHETIC_LIKE,))
            deleted = cur.rowcount

    with connect() as conn:
        left = conn.execute(
            "SELECT COUNT(*) FROM trips WHERE ride_id LIKE %s",
            (SYNTHETIC_LIKE,),
        ).fetchone()[0]

    print(f"\nDeleted {deleted:,} synthetic records.")
    print(f"Synthetic records left in trips: {left:,}")
    print("Now rerun build_station_matches.py and build_app_tables.py.")
    raise SystemExit(0 if left == 0 else 1)


# --------------------------------------------------
# Load synthetic rides
# --------------------------------------------------

try:
    with connect() as conn:

        with conn.cursor() as cur:

            # Make sure the prefixed ride_id fits the column.
            cur.execute("""
                SELECT character_maximum_length
                FROM information_schema.columns
                WHERE table_name = 'trips' AND column_name = 'ride_id';
            """)
            max_length = cur.fetchone()[0]

            # Refuse to run if real December rides are already loaded.
            cur.execute(
                """
                SELECT COUNT(*)
                FROM trips
                WHERE started_at >= '2026-12-01'
                  AND started_at < '2027-01-01'
                  AND ride_id NOT LIKE %s;
                """,
                (SYNTHETIC_LIKE,),
            )
            real_december = cur.fetchone()[0]
            if real_december:
                raise RuntimeError(
                    f"{real_december:,} real December rides already in "
                    "`trips`; synthetic data not needed."
                )

            # Create a temporary staging table.
            cur.execute("""
                CREATE TEMP TABLE trips_staging
                (LIKE trips)
                ON COMMIT DROP;
            """)

            # Widen ride_id in staging so the raw November IDs always fit.
            cur.execute(
                "ALTER TABLE trips_staging ALTER COLUMN ride_id TYPE TEXT;"
            )

            # Stream the November CSV into the staging table.
            copy_sql = f"""
                COPY trips_staging ({column_list})
                FROM STDIN
                WITH (FORMAT CSV, HEADER TRUE, NULL '');
            """

            with csv_path.open(
                "r", encoding="utf-8-sig", newline=""
            ) as file:

                with cur.copy(copy_sql) as copy:
                    while chunk := file.read(1024 * 1024):
                        copy.write(chunk)

            # Keep only rides that start inside the three-week window.
            cur.execute(
                """
                DELETE FROM trips_staging
                WHERE started_at < %s OR started_at >= %s;
                """,
                (WINDOW_START, WINDOW_END),
            )

            # Count records left in staging.
            cur.execute("SELECT COUNT(*) FROM trips_staging")
            staged = cur.fetchone()[0]

            if max_length is not None:
                cur.execute(
                    "SELECT MAX(LENGTH(ride_id)) FROM trips_staging"
                )
                longest = cur.fetchone()[0] + len(SYNTHETIC_PREFIX)
                if longest > max_length:
                    raise RuntimeError(
                        f"`trips`.ride_id is VARCHAR({max_length}) but "
                        f"prefixed IDs need {longest} characters. Widen it "
                        "with: ALTER TABLE trips ALTER COLUMN ride_id "
                        "TYPE TEXT;"
                    )

            # Insert shifted copies into the permanent table.
            cur.execute(f"""
                INSERT INTO trips ({column_list})
                SELECT {select_list}
                FROM trips_staging
                ON CONFLICT (ride_id) DO NOTHING;
            """)

            inserted = cur.rowcount
            skipped = staged - inserted

            cur.execute(
                """
                SELECT MIN(started_at), MAX(started_at)
                FROM trips
                WHERE ride_id LIKE %s;
                """,
                (SYNTHETIC_LIKE,),
            )
            first, last = cur.fetchone()

    print("\nSYNTHETIC DECEMBER INGESTION COMPLETE")
    print("=" * 40)
    print(f"Records staged: {staged:,}")
    print(f"Records inserted: {inserted:,}")
    print(f"Duplicate records skipped: {skipped:,}")
    print(
        f"Synthetic started_at range: {first:%a %Y-%m-%d %H:%M} "
        f"through {last:%a %Y-%m-%d %H:%M}"
    )

except Exception as error:
    print(f"\nINGESTION FAILED: {error}")
    raise