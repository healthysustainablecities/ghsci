-- 0002_extensions.sql

-- Install & load DuckDB’s spatial (GIS) extension
INSTALL spatial;
LOAD spatial;

-- DuckDB has built-in JSON support—no separate hstore needed.
INSTALL httpfs;
LOAD httpfs;
