-- Migration: 0003_crs_schema.sql
-- Add CRS metadata management table

CREATE TABLE IF NOT EXISTS crs_schema (
    table_name VARCHAR NOT NULL,
    schema_name VARCHAR NOT NULL,
    crs VARCHAR NOT NULL,
    geometry_column VARCHAR,
    spatial_type VARCHAR,
    created_at TIMESTAMP DEFAULT (NOW()),
    updated_at TIMESTAMP DEFAULT (NOW()),
    PRIMARY KEY (table_name, schema_name)
);

-- Index for efficient lookups
CREATE INDEX IF NOT EXISTS idx_crs_schema_lookup 
ON crs_schema(table_name, schema_name);

-- Add comment for documentation
COMMENT ON TABLE crs_schema IS 'CRS metadata for spatial tables - remove when DuckDB supports native CRS'; 