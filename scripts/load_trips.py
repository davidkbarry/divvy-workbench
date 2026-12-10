import getpass
from pathlib import Path

import psycopg


csv_path = Path(
    "data/raw/trips/2026-10/202610-divvy-tripdata.csv"
)

password = getpass.getpass("PostgreSQL password: ")

columns = """
    ride_id,
    rideable_type,
    started_at,
    ended_at,
    start_station_name,
    start_station_id,
    end_station_name,
    end_station_id,
    start_lat,
    start_lng,
    end_lat,
    end_lng,
    member_casual
"""

try:
    with psycopg.connect(
        dbname="divvy_workbench",
        user="postgres",
        password=password,
        host="localhost",
        port=5432,
    ) as conn:

        with conn.cursor() as cur:

            # Create a temporary staging table.
            cur.execute("""
                CREATE TEMP TABLE trips_staging
                (LIKE trips)
                ON COMMIT DROP;
            """)

            # Stream the CSV into the staging table.
            copy_sql = f"""
                COPY trips_staging ({columns})
                FROM STDIN
                WITH (FORMAT CSV, HEADER TRUE, NULL '');
            """

            with csv_path.open(
                "r", encoding="utf-8-sig", newline=""
            ) as file:

                with cur.copy(copy_sql) as copy:
                    while chunk := file.read(1024 * 1024):
                        copy.write(chunk)

            # Count records loaded into staging.
            cur.execute("SELECT COUNT(*) FROM trips_staging")
            staged = cur.fetchone()[0]

            # Insert into the permanent table.
            cur.execute(f"""
                INSERT INTO trips ({columns})
                SELECT {columns}
                FROM trips_staging
                ON CONFLICT (ride_id) DO NOTHING;
            """)

            inserted = cur.rowcount
            skipped = staged - inserted

    print("\nINGESTION COMPLETE")
    print("=" * 40)
    print(f"Records staged: {staged:,}")
    print(f"Records inserted: {inserted:,}")
    print(f"Duplicate records skipped: {skipped:,}")

except Exception as error:
    print(f"\nINGESTION FAILED: {error}")
    raise