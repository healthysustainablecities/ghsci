"""Which storage backends the contract tier runs against.

The contract suite is the conformance suite: it asserts behaviour of the ports in
``ghsci/storage/interfaces/``, not of any one adapter. Binding it to a single
adapter meant "the contracts pass" and "DuckDB passes" were the same statement,
so a second adapter would have had nothing to be checked against — and the
config switch that selects one (``StorageSettings.backend``) would have been a
promise no test kept.

Adding a backend is one entry in ``CONTRACT_BACKENDS`` plus one branch in
``open_backend``. Everything else — the entire contract tier, ~1,250 tests
at last count — comes along.

An adapter that needs a service the machine does not have SKIPS rather than
fails: a contributor without a PostGIS server still gets a meaningful contract
run, and CI decides coverage by what it provisions. A skip is visible in the
summary; a silently-absent parameter is not.
"""

from __future__ import annotations

import hashlib
import os
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from uuid import NAMESPACE_URL, uuid4, uuid5

import numpy as np
import pytest

from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarObservations,
)
from ghsci.settings import DeploymentConfig

# The backends every contract test is parametrised over. Test ids gain a
# ``[duckdb]``-style suffix, which is how a run states what it actually covered.
CONTRACT_BACKENDS: tuple[str, ...] = ("duckdb", "postgres")

# A Postgres leg needs a live server, which not every machine has. The DSN comes
# from the environment rather than being discovered, so the same gate works for a
# developer's local cluster, a CI service container, and a testcontainers fixture
# — the mechanism is the caller's business, the presence of a DSN is ours.
#
# Locally, anything that speaks PostGIS will do. Postgres.app ships it; so does
# `docker run postgis/postgis`. Pin the image or cluster to the version you intend
# to deploy rather than whatever is newest: an adapter proven against one major is
# not proven against another.
POSTGRES_DSN_ENV = "GHSCI_TEST_POSTGRES_DSN"

# Where Postgres is provisioned, a skip means the provisioning broke: CI sets
# this, and tests/conftest.py then stops the run before any test if the leg
# cannot run, instead of letting every Postgres case skip under a green run.
REQUIRE_POSTGRES_ENV = "GHSCI_REQUIRE_POSTGRES"


def postgres_requirement_unmet() -> str | None:
    """Why a run that must cover the Postgres edition cannot, or None."""
    if os.environ.get(REQUIRE_POSTGRES_ENV) != "1":
        return None
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        return (
            f"{REQUIRE_POSTGRES_ENV}=1 but {POSTGRES_DSN_ENV} is not set, so "
            "every Postgres leg would skip"
        )
    try:
        import psycopg

        from ghsci_server.storage_postgres import PostgresBackend  # noqa: F401
    except ImportError as exc:
        return (
            f"{REQUIRE_POSTGRES_ENV}=1 but the server edition is not importable: {exc}"
        )
    try:
        with psycopg.connect(dsn, connect_timeout=5):
            pass
    except psycopg.Error as exc:
        # psycopg's message names the host and port, never the password.
        return f"{REQUIRE_POSTGRES_ENV}=1 but {POSTGRES_DSN_ENV} cannot connect: {exc}"
    return None


def postgres_app_requirement_unmet() -> str | None:
    """The restricted-role leg must not silently disappear from deployment CI."""
    if os.environ.get("GHSCI_REQUIRE_POSTGRES_APP_DSN") != "1":
        return None
    dsn = os.environ.get("GHSCI_TEST_POSTGRES_APP_DSN")
    if not dsn:
        return "GHSCI_REQUIRE_POSTGRES_APP_DSN=1 but GHSCI_TEST_POSTGRES_APP_DSN is not set"
    try:
        import psycopg

        with psycopg.connect(dsn, connect_timeout=5) as conn:
            privileged = conn.execute(
                "SELECT rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole "
                "FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            if not privileged or privileged[0]:
                return (
                    "the application-role test DSN must use a restricted runtime login"
                )
    except ImportError:
        return "the application-role test requires psycopg"
    except psycopg.Error:
        return "the application-role test DSN cannot connect"
    return None


@contextmanager
def open_backend(kind: str, tmp_path: Path | Any) -> Iterator[Any]:
    """Yield a fresh, function-scoped backend of ``kind``, closed on exit.

    Per ADR 0001 this is a real backend over temp storage, never an in-memory
    fake: a fake proves the fake conforms.
    """
    if kind == "duckdb":
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend
        finally:
            backend.close()
        return

    if kind == "postgres":
        dsn = os.environ.get(POSTGRES_DSN_ENV)
        if not dsn:
            pytest.skip(
                f"{POSTGRES_DSN_ENV} is not set, so the Postgres contract leg "
                "cannot run; export a DSN for a PostGIS-enabled database to "
                "include it"
            )
        try:
            from ghsci_server.storage_postgres import PostgresBackend
        except ImportError:
            # The state before the adapter existed at all. A skip rather than an
            # error on purpose: the COUNT of skips is the remaining work, and a
            # suite that errors instead cannot be run at all while it is being
            # built.
            pytest.skip(
                "the Postgres storage adapter is not importable "
                "(ghsci_server.storage_postgres.PostgresBackend)"
            )
        # The same tmp-path deployment the DuckDB leg builds, so
        # `project_lifecycle` is real and the filesystem stages of resumable
        # deletion are exercised rather than skipped as deployment-less no-ops.
        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = PostgresBackend(
            dsn=dsn, schema=_unique_schema(tmp_path), deployment=deployment
        )
        try:
            yield backend
        finally:
            # Drop before close: the schemas are this test's, in the way a
            # per-test DuckDB file is, and leaving them behind would fill a
            # shared server one test at a time.
            try:
                backend.drop_schemas()
            finally:
                backend.close()
        return

    pytest.skip(f"no test harness for storage backend {kind!r}")


def _unique_schema(tmp_path: Path | Any) -> str:
    """A per-test schema name, so a shared server isolates tests the way a
    per-test temp file does for an embedded one.

    Derived from the test's own tmp_path, which pytest already guarantees unique,
    rather than a counter or a random value — the same test re-run gets a name
    that says which test it belongs to when one is left behind.
    """
    return (
        "ghsci_test_"
        + hashlib.sha1(  # noqa: S324 - a name, not a secret
            str(tmp_path).encode()
        ).hexdigest()[:16]
    )


class ProjectFixture(NamedTuple):
    """What a contract test needs to write project-tier rows.

    The Postgres schema makes `project_id` and `config_snapshot_id` real foreign
    keys where the DuckDB baseline leaves them as documented conventions, so a
    test that writes an ingestion run needs a project AND a snapshot that
    actually exist. Returning them beats stashing them on the backend object.
    """

    backend: Any
    project_id: Any
    snapshot_id: Any


def open_project(backend: Any, project_id: Any | None = None) -> ProjectFixture:
    """Anchor a project, then open the project handle.

    Most contract fixtures used to call ``open_project_backend(ProjectId(uuid4()))``
    directly, which works on DuckDB because opening a project there CREATES its
    database file — an unknown id is simply a new file. The Postgres edition has
    no per-project database (ADR 0008 D1): project data lives in one shared
    schema keyed by ``project_id``, with real foreign keys onto ``projects``, so
    rows written for a project that was never anchored are refused.

    Registering first is the more faithful setup on every backend, not a
    concession to one: a project handle whose project does not exist describes a
    state no production path can reach, and the rows it writes are unreachable
    from any read that starts at a project.
    """
    from ghsci.storage.ids import ConfigSnapshotId, ProjectId

    pid = ProjectId(uuid4()) if project_id is None else project_id
    _register(backend, pid)
    # A lineage token: the project tier's `config_snapshot_id` columns carry no
    # foreign key on either edition, and snapshots live in the control plane.
    snapshot_id = ConfigSnapshotId(uuid4())
    handle = backend.open_project_backend(pid)
    # Test scaffolding hung on the handle, so a fixture that yields only the
    # project backend can still reach what a shared schema requires.
    #
    # `contract_register_project` exists because a few ports take a project_id
    # ARGUMENT even though the handle is already project-scoped —
    # `scenario.create_scenario` is the clear case, and its contract tests
    # legitimately invent several project ids to prove uniqueness is per-project
    # and not global. On DuckDB those ids are free-floating data in a file that
    # is itself the tenant; under ADR 0008 D1 they are a foreign key onto
    # `projects`, so each one has to exist.
    handle.contract_project_id = pid
    handle.contract_snapshot_id = snapshot_id
    handle.contract_register_project = lambda other: _register(backend, other)
    # A real ingestion run to hang features and assets off. `feature.ingestion_run_id`
    # is a foreign key under a shared schema, where the DuckDB baseline leaves it
    # unenforced because it has no cross-schema foreign keys — several seeds say
    # "use any UUID" in a comment and mean it. Unlike config_snapshot_id, this
    # reference stays inside one project, and production always holds a run
    # returned by `start_ingestion_run`.
    handle.contract_ingestion_run_id = _default_ingestion_run(handle, snapshot_id)
    return ProjectFixture(backend=handle, project_id=pid, snapshot_id=snapshot_id)


def _register(backend: Any, project_id: Any) -> Any:
    """Anchor one more project on the same backend and return its id: the
    ``projects`` row the Postgres edition's foreign keys need (spec D3)."""
    from datetime import UTC, datetime

    from ghsci.storage.interfaces.project_config import ProjectRecord

    backend.project_anchor.ensure(
        ProjectRecord(
            id=project_id,
            # The tail of the id, not the head: row ids are UUIDv7 and their
            # leading bits are a millisecond timestamp, so ids minted together
            # share a prefix and would collide on the per-owner codename index.
            codename=f"contract-{str(project_id)[-12:]}",
            name="Contract",
            created_at=datetime.now(UTC),
        )
    )
    return project_id


def ingestion_run(handle: Any) -> Any:
    """A fresh real ingestion run on this project handle.

    For seeds that used to write `IngestionRunId(uuid4())`. Under a shared schema
    `feature.ingestion_run_id` is a foreign key; on DuckDB it is unenforced only
    because that engine has no cross-schema foreign keys.
    """
    # `contract_snapshot_id` is only present on a handle `open_project` built.
    # A handle from elsewhere gets a bare id, which is safe on both editions:
    # `ingestion_run.config_snapshot_id` deliberately carries no foreign key —
    # it is a lineage token the ports never resolve (see the migration).
    snapshot = getattr(handle, "contract_snapshot_id", None) or uuid4()
    return _default_ingestion_run(handle, snapshot)


def cell_batch(handle: Any, n: int) -> ColumnarCuratedBatch:
    """One uniform grid-cell batch with its population observations."""
    ftype = handle.feature_type.upsert_feature_type(
        type_slug="cell", name="Cell", geometry_family="point"
    )
    source = handle.source_catalog.register_or_get_source(
        slot_name="population",
        provider="contract",
        storage_type="raster",
        integration_role="population",
        loader="contract",
        upstream_version="v1",
        citation={"title": "t", "attribution": "a", "license": "l"},
    )
    now = datetime.now(UTC)
    return ColumnarCuratedBatch(
        features=ColumnarFeatures(
            ids=[uuid5(NAMESPACE_URL, f"partition-stats/{i}") for i in range(n)],
            geometry_wkb=[struct.pack("<BIdd", 1, 1, i * 0.001, 0.0) for i in range(n)],
            source_record_ref=[f"r-{i}" for i in range(n)],
            attributes_json=[{} for _ in range(n)],
            feature_type_id=ftype.id,
            type_slug="cell",
            source_id=source.id,
            ingestion_run_id=handle.contract_ingestion_run_id,
            valid_from=now,
        ),
        observations=ColumnarObservations(
            feature_idx=np.arange(n, dtype=np.int64),
            value_numeric=[1.0] * n,
            quality_flag=["ok"] * n,
            lineage_json=[{"band": 1}] * n,
            attribute_key="population_total",
            unit="people",
            source_id=source.id,
            ingestion_run_id=handle.contract_ingestion_run_id,
            valid_from=now,
        ),
        materialize_applied_rows=False,
    )


def _default_ingestion_run(handle: Any, snapshot_id: Any) -> Any:
    """One `running` ingestion run, with the source it needs."""
    source = handle.source_catalog.register_or_get_source(
        slot_name="contract-fixture",
        provider="contract",
        storage_type="vector",
        integration_role="custom",
        loader="contract_loader",
        upstream_version="v1",
        citation={"title": "T", "attribution": "A", "license": "L"},
    )
    return handle.ingestion_run.start_ingestion_run(
        source_id=source.id,
        orchestrator="contract",
        phase_run_id=uuid4(),
        transformation_step="standardize",
        code_version="ghsci/0.1.0",
        idempotency_key=f"contract-{uuid4().hex[:12]}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=snapshot_id,
    ).id


def postgres_anchor(backend: Any, project_id: Any) -> tuple[str | None, bool] | None:
    """A Postgres project's anchor: ``(owner_id, has its feature partition)``,
    or ``None`` when the ``projects`` row is absent."""
    with backend._connections.connection() as conn:  # noqa: SLF001 - test probe
        row = conn.execute(
            "SELECT owner_id FROM projects WHERE id = %s", (project_id,)
        ).fetchone()
        if row is None:
            return None
        (partitions,) = conn.execute(
            "SELECT count(*) FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE c.relname = %s",
            ("feature_p" + str(project_id).replace("-", ""),),
        ).fetchone()
    return row[0], partitions == 1
