-- Migration 0012: Drop cache_entries table
-- The cache system has been migrated to use diskcache and cachetools
-- instead of DuckDB for caching. This table is no longer needed.

DROP TABLE IF EXISTS cache_entries;
