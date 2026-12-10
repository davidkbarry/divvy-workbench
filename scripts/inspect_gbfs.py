from collections import Counter
import getpass
from datetime import datetime, timezone
from urllib.request import Request, urlopen
import json

import psycopg


INFO_URL = "https://gbfs.lyft.com/gbfs/2.3/chi/en/station_information.json"
STATUS_URL = "https://gbfs.lyft.com/gbfs/2.3/chi/fr/station_status.json"


def fetch_feed(url):
    request = Request(
        url,
        headers={"User-Agent": "DivvyWorkbench/0.1"}
    )

    with urlopen(request, timeout=30) as response:
        return json.load(response)


def show_feed(name, feed):
    stations = feed["data"]["stations"]

    print(f"\n{name}")
    print("=" * 55)
    print(f"GBFS version: {feed['version']}")
    print(f"Last updated: {datetime.fromtimestamp(feed['last_updated'], timezone.utc)}")
    print(f"Stations: {len(stations):,}")

    print("\nAvailable fields:")
    print(sorted(stations[0].keys()))

    print("\nSample station:")
    print(json.dumps(stations[0], indent=2))

    return stations


# Download both feeds.
info_feed = fetch_feed(INFO_URL)
status_feed = fetch_feed(STATUS_URL)

info_stations = show_feed("STATION INFORMATION", info_feed)
status_stations = show_feed("STATION STATUS", status_feed)


# Compare station identifiers.
info_ids = {s["station_id"] for s in info_stations}
status_ids = {s["station_id"] for s in status_stations}

short_names = sorted({
    s["short_name"]
    for s in info_stations
    if s.get("short_name")
})

short_name_counts = Counter(
    s["short_name"]
    for s in info_stations
    if s.get("short_name")
)

duplicates = {
    name: count
    for name, count in short_name_counts.items()
    if count > 1
}

missing = sum(
    1 for s in info_stations
    if not s.get("short_name")
)

print("\nSHORT NAME QUALITY")
print("=" * 55)
print(f"Total station records: {len(info_stations):,}")
print(f"Missing short names: {missing:,}")
print(f"Unique short names: {len(short_names):,}")
print(f"Duplicate short names: {len(duplicates):,}")
print("Duplicate examples:", list(duplicates.items())[:15])


print("\nSTATION IDENTIFIER COMPARISON")
print("=" * 55)
print(f"Information feed station IDs: {len(info_ids):,}")
print(f"Status feed station IDs: {len(status_ids):,}")
print(f"IDs in both feeds: {len(info_ids & status_ids):,}")
print(f"Only in information: {len(info_ids - status_ids):,}")
print(f"Only in status: {len(status_ids - info_ids):,}")
print(f"Information feed short names: {len(short_names):,}")


# Compare GBFS identifiers with our trip data.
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

            cur.execute(f"""
                SELECT
                    COUNT(*) AS total_trips,
                    COUNT({column}) AS trips_with_station_id,
                    COUNT(*) FILTER (
                        WHERE {column} = ANY(%s)
                    ) AS matched_short_name,
                    COUNT(*) FILTER (
                        WHERE {column} = ANY(%s)
                    ) AS matched_gbfs_station_id
                FROM trips;
            """, (short_names, sorted(info_ids)))

            result = cur.fetchone()

            print(f"\n{column.upper()} MATCHES")
            print("=" * 55)
            print(f"Total trips: {result[0]:,}")
            print(f"With station ID: {result[1]:,}")
            print(f"Matching GBFS short_name: {result[2]:,}")
            print(f"Matching GBFS station_id: {result[3]:,}")