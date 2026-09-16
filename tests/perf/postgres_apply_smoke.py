"""Small actual-schema apply benchmark; creates and removes isolated test schemas.

Run with GHSCI_TEST_POSTGRES_DSN pointing to a disposable local test database:
  python -m tests.perf.postgres_apply_smoke --candidate /path/to/prototype.py

The candidate module exposes candidate(), a context manager. No alternative
writer is shipped in application code. Setup and semantic comparisons are
outside timings; apply includes validation, insertion, statistics and commit.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import statistics
import tempfile
import time
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import numpy as np
import shapely
from psycopg import sql
from psycopg.errors import InsufficientPrivilege

from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarObservations,
    ColumnarRelationships,
)
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance
from ghsci_server.storage_postgres._connection import (
    PostgresConnections,
    _RecordingCursor,
)
from tests._support.backends import ingestion_run, open_backend, open_project
from tests.contract.test_sample_point_loader_contract import (
    _make_region_upstream,
    _seed_sample_point_feature_type_and_source,
)


@contextmanager
def restricted_role(owner):
    original = PostgresConnections._checked_out

    @contextmanager
    def checkout(self):
        with original(self) as conn, conn.transaction():
            conn.execute("SET LOCAL ROLE ghsci_app")
            conn.execute("SELECT set_config('ghsci.principal', %s, true)", (owner,))
            role = conn.execute(
                "SELECT current_user, row_security_active('feature'::regclass)"
            ).fetchone()
            assert role == ("ghsci_app", True), role
            yield conn

    with patch.object(PostgresConnections, "_checked_out", checkout):
        yield


@contextmanager
def trace_statements():
    original = _RecordingCursor.execute
    slow = []

    def execute(self, query, *args, **kwargs):
        start = time.perf_counter()
        try:
            return original(self, query, *args, **kwargs)
        finally:
            elapsed = time.perf_counter() - start
            if elapsed >= 0.1:
                slow.append({"seconds": elapsed, "sql": str(query)})

    with patch.object(_RecordingCursor, "execute", execute):
        yield slow


def assert_tenant_isolation(backend, project, other_id):
    with backend._connections.connection() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM projects WHERE id=%s", (other_id,)
            ).fetchone()[0]
            == 0
        )
        conn.execute(
            "CREATE TEMP TABLE security_probe (id uuid, project_id uuid) ON COMMIT DROP"
        )
        with conn.cursor().copy("COPY security_probe FROM STDIN") as copy:
            copy.write_row((uuid4(), other_id))
        try:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO feature (id, project_id, feature_type_id, type_slug, source_id, ingestion_run_id, geometry, source_record_ref, attributes_json, valid_from, is_current, created_at) SELECT s.id, s.project_id, f.feature_type_id, f.type_slug, f.source_id, f.ingestion_run_id, f.geometry, 'unauthorized', f.attributes_json, f.valid_from, true, f.created_at FROM security_probe s CROSS JOIN feature f WHERE f.project_id=%s LIMIT 1",
                    (project.project_id,),
                )
        except InsufficientPrivilege as error:
            assert "row-level security" in str(error)
        else:
            raise AssertionError("Cross-tenant staged insertion was accepted")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--rls", action="store_true")
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--fresh-only", action="store_true")
    parser.add_argument(
        "--maintain",
        action="store_true",
        help="Grant MAINTAIN on disposable curated tables only; RLS remains enabled",
    )
    args = parser.parse_args()
    assert 0 < args.rows <= 100000 and 0 < args.repeats <= 10
    spec = importlib.util.spec_from_file_location("apply_candidate", args.candidate)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    timings = {
        mode: {
            state: []
            for state in (
                ("fresh",) if args.fresh_only else ("fresh", "unchanged", "changed")
            )
        }
        for mode in ("baseline", "candidate")
    }
    references = {}
    with tempfile.TemporaryDirectory(prefix="ghsci-apply-smoke-") as folder:
        for repeat in range(args.repeats):
            for mode in (
                ("baseline", "candidate")
                if repeat % 2 == 0
                else ("candidate", "baseline")
            ):
                with open_backend(
                    "postgres", Path(folder) / f"{repeat}-{mode}"
                ) as backend:
                    project = open_project(backend).backend
                    owner = str(uuid4())
                    other = open_project(backend).backend if args.rls else None
                    if args.rls:
                        with backend._connections.connection() as conn:
                            conn.execute(
                                "UPDATE projects SET owner_id=%s WHERE id=%s",
                                (owner, project.project_id),
                            )
                            conn.execute(
                                "UPDATE projects SET owner_id=%s WHERE id=%s",
                                (str(uuid4()), other.project_id),
                            )
                    parent = _make_region_upstream(project).applied["features"][0]
                    ftype, source = _seed_sample_point_feature_type_and_source(project)
                    if args.maintain:
                        with backend._connections.connection() as conn:
                            conn.execute(
                                sql.SQL(
                                    "GRANT MAINTAIN ON ALL TABLES IN SCHEMA {} TO ghsci_app"
                                ).format(
                                    sql.Identifier(
                                        backend._connections.names["curated"]
                                    )
                                )
                            )
                    n = args.rows
                    now = datetime(2026, 1, 1, tzinfo=UTC)
                    run = ingestion_run(project)
                    batch = ColumnarCuratedBatch(
                        features=ColumnarFeatures(
                            ids=[uuid4() for _ in range(n)],
                            geometry_wkb=shapely.to_wkb(
                                shapely.points(
                                    np.arange(n) % 100 / 1000,
                                    np.arange(n) // 100 / 1000,
                                )
                            ),
                            source_record_ref=[f"point-{i}" for i in range(n)],
                            attributes_json=[
                                {"label": "café\t\\\n", "index": i} for i in range(n)
                            ],
                            feature_type_id=ftype.id,
                            type_slug="sample_point",
                            source_id=source.id,
                            ingestion_run_id=run,
                            valid_from=now,
                        ),
                        observations=ColumnarObservations(
                            feature_idx=np.arange(n),
                            value_numeric=[float(i) for i in range(n)],
                            quality_flag=["ok"] * n,
                            lineage_json=[{}] * n,
                            attribute_key="population_total",
                            unit="people",
                            source_id=source.id,
                            ingestion_run_id=run,
                            valid_from=now,
                        ),
                        relationships=ColumnarRelationships(
                            parent_ids=[parent.id] * n,
                            child_idx=np.arange(n),
                            relationship_kind="spatial_containment",
                            derived_from_ingestion_run_id=run,
                            valid_from=now,
                        ),
                        materialize_applied_rows=False,
                    )
                    for state in timings[mode]:
                        if state == "changed":
                            batch.features.attributes_json[0] = {"changed": True}
                        recorder = TaskPerformanceRecorder()
                        with (
                            trace_statements() if args.trace else nullcontext() as slow,
                            bind_task_performance(recorder),
                            restricted_role(owner) if args.rls else nullcontext(),
                            module.candidate()
                            if mode == "candidate"
                            else nullcontext() as counts,
                        ):
                            start = time.perf_counter()
                            project.apply_curated_write_batch(batch)
                            elapsed = time.perf_counter() - start
                        timings[mode][state].append(elapsed)
                        with backend._connections.connection() as conn:
                            actual = conn.execute(
                                "SELECT f.source_record_ref, encode(ST_AsEWKB(f.geometry),'hex'), f.attributes_json, o.value_numeric, o.quality_flag, r.relationship_kind FROM feature f JOIN observation o ON o.project_id=f.project_id AND o.feature_id=f.id AND o.is_current JOIN feature_relationship r ON r.project_id=f.project_id AND r.child_feature_id=f.id AND r.is_current WHERE f.project_id=%s AND f.is_current AND f.type_slug='sample_point' ORDER BY f.source_record_ref",
                                (project.project_id,),
                            ).fetchall()
                        assert len(actual) == n
                        if state not in references:
                            references[state] = actual
                        assert actual == references[state], (
                            mode,
                            state,
                            "semantic mismatch",
                        )
                        if args.rls:
                            with restricted_role(owner):
                                assert_tenant_isolation(
                                    backend, project, other.project_id
                                )
                        print(
                            json.dumps(
                                {
                                    "mode": mode,
                                    "state": state,
                                    "trial": repeat + 1,
                                    "seconds": elapsed,
                                    "copy_calls": counts,
                                    "phases": recorder.snapshot().phases,
                                    "slow_statements": slow,
                                }
                            ),
                            flush=True,
                        )
    print(
        json.dumps(
            {
                "equal_outputs": True,
                "rls_enforced": args.rls,
                "test_tables_maintain_granted": args.maintain,
                "rows_per_table": args.rows,
                "median_seconds": {
                    mode: {
                        state: statistics.median(values)
                        for state, values in states.items()
                    }
                    for mode, states in timings.items()
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
