"""Actual row-write readbacks prune other projects' partitions."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import open_backend, open_project
from tests.contract.test_layer_transport_contract import (
    _feature_write_at,
    _seed_types_only,
)


def test_write_readbacks_prune_other_projects(tmp_path: Path, monkeypatch: Any) -> None:
    pytest.importorskip("psycopg")
    from ghsci_server.storage_postgres._connection import _RecordingCursor
    from ghsci_server.storage_postgres._partitions import partition_name

    captured: list[tuple[str, Any]] = []
    execute = _RecordingCursor.execute

    def record(self: Any, query: Any, params: Any = None, **kwargs: Any) -> Any:
        if (
            isinstance(query, str)
            and query.startswith("SELECT")
            and "id = ANY(%s)" in query
        ):
            captured.append((query, params))
        return execute(self, query, params, **kwargs)

    with open_backend("postgres", tmp_path) as db:
        b = open_project(db).backend
        other = open_project(db).backend
        ft, src, run = _seed_types_only(b)
        monkeypatch.setattr(_RecordingCursor, "execute", record)
        rows = b.feature.bulk_insert_features(
            [
                _feature_write_at(
                    ftype_id=ft, src_id=src, run_id=run, record_ref=str(x), x0=x
                )
                for x in (0.0, 10.0)
            ]
        )
        b.observation.bulk_upsert_current_observations(
            [
                ObservationWrite(
                    feature_id=rows[0].id,
                    source_id=src,
                    ingestion_run_id=run,
                    attribute_key="population_total",
                    value_type="numeric",
                    value_numeric=1.0,
                    valid_from=datetime.now(UTC),
                )
            ]
        )
        b.feature_relationship.bulk_upsert_current_relationships(
            [
                RelationshipWrite(
                    parent_feature_id=rows[0].id,
                    child_feature_id=rows[1].id,
                    relationship_kind="spatial_containment",
                    derived_from_ingestion_run_id=run,
                    valid_from=datetime.now(UTC),
                )
            ]
        )
        # Endpoint and generation validation may add reads; exercise all of
        # them without pinning an incidental statement count.
        assert len(captured) >= 3
        with db._connections.connection() as conn:
            for query, params in captured:
                plan = json.dumps(
                    conn.execute("EXPLAIN (FORMAT JSON) " + query, params).fetchone()[0]
                )
                for table in (
                    "feature",
                    "observation",
                    "observation_lineage",
                    "feature_relationship",
                ):
                    assert partition_name(table, other.project_id) not in plan
                assert "Append" not in plan
