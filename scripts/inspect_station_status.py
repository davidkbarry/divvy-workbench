import json
from pathlib import Path
from collections import Counter
from datetime import datetime, timezone

# Find latest saved status feed.
files = sorted(
    Path("data/raw/gbfs/station_status").glob(
        "station_status_*.json"
    )
)

if not files:
    raise FileNotFoundError("No station status file found.")

with files[-1].open("r", encoding="utf-8") as file:
    feed = json.load(file)

stations = feed["data"]["stations"]

print("\nFEED METADATA")
print("=" * 50)

print("GBFS version:", feed["version"])
print("TTL:", feed["ttl"], "seconds")
print("Number of stations:", len(stations))

updated = datetime.fromtimestamp(
    feed["last_updated"], timezone.utc
)
print("Feed last updated:", updated)

# Examine all station fields.
all_fields = set()

for station in stations:
    all_fields.update(station.keys())

print("\nSTATION FIELDS")
print("=" * 50)

for field in sorted(all_fields):
    values = [
        s.get(field) for s in stations
        if s.get(field) is not None
    ]

    types = sorted({type(v).__name__ for v in values})

    missing = len(stations) - len(values)

    print(
        f"{field}: types={types}, "
        f"missing={missing:,}"
    )

# Show one complete station record.
print("\nSAMPLE STATION")
print("=" * 50)
print(json.dumps(stations[0], indent=2))

# Examine vehicle-type availability.
vehicle_types = Counter()

for station in stations:
    for vehicle in station.get("vehicle_types_available", []):
        vehicle_types[vehicle["vehicle_type_id"]] += 1

print("\nVEHICLE TYPES")
print("=" * 50)

for vehicle_type, count in vehicle_types.items():
    print(f"{vehicle_type}: found at {count:,} stations")

# Check station ID coverage against our database.
import getpass
import psycopg

password = getpass.getpass("\nPostgreSQL password: ")

with psycopg.connect(
    dbname="divvy_workbench",
    user="postgres",
    password=password,
    host="localhost",
    port=5432,
) as conn:

    with conn.cursor() as cur:
        cur.execute("SELECT station_id FROM stations")
        known_ids = {row[0] for row in cur.fetchall()}

status_ids = {s["station_id"] for s in stations}

print("\nDATABASE STATION ID CHECK")
print("=" * 50)
print(f"Status feed IDs: {len(status_ids):,}")
print(f"IDs already in stations table: {len(status_ids & known_ids):,}")
unknown_ids = status_ids - known_ids

print(f"Unknown IDs: {len(unknown_ids):,}")

print("\nUNKNOWN STATION IDs")
print("=" * 50)

for station in stations:
    if station["station_id"] in unknown_ids:
        print(json.dumps(station, indent=2))