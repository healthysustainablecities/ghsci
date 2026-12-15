"""The Postgres project-tier schema applies, and enforces what DuckDB could not.

Ported from twelve baseline migrations (898 lines). The baseline stays the source
of truth for WHAT the schema means; most of these tests assert the places where
expressing that meaning in Postgres CHANGES the file — the invariants the DuckDB
edition states in prose and enforces in Python because its engine cannot.

A schema that merely applies proves very little here. Every assertion below would
fail for a plausible mistranslation rather than only for a typo.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")
import psycopg  # noqa: E402

from ghsci_server.storage_postgres._connection import (  # noqa: E402
    _MIGRATIONS as MIGRATION_ORDER,
)
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

_MIGRATIONS = (
    Path(__file__).resolve().parents[2] / "src/ghsci_server/storage_postgres/migrations"
)
_GLOBAL_DDL = _MIGRATIONS / "0001_orchestration.sql"
_PROJECT_DDL = _MIGRATIONS / "0002_project.sql"

# Every migration, in the adapter's own order — not just the two that create
# the tiers. This file asserts what the schema IS, and the schema is the end
# state of the whole ledger: a later migration that adds an index, drops one,
# or changes a constraint has to be visible here, or these invariants quietly
# describe a version nothing runs.
_ALL_MIGRATIONS = tuple(_MIGRATIONS / name for name in MIGRATION_ORDER)

# The DuckDB baseline's inventory, minus `_migration` which the runner owns.
# Copied from tests/contract/duckdb/test_schema_invariants.py so that a table
# dropped in translation fails here rather than being silently absent.
_BASELINE_TABLES = {
    "catalog.data_source",
    "catalog.ingestion_run",
    "catalog.ingestion_quarantine",
    "catalog.file_asset",
    "catalog.scenario",
    "catalog.phase_output_marker",
    "catalog.loader_output_manifest",
    "catalog.input_generation",
    # Not in the DuckDB baseline's migrations: its adapter creates this one
    # lazily in the repository constructor. Schema belongs in a migration, so it
    # is here — and the inventory test says so rather than quietly diverging.
    "catalog.indicator_catalog_sync",
    "curated.feature_type",
    "curated.feature",
    "curated.observation_lineage",
    "curated.observation",
    "curated.feature_relationship",
    "curated.grid",
    "curated.grid_input",
    "curated.scenario_delta",
    "curated.indicator_definition",
    "curated.indicator_input",
    "curated.indicator_dependency",
    "curated.indicator_result_set",
    "curated.indicator_result",
    "curated.indicator_result_generation",
    "curated.indicator_result_generation_member",
    "curated.indicator_result_publication",
    "curated.report_definition",
    "curated.report_run",
}

# [D1] The tables that hold no project data — synced from the Python registries
# and identical for every project on the server, plus the ledger that records
# which manifest was last synced (a hash of the same code).
_SHARED_REGISTRIES = {
    "catalog.indicator_catalog_sync",
    "curated.indicator_definition",
    "curated.indicator_input",
    "curated.indicator_dependency",
    "curated.report_definition",
}

_P = "11111111-0000-0000-0000-0000000000{:02x}"


def _render(ddl: str) -> str:
    """Substitute the sub-schema tokens the adapter substitutes.

    The project migration names its schemas `@catalog@` / `@curated@` /
    `@serving@` so one server can hold several deployments — a contract test
    needs the isolation a per-test DuckDB file gives it for free. This file gets
    a whole database to itself, so it renders the plain names and every
    assertion below can keep saying `catalog.feature`.
    """
    for token in ("catalog", "curated", "serving"):
        ddl = ddl.replace(f"@{token}@", token)
    # The global tier is unqualified DDL (0001) that lands in the default
    # search_path; later migrations that NAME it (0006) mean the same place.
    return ddl.replace("@global@", "public")


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    """A throwaway DATABASE, not a schema.

    The global tier could use a per-test schema because its table names are
    unqualified. This tier creates `catalog`, `curated` and `serving`, which are
    absolute names — two tests sharing a database would collide on them.
    """
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    # Per xdist worker, not a fixed name. The suite runs under `-n auto`, and with
    # one name every worker DROPped and CREATEd the same database while the others
    # were using it — the teardown's `WITH (FORCE)` then terminated their
    # connections, which surfaced as "PostGIS is not available on this cluster".
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    name = f"ghsci_proj_ddl_{worker}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        admin.execute(f'CREATE DATABASE "{name}"')
    target = psycopg.conninfo.make_conninfo(dsn, dbname=name)
    try:
        with psycopg.connect(target, autocommit=True) as conn:
            try:
                conn.execute("CREATE EXTENSION IF NOT EXISTS postgis")
            except psycopg.Error as exc:  # pragma: no cover - environment gate
                pytest.skip(f"PostGIS is not available on this cluster: {exc}")
            # This fixture executes raw DDL rather than the migration runner.
            # Supply the runner-owned ledger so runtime privilege revocation
            # is tested against the same object inventory as a real bootstrap.
            conn.execute(
                "CREATE TABLE _migration (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP, checksum text)"
            )
            for migration in _ALL_MIGRATIONS:
                conn.execute(_render(migration.read_text()))
        yield target
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def conn(database: str) -> Iterator[Any]:
    """One transaction per test, rolled back — so tests that write can share the
    single migrated database without ordering effects."""
    with psycopg.connect(database) as c:
        yield c
        c.rollback()


def _seed(conn: Any) -> dict[str, str]:
    """The smallest graph that satisfies every NOT NULL and foreign key: one
    project, snapshot, source, ingestion run, feature type and three features."""
    ids = {
        k: _P.format(i)
        for i, k in enumerate(
            ["project", "snapshot", "source", "run", "ftype", "f1", "f2", "f3"], start=1
        )
    }
    conn.execute(
        "INSERT INTO projects (id, codename, name) VALUES (%s, 'p', 'P')",
        (ids["project"],),
    )
    conn.execute(
        "INSERT INTO project_config_snapshot (id, project_id, config_version, "
        "config_hash, config_json, resolved_sources_json, source, code_version) "
        "VALUES (%s, %s, 1, 'h', '{}', '{}', 'api', 'v')",
        (ids["snapshot"], ids["project"]),
    )
    conn.execute(
        "INSERT INTO catalog.data_source (id, project_id, slot_name, provider, "
        "storage_type, integration_role, loader, title, attribution, license) "
        "VALUES (%s, %s, 'slot', 'prov', 'vector', 'osm', 'l', 't', 'a', 'l')",
        (ids["source"], ids["project"]),
    )
    conn.execute(
        "INSERT INTO catalog.ingestion_run (id, project_id, source_id, orchestrator, "
        "phase_run_id, transformation_step, code_version, idempotency_key, status, "
        "config_snapshot_id) VALUES (%s, %s, %s, 'o', %s, 's', 'v', 'KEY', "
        "'running', %s)",
        (ids["run"], ids["project"], ids["source"], _P.format(99), ids["snapshot"]),
    )
    conn.execute(
        "INSERT INTO curated.feature_type (id, project_id, type_slug, name, "
        "geometry_family) VALUES (%s, %s, 'sample_point', 'SP', 'point')",
        (ids["ftype"], ids["project"]),
    )
    for key, ref in (("f1", "rec-1"), ("f2", "rec-2"), ("f3", "rec-3")):
        _insert_feature(conn, ids, ids[key], ref)
    return ids


def _insert_feature(
    conn: Any,
    ids: dict[str, str],
    fid: str,
    ref: str,
    *,
    current: bool = True,
    srid: int = 4326,
) -> None:
    conn.execute(
        "INSERT INTO curated.feature (id, project_id, feature_type_id, type_slug, "
        "source_id, ingestion_run_id, geometry, source_record_ref, valid_from, "
        "is_current) VALUES (%s, %s, %s, 'sample_point', %s, %s, "
        "ST_SetSRID(ST_MakePoint(9.19, 45.46), %s), %s, now(), %s)",
        (
            fid,
            ids["project"],
            ids["ftype"],
            ids["source"],
            ids["run"],
            srid,
            ref,
            current,
        ),
    )


# ---- Inventory -----------------------------------------------------


def test_every_baseline_table_survived_the_port(conn: Any) -> None:
    rows = conn.execute(
        # Partitions are storage for their parent, not tables the port carried
        # across — since 0011 the curated fact tables have one per project plus
        # a DEFAULT. `information_schema` cannot express "not a partition", so
        # this reads pg_class directly.
        "SELECT n.nspname||'.'||c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname IN ('catalog','curated') "
        "AND c.relkind IN ('r','p') AND NOT c.relispartition"
    ).fetchall()

    assert {r[0] for r in rows} == _BASELINE_TABLES


def test_pyramid_tables_are_gone_after_migration(conn: Any) -> None:
    """0026 drops the grid pyramid 0019 created, partitions included, and no
    function still names it."""
    relations = conn.execute(
        "SELECT relname FROM pg_class WHERE relname LIKE 'grid%block%'"
    ).fetchall()
    functions = conn.execute(
        "SELECT proname FROM pg_proc WHERE prosrc LIKE '%grid%block%'"
    ).fetchall()

    assert relations == []
    assert functions == []


def test_every_serving_view_survived_the_port(conn: Any) -> None:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.views WHERE table_schema='serving'"
    ).fetchall()

    assert {r[0] for r in rows} == {
        "feature_v",
        "observation_current_v",
        "indicator_definition_v",
        "indicator_input_v",
        "indicator_result_set_v",
        "indicator_result_current_v",
        "indicator_result_compare_v",
    }


def test_project_data_is_keyed_by_project_and_registries_are_not(conn: Any) -> None:
    """[D1] ADR 0008: one shared schema keyed by project_id, never a schema per
    project. The rule has one exception and it has to be exactly five tables —
    the ones synced from the Python registries, which are identical for every
    project running the same code. Anything else missing project_id is a table
    that silently mixes tenants."""
    rows = conn.execute(
        "SELECT t.table_schema||'.'||t.table_name, "
        "  EXISTS (SELECT 1 FROM information_schema.columns c "
        "          WHERE c.table_schema=t.table_schema AND c.table_name=t.table_name "
        "          AND c.column_name='project_id') "
        "FROM information_schema.tables t "
        "WHERE t.table_schema IN ('catalog','curated') AND t.table_type='BASE TABLE'"
    ).fetchall()

    without = {name for name, has in rows if not has}
    assert without == _SHARED_REGISTRIES


# ---- Geometry ------------------------------------------------------


def test_the_geometry_column_takes_per_value_srids_and_refuses_srid_0(
    conn: Any,
) -> None:
    """[TYPE] PostGIS's `geometry` type with the SRID carried PER VALUE —
    the standard PostGIS representation of a legitimately mixed-CRS column.

    No typmod SRID, because one declaration cannot be true for every layer:
    `sample_point` is genuinely stored in the network's metric CRS
    (`storage/duckdb/_layer_crs.py` exists because both readers transform
    FROM it). But unlike the earlier SRID-0-everywhere form, the CRS is no
    longer application bookkeeping: the write path stamps each value's true
    SRID, reads run plain `ST_Transform(geometry, target)`, and the CHECK
    refuses the unlabeled form outright.
    """
    import psycopg

    declared = conn.execute(
        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
        "WHERE attrelid='curated.feature'::regclass AND attname='geometry'"
    ).fetchone()[0]

    assert declared == "geometry"

    ids = _seed(conn)
    _insert_feature(conn, ids, _P.format(30), "metric-crs", srid=32629)

    srids = conn.execute(
        "SELECT DISTINCT ST_SRID(geometry) FROM curated.feature ORDER BY 1"
    ).fetchall()
    assert {r[0] for r in srids} == {4326, 32629}

    with conn.transaction():
        with pytest.raises(psycopg.errors.CheckViolation):
            with conn.transaction():
                _insert_feature(conn, ids, _P.format(33), "no-srid", srid=0)


def test_the_spatial_index_covers_only_current_geometries(conn: Any) -> None:
    """[PG] The baseline's RTREE indexes every row. Every bbox read goes through
    serving.feature_v, which is `WHERE is_current`, so retired history was being
    indexed for nobody. DuckDB has no partial index of any kind.

    It stays ONE index. 0012 tried splitting it per SRID — the column carries
    4326 for every layer except `sample_point` — and that made it unusable: a
    partial index needs the planner to prove the query implies its predicate,
    and no spatial query mentions `ST_SRID`. The tile predicate fell back to a
    sequential scan, which `test_the_dense_tile_intersect_reads_the_gist_index`
    caught.
    """
    defn = conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE indexname='gix_feature_geometry'"
    ).fetchone()

    assert defn is not None
    assert "USING gist" in defn[0]
    assert "is_current" in defn[0], defn[0]
    assert "st_srid" not in defn[0].lower(), (
        "an SRID predicate makes this index unusable by every spatial query"
    )


# ---- Current-row uniqueness (the promised partial unique indexes) ---


def test_two_current_features_cannot_share_an_identity(conn: Any) -> None:
    """[UNMIRROR] The baseline: "Current-row uniqueness on feature and observation
    is enforced at the repository layer because DuckDB v1.5 does not support
    partial unique indexes."

    The tuple is read off `bulk_insert_features`, which pre-fetches current rows
    by (feature_type_id, source_id, source_record_ref) — not off the prose.
    """
    ids = _seed(conn)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_feature(conn, ids, _P.format(31), "rec-1")


def test_a_retired_feature_may_share_a_current_feature_s_identity(conn: Any) -> None:
    """The half a plain UNIQUE would break. Retire-then-insert leaves the old row
    in place with is_current=false, so the identity tuple legitimately repeats
    across history — only one may be current."""
    ids = _seed(conn)
    _insert_feature(conn, ids, _P.format(32), "rec-1", current=False)

    assert (
        conn.execute(
            "SELECT count(*) FROM curated.feature WHERE source_record_ref='rec-1'"
        ).fetchone()[0]
        == 2
    )


def _insert_observation(
    conn: Any,
    ids: dict[str, str],
    oid: str,
    feature: str,
    key: str,
    *,
    current: bool = True,
) -> None:
    conn.execute(
        "INSERT INTO curated.observation (id, project_id, feature_id, source_id, "
        "ingestion_run_id, attribute_key, value_type, value_numeric, valid_from, "
        "is_current) VALUES (%s, %s, %s, %s, %s, %s, 'numeric', 1.0, now(), %s)",
        (oid, ids["project"], feature, ids["source"], ids["run"], key, current),
    )


def test_one_current_observation_per_feature_and_attribute(conn: Any) -> None:
    """[UNMIRROR] Read off `write_current_observations`, which retires by
    exactly this pair: one UPDATE per attribute_key filtering feature_id IN (...)."""
    ids = _seed(conn)
    _insert_observation(conn, ids, _P.format(40), ids["f1"], "population")

    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_observation(conn, ids, _P.format(41), ids["f1"], "population")


def test_an_observation_cannot_reference_a_feature_that_does_not_exist(
    conn: Any,
) -> None:
    """[UNMIRROR] The baseline omits this foreign key because "DuckDB v1.x blocks
    UPDATE on a parent row whose PK is referenced by a child FK", which would make
    the retire-then-insert on features unworkable. Postgres allows that UPDATE, so
    the reference is real and the repository's validation loop becomes redundant."""
    ids = _seed(conn)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _insert_observation(conn, ids, _P.format(42), _P.format(0x7E), "population")


def test_retiring_a_feature_still_works_with_children_referencing_it(
    conn: Any,
) -> None:
    """The reason the baseline dropped that foreign key, verified NOT to bite
    here. If Postgres behaved like DuckDB v1.x this UPDATE would fail, and the
    whole retire-then-insert model would be unportable."""
    ids = _seed(conn)
    _insert_observation(conn, ids, _P.format(43), ids["f1"], "population")

    conn.execute(
        "UPDATE curated.feature SET is_current = false, valid_to = now() WHERE id = %s",
        (ids["f1"],),
    )

    assert (
        conn.execute(
            "SELECT is_current FROM curated.feature WHERE id = %s", (ids["f1"],)
        ).fetchone()[0]
        is False
    )


# ---- Per-kind relationship invariants -------------------------------


def _insert_relationship(
    conn: Any,
    ids: dict[str, str],
    rid: str,
    parent: str,
    child: str,
    kind: str = "spatial_containment",
    metric: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO curated.feature_relationship (id, project_id, "
        "parent_feature_id, child_feature_id, relationship_kind, "
        "relationship_metric, distance_m, derived_from_ingestion_run_id, "
        "valid_from, is_current) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now(), true)",
        (
            rid,
            ids["project"],
            parent,
            child,
            kind,
            metric,
            None if metric is None else 10.0,
            ids["run"],
        ),
    )


def test_containment_allows_one_current_parent_per_child(conn: Any) -> None:
    """[UNMIRROR] The baseline's promise: "PostgreSQL gets the partial unique
    indexes from day one." Containment's key comes from its retire predicate —
    by child, `AND scenario_id IS NULL AND relationship_kind = ?` — so one parent
    per child per kind.

    NULLS NOT DISTINCT is what makes this fire: both rows have scenario_id NULL,
    and under the default NULL semantics they would be considered distinct and
    both accepted.
    """
    ids = _seed(conn)
    _insert_relationship(conn, ids, _P.format(50), ids["f2"], ids["f1"])

    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_relationship(conn, ids, _P.format(51), ids["f3"], ids["f1"])


def test_proximity_allows_many_parents_but_not_a_duplicate_edge(conn: Any) -> None:
    """The other kind, with a genuinely different key: proximity retires by
    (parent, child, kind, metric), so many parents per child is normal and only
    the exact edge repeating is an error. One index could not express both rules,
    which is why there are two."""
    ids = _seed(conn)
    _insert_relationship(
        conn,
        ids,
        _P.format(52),
        ids["f2"],
        ids["f1"],
        kind="network_proximity",
        metric="network_walking",
    )
    _insert_relationship(
        conn,
        ids,
        _P.format(53),
        ids["f3"],
        ids["f1"],
        kind="network_proximity",
        metric="network_walking",
    )

    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_relationship(
            conn,
            ids,
            _P.format(54),
            ids["f2"],
            ids["f1"],
            kind="network_proximity",
            metric="network_walking",
        )


# ---- Live-row guards ------------------------------------------------


def _insert_run(
    conn: Any, ids: dict[str, str], rid: str, key: str, status: str
) -> None:
    conn.execute(
        "INSERT INTO catalog.ingestion_run (id, project_id, source_id, orchestrator, "
        "phase_run_id, transformation_step, code_version, idempotency_key, status, "
        "config_snapshot_id) VALUES (%s, %s, %s, 'o', %s, 's', 'v', %s, %s, %s)",
        (
            rid,
            ids["project"],
            ids["source"],
            _P.format(99),
            key,
            status,
            ids["snapshot"],
        ),
    )


def test_two_live_ingestion_runs_cannot_share_an_idempotency_key(conn: Any) -> None:
    """[UNMIRROR] The baseline: "PostgreSQL gets the partial unique index."

    Not merely tidier. The repository guard is a read-modify-write, correct only
    while one writer is in the database — which is the property this edition
    exists to remove. Two workers starting the same run concurrently both read
    "no live run" and both insert; the index makes the second one lose.
    """
    ids = _seed(conn)  # seeds one 'running' row with key 'KEY'
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_run(conn, ids, _P.format(60), "KEY", "running")


def test_a_failed_ingestion_run_does_not_block_a_retry(conn: Any) -> None:
    """The half the guard must NOT do. `failed` and `cancelled` are outside the
    partial index's predicate, so a key is reusable after a failure — which is
    the whole point of retrying one."""
    ids = _seed(conn)
    _insert_run(conn, ids, _P.format(61), "RETRY", "failed")
    _insert_run(conn, ids, _P.format(62), "RETRY", "running")

    assert (
        conn.execute(
            "SELECT count(*) FROM catalog.ingestion_run WHERE idempotency_key='RETRY'"
        ).fetchone()[0]
        == 2
    )


def _insert_result_set(
    conn: Any,
    ids: dict[str, str],
    rsid: str,
    fingerprint: str,
    mode: str | None,
    status: str = "succeeded",
    completed: str | None = "2026-01-01",
    created: str = "2026-01-01",
) -> None:
    conn.execute(
        "INSERT INTO curated.indicator_result_set (id, project_id, indicator_slug, "
        "task_run_id, network_mode, config_snapshot_id, parameters_hash, "
        "input_fingerprint, code_version, status, created_at, completed_at) "
        "VALUES (%s, %s, 'walkability', %s, %s, %s, 'h', %s, 'v', %s, %s, %s)",
        (
            rsid,
            ids["project"],
            _P.format(99),
            mode,
            ids["snapshot"],
            fingerprint,
            status,
            created,
            completed,
        ),
    )


def _seed_indicator(conn: Any) -> dict[str, str]:
    ids = _seed(conn)
    conn.execute(
        "INSERT INTO curated.indicator_definition (slug, name, version, status, "
        "computation_kind, implementation_ref, result_grain, value_type) VALUES "
        "('walkability', 'W', '1', 'active', 'direct', 'ref', 'feature', 'numeric')"
    )
    return ids


def test_travel_mode_is_part_of_the_duplicate_run_guard(conn: Any) -> None:
    """The guard the baseline states is (indicator_slug, input_fingerprint,
    scenario_id). network_mode is a result-set dimension that statement predates —
    migration 0010 exists precisely because a walking baseline was being compared
    against a cycling scenario. Without it in the key, computing the second travel
    mode for one indicator would be refused as a duplicate."""
    ids = _seed_indicator(conn)
    _insert_result_set(conn, ids, _P.format(70), "fp", "walking")
    _insert_result_set(conn, ids, _P.format(71), "fp", "cycling")

    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_result_set(conn, ids, _P.format(72), "fp", "walking")


# ---- Serving views --------------------------------------------------


def test_the_result_set_view_reads_the_published_set_per_mode(conn: Any) -> None:
    """Private build history stays hidden until each mode's pointer moves."""
    ids = _seed_indicator(conn)
    _insert_result_set(
        conn,
        ids,
        _P.format(73),
        "fp-old",
        "walking",
        completed="2026-01-01",
        created="2026-01-01",
    )
    _insert_result_set(
        conn,
        ids,
        _P.format(74),
        "fp-new",
        "walking",
        completed="2026-02-01",
        created="2026-02-01",
    )
    _insert_result_set(
        conn,
        ids,
        _P.format(75),
        "fp-live",
        "walking",
        completed=None,
        created="2026-03-01",
    )
    _insert_result_set(
        conn,
        ids,
        _P.format(76),
        "fp-cyc",
        "cycling",
        completed="2026-01-15",
        created="2026-01-15",
    )
    conn.execute(
        "INSERT INTO curated.indicator_result_generation "
        "(id, project_id, scenario_id, network_mode, config_snapshot_id, "
        "published_at) VALUES "
        "(%s, %s, NULL, 'walking', %s, now()), "
        "(%s, %s, NULL, 'cycling', %s, now())",
        (
            _P.format(77),
            ids["project"],
            ids["snapshot"],
            _P.format(78),
            ids["project"],
            ids["snapshot"],
        ),
    )
    conn.execute(
        "INSERT INTO curated.indicator_result_generation_member "
        "(project_id, generation_id, indicator_slug, result_set_id) VALUES "
        "(%s, %s, 'walkability', %s), (%s, %s, 'walkability', %s)",
        (
            ids["project"],
            _P.format(77),
            _P.format(74),
            ids["project"],
            _P.format(78),
            _P.format(76),
        ),
    )
    conn.execute(
        "INSERT INTO curated.indicator_result_publication "
        "(project_id, scenario_id, network_mode, generation_id, published_at) "
        "VALUES (%s, NULL, 'walking', %s, now()), "
        "(%s, NULL, 'cycling', %s, now())",
        (ids["project"], _P.format(77), ids["project"], _P.format(78)),
    )

    picked = conn.execute(
        "SELECT network_mode, input_fingerprint FROM serving.indicator_result_set_v "
        "ORDER BY network_mode"
    ).fetchall()

    assert picked == [("cycling", "fp-cyc"), ("walking", "fp-new")]


def test_the_result_set_view_does_not_rank_result_history(conn: Any) -> None:
    definition = (
        conn.execute(
            "SELECT pg_get_viewdef('serving.indicator_result_set_v'::regclass, true)"
        )
        .fetchone()[0]
        .lower()
    )

    assert "indicator_result_publication" in definition
    assert "indicator_result_generation_member" in definition
    assert "distinct on" not in definition
    assert "row_number" not in definition


def test_the_comparison_view_keeps_travel_modes_apart(conn: Any) -> None:
    """[SAME] This is migration 0010's definition, not 0007's. 0007 joined only on
    feature and indicator, which compares a walking baseline against a cycling
    scenario once both modes coexist. Only the fixed form is ported."""
    definition = conn.execute(
        "SELECT pg_get_viewdef('serving.indicator_result_compare_v'::regclass, true)"
    ).fetchone()[0]

    assert "network_mode = base.network_mode" in definition.replace("scen.", "")


# ---- Structural invariants ------------------------------------------


def test_every_foreign_key_column_has_a_usable_index(conn: Any) -> None:
    """Postgres indexes only the REFERENCED side of a foreign key; DuckDB builds
    an ART index on the referencing column, so the baseline gets these free and
    never had to write them down.

    `indpred IS NULL` is the part that matters and the part a first attempt gets
    wrong. Postgres cannot use a PARTIAL index for the scan that proves a parent
    has no children, so a `WHERE is_current` read index leaves the key uncovered
    while looking like it covered it. Ten foreign keys were uncovered under this
    rule and passed under the lenient one.

    This is not theoretical here: the DuckDB edition deletes a project by deleting
    its FILE, and under ADR 0008 D1 that becomes row deletion across sixteen
    tables holding every project on the server.
    """
    uncovered = conn.execute(
        """
        SELECT c.conrelid::regclass::text || '.' || a.attname
        FROM pg_constraint c
        JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
        WHERE c.contype = 'f'
          AND k.ord = 1
          AND c.connamespace IN ('catalog'::regnamespace, 'curated'::regnamespace)
          AND NOT EXISTS (
              SELECT 1 FROM pg_index i
              WHERE i.indrelid = c.conrelid
                AND i.indkey[0] = k.attnum
                AND i.indpred IS NULL
          )
        ORDER BY 1
        """
    ).fetchall()

    assert [r[0] for r in uncovered] == []


def test_high_volume_vocabularies_are_native_enums(conn: Any) -> None:
    """The two tables that grow with city size each carry two of these columns, so
    a varlena instead of 4 bytes is paid per row on millions of rows — in tables
    that are also bulk-loaded."""
    rows = conn.execute(
        "SELECT table_name||'.'||column_name, data_type, udt_name "
        "FROM information_schema.columns "
        "WHERE table_schema='curated' "
        "AND table_name IN ('observation','indicator_result','feature_relationship') "
        "AND column_name IN ('value_type','quality_flag','status','relationship_kind',"
        "'relationship_metric')"
    ).fetchall()

    assert dict((r[0], r[2]) for r in rows) == {
        "observation.value_type": "value_type",
        "observation.quality_flag": "quality_flag",
        "indicator_result.value_type": "value_type",
        "indicator_result.quality_flag": "quality_flag",
        "indicator_result.status": "indicator_result_status",
        "feature_relationship.relationship_kind": "relationship_kind",
        "feature_relationship.relationship_metric": "relationship_metric",
    }
    for key, data_type, _ in rows:
        assert data_type == "USER-DEFINED", f"{key} is {data_type}"


def test_no_table_name_appears_in_two_schemas(conn: Any) -> None:
    """Every repository writes UNQUALIFIED table names and lets `search_path`
    resolve them, because the deployment's sub-schemas carry a prefix
    (`<name>_curated`) and `curated.feature` therefore does not resolve.

    That is only safe while no name occurs twice: with a duplicate, the order of
    `search_path` would silently decide which table a query hit, and the failure
    would look like missing rows rather than an error. Asserted here so adding a
    `catalog.scenario` next to a `curated.scenario` fails now rather than in
    whichever read happened to be pointed at the wrong one.
    """
    duplicated = conn.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema IN ('catalog', 'curated', 'serving') "
        "GROUP BY table_name HAVING count(*) > 1"
    ).fetchall()

    assert [r[0] for r in duplicated] == []


# ---- ingestion_run_id indexing ---------------------------------------


def test_only_the_foreign_key_ingestion_run_columns_stay_indexed(conn: Any) -> None:
    """0002 indexed `ingestion_run_id` on every table carrying it; 0004 drops
    the two that are not foreign keys.

    Where the column IS a key the index is load-bearing — Postgres does not
    index the referencing side, so an uncovered key turns every parent delete
    into a sequential scan of the child. On `curated.feature` and
    `curated.observation` the column is a lineage token with no `REFERENCES`
    (0002 says so where it declares them), nothing reads either table by it,
    and the one predicate that mentions it is a `<> ALL` anti-match no btree
    can serve. Those two were pure write amplification on the two tables that
    grow with city size.

    Asserted by column rather than by index name, so the rule stays checked if
    an index is ever renamed — and so it reads as the invariant it is.
    """
    indexed = {
        (row[0], row[1])
        for row in conn.execute(
            "SELECT c.relname, n.nspname FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = c.oid "
            "  AND a.attnum = i.indkey[0] "
            "WHERE a.attname = 'ingestion_run_id' AND i.indpred IS NULL"
        ).fetchall()
    }
    keyed = {
        (row[0], row[1])
        for row in conn.execute(
            "SELECT c.relname, n.nspname FROM pg_constraint k "
            "JOIN pg_class c ON c.oid = k.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = c.oid "
            "  AND a.attnum = k.conkey[1] "
            "WHERE k.contype = 'f' AND a.attname = 'ingestion_run_id'"
        ).fetchall()
    }

    # Every foreign key on the column is covered...
    assert keyed <= indexed, (
        f"uncovered ingestion_run_id foreign key: {keyed - indexed}"
    )
    # ...and nothing else on the column is indexed for no one.
    assert indexed == keyed, f"index with no key to serve: {indexed - keyed}"
    # The two this migration removed, named explicitly so the intent is legible.
    assert ("feature", "curated") not in indexed
    assert ("observation", "curated") not in indexed


# ---- cross-dialect column parity ------------------------------------------
#
# The compounding cost of the two-dialect schema is not the Python (the
# adapters are deliberately divergent) — it is the DDL: every new column must
# land in the DuckDB baseline AND here, and until this test nothing checked
# them against each other mechanically. Table-level parity is asserted above
# (`test_every_baseline_table_survived_the_port`); this walks COLUMNS.


def _columns_by_table(
    rows: list[tuple[str, str, str]],
) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for table_schema, table_name, column in rows:
        out.setdefault(f"{table_schema}.{table_name}", set()).add(column)
    return out


#: Columns one dialect legitimately carries and the other must not. Every
#: entry is a documented decision — an UNDOCUMENTED difference fails the test.
#: Postgres puts every deployment's projects in ONE shared schema, so each
#: project-tier table is tenant-keyed; the DuckDB edition is a file per
#: project and needs no such column (ADR 0008 D1).
_PG_ONLY_COLUMNS = {"project_id"}


def test_every_duckdb_column_exists_in_postgres_and_vice_versa(
    conn: Any,
) -> None:
    """A column added to one dialect's DDL and forgotten in the other fails
    here by name, instead of surfacing as an adapter INSERT error (or a
    silently-absent value) on the other backend months later."""
    import duckdb  # noqa: TID251 — this test builds the baseline schema itself

    from ghsci.storage.duckdb.migrations import MigrationRunner

    ddb = duckdb.connect(":memory:")
    MigrationRunner(ddb).apply_directory(
        Path(__file__).resolve().parents[2] / "src/ghsci/migrations/v1/project"
    )
    duck_rows = ddb.execute(
        """
        SELECT table_schema, table_name, column_name
        FROM information_schema.columns
        WHERE table_schema IN ('catalog', 'curated', 'serving')
          AND table_name IN (
            SELECT table_name FROM information_schema.tables
            WHERE table_type = 'BASE TABLE'
          )
        """
    ).fetchall()
    duck = _columns_by_table([tuple(r) for r in duck_rows])

    pg_rows = conn.execute(
        """
        SELECT c.table_schema, c.table_name, c.column_name
        FROM information_schema.columns c
        JOIN information_schema.tables t
          ON t.table_schema = c.table_schema
         AND t.table_name = c.table_name
        WHERE c.table_schema IN ('catalog', 'curated', 'serving')
          AND t.table_type = 'BASE TABLE'
        """
    ).fetchall()
    pg_cols = _columns_by_table([tuple(r) for r in pg_rows])

    shared = duck.keys() & pg_cols.keys()
    # Guard against a vacuous pass: if either side's introspection query broke,
    # an empty intersection would "assert nothing" and read as parity.
    assert len(shared) >= 15, f"suspiciously few shared tables: {sorted(shared)}"

    problems: list[str] = []
    for table in sorted(shared):
        missing_in_pg = duck[table] - pg_cols[table]
        extra_in_pg = pg_cols[table] - duck[table] - _PG_ONLY_COLUMNS
        if missing_in_pg:
            problems.append(f"{table}: missing in postgres: {sorted(missing_in_pg)}")
        if extra_in_pg:
            problems.append(
                f"{table}: only in postgres (undocumented): {sorted(extra_in_pg)}"
            )
    assert not problems, (
        "column parity broken between the DuckDB baseline and the Postgres "
        "schema — a new column must land in BOTH DDL series in the same PR "
        "(or be recorded in _PG_ONLY_COLUMNS with its reason):\n" + "\n".join(problems)
    )
