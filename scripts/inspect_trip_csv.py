import csv
from pathlib import Path
from datetime import datetime
from collections import Counter

csv_path = Path(
    "data/raw/trips/2026-10/202610-divvy-tripdata.csv"
)

missing = Counter()
categories = {
    "rideable_type": set(),
    "member_casual": set()
}

date_ranges = {
    "started_at": [None, None],
    "ended_at": [None, None]
}

invalid_timestamps = Counter()
coordinate_errors = Counter()
coordinate_ranges = {}

row_count = 0

with csv_path.open("r", encoding="utf-8-sig", newline="") as file:
    reader = csv.DictReader(file)

    for row in reader:
        row_count += 1

        # Check for missing values
        for column, value in row.items():
            if not value or not value.strip():
                missing[column] += 1

        # Check categorical values
        for column in categories:
            if row[column]:
                categories[column].add(row[column])

        # Check timestamps
        for column in date_ranges:
            value = row[column]

            if value:
                try:
                    dt = datetime.fromisoformat(value)

                    if date_ranges[column][0] is None or dt < date_ranges[column][0]:
                        date_ranges[column][0] = dt

                    if date_ranges[column][1] is None or dt > date_ranges[column][1]:
                        date_ranges[column][1] = dt

                except ValueError:
                    invalid_timestamps[column] += 1

        # Check coordinates
        for column in ["start_lat", "start_lng", "end_lat", "end_lng"]:
            value = row[column]

            if value:
                try:
                    number = float(value)

                    if column not in coordinate_ranges:
                        coordinate_ranges[column] = [number, number]
                    else:
                        coordinate_ranges[column][0] = min(
                            coordinate_ranges[column][0], number
                        )
                        coordinate_ranges[column][1] = max(
                            coordinate_ranges[column][1], number
                        )

                except ValueError:
                    coordinate_errors[column] += 1


print("\nDATASET SUMMARY")
print("=" * 55)
print(f"Total records: {row_count:,}")

print("\nDATE RANGES")
print("=" * 55)

for column, values in date_ranges.items():
    print(f"{column}: {values[0]} through {values[1]}")

print("\nMISSING VALUES")
print("=" * 55)

for column, count in missing.items():
    print(f"{column}: {count:,} ({count / row_count:.2%})")

print("\nCATEGORICAL VALUES")
print("=" * 55)

for column, values in categories.items():
    print(f"{column}: {sorted(values)}")

print("\nCOORDINATE RANGES")
print("=" * 55)

for column, values in coordinate_ranges.items():
    print(f"{column}: {values[0]} through {values[1]}")

print("\nINVALID VALUES")
print("=" * 55)
print(f"Invalid timestamps: {dict(invalid_timestamps)}")
print(f"Invalid coordinates: {dict(coordinate_errors)}")