"""Postgres backend for the execution-class certification harness.

The server edition's half of ADR 0007 invariant 5. Same deterministic data as
the DuckDB seeder — the id derivations are byte-identical (``md5(...)::uuid``
and ``uuid5`` compute the same values in both engines), so the canonical result
snapshots of the two editions are comparable row for row — expressed in the
server schema's dialect: every table carries ``project_id``, geometry values
carry their SRID (the migration CHECK refuses SRID 0), and the fixture is a
SCHEMA in the target cluster rather than a file.

Trial isolation differs by necessity and is safe by the same mechanism the
DuckDB edition relies on: the worker deletes the certified slug's result sets
before computing, so each trial starts from the same logical state. The seeded
tables the digest covers (features, relationships, observations, the
sample-point upstream) are never written by a trial; the immutability check
hashes their counts rather than a file that does not exist.

What RSS means here is narrower than on DuckDB, on purpose: the sampled
process tree is the CLIENT — worker, kernels, adapters. The relational work
happens inside the Postgres server, whose memory is a server budget
(``work_mem``), not an artifact of this codebase's Python. The wall-clock gate
covers both sides; the memory gate covers the side this repository can regress.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from ghsci.indicators import indicator_registry
from ghsci.storage.ids import ProjectId

DSN_ENV = "GHSCI_TEST_POSTGRES_DSN"

_FINITE = (
    "(ir.value_numeric > '-Infinity'::float8 AND ir.value_numeric < 'Infinity'::float8)"
)


def require_dsn() -> str:
    dsn = os.environ.get(DSN_ENV)
    if not dsn:
        raise RuntimeError(
            f"{DSN_ENV} is not set; the Postgres certification leg needs a "
            "PostGIS-enabled cluster"
        )
    return dsn


def open_backend(schema: str) -> Any:
    from ghsci_server.storage_postgres import PostgresBackend

    return PostgresBackend(dsn=require_dsn(), schema=schema)


def schema_for(scale: str) -> str:
    return f"ghsci_cert_{scale}"


def seed_fixture(
    *,
    scale: str,
    n_cells: int,
    n_points: int,
    generator_version: int,
) -> dict[str, Any]:
    """Seed the certification schema; returns the manifest fields this backend
    owns. Drops and recreates the schema set, so `prepare` is the only writer
    of the seeded tables."""

    def deterministic_id(name: str) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"ghsci-certification-v{generator_version}:{scale}:{name}",
        )

    schema = schema_for(scale)
    project_id = ProjectId(deterministic_id("project"))
    backend = open_backend(schema)
    backend.drop_schemas()
    backend.close()
    backend = open_backend(schema)
    try:
        from datetime import UTC, datetime

        from ghsci.storage.interfaces.project_config import ProjectRecord

        backend.project_anchor.ensure(
            ProjectRecord(
                id=project_id,
                codename=f"cert-{scale}",
                name="Certification",
                created_at=datetime.now(UTC),
            )
        )
        pb = backend.open_project_backend(project_id)
        pb.indicator_catalog.sync(indicator_registry.to_manifest())

        ids = {
            name: str(deterministic_id(name))
            for name in ("source", "run", "region", "upstream")
        }
        with backend._connections.connection() as conn, conn.transaction():  # noqa: SLF001
            pid = str(project_id)
            conn.execute(
                "INSERT INTO data_source (id, project_id, slot_name, provider, "
                "storage_type, integration_role, loader, title, attribution, "
                "license) VALUES (%s, %s, 'cert', 'synthetic', 'vector', "
                "'custom', 'cert', 'Certification', 'tests', 'CC0-1.0')",
                (ids["source"], pid),
            )
            conn.execute(
                "INSERT INTO ingestion_run (id, project_id, source_id, "
                "orchestrator, phase_run_id, transformation_step, code_version, "
                "idempotency_key, status, config_snapshot_id) VALUES "
                "(%s, %s, %s, 'cert', gen_random_uuid(), 'derive', "
                "'certification-v1', 'cert-run', 'succeeded', gen_random_uuid())",
                (ids["run"], pid, ids["source"]),
            )
            conn.execute(
                "INSERT INTO feature_type "
                "(id, project_id, type_slug, name, geometry_family, "
                " parent_type_slug) VALUES "
                "(md5('cert-feature-type:region')::uuid, %s, "
                " 'region', 'Region', 'polygon', NULL), "
                "(md5('cert-feature-type:grid-cell')::uuid, %s, "
                " 'grid_cell', 'Grid cell', 'polygon', 'region'), "
                "(md5('cert-feature-type:sample-point')::uuid, %s, "
                " 'sample_point', 'Sample point', 'point', 'grid_cell')",
                (pid, pid, pid),
            )
            conn.execute(
                "CREATE TEMP TABLE _bench_grid ON COMMIT DROP AS "
                "SELECT i::bigint AS i, md5('cert-grid:' || i)::uuid AS id "
                "FROM generate_series(0, %s - 1) t(i)",
                (n_cells,),
            )
            conn.execute(
                "CREATE TEMP TABLE _bench_point ON COMMIT DROP AS "
                "SELECT i::bigint AS i, md5('cert-point:' || i)::uuid AS id, "
                "floor(i * %s::double precision / %s::double precision)::bigint "
                "AS cell_i FROM generate_series(0, %s - 1) t(i)",
                (n_cells, n_points, n_points),
            )
            conn.execute(
                "INSERT INTO feature (id, project_id, feature_type_id, "
                "type_slug, source_id, ingestion_run_id, geometry, "
                "source_record_ref, attributes_json, valid_from, is_current) "
                "SELECT %s::uuid, %s, ft.id, 'region', %s::uuid, %s::uuid, "
                "ST_GeomFromText('POLYGON((0 0,1 0,1 1,0 1,0 0))', 4326), "
                "'cert-region', '{}', now(), TRUE "
                "FROM feature_type ft "
                "WHERE ft.project_id = %s AND ft.type_slug = 'region'",
                (ids["region"], pid, ids["source"], ids["run"], pid),
            )
            conn.execute(
                "INSERT INTO feature (id, project_id, feature_type_id, "
                "type_slug, source_id, ingestion_run_id, geometry, "
                "source_record_ref, attributes_json, valid_from, is_current) "
                "SELECT g.id, %s, ft.id, 'grid_cell', %s::uuid, %s::uuid, "
                "ST_SetSRID(ST_Point(0, 0), 4326), 'cert-grid-' || g.i, "
                "'{\"analysis_region_overlap_fraction\":1.0}', now(), TRUE "
                "FROM _bench_grid g CROSS JOIN (SELECT id FROM feature_type "
                "WHERE project_id = %s AND type_slug = 'grid_cell') ft",
                (pid, ids["source"], ids["run"], pid),
            )
            conn.execute(
                "INSERT INTO feature (id, project_id, feature_type_id, "
                "type_slug, source_id, ingestion_run_id, geometry, "
                "source_record_ref, attributes_json, valid_from, is_current) "
                "SELECT p.id, %s, ft.id, 'sample_point', %s::uuid, %s::uuid, "
                "ST_SetSRID(ST_Point(0, 0), 4326), 'cert-point-' || p.i, "
                "'{}', now(), TRUE "
                "FROM _bench_point p CROSS JOIN (SELECT id FROM feature_type "
                "WHERE project_id = %s AND type_slug = 'sample_point') ft",
                (pid, ids["source"], ids["run"], pid),
            )
            conn.execute(
                "INSERT INTO feature_relationship (id, project_id, "
                "parent_feature_id, child_feature_id, relationship_kind, "
                "derived_from_ingestion_run_id, metadata_json, valid_from, "
                "is_current) "
                "SELECT md5('cert-point-grid-rel:' || p.i)::uuid, %s, "
                "g.id, p.id, 'spatial_containment', %s::uuid, '{}', now(), TRUE "
                "FROM _bench_point p JOIN _bench_grid g ON g.i = p.cell_i",
                (pid, ids["run"]),
            )
            conn.execute(
                "INSERT INTO feature_relationship (id, project_id, "
                "parent_feature_id, child_feature_id, relationship_kind, "
                "derived_from_ingestion_run_id, metadata_json, valid_from, "
                "is_current) "
                "SELECT md5('cert-grid-region-rel:' || g.i)::uuid, %s, "
                "%s::uuid, g.id, 'spatial_containment', %s::uuid, '{}', "
                "now(), TRUE FROM _bench_grid g",
                (pid, ids["region"], ids["run"]),
            )
            conn.execute(
                # `lineage_json` moved to `observation_lineage` in migration
                # 0010. This seeder wrote `'{}'`, which is exactly the value the
                # satellite does not store — an absent row and an empty object
                # are the same to every reader — so nothing replaces it.
                "INSERT INTO observation (id, project_id, feature_id, "
                "source_id, ingestion_run_id, attribute_key, value_type, "
                "value_numeric, unit, quality_flag, valid_from, "
                "is_current) "
                "SELECT md5('cert-population:' || g.i)::uuid, %s, g.id, "
                "%s::uuid, %s::uuid, 'population_total', 'numeric', "
                "50.0 + (g.i %% 4951), 'people', 'ok', now(), TRUE "
                "FROM _bench_grid g",
                (pid, ids["source"], ids["run"]),
            )
            conn.execute(
                "INSERT INTO indicator_result_set (id, project_id, "
                "indicator_slug, task_run_id, config_snapshot_id, "
                "parameters_hash, parameters_json, input_fingerprint, "
                "code_version, status, lineage_json, completed_at) VALUES "
                "(%s::uuid, %s, 'sp_walkability_index', gen_random_uuid(), "
                "gen_random_uuid(), 'cert-params', '{}', 'cert-upstream', "
                "'certification-v1', 'succeeded', '{}', now())",
                (ids["upstream"], pid),
            )
            conn.execute(
                "INSERT INTO indicator_result (id, project_id, result_set_id, "
                "feature_id, value_type, value_numeric, unit, quality_flag, "
                "status, lineage_json) "
                "SELECT md5('cert-upstream-result:' || p.i)::uuid, %s, "
                "%s::uuid, p.id, 'numeric', "
                "((p.i %% 2001)::double precision - 1000.0) / 100.0, "
                "'index', 'ok', 'ok', '{}' FROM _bench_point p",
                (pid, ids["upstream"]),
            )
            from ghsci_server.storage_postgres.input_generation import (
                bump_generations,
                feature_term,
                observation_term,
                relationship_term,
            )

            bump_generations(
                conn,
                project_id,
                [
                    feature_term("region"),
                    feature_term("grid_cell"),
                    feature_term("sample_point"),
                    observation_term("grid_cell", "population_total"),
                    relationship_term("sample_point", "spatial_containment"),
                    relationship_term("grid_cell", "spatial_containment"),
                ],
            )
        _ensure_weighted_upstream(backend, project_id)
        with backend._connections.connection() as conn:  # noqa: SLF001
            conn.execute(
                "ANALYZE feature, feature_relationship, observation, "
                "indicator_result, indicator_result_set"
            )
        digest = fixture_digest(backend, project_id)
    finally:
        backend.close()

    seeder_source = "".join(
        inspect.getsource(fn) for fn in (seed_fixture, _ensure_weighted_upstream)
    )
    fixture_identity = hashlib.sha256(
        json.dumps(
            {
                "backend": "postgres",
                "generator_version": generator_version,
                "scale": scale,
                "grid_cells": n_cells,
                "sample_points": n_points,
                "seeder_sha256": hashlib.sha256(seeder_source.encode()).hexdigest(),
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return {
        "backend": "postgres",
        "schema": schema,
        "dsn_env": DSN_ENV,
        "project_id": str(project_id),
        "fixture_identity": fixture_identity,
        "fixture_content_digest": digest,
    }


def _ensure_weighted_upstream(backend: Any, project_id: ProjectId) -> None:
    """The grid-level upstream the weighted rollup consumes, seeded at prepare
    time for the same reason as on DuckDB (its build must not pollute a
    measured trial). Derived by the same aggregate, in this dialect."""
    with backend._connections.connection() as conn, conn.transaction():  # noqa: SLF001
        existing = conn.execute(
            "SELECT 1 FROM indicator_result_set WHERE project_id = %s AND "
            "indicator_slug = 'local_walkability' AND status = 'succeeded'",
            (project_id,),
        ).fetchone()
        if existing is not None:
            return
        result_set_id = str(uuid5(NAMESPACE_URL, f"{project_id}:weighted-upstream"))
        conn.execute(
            "INSERT INTO indicator_result_set (id, project_id, indicator_slug, "
            "task_run_id, config_snapshot_id, parameters_hash, parameters_json, "
            "input_fingerprint, code_version, status, lineage_json, "
            "completed_at) VALUES (%s::uuid, %s, 'local_walkability', "
            "gen_random_uuid(), gen_random_uuid(), 'cert-weighted-params', "
            "'{}', 'cert-weighted-upstream', 'certification-v1', 'succeeded', "
            "'{}', now())",
            (result_set_id, project_id),
        )
        conn.execute(
            "INSERT INTO indicator_result (id, project_id, result_set_id, "
            "feature_id, value_type, value_numeric, unit, quality_flag, "
            "status, lineage_json) "
            "SELECT md5('cert-grid-upstream-result:' || fr.parent_feature_id)"
            "::uuid, %s, %s::uuid, fr.parent_feature_id, 'numeric', "
            "AVG(ir.value_numeric), 'index', 'ok', 'ok', '{}' "
            "FROM indicator_result ir "
            "JOIN indicator_result_set rs "
            "  ON rs.project_id = ir.project_id AND rs.id = ir.result_set_id "
            "JOIN feature_relationship fr "
            "  ON fr.project_id = ir.project_id "
            " AND fr.child_feature_id = ir.feature_id "
            "WHERE ir.project_id = %s "
            "  AND rs.indicator_slug = 'sp_walkability_index' "
            "  AND rs.status = 'succeeded' "
            "  AND fr.is_current AND fr.scenario_id IS NULL "
            "  AND fr.relationship_kind = 'spatial_containment' "
            "GROUP BY fr.parent_feature_id",
            (project_id, result_set_id, project_id),
        )


def fixture_digest(backend: Any, project_id: ProjectId) -> str:
    """Immutability witness over the tables trials never write: the seeded
    canonical rows and the sample-point upstream. The certified slugs' result
    sets are excluded — deleting and recomputing them IS the trial."""
    with backend._connections.connection() as conn:  # noqa: SLF001
        row = conn.execute(
            "SELECT "
            " (SELECT count(*) FROM feature WHERE project_id = %(p)s), "
            " (SELECT count(*) FROM feature_relationship WHERE project_id = %(p)s), "
            " (SELECT count(*) FROM observation WHERE project_id = %(p)s), "
            " (SELECT count(*) FROM indicator_result ir "
            "  JOIN indicator_result_set rs "
            "    ON rs.project_id = ir.project_id AND rs.id = ir.result_set_id "
            "  WHERE ir.project_id = %(p)s "
            "  AND rs.indicator_slug = 'sp_walkability_index')",
            {"p": str(project_id)},
        ).fetchone()
    return hashlib.sha256(json.dumps(list(row)).encode()).hexdigest()


# -- worker-side helpers (run inside the measured subprocess) ----------


def clear_slug_results(backend: Any, project_id: ProjectId, slug: str) -> None:
    with backend._connections.connection() as conn, conn.transaction():  # noqa: SLF001
        conn.execute(
            "DELETE FROM indicator_result WHERE result_set_id IN "
            "(SELECT id FROM indicator_result_set "
            " WHERE project_id = %s AND indicator_slug = %s)",
            (project_id, slug),
        )
        conn.execute(
            "DELETE FROM indicator_result_set "
            "WHERE project_id = %s AND indicator_slug = %s",
            (project_id, slug),
        )


def canonical_result_snapshot(
    backend: Any, project_id: ProjectId, result_set_id: UUID
) -> list[tuple[Any, ...]]:
    with backend._connections.connection() as conn:  # noqa: SLF001
        return conn.execute(
            "SELECT feature_id::text, value_type::text, value_numeric, "
            "value_text, value_json::text, unit, quality_flag::text, "
            "confidence, status::text "
            "FROM indicator_result WHERE project_id = %s AND result_set_id = %s "
            "ORDER BY feature_id",
            (project_id, str(result_set_id)),
        ).fetchall()


def assert_mean_parity(
    backend: Any, project_id: ProjectId, result_set_id: UUID
) -> None:
    with backend._connections.connection() as conn:  # noqa: SLF001
        mismatch = conn.execute(
            "WITH expected AS ("
            " SELECT fr.parent_feature_id AS feature_id, "
            "        AVG(ir.value_numeric) AS value "
            # Every join carries project_id: these tables are partitioned by
            # it (migration 0011), and an id-only join appends every
            # partition AND leaves the planner estimating one row where
            # there are thousands — the misestimated nested loop #388 fixed
            # in the production aggregate. Measured on the medium fixture:
            # 4.30 s and 4.2 M shared buffers as written below without it,
            # 0.02 s and 60 k with it, identical result.
            " FROM indicator_result ir "
            " JOIN indicator_result_set rs "
            "   ON rs.project_id = ir.project_id AND rs.id = ir.result_set_id "
            " JOIN feature_relationship fr "
            "   ON fr.project_id = ir.project_id "
            "  AND fr.child_feature_id = ir.feature_id "
            " WHERE ir.project_id = %s "
            "   AND rs.indicator_slug = 'sp_walkability_index' "
            "   AND rs.status = 'succeeded' "
            "   AND fr.is_current AND fr.scenario_id IS NULL "
            "   AND fr.relationship_kind = 'spatial_containment' "
            " GROUP BY fr.parent_feature_id"
            "), actual AS ("
            " SELECT feature_id, value_numeric AS value FROM indicator_result "
            " WHERE project_id = %s AND result_set_id = %s"
            ") SELECT count(*) FROM expected e FULL JOIN actual a USING (feature_id) "
            "WHERE e.feature_id IS NULL OR a.feature_id IS NULL "
            "   OR abs(e.value - a.value) > 1e-12 + 1e-12 * abs(e.value)",
            (project_id, project_id, str(result_set_id)),
        ).fetchone()[0]
    if mismatch:
        raise AssertionError(f"mean parity failed for {mismatch} grid-cell results")


def assert_weighted_parity(
    backend: Any, project_id: ProjectId, result_set_id: UUID
) -> None:
    with backend._connections.connection() as conn:  # noqa: SLF001
        mismatch = conn.execute(
            "WITH expected AS ("
            " SELECT fr.parent_feature_id AS feature_id, "
            "  SUM(ir.value_numeric * o.value_numeric * "
            "      (child.attributes_json ->> "
            "       'analysis_region_overlap_fraction')::float8) / "
            "  NULLIF(SUM(o.value_numeric * "
            "      (child.attributes_json ->> "
            "       'analysis_region_overlap_fraction')::float8), 0) AS value "
            # Every join carries project_id: these tables are partitioned by
            # it (migration 0011), and an id-only join appends every
            # partition AND leaves the planner estimating one row where
            # there are thousands — the misestimated nested loop #388 fixed
            # in the production aggregate. Measured on the medium fixture:
            # 4.30 s and 4.2 M shared buffers as written below without it,
            # 0.02 s and 60 k with it, identical result.
            " FROM indicator_result ir "
            " JOIN indicator_result_set rs "
            "   ON rs.project_id = ir.project_id AND rs.id = ir.result_set_id "
            " JOIN feature child "
            "   ON child.project_id = ir.project_id AND child.id = ir.feature_id "
            " JOIN feature_relationship fr "
            "   ON fr.project_id = ir.project_id "
            "  AND fr.child_feature_id = ir.feature_id "
            " JOIN feature parent "
            "   ON parent.project_id = ir.project_id "
            "  AND parent.id = fr.parent_feature_id "
            " JOIN observation o "
            "   ON o.project_id = ir.project_id AND o.feature_id = ir.feature_id "
            " WHERE ir.project_id = %s "
            "   AND rs.indicator_slug = 'local_walkability' "
            "   AND rs.status = 'succeeded' "
            f"  AND ir.value_numeric IS NOT NULL AND {_FINITE} "
            "   AND child.is_current AND child.type_slug = 'grid_cell' "
            "   AND fr.is_current AND fr.scenario_id IS NULL "
            "   AND fr.relationship_kind = 'spatial_containment' "
            "   AND parent.is_current AND parent.type_slug = 'region' "
            "   AND o.is_current AND o.attribute_key = 'population_total' "
            " GROUP BY fr.parent_feature_id"
            "), actual AS ("
            " SELECT feature_id, value_numeric AS value FROM indicator_result "
            " WHERE project_id = %s AND result_set_id = %s"
            ") SELECT count(*) FROM expected e FULL JOIN actual a USING (feature_id) "
            "WHERE e.feature_id IS NULL OR a.feature_id IS NULL "
            "   OR abs(e.value - a.value) > 1e-12 + 1e-12 * abs(e.value)",
            (project_id, project_id, str(result_set_id)),
        ).fetchone()[0]
    if mismatch:
        raise AssertionError(
            f"weighted-mean parity failed for {mismatch} regional results"
        )


__all__ = [
    "DSN_ENV",
    "assert_mean_parity",
    "assert_weighted_parity",
    "canonical_result_snapshot",
    "clear_slug_results",
    "fixture_digest",
    "open_backend",
    "require_dsn",
    "schema_for",
    "seed_fixture",
]
