"""Core database schema definitions for the storage system."""

from .schema_registry import register_schema


@register_schema("table_metadata")
def create_table_metadata_schema(connection):
    """Create table metadata schema."""
    connection.execute(
        """
    CREATE TABLE IF NOT EXISTS table_metadata (
        table_name VARCHAR NOT NULL,
        schema_name VARCHAR NOT NULL,
        data_type VARCHAR NOT NULL,
        metadata VARCHAR NOT NULL,
        created_at TIMESTAMP DEFAULT NOW(),
        updated_at TIMESTAMP DEFAULT NOW(),
        PRIMARY KEY (table_name, schema_name)
    )
    """
    )

    # Create index if it doesn't exist
    try:
        connection.execute(
            """
        CREATE INDEX IF NOT EXISTS idx_table_metadata_lookup
        ON table_metadata(table_name, schema_name)
        """
        )
    except Exception as e:
        # Index might already exist or have a different name
        pass


@register_schema("crs_metadata")
def create_crs_schema(connection):
    """Create CRS metadata schema."""
    connection.execute(
        """
    CREATE TABLE IF NOT EXISTS crs_schema (
        table_name VARCHAR NOT NULL,
        schema_name VARCHAR NOT NULL,
        crs VARCHAR NOT NULL,
        geometry_column VARCHAR,
        spatial_type VARCHAR,
        created_at TIMESTAMP DEFAULT (NOW()),
        updated_at TIMESTAMP DEFAULT (NOW()),
        PRIMARY KEY (table_name, schema_name)
    )
    """
    )

    # Create index if it doesn't exist
    try:
        connection.execute(
            """
        CREATE INDEX IF NOT EXISTS idx_crs_schema_lookup
        ON crs_schema(table_name, schema_name)
        """
        )
    except Exception as e:
        # Index might already exist or have a different name
        pass
