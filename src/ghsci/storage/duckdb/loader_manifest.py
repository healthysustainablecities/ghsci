"""Durable per-loader output manifest (see migration 0011).

Written once per SUCCEEDED ingestion run; read when a later apply reuses that
run's identity, so the runner can rehydrate a lightweight ``LoaderRunResult``
instead of re-deriving and rewriting canonical rows. Best-effort on the write
side (a missing manifest only costs the old full-recompute path) and
paranoid on the read side (the caller re-validates the stored feature
digests against canonical state before trusting it).
"""

from __future__ import annotations

import json
from typing import Any

import duckdb
from pydantic import BaseModel, ConfigDict

from ghsci.storage.duckdb._shared import fetch_one_dict


class LoaderOutputManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ingestion_run_id: str
    integration_role: str
    produced_feature_types: list[str] = []
    feature_digests: dict[str, str] = {}
    feature_count: int = 0
    observation_count: int = 0
    relationship_count: int = 0
    batch_details_json: dict[str, Any] = {}
    standardized_asset_json: dict[str, Any] | None = None
    raw_asset_json: dict[str, Any] | None = None


_COLUMNS = (
    "ingestion_run_id, integration_role, produced_feature_types, "
    "feature_digests_json, feature_count, observation_count, "
    "relationship_count, batch_details_json, standardized_asset_json, "
    "raw_asset_json"
)


class DuckdbLoaderManifestRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def commit_manifest(self, manifest: LoaderOutputManifest) -> None:
        self._con.execute(
            "INSERT OR REPLACE INTO catalog.loader_output_manifest "  # noqa: S608 - constant columns
            f"({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                manifest.ingestion_run_id,
                manifest.integration_role,
                json.dumps(manifest.produced_feature_types),
                json.dumps(manifest.feature_digests),
                manifest.feature_count,
                manifest.observation_count,
                manifest.relationship_count,
                json.dumps(manifest.batch_details_json),
                (
                    json.dumps(manifest.standardized_asset_json)
                    if manifest.standardized_asset_json is not None
                    else None
                ),
                (
                    json.dumps(manifest.raw_asset_json)
                    if manifest.raw_asset_json is not None
                    else None
                ),
            ],
        )

    def get_manifest(self, ingestion_run_id: str) -> LoaderOutputManifest | None:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.loader_output_manifest "  # noqa: S608 - constant columns
                "WHERE ingestion_run_id = ?",
                [ingestion_run_id],
            )
        )
        if row is None:
            return None
        return LoaderOutputManifest(
            ingestion_run_id=str(row["ingestion_run_id"]),
            integration_role=row["integration_role"],
            produced_feature_types=json.loads(row["produced_feature_types"] or "[]"),
            feature_digests=json.loads(row["feature_digests_json"] or "{}"),
            feature_count=int(row["feature_count"] or 0),
            observation_count=int(row["observation_count"] or 0),
            relationship_count=int(row["relationship_count"] or 0),
            batch_details_json=json.loads(row["batch_details_json"] or "{}"),
            standardized_asset_json=(
                json.loads(row["standardized_asset_json"])
                if row["standardized_asset_json"] is not None
                else None
            ),
            raw_asset_json=(
                json.loads(row["raw_asset_json"])
                if row["raw_asset_json"] is not None
                else None
            ),
        )


__all__ = ["DuckdbLoaderManifestRepository", "LoaderOutputManifest"]
