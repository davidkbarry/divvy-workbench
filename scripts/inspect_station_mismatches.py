import getpass
from collections import Counter
from urllib.request import urlopen
import json

import psycopg

INFO_URL = "https://gbfs.lyft.com/gbfs/2.3/chi/en/station_information.json"

with urlopen(INFO_URL) as response:
    feed = json.load(response)

stations = feed["data"]["stations"]

short_names = [
    s["short_name"] for s in stations
    if s.get("short_name")
]

missing = [
    s for s in stations
    if not s.get("short_name")
]

print("\nSTATIONS WITHOUT SHORT NAMES")
print("=" * 55)
print(f"Total: {len(missing):,}")

print("\nBreakdown by station type:")
for key, count in Counter(
    (s.get("is_virtual_station"), s.get("parking_type"))
    for s in missing
).most_common():
    print(f"{key}: {count:,}")

print("\n20 SAMPLE STATIONS WITHOUT SHORT NAMES:")
for s in missing[:20]:
    print(
        s["station_id"],
        "|", s["name"],
        "| virtual:", s.get("is_virtual_station"),
        "| capacity:", s.get("capacity")
    )

password = getpass.getpass("\nPostgreSQL password: ")

with psycopg.connect(
    dbname="divvy_workbench",
    user="postgres",
    password=password,
    host="localhost",
    port=5432,
) as conn:

    with conn.cursor() as cur:

        for column in ["start_station_id", "end_station_id"]:
            print(f"\nUNMATCHED {column.upper()}")
            print("=" * 55)

            cur.execute(f"""
                SELECT
                    COUNT(DISTINCT {column}),
                    COUNT(*)
                FROM trips
                WHERE {column} IS NOT NULL
                  AND NOT ({column} = ANY(%s));
            """, (short_names,))

            distinct_ids, trip_count = cur.fetchone()

            print(f"Distinct unmatched IDs: {distinct_ids:,}")
            print(f"Trips affected: {trip_count:,}")

            cur.execute(f"""
                SELECT
                    {column},
                    {"start_station_name" if column == "start_station_id" else "end_station_name"},
                    COUNT(*) AS trip_count
                FROM trips
                WHERE {column} IS NOT NULL
                  AND NOT ({column} = ANY(%s))
                GROUP BY 1, 2
                ORDER BY trip_count DESC
                LIMIT 25;
            """, (short_names,))

            for row in cur.fetchall():
                print(row)