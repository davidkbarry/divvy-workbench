"""
Check two things before changing build_station_matches.py.

1. Rounded coordinates: per year and rideable type, the share of trips
   (with a start station) whose start coordinates have 2 or fewer decimal
   places. 2 decimals = a grid of about 1.1 km north-south by 0.8 km
   east-west in Chicago.

2. Stations retired on RETIRED_ON: for each, the nearest current station
   (with its short name), and the distance to it measured two ways:
   from the median location of classic-bike departures only, and from
   the median location of all departures (how build_station_matches.py
   measures it today). If the classic distance is <= 25 m and the all-rides
   distance isn't, locating stations from classic rides would match it.

Read-only. Run from the project folder:
    .\\.venv\\Scripts\\python.exe scripts\\inspect_retired_stations.py
"""

import keyring
import psycopg


RETIRED_ON = "2025-05-31"
LOCATION_MATCH_METERS = 25   # same as build_station_matches.py

ROUNDING_SQL = """
    SELECT EXTRACT(YEAR FROM started_at)::int AS year,
           rideable_type,
           COUNT(*) AS trips,
           AVG((start_lat::numeric = round(start_lat::numeric, 2)
                AND start_lng::numeric = round(start_lng::numeric, 2))::int)
               ::float8 AS rounded_share
    FROM trips
    WHERE start_station_id IS NOT NULL
      AND start_lat IS NOT NULL
      AND start_lng IS NOT NULL
    GROUP BY 1, 2
    ORDER BY 1, 2;
"""

RETIRED_SQL = """
    WITH r AS (
        SELECT trip_station_id, name
        FROM retired_stations
        WHERE last_trip_at::date = %(day)s
    ),
    pts AS (
        SELECT t.start_station_id AS id,
               t.rideable_type = 'classic_bike' AS is_classic,
               t.start_lat::float8 AS lat,
               t.start_lng::float8 AS lng
        FROM trips t
        JOIN r ON r.trip_station_id = t.start_station_id
        WHERE t.start_lat IS NOT NULL AND t.start_lng IS NOT NULL
    ),
    locs AS (
        SELECT id,
               COUNT(*) AS departures,
               COUNT(*) FILTER (WHERE is_classic) AS classic,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lat) AS a_lat,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lng) AS a_lng,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lat)
                   FILTER (WHERE is_classic) AS c_lat,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lng)
                   FILTER (WHERE is_classic) AS c_lng
        FROM pts
        GROUP BY id
    )
    SELECT r.trip_station_id, r.name, l.departures, l.classic,
           n.short_name, n.name,
           ROUND(n.c_dist::numeric), ROUND(n.a_dist::numeric)
    FROM r
    JOIN locs l ON l.id = r.trip_station_id
    LEFT JOIN LATERAL (
        SELECT s.short_name, s.name,
               111320 * sqrt(
                   power(s.lat::float8 - l.c_lat, 2)
                 + power((s.lon::float8 - l.c_lng) * cos(radians(l.c_lat)), 2)
               ) AS c_dist,
               111320 * sqrt(
                   power(s.lat::float8 - l.a_lat, 2)
                 + power((s.lon::float8 - l.a_lng) * cos(radians(l.a_lat)), 2)
               ) AS a_dist
        FROM stations s
        WHERE s.lat IS NOT NULL AND s.lon IS NOT NULL
          AND l.c_lat IS NOT NULL
        ORDER BY c_dist
        LIMIT 1
    ) n ON TRUE
    ORDER BY l.departures DESC;
"""


password = keyring.get_password("DivvyWorkbench", "postgres")
if password is None:
    raise RuntimeError(
        "PostgreSQL credentials not found in Windows Credential Manager."
    )

with psycopg.connect(
    dbname="divvy_workbench",
    user="postgres",
    password=password,
    host="localhost",
    port=5432,
) as conn, conn.cursor() as cur:

    print("Checking rounded coordinates (scans all of `trips`)...")
    cur.execute(ROUNDING_SQL)
    rounding = cur.fetchall()

    print(f"Checking stations retired on {RETIRED_ON}...")
    cur.execute(RETIRED_SQL, {"day": RETIRED_ON})
    retired = cur.fetchall()


print("\n1. TRIPS WITH START COORDINATES AT 2 OR FEWER DECIMALS")
print("   (trips with a start station only)")
print("=" * 55)
print(f"{'Year':<6}{'Rideable type':<16}{'Trips':>12}{'Rounded':>10}")
for year, rideable, trips, share in rounding:
    print(f"{year:<6}{rideable:<16}{trips:>12,}{share:>10.1%}")

print(f"\n2. STATIONS RETIRED ON {RETIRED_ON} ({len(retired)})")
print("=" * 55)
would_match = 0
for (trip_id, name, deps, classic, short, nearest,
     c_dist, a_dist) in retired:
    if c_dist is None:
        print(f"{trip_id} | {name} | {deps:,} departures | "
              "no classic-bike departures")
        continue
    hit = c_dist <= LOCATION_MATCH_METERS < a_dist
    would_match += hit
    print(f"{trip_id} | {name} | {deps:,} departures "
          f"({classic / deps:.0%} classic)")
    print(f"    nearest current: {nearest} (`{short}`) | "
          f"classic-only {c_dist:,.0f} m | all rides {a_dist:,.0f} m"
          + ("  <- would match" if hit else ""))

print(f"\n{would_match} of {len(retired)} would location-match "
      f"(<= {LOCATION_MATCH_METERS} m) using classic-bike departures only.")