"""
Build the `station_matches` lookup table (and `retired_stations`).

Matches every trip_station_id + trip_station_name combo found in `trips`
to a station:
  1. short_name  trip station ID = stations.short_name
  2. name        normalized for case and whitespace
  3. same_id     the combo's trip station ID has other combos matched by
                 short_name/name; the combo gets the nearest of those
                 stations, if its trips are within SAME_ID_MAX_METERS of it
                 (SAME_ID_MAX_METERS_ROUNDED if the combo has only rounded
                 coordinates). A combo with no coordinates gets the station
                 only if there is exactly one.
  4. location    the combo's trip station ID, located from the precise
                 coordinates of its unmatched combos, is within
                 LOCATION_MATCH_METERS of a current station, except IDs in
                 LOCATION_MATCH_EXCLUDE
  5. retired     no current station nearby (or only rounded coordinates):
                 added to `retired_stations`. Trip station IDs with the same
                 name within RETIRED_MERGE_METERS of each other become one
                 retired station (e.g. an old ID and its CHI... ID for a
                 station that later closed), named and located after the
                 most recently used ID, with ID retired-<that trip station ID>.
Test/staff stations are left `unmatched`.

Rounded coordinates: some older e-bike trips have coordinates rounded to
2 decimals, which can be off by up to ~690 m. Locations use precise
coordinates when a combo has any, and rounded ones only as a fallback.
A combo is never located from other combos' trips (trip station IDs were
sometimes reused for stations kilometers apart).

Also maintains the `all_stations` view (current + retired stations).

Rebuilds from scratch each run; run after each monthly trip load
(monthly_refresh.py does this).
"""

import keyring
import psycopg


LOCATION_MATCH_METERS = 25

# same_id: max distance from the combo's trips to the station it gets.
# Stations that moved and were renamed but kept their trip station ID are
# up to ~230 m away; reused trip station IDs are kilometers away.
SAME_ID_MAX_METERS = 300
# For combos with only rounded coordinates (up to ~690 m of rounding error).
SAME_ID_MAX_METERS_ROUNDED = 1000

# Retired trip station IDs with the same name are merged into one retired
# station if within this distance of each other (same limits as same_id).
RETIRED_MERGE_METERS = SAME_ID_MAX_METERS
RETIRED_MERGE_METERS_ROUNDED = SAME_ID_MAX_METERS_ROUNDED

# Trip station IDs that should never be location-matched, because the
# nearby current station is a different station. These become retired.
LOCATION_MATCH_EXCLUDE = [
    "CHI01744",  # St. Clair St & Erie St 1 (next to St. Clair St & Erie St 2)
]


def rounded(lat, lng):
    """SQL test: coordinates have 2 or fewer decimal places."""
    return (f"({lat}::numeric = round({lat}::numeric, 2) "
            f"AND {lng}::numeric = round({lng}::numeric, 2))")


def distance(lat1, lng1, lat2, lng2):
    """SQL expression: approximate distance in meters."""
    return (f"111320 * sqrt(power({lat1} - {lat2}, 2) "
            f"+ power(({lng1} - {lng2}) * cos(radians({lat2})), 2))")


CREATE_SQL = """
    CREATE TABLE IF NOT EXISTS station_matches (
        trip_station_id   text        NOT NULL,
        trip_station_name text        NOT NULL,
        station_id        text,
        match_method      text        NOT NULL,
        trip_count        integer     NOT NULL,
        updated_at        timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (trip_station_id, trip_station_name)
    );

    CREATE TABLE IF NOT EXISTS retired_stations (
        station_id      text PRIMARY KEY,
        trip_station_id text NOT NULL,
        name            text,
        lat             double precision,
        lon             double precision,
        first_trip_at   timestamp,
        last_trip_at    timestamp,
        trip_count      integer,
        updated_at      timestamptz NOT NULL DEFAULT now()
    );

    CREATE OR REPLACE VIEW all_stations AS
    SELECT station_id::text   AS station_id,
           name,
           short_name,
           lat::float8        AS lat,
           lon::float8        AS lon,
           capacity,
           FALSE              AS is_retired,
           NULL::timestamp    AS last_trip_at
    FROM stations
    UNION ALL
    SELECT station_id,
           name,
           trip_station_id,
           lat,
           lon,
           NULL::integer,
           TRUE,
           last_trip_at
    FROM retired_stations;
"""

BUILD_SQL = r"""
    WITH trip_stations AS (
        SELECT start_station_id AS trip_station_id,
               COALESCE(start_station_name, '') AS trip_station_name
        FROM trips
        WHERE start_station_id IS NOT NULL

        UNION ALL

        SELECT end_station_id,
               COALESCE(end_station_name, '')
        FROM trips
        WHERE end_station_id IS NOT NULL
    ),
    combos AS (
        SELECT trip_station_id, trip_station_name, COUNT(*) AS trip_count
        FROM trip_stations
        GROUP BY 1, 2
    ),
    by_short_name AS (
        SELECT short_name,
               MIN(station_id::text) AS station_id,
               COUNT(*) AS n
        FROM stations
        WHERE short_name IS NOT NULL
        GROUP BY short_name
    ),
    by_name AS (
        SELECT lower(regexp_replace(trim(name), '\s+', ' ', 'g')) AS norm_name,
               MIN(station_id::text) AS station_id,
               COUNT(*) AS n
        FROM stations
        GROUP BY 1
    )
    INSERT INTO station_matches (
        trip_station_id, trip_station_name,
        station_id, match_method, trip_count
    )
    SELECT
        c.trip_station_id,
        c.trip_station_name,
        CASE
            WHEN s.n = 1 THEN s.station_id
            WHEN nm.n = 1 THEN nm.station_id
        END,
        CASE
            WHEN s.n = 1 THEN 'short_name'
            WHEN nm.n = 1 THEN 'name'
            WHEN COALESCE(s.n, 0) > 1 OR COALESCE(nm.n, 0) > 1 THEN 'ambiguous'
            ELSE 'unmatched'
        END,
        c.trip_count
    FROM combos c
    LEFT JOIN by_short_name s
           ON s.short_name = c.trip_station_id
    LEFT JOIN by_name nm
           ON nm.norm_name =
              lower(regexp_replace(trim(c.trip_station_name), '\s+', ' ', 'g'));
"""

# Location of every combo still unmatched after short_name/name, from its
# own trips (starts and ends): median of precise coordinates if it has any,
# else median of rounded ones.
COMBO_LOCATE_SQL = f"""
    CREATE TEMP TABLE combo_locations ON COMMIT DROP AS
    WITH combos AS (
        SELECT trip_station_id, trip_station_name
        FROM station_matches
        WHERE match_method = 'unmatched'
    ),
    endpoints AS (
        SELECT c.trip_station_id, c.trip_station_name,
               t.start_lat::float8 AS lat,
               t.start_lng::float8 AS lng,
               {rounded('t.start_lat', 't.start_lng')} AS is_rounded
        FROM trips t
        JOIN combos c
          ON c.trip_station_id   = t.start_station_id
         AND c.trip_station_name = COALESCE(t.start_station_name, '')
        WHERE t.start_lat IS NOT NULL AND t.start_lng IS NOT NULL

        UNION ALL

        SELECT c.trip_station_id, c.trip_station_name,
               t.end_lat::float8,
               t.end_lng::float8,
               {rounded('t.end_lat', 't.end_lng')}
        FROM trips t
        JOIN combos c
          ON c.trip_station_id   = t.end_station_id
         AND c.trip_station_name = COALESCE(t.end_station_name, '')
        WHERE t.end_lat IS NOT NULL AND t.end_lng IS NOT NULL
    ),
    agg AS (
        SELECT trip_station_id, trip_station_name,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lat)
                   FILTER (WHERE NOT is_rounded) AS p_lat,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lng)
                   FILTER (WHERE NOT is_rounded) AS p_lng,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lat) AS r_lat,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY lng) AS r_lng
        FROM endpoints
        GROUP BY 1, 2
    )
    SELECT trip_station_id, trip_station_name,
           COALESCE(p_lat, r_lat) AS lat,
           COALESCE(p_lng, r_lng) AS lng,
           p_lat IS NULL AS rounded_only
    FROM agg;
"""

# same_id candidates: every station the combo's trip station ID matched by
# short_name/name, with the distance from the combo's location (NULL if the
# combo has no coordinates).
SAME_ID_CANDIDATES_SQL = f"""
    CREATE TEMP TABLE same_id_candidates ON COMMIT DROP AS
    WITH matched AS (
        SELECT DISTINCT trip_station_id, station_id
        FROM station_matches
        WHERE match_method IN ('short_name', 'name')
    ),
    unmatched AS (
        SELECT trip_station_id, trip_station_name, trip_count
        FROM station_matches
        WHERE match_method = 'unmatched'
    )
    SELECT u.trip_station_id,
           u.trip_station_name,
           u.trip_count,
           m.station_id,
           s.name AS station_name,
           l.rounded_only,
           {distance('s.lat::float8', 's.lon::float8', 'l.lat', 'l.lng')}
               AS dist_m,
           COUNT(*) OVER (
               PARTITION BY u.trip_station_id, u.trip_station_name
           ) AS n_candidates
    FROM unmatched u
    JOIN matched m USING (trip_station_id)
    JOIN stations s ON s.station_id::text = m.station_id
    LEFT JOIN combo_locations l USING (trip_station_id, trip_station_name);
"""

# Nearest acceptable candidate per combo.
SAME_ID_PICK_SQL = """
    CREATE TEMP TABLE same_id_picks ON COMMIT DROP AS
    SELECT DISTINCT ON (trip_station_id, trip_station_name) *
    FROM same_id_candidates
    WHERE (dist_m IS NULL AND n_candidates = 1)
       OR dist_m <= CASE WHEN rounded_only THEN %(rounded)s
                         ELSE %(precise)s END
    ORDER BY trip_station_id, trip_station_name, dist_m NULLS LAST;
"""

SAME_ID_APPLY_SQL = """
    UPDATE station_matches m
    SET station_id = p.station_id,
        match_method = 'same_id'
    FROM same_id_picks p
    WHERE m.trip_station_id   = p.trip_station_id
      AND m.trip_station_name = p.trip_station_name
      AND m.match_method = 'unmatched';
"""

# Location of each still-unmatched trip ID, from the trips of its unmatched
# combos only: median of precise coordinates if any, else rounded ones.
LOCATE_SQL = rf"""
    CREATE TEMP TABLE unmatched_locations ON COMMIT DROP AS
    WITH unmatched_combos AS (
        SELECT trip_station_id, trip_station_name
        FROM station_matches
        WHERE match_method = 'unmatched'
    ),
    endpoints AS (
        SELECT t.start_station_id   AS id,
               t.start_station_name AS name,
               t.start_lat::float8  AS lat,
               t.start_lng::float8  AS lng,
               t.started_at         AS at,
               {rounded('t.start_lat', 't.start_lng')} AS is_rounded
        FROM trips t
        JOIN unmatched_combos u
          ON u.trip_station_id   = t.start_station_id
         AND u.trip_station_name = COALESCE(t.start_station_name, '')
        WHERE t.start_lat IS NOT NULL AND t.start_lng IS NOT NULL

        UNION ALL

        SELECT t.end_station_id,
               t.end_station_name,
               t.end_lat::float8,
               t.end_lng::float8,
               t.ended_at,
               {rounded('t.end_lat', 't.end_lng')}
        FROM trips t
        JOIN unmatched_combos u
          ON u.trip_station_id   = t.end_station_id
         AND u.trip_station_name = COALESCE(t.end_station_name, '')
        WHERE t.end_lat IS NOT NULL AND t.end_lng IS NOT NULL
    ),
    agg AS (
        SELECT
            id,
            regexp_replace(
                mode() WITHIN GROUP (ORDER BY name),
                '^\[Archived\]\s*', ''
            ) AS name,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY lat)
                FILTER (WHERE NOT is_rounded) AS p_lat,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY lng)
                FILTER (WHERE NOT is_rounded) AS p_lng,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY lat) AS r_lat,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY lng) AS r_lng,
            MIN(at)  AS first_trip_at,
            MAX(at)  AS last_trip_at,
            COUNT(*) AS trip_count
        FROM endpoints
        GROUP BY id
    )
    SELECT id, name,
           COALESCE(p_lat, r_lat) AS lat,
           COALESCE(p_lng, r_lng) AS lng,
           p_lat IS NULL AS rounded_only,
           first_trip_at, last_trip_at, trip_count
    FROM agg;

    CREATE TEMP TABLE unmatched_nearest ON COMMIT DROP AS
    SELECT u.*,
           n.station_id AS nearest_id,
           n.name       AS nearest_name,
           n.dist_m
    FROM unmatched_locations u
    CROSS JOIN LATERAL (
        SELECT s.station_id::text AS station_id,
               s.name,
               {distance('s.lat::float8', 's.lon::float8', 'u.lat', 'u.lng')}
                   AS dist_m
        FROM stations s
        WHERE s.lat IS NOT NULL AND s.lon IS NOT NULL
        ORDER BY dist_m
        LIMIT 1
    ) n;
"""

# Only IDs located from precise coordinates can be location-matched.
LOCATION_MATCH_SQL = """
    UPDATE station_matches m
    SET station_id = n.nearest_id,
        match_method = 'location'
    FROM unmatched_nearest n
    WHERE m.trip_station_id = n.id
      AND m.match_method = 'unmatched'
      AND NOT n.rounded_only
      AND n.dist_m <= %s
      AND NOT (n.id = ANY(%s));
"""

# Trip station IDs still unmatched after location matching, minus
# test/staff/warehouse names (those stay unmatched).
RETIRED_CANDIDATES_SQL = r"""
    CREATE TEMP TABLE retired_candidates ON COMMIT DROP AS
    SELECT n.*,
           lower(regexp_replace(trim(n.name), '\s+', ' ', 'g')) AS norm_name
    FROM unmatched_nearest n
    WHERE EXISTS (
              SELECT 1 FROM station_matches m
              WHERE m.trip_station_id = n.id
                AND m.match_method = 'unmatched'
          )
      AND n.name !~* '\m(test|staff|warehouse)\M';
"""

# Each candidate joins the same-name candidate within the merge distance
# that was used most recently (ties: more trips), following one more hop
# so chains end at the same ID.
RETIRED_GROUPS_SQL = f"""
    CREATE TEMP TABLE retired_groups ON COMMIT DROP AS
    WITH pairs AS (
        SELECT a.id, b.id AS other_id, b.last_trip_at, b.trip_count
        FROM retired_candidates a
        JOIN retired_candidates b ON b.norm_name = a.norm_name
        WHERE a.id = b.id
           OR {distance('b.lat', 'b.lng', 'a.lat', 'a.lng')}
              <= CASE WHEN a.rounded_only OR b.rounded_only
                      THEN %(rounded)s ELSE %(precise)s END
    ),
    best AS (
        SELECT DISTINCT ON (id) id, other_id AS leader
        FROM pairs
        ORDER BY id, last_trip_at DESC, trip_count DESC, other_id
    )
    SELECT b1.id, COALESCE(b2.leader, b1.leader) AS leader
    FROM best b1
    LEFT JOIN best b2 ON b2.id = b1.leader;
"""

RETIRED_INSERT_SQL = """
    INSERT INTO retired_stations (
        station_id, trip_station_id, name, lat, lon,
        first_trip_at, last_trip_at, trip_count
    )
    SELECT 'retired-' || g.leader, g.leader, l.name, l.lat, l.lng,
           MIN(c.first_trip_at), MAX(c.last_trip_at), SUM(c.trip_count)
    FROM retired_groups g
    JOIN retired_candidates c ON c.id = g.id
    JOIN retired_candidates l ON l.id = g.leader
    GROUP BY g.leader, l.name, l.lat, l.lng;
"""

RETIRED_MATCH_SQL = """
    UPDATE station_matches m
    SET station_id = 'retired-' || g.leader,
        match_method = 'retired'
    FROM retired_groups g
    WHERE m.trip_station_id = g.id
      AND m.match_method = 'unmatched';
"""


def main():
    password = keyring.get_password("DivvyWorkbench", "postgres")

    if password is None:
        raise RuntimeError(
            "PostgreSQL credentials not found in Windows Credential Manager."
        )

    limits = {"precise": SAME_ID_MAX_METERS,
              "rounded": SAME_ID_MAX_METERS_ROUNDED}

    with psycopg.connect(
        dbname="divvy_workbench",
        user="postgres",
        password=password,
        host="localhost",
        port=5432,
    ) as conn:

        with conn.cursor() as cur:

            # Rebuild in one transaction: a failure leaves the old tables intact.
            cur.execute(CREATE_SQL)
            cur.execute("TRUNCATE station_matches, retired_stations;")
            cur.execute(BUILD_SQL)

            # same_id
            cur.execute(COMBO_LOCATE_SQL)
            cur.execute(SAME_ID_CANDIDATES_SQL)
            cur.execute(SAME_ID_PICK_SQL, limits)

            # Combos with candidates but none close enough.
            cur.execute("""
                SELECT DISTINCT ON (c.trip_station_id, c.trip_station_name)
                       c.trip_station_id, c.trip_station_name,
                       c.station_name, ROUND(c.dist_m::numeric),
                       c.rounded_only, c.trip_count
                FROM same_id_candidates c
                LEFT JOIN same_id_picks p
                  USING (trip_station_id, trip_station_name)
                WHERE p.trip_station_id IS NULL
                ORDER BY c.trip_station_id, c.trip_station_name,
                         c.dist_m NULLS LAST;
            """)
            same_id_rejected = sorted(cur.fetchall(), key=lambda r: -r[5])

            # Combos whose trip station ID matched several stations.
            cur.execute("""
                SELECT trip_station_id, trip_station_name, station_name,
                       ROUND(dist_m::numeric), rounded_only, trip_count,
                       n_candidates
                FROM same_id_picks
                WHERE n_candidates > 1
                ORDER BY trip_count DESC;
            """)
            same_id_multi = cur.fetchall()

            cur.execute("""
                SELECT COUNT(*) FILTER (WHERE rounded_only),
                       COUNT(*) FILTER (WHERE dist_m IS NULL)
                FROM same_id_picks;
            """)
            same_id_rounded, same_id_no_coords = cur.fetchone()

            cur.execute(SAME_ID_APPLY_SQL)

            # location / retired
            cur.execute(LOCATE_SQL)

            cur.execute(
                """
                SELECT id, name, nearest_name, ROUND(dist_m::numeric)
                FROM unmatched_nearest
                WHERE NOT rounded_only
                  AND dist_m <= %s
                  AND NOT (id = ANY(%s))
                ORDER BY trip_count DESC;
                """,
                (LOCATION_MATCH_METERS, LOCATION_MATCH_EXCLUDE),
            )
            location_matches = cur.fetchall()

            cur.execute(
                LOCATION_MATCH_SQL,
                (LOCATION_MATCH_METERS, LOCATION_MATCH_EXCLUDE),
            )
            cur.execute(RETIRED_CANDIDATES_SQL)
            cur.execute(RETIRED_GROUPS_SQL, {
                "precise": RETIRED_MERGE_METERS,
                "rounded": RETIRED_MERGE_METERS_ROUNDED,
            })
            cur.execute(RETIRED_INSERT_SQL)
            cur.execute(RETIRED_MATCH_SQL)

            cur.execute("""
                SELECT COUNT(*)
                FROM retired_candidates
                WHERE rounded_only;
            """)
            retired_rounded = cur.fetchone()[0]

            # Retired stations made from more than one trip station ID.
            cur.execute("""
                SELECT 'retired-' || g.leader, l.name,
                       string_agg(c.id || ' (' || c.first_trip_at::date
                                  || ' to ' || c.last_trip_at::date || ')',
                                  ', ' ORDER BY c.last_trip_at)
                FROM retired_groups g
                JOIN retired_candidates c ON c.id = g.id
                JOIN retired_candidates l ON l.id = g.leader
                GROUP BY g.leader, l.name
                HAVING COUNT(*) > 1
                ORDER BY SUM(c.trip_count) DESC;
            """)
            retired_merged = cur.fetchall()

            cur.execute("""
                SELECT trip_station_id, name, trip_count, last_trip_at::date
                FROM retired_stations
                ORDER BY trip_count DESC;
            """)
            retired = cur.fetchall()

            cur.execute("""
                SELECT match_method,
                       COUNT(*)        AS combos,
                       SUM(trip_count) AS trip_endpoints
                FROM station_matches
                GROUP BY 1
                ORDER BY 3 DESC;
            """)
            summary = cur.fetchall()

            cur.execute("""
                SELECT trip_station_id, trip_station_name, match_method, trip_count
                FROM station_matches
                WHERE match_method IN ('unmatched', 'ambiguous')
                ORDER BY trip_count DESC
                LIMIT 15;
            """)
            problems = cur.fetchall()

            cur.execute("""
                SELECT
                    COUNT(*) FILTER (WHERE start_station_id IS NULL),
                    COUNT(*) FILTER (WHERE end_station_id IS NULL),
                    COUNT(*)
                FROM trips;
            """)
            no_start, no_end, total_trips = cur.fetchone()

    total_endpoints = sum(row[2] for row in summary)

    print("\nSTATION MATCHING COMPLETE")
    print("=" * 55)
    print(f"{'Method':<12}{'Combos':>16}{'Trip endpoints':>16}{'Share':>9}")
    for method, combos, endpoints in summary:
        share = endpoints / total_endpoints if total_endpoints else 0
        print(f"{method:<12}{combos:>16,}{endpoints:>16,}{share:>9.1%}")

    print(f"\nSAME_ID: {same_id_rounded:,} combos accepted on rounded "
          f"coordinates (<= {SAME_ID_MAX_METERS_ROUNDED} m), "
          f"{same_id_no_coords:,} with no coordinates (only one candidate).")

    print(f"\nSAME_ID PICKS WHERE THE TRIP STATION ID MATCHED SEVERAL STATIONS "
          f"({len(same_id_multi)}; nearest acceptable one chosen):")
    for trip_id, trip_name, station_name, dist, rnd, count, n in same_id_multi[:40]:
        print(f"{trip_id} | {trip_name} -> {station_name} "
              f"({dist if dist is not None else '?'} m"
              f"{', rounded' if rnd else ''}, {n} candidates, "
              f"{count:,} endpoints)")
    if len(same_id_multi) > 40:
        print(f"... and {len(same_id_multi) - 40} more")
    if not same_id_multi:
        print("None")

    print(f"\nSAME_ID REJECTED (no candidate within {SAME_ID_MAX_METERS} m, "
          f"or {SAME_ID_MAX_METERS_ROUNDED} m if rounded; sent on to "
          "location matching / retired). Nearest candidate shown:")
    for trip_id, trip_name, station_name, dist, rnd, count in same_id_rejected:
        print(f"{trip_id} | {trip_name} -x-> {station_name} "
              f"({dist if dist is not None else '?'} m"
              f"{', rounded' if rnd else ''}, {count:,} endpoints)")
    if not same_id_rejected:
        print("None")

    print(f"\nLOCATION MATCHES (within {LOCATION_MATCH_METERS} m of a current station):")
    for trip_id, name, nearest, dist in location_matches:
        print(f"{trip_id} | {name} -> {nearest} ({dist} m)")
    if not location_matches:
        print("None")

    print(f"\nRETIRED STATIONS ({len(retired)}; {retired_rounded:,} trip station "
          "IDs had only rounded coordinates, so weren't location-matched):")
    for trip_id, name, count, last_date in retired[:15]:
        print(f"{trip_id} | {name} | {count:,} endpoints | last trip {last_date}")
    if len(retired) > 15:
        print(f"... and {len(retired) - 15} more")

    print(f"\nRETIRED STATIONS MERGED FROM SEVERAL TRIP STATION IDS "
          f"({len(retired_merged)}; same name, within {RETIRED_MERGE_METERS} m):")
    for station_id, name, members in retired_merged:
        print(f"{station_id} | {name} <- {members}")
    if not retired_merged:
        print("None")

    print("\nSTILL UNMATCHED / AMBIGUOUS:")
    for trip_id, trip_name, method, count in problems:
        print(f"{trip_id} | {trip_name} | {method} | {count:,} endpoints")
    if not problems:
        print("None")

    print("\nTRIPS WITH NO STATION (can't be matched):")
    print(f"No start station: {no_start:,} of {total_trips:,} trips")
    print(f"No end station:   {no_end:,} of {total_trips:,} trips")


if __name__ == "__main__":
    main()