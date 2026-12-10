import getpass
import json
from pathlib import Path
from collections import defaultdict

import psycopg


# Find our latest saved station information file.
files = sorted(
    Path("data/raw/gbfs/station_information").glob(
        "station_information_*.json"
    )
)

with files[-1].open("r", encoding="utf-8") as file:
    feed = json.load(file)

stations = feed["data"]["stations"]


# Normalize names for case and whitespace differences.
def normalize(value):
    if not value:
        return None
    return " ".join(value.casefold().split())


# Build a lookup using GBFS station names.
gbfs_by_name = defaultdict(list)

for station in stations:
    name = normalize(station.get("name"))
    if name:
        gbfs_by_name[name].append(station)


short_names = [
    s["short_name"]
    for s in stations
    if s.get("short_name")
]


password = getpass.getpass("PostgreSQL password: ")

with psycopg.connect(
    dbname="divvy_workbench",
    user="postgres",
    password=password,
    host="localhost",
    port=5432,
) as conn:

    with conn.cursor() as cur:

        for id_col, name_col in [
            ("start_station_id", "start_station_name"),
            ("end_station_id", "end_station_name"),
        ]:

            cur.execute(f"""
                SELECT
                    {id_col},
                    {name_col},
                    COUNT(*)
                FROM trips
                WHERE {id_col} IS NOT NULL
                  AND NOT ({id_col} = ANY(%s))
                GROUP BY 1, 2
                ORDER BY 3 DESC;
            """, (short_names,))

            rows = cur.fetchall()

            matched = []
            ambiguous = []
            unmatched = []

            for trip_id, trip_name, count in rows:
                candidates = gbfs_by_name.get(
                    normalize(trip_name), []
                )

                result = (trip_id, trip_name, count)

                if len(candidates) == 1:
                    matched.append((result, candidates[0]))
                elif len(candidates) > 1:
                    ambiguous.append((result, candidates))
                else:
                    unmatched.append(result)

            print(f"\n{id_col.upper()} NAME MATCHING")
            print("=" * 55)
            print(f"Distinct ID/name combinations: {len(rows):,}")
            print(f"Unique GBFS name matches: {len(matched):,}")
            print(f"Ambiguous matches: {len(ambiguous):,}")
            print(f"No name match: {len(unmatched):,}")

            print("\nTOP UNIQUE MATCHES:")

            for (trip_id, trip_name, count), station in matched[:15]:
                print(
                    f"{trip_id} | {trip_name} | {count:,} trips"
                    f" -> GBFS {station['station_id']}"
                )

            print("\nTOP UNMATCHED:")
            for trip_id, trip_name, count in unmatched[:15]:
                print(f"{trip_id} | {trip_name} | {count:,} trips")