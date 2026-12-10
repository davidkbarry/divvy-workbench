
-- 1. One record for every feed collection
CREATE TABLE IF NOT EXISTS station_status_collections (
    collection_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    collected_at TIMESTAMPTZ NOT NULL,
    feed_last_updated TIMESTAMPTZ NOT NULL,
    feed_ttl INTEGER,
    gbfs_version TEXT NOT NULL,
    source_file TEXT NOT NULL,
    station_count INTEGER NOT NULL
);


-- 2. One record per station per collection
CREATE TABLE IF NOT EXISTS station_status (
    collection_id BIGINT NOT NULL
        REFERENCES station_status_collections(collection_id),

    station_id TEXT NOT NULL,

    num_bikes_available INTEGER,
    num_bikes_disabled INTEGER,
    num_docks_available INTEGER,
    num_docks_disabled INTEGER,

    is_installed BOOLEAN,
    is_renting BOOLEAN,
    is_returning BOOLEAN,

    last_reported TIMESTAMPTZ,

    num_ebikes_available INTEGER,
    num_scooters_available INTEGER,
    num_scooters_unavailable INTEGER,

    raw_data JSONB NOT NULL,

    PRIMARY KEY (collection_id, station_id)
);


-- 3. Vehicle-type breakdown per station per collection
CREATE TABLE IF NOT EXISTS station_vehicle_status (
    collection_id BIGINT NOT NULL,
    station_id TEXT NOT NULL,
    vehicle_type_id TEXT NOT NULL,
    vehicle_count INTEGER NOT NULL,

    PRIMARY KEY (collection_id, station_id, vehicle_type_id),

    FOREIGN KEY (collection_id, station_id)
        REFERENCES station_status(collection_id, station_id)
);


-- Indexes for common historical queries
CREATE INDEX IF NOT EXISTS idx_station_status_station_time
    ON station_status(station_id, collection_id);

CREATE INDEX IF NOT EXISTS idx_station_collections_collected_at
    ON station_status_collections(collected_at);
