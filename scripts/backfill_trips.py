"""
Backfill: load a range of past months of Divvy trip data in one run.

Usage (from the project folder):
    .\\.venv\\Scripts\\python.exe scripts\\backfill_trips.py 2025-01 2025-12

For each month in the range:
    1. Download YYYYMM-divvy-tripdata.zip from the Divvy bucket, unless
       data\\raw\\trips\\YYYY-MM\\YYYYMM-divvy-tripdata.csv already exists.
       The zip's CSV is saved under that name, whatever it's called
       inside the zip (Jan 2026's zip held a misnamed `202501-...` file).
    2. Load the CSV into `trips`, with the same check as
       monthly_refresh.py: skip the month without loading if >1% of
       trips start outside it.
A month that fails is reported and skipped; the others still load.

Then, once for the whole backfill:
    3. build_station_matches.py  -> rebuilds `station_matches`
    4. build_app_tables.py       -> rebuilds `trips_matched`,
                                    `station_daily_usage`, `station_percentiles`
    5. Matching review: backfilled station IDs/names matched by short_name,
       name or same_id whose classic-bike trips sit > REVIEW_METERS from the
       matched station (possible reused ID or renamed-and-moved station).

Safe to rerun: CSVs already on disk aren't downloaded again, and rides
already in `trips` are skipped (ON CONFLICT (ride_id) DO NOTHING).

Options:
    --skip-rebuild   load only; skip steps 3-5
"""

import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import keyring
import psycopg


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
TRIPS_DIR = PROJECT_ROOT / "data" / "raw" / "trips"

BUCKET_URL = "https://divvy-tripdata.s3.amazonaws.com"

# Same threshold as monthly_refresh.py.
MAX_OUTSIDE_SHARE = 0.01

# Matching review: flag matches whose trips sit farther than this from
# the matched station.
REVIEW_METERS = 100

COLUMNS = """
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

# Classic bikes must dock, so their coordinates are the station's own.
# (E-bike coordinates are GPS and sometimes rounded to ~1 km.)
REVIEW_SQL = """
    WITH endpoints AS (
        SELECT start_station_id AS id,
               COALESCE(start_station_name, '') AS name,
               start_lat::float8 AS lat,
               start_lng::float8 AS lng
        FROM trips
        WHERE started_at >= %(first)s AND started_at < %(after)s
          AND rideable_type = 'classic_bike'
          AND start_station_id IS NOT NULL
          AND start_lat IS NOT NULL

        UNION ALL

        SELECT end_station_id,
               COALESCE(end_station_name, ''),
               end_lat::float8,
               end_lng::float8
        FROM trips
        WHERE started_at >= %(first)s AND started_at < %(after)s
          AND rideable_type = 'classic_bike'
          AND end_station_id IS NOT NULL
          AND end_lat IS NOT NULL
    ),
    locs AS (
        SELECT id, name,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lat) AS lat,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lng) AS lng,
               COUNT(*) AS n
        FROM endpoints
        GROUP BY id, name
    )
    SELECT l.id, l.name, m.match_method, a.name, ROUND(d.dist_m), l.n
    FROM locs l
    JOIN station_matches m
      ON m.trip_station_id = l.id
     AND m.trip_station_name = l.name
    JOIN all_stations a ON a.station_id = m.station_id
    CROSS JOIN LATERAL (
        SELECT 111320 * sqrt(
                   power(a.lat - l.lat, 2)
                 + power((a.lon - l.lng) * cos(radians(l.lat)), 2)
               ) AS dist_m
    ) d
    WHERE m.match_method IN ('short_name', 'name', 'same_id')
      AND d.dist_m > %(meters)s
    ORDER BY l.n DESC
    LIMIT 25;
"""


# --------------------------------------------------
# Helpers
# --------------------------------------------------

def month_range(first, last):
    """'2025-01', '2025-03' -> ['2025-01', '2025-02', '2025-03']."""
    y, m = map(int, first.split("-"))
    end = tuple(map(int, last.split("-")))
    months = []
    while (y, m) <= end:
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return months


def next_month(month):
    y, m = map(int, month.split("-"))
    return f"{y + 1:04d}-01" if m == 12 else f"{y:04d}-{m + 1:02d}"


def csv_path_for(month):
    yyyymm = month.replace("-", "")
    return TRIPS_DIR / month / f"{yyyymm}-divvy-tripdata.csv"


def download_csv(month):
    """Download and unzip the month's file. Returns the CSV path."""
    csv_path = csv_path_for(month)
    zip_name = f"{month.replace('-', '')}-divvy-tripdata.zip"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    zip_path = csv_path.parent / zip_name
    part_path = zip_path.with_suffix(".zip.part")

    request = urllib.request.Request(
        f"{BUCKET_URL}/{zip_name}",
        headers={"User-Agent": "DivvyWorkbench backfill"},
    )
    with urllib.request.urlopen(request, timeout=120) as response, \
            part_path.open("wb") as out:
        shutil.copyfileobj(response, out, length=1024 * 1024)
    part_path.replace(zip_path)

    extract_csv(zip_path, csv_path)
    zip_path.unlink()
    return csv_path


def extract_csv(zip_path, csv_path):
    """Save the zip's one trip CSV as csv_path (ignores __MACOSX files)."""
    with zipfile.ZipFile(zip_path) as zf:
        csvs = [
            n for n in zf.namelist()
            if n.lower().endswith(".csv")
            and not n.startswith("__MACOSX/")
            and not Path(n).name.startswith("._")
        ]
        if len(csvs) != 1:
            raise RuntimeError(
                f"expected 1 CSV in {zip_path.name}, found {len(csvs)}: {csvs}"
            )
        inner = csvs[0]
        if Path(inner).name != csv_path.name:
            print(f"  Note: zip's CSV is named {inner}; "
                  f"saving as {csv_path.name}")
        tmp_path = csv_path.with_suffix(".csv.part")
        with zf.open(inner) as src, tmp_path.open("wb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
        tmp_path.replace(csv_path)


def load_month(conn, month, csv_path):
    """
    Load one month in its own transaction.
    Returns (staged, inserted, outside_month).
    Raises RuntimeError (nothing loaded) if the month check fails.
    """
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("""
            CREATE TEMP TABLE trips_staging
            (LIKE trips)
            ON COMMIT DROP;
        """)

        copy_sql = f"""
            COPY trips_staging ({COLUMNS})
            FROM STDIN
            WITH (FORMAT CSV, HEADER TRUE, NULL '');
        """
        with csv_path.open("r", encoding="utf-8-sig", newline="") as file:
            with cur.copy(copy_sql) as copy:
                while chunk := file.read(1024 * 1024):
                    copy.write(chunk)

        cur.execute("SELECT COUNT(*) FROM trips_staging")
        staged = cur.fetchone()[0]

        cur.execute(
            """
            SELECT COUNT(*)
            FROM trips_staging
            WHERE to_char(started_at, 'YYYY-MM') <> %s
            """,
            (month,),
        )
        outside_month = cur.fetchone()[0]

        if staged == 0 or outside_month > staged * MAX_OUTSIDE_SHARE:
            cur.execute("""
                SELECT to_char(started_at, 'YYYY-MM'), COUNT(*)
                FROM trips_staging
                GROUP BY 1
                ORDER BY 2 DESC
                LIMIT 5
            """)
            found = ", ".join(f"{m}: {n:,}" for m, n in cur.fetchall())
            # Raising inside conn.transaction() rolls it back.
            raise RuntimeError(
                f"{outside_month:,} of {staged:,} trips don't start in "
                f"{month} (months found: {found or 'none'}). "
                "Nothing loaded; check the CSV is the right file."
            )

        cur.execute(f"""
            INSERT INTO trips ({COLUMNS})
            SELECT {COLUMNS}
            FROM trips_staging
            ON CONFLICT (ride_id) DO NOTHING;
        """)
        inserted = cur.rowcount

    return staged, inserted, outside_month


def run_script(script):
    result = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script)],
        cwd=PROJECT_ROOT,
    )
    return result.returncode


# --------------------------------------------------
# Main
# --------------------------------------------------

def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    month_re = re.compile(r"\d{4}-(0[1-9]|1[0-2])")

    if (len(args) != 2
            or not all(month_re.fullmatch(a) for a in args)
            or args[0] > args[1]
            or not flags <= {"--skip-rebuild"}):
        sys.exit("Usage: backfill_trips.py FIRST_MONTH LAST_MONTH "
                 "[--skip-rebuild]   (e.g. 2025-01 2025-12)")

    months = month_range(*args)
    skip_rebuild = "--skip-rebuild" in flags

    password = keyring.get_password("DivvyWorkbench", "postgres")
    if password is None:
        sys.exit("PostgreSQL credentials not found in Windows Credential Manager.")

    print(f"BACKFILL: {months[0]} to {months[-1]} ({len(months)} months)")
    print("=" * 55)
    run_start = time.time()

    results = {}   # month -> (staged, inserted, outside) or error text

    with psycopg.connect(
        dbname="divvy_workbench",
        user="postgres",
        password=password,
        host="localhost",
        port=5432,
        autocommit=True,   # each month commits in its own transaction
    ) as conn:

        for i, month in enumerate(months, 1):
            print(f"\n[{i}/{len(months)}] {month}")
            step_start = time.time()
            csv_path = csv_path_for(month)

            try:
                if csv_path.is_file():
                    print(f"  Using existing {csv_path.name}")
                else:
                    print("  Downloading...")
                    download_csv(month)
                    size_mb = csv_path.stat().st_size / 1e6
                    print(f"  Saved {csv_path.name} ({size_mb:,.0f} MB)")

                print("  Loading into trips...")
                staged, inserted, outside = load_month(conn, month, csv_path)
                results[month] = (staged, inserted, outside)
                print(f"  Staged {staged:,} | inserted {inserted:,} | "
                      f"duplicates {staged - inserted:,} | "
                      f"outside month {outside:,} "
                      f"({time.time() - step_start:.0f}s)")

            except Exception as error:
                results[month] = str(error)
                print(f"  SKIPPED: {error}")

        print("\nANALYZE trips...")
        conn.execute("ANALYZE trips;")

    # ----- Load summary -----
    loaded = {m: r for m, r in results.items() if isinstance(r, tuple)}
    failed = {m: r for m, r in results.items() if isinstance(r, str)}
    total_inserted = sum(r[1] for r in loaded.values())

    print("\nLOAD SUMMARY")
    print("=" * 55)
    print(f"{'Month':<9}{'Staged':>12}{'Inserted':>12}{'Dupes':>10}{'Outside':>10}")
    for month in months:
        r = results[month]
        if isinstance(r, tuple):
            staged, inserted, outside = r
            print(f"{month:<9}{staged:>12,}{inserted:>12,}"
                  f"{staged - inserted:>10,}{outside:>10,}")
        else:
            print(f"{month:<9}  FAILED (see above)")
    print(f"Total inserted: {total_inserted:,}")

    if skip_rebuild:
        print("\n--skip-rebuild: not rebuilding matching or app tables.")
    elif total_inserted == 0:
        print("\nNothing new inserted; skipping the rebuilds.")
    else:
        # ----- Rebuild once -----
        for script in ["build_station_matches.py", "build_app_tables.py"]:
            print(f"\nRunning {script}...")
            step_start = time.time()
            code = run_script(script)
            if code != 0:
                sys.exit(f"\nBACKFILL STOPPED: {script} failed "
                         f"(exit code {code}). Trips are loaded; "
                         "fix and rerun the script.")
            print(f"Step time: {time.time() - step_start:.0f}s")

        # ----- Matching review -----
        print(f"\nMATCHING REVIEW: backfilled IDs/names whose classic-bike "
              f"trips sit > {REVIEW_METERS} m from the matched station")
        with psycopg.connect(
            dbname="divvy_workbench", user="postgres", password=password,
            host="localhost", port=5432,
        ) as conn, conn.cursor() as cur:
            cur.execute(REVIEW_SQL, {
                "first": f"{months[0]}-01",
                "after": f"{next_month(months[-1])}-01",
                "meters": REVIEW_METERS,
            })
            flagged = cur.fetchall()

        for trip_id, trip_name, method, station_name, dist, n in flagged:
            print(f"{trip_id} | {trip_name} -> {station_name} "
                  f"({method}, {dist:,.0f} m, {n:,} endpoints)")
        if not flagged:
            print("None")
        else:
            print("Each line may be a reused ID or a station that moved. "
                  "Check before trusting those stations' 2025 numbers.")

    print(f"\nTotal time: {(time.time() - run_start) / 60:.1f} min")

    if failed:
        print(f"\nBACKFILL FINISHED WITH {len(failed)} SKIPPED MONTH(S): "
              + ", ".join(failed))
        print("Fix those months, then rerun just that range.")
        sys.exit(1)

    print("\nBACKFILL COMPLETE. Restart Streamlit (queries are cached for 1 h).")


if __name__ == "__main__":
    main()