import csv
from pathlib import Path
from datetime import datetime

csv_path = Path(
    "data/raw/trips/2026-10/202610-divvy-tripdata.csv"
)

seen_ids = set()
duplicates = 0
invalid_durations = 0
over_24_hours = 0

shortest = None
longest = None

with csv_path.open("r", encoding="utf-8-sig", newline="") as file:
    reader = csv.DictReader(file)

    for row in reader:
        ride_id = row["ride_id"]

        if ride_id in seen_ids:
            duplicates += 1
        else:
            seen_ids.add(ride_id)

        started = datetime.fromisoformat(row["started_at"])
        ended = datetime.fromisoformat(row["ended_at"])

        duration = (ended - started).total_seconds()

        if duration <= 0:
            invalid_durations += 1

        if duration > 86400:
            over_24_hours += 1

        shortest = duration if shortest is None else min(shortest, duration)
        longest = duration if longest is None else max(longest, duration)

print("\nVALIDATION RESULTS")
print("=" * 45)
print(f"Unique ride IDs: {len(seen_ids):,}")
print(f"Duplicate ride IDs: {duplicates:,}")
print(f"Invalid durations: {invalid_durations:,}")
print(f"Trips over 24 hours: {over_24_hours:,}")
print(f"Shortest trip: {shortest / 60:.2f} minutes")
print(f"Longest trip: {longest / 3600:.2f} hours")