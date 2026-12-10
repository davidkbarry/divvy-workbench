CREATE TABLE IF NOT EXISTS stations (
    station_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    short_name TEXT,
    lat DOUBLE PRECISION NOT NULL,
    lon DOUBLE PRECISION NOT NULL,
    capacity INTEGER,
    is_charging_station BOOLEAN,
    gbfs_version TEXT NOT NULL,
    feed_last_updated TIMESTAMPTZ NOT NULL,
    loaded_at TIMESTAMPTZ NOT NULL,
    raw_data JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stations_short_name
    ON stations(short_name);

CREATE INDEX IF NOT EXISTS idx_stations_name
    ON stations(name);