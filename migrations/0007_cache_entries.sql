-- Create cache_entries table for geocoding and other cached data
CREATE TABLE IF NOT EXISTS cache_entries (
    namespace VARCHAR,
    key VARCHAR,
    value TEXT,
    created_at INTEGER,
    ttl_seconds INTEGER,
    last_access INTEGER,
    PRIMARY KEY (namespace, key)
);
