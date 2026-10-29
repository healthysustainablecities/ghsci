"""Durable per-loader output manifest — the Postgres half.

Same contract as the DuckDB adapter it mirrors: written once per SUCCEEDED
ingestion run, read when a later apply reuses that run's identity, best-effort
on the write side and re-validated by the caller on the read side. The model
is shared in storage.interfaces.loader_manifest; neither adapter owns it.

[D1] differences from the mirror: every row carries ``project_id`` (stamped
here, filtered here), and ``ingestion_run_id`` is a real foreign key — a
manifest for a run that does not exist is refused by the schema instead of
sitting unreachable.
"""

from __future__ import annotations

from uuid import UUID

from psycopg.types.json import Jsonb

from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.loader_manifest import LoaderOutputManifest
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor

_COLUMNS = (
    "ingestion_run_id, integration_role, produced_feature_types, "
    "feature_digests_json, feature_count, observation_count, "
    "relationship_count, batch_details_json, standardized_asset_json, "
    "raw_asset_json, manifest_version, required_artifacts_json"
)


class PostgresLoaderManifestRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

    def commit_manifest(self, manifest: LoaderOutputManifest) -> None:
        # ON CONFLICT DO UPDATE is the baseline's INSERT OR REPLACE: one
        # manifest per run, and a re-persisted run overwrites its own row
        # rather than erroring or duplicating.
        with self._connections.connection() as conn:
            conn.execute(
                f"INSERT INTO loader_output_manifest (project_id, {_COLUMNS}) "  # noqa: S608 - constant columns
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (ingestion_run_id) DO UPDATE SET "
                "integration_role = EXCLUDED.integration_role, "
                "produced_feature_types = EXCLUDED.produced_feature_types, "
                "feature_digests_json = EXCLUDED.feature_digests_json, "
                "feature_count = EXCLUDED.feature_count, "
                "observation_count = EXCLUDED.observation_count, "
                "relationship_count = EXCLUDED.relationship_count, "
                "batch_details_json = EXCLUDED.batch_details_json, "
                "standardized_asset_json = EXCLUDED.standardized_asset_json, "
                "raw_asset_json = EXCLUDED.raw_asset_json, "
                "manifest_version = EXCLUDED.manifest_version, "
                "required_artifacts_json = EXCLUDED.required_artifacts_json",
                (
                    self._project_id,
                    UUID(manifest.ingestion_run_id),
                    manifest.integration_role,
                    Jsonb(manifest.produced_feature_types),
                    Jsonb(manifest.feature_digests),
                    manifest.feature_count,
                    manifest.observation_count,
                    manifest.relationship_count,
                    Jsonb(manifest.batch_details_json),
                    (
                        None
                        if manifest.standardized_asset_json is None
                        else Jsonb(manifest.standardized_asset_json)
                    ),
                    (
                        None
                        if manifest.raw_asset_json is None
                        else Jsonb(manifest.raw_asset_json)
                    ),
                    manifest.manifest_version,
                    Jsonb(manifest.model_dump(mode="json")["required_artifacts"]),
                ),
            )

    def get_manifest(self, ingestion_run_id: str) -> LoaderOutputManifest | None:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM loader_output_manifest "  # noqa: S608 - constant columns
                "WHERE project_id = %s AND ingestion_run_id = %s",
                (self._project_id, UUID(ingestion_run_id)),
            )
            row = cur.fetchone()
        if row is None:
            return None
        # JSONB arrives already parsed — psycopg loads it — so unlike the
        # mirror there is no json.loads here, and the NOT NULL DEFAULTs make
        # the ``or`` fallbacks unreachable rather than load-bearing.
        return LoaderOutputManifest(
            ingestion_run_id=str(row["ingestion_run_id"]),
            manifest_version=row["manifest_version"],
            required_artifacts=row["required_artifacts_json"],
            integration_role=row["integration_role"],
            produced_feature_types=row["produced_feature_types"],
            feature_digests=row["feature_digests_json"],
            feature_count=int(row["feature_count"]),
            observation_count=int(row["observation_count"]),
            relationship_count=int(row["relationship_count"]),
            batch_details_json=row["batch_details_json"],
            standardized_asset_json=row["standardized_asset_json"],
            raw_asset_json=row["raw_asset_json"],
        )


__all__ = ["PostgresLoaderManifestRepository"]
