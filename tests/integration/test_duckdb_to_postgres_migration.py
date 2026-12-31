"""The migration tool, end to end: a real DuckDB city into a real Postgres.

The synthetic city is the same one the perf suite benchmarks — region, grid,
sample points, containment relationships, a population layer, a routable
network sentinel and destination layers — so the copy is exercised by data
shaped like production's, including the case that breaks naive copies:
``sample_point`` geometry stored in the network's metric CRS while everything
else is EPSG:4326.

Verification is not re-implemented here. The tool's own gate — the repository
digests both adapters compute in their own SQL — runs inside
``migrate_project`` and raises on any mismatch, so these tests assert the
things the gate cannot: the refusals, the read-only source, and that the
migrated project actually serves through the Postgres API surface.
"""

from __future__ import annotations

import dataclasses
import json
import os
import runpy
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pytest

from tests._support.control_plane import seed_project

psycopg = pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.api.city_snapshots import snapshots_dir  # noqa: E402
from ghsci.indicators.registry import indicator_registry  # noqa: E402
from ghsci.orchestration.rasters import (  # noqa: E402
    attribute_raster_key,
    composite_raster_key,
    raster_files,
)
from ghsci.settings.deployment import DeploymentConfig  # noqa: E402
from ghsci.storage.duckdb import DuckdbBackend  # noqa: E402
from ghsci.storage.duckdb.backend import _resolve_project_path  # noqa: E402
from ghsci.storage.ids import ConfigSnapshotId, ProjectId  # noqa: E402
from ghsci.storage.project_lifecycle import ProjectLifecycle  # noqa: E402
from ghsci.testing.synthetic import seed_synthetic_city  # noqa: E402
from ghsci_server.migrate import (  # noqa: E402
    MigrationError,
    _plane_projects,
    migrate_project,
)
from ghsci_server.storage_postgres.project_anchor import ensure_anchor  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV, _unique_schema  # noqa: E402
from tests._support.grid import grid_batch, write_grid, write_layer  # noqa: E402
from tests._support.indicator_results import (  # noqa: E402
    complete_on_grid,
    open_set,
    publish,
    stored_flags,
)

pytestmark = pytest.mark.integration

PEOPLE = "population_total"


def _deployment(home: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(home),
                "global_db_path": str(home / "global.duckdb"),
                "project_db_dir": str(home / "projects"),
            }
        }
    )


@pytest.fixture(scope="module")
def duckdb_city(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """One seeded DuckDB project, shared by the module: seeding builds a real
    routable network and is the expensive part."""
    import ghsci.indicators.builtins  # noqa: F401 - registers the catalog

    home = tmp_path_factory.mktemp("duck_city")
    deployment = _deployment(home)
    backend = DuckdbBackend(deployment)
    project_id = ProjectId(uuid4())
    project = backend.open_project_backend(project_id)
    project.indicator_catalog.sync(indicator_registry.to_manifest())
    counts = seed_synthetic_city(
        project, scale="small", config_snapshot_id=ConfigSnapshotId(uuid4())
    )
    # The seeder works purely on the project tier.
    _seed_plane_project(deployment, project_id)
    backend.close()
    return deployment, project_id, counts


def _seed_plane_project(deployment: DeploymentConfig, project_id: ProjectId) -> None:
    """The control-plane project the migration ports (ADR 0026)."""
    from ghsci.storage.sqlite.backend import SqliteControlPlane
    from ghsci.testing import make_project_config

    plane = SqliteControlPlane.for_deployment(deployment)
    try:
        seed_project(
            plane.project_config,
            project_id,
            make_project_config(
                codename=f"migrated-{str(project_id)[-12:]}", name="Migrated"
            ),
        )
    finally:
        plane.close()


@pytest.fixture
def target(tmp_path: Path) -> Any:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    schema = _unique_schema(tmp_path)
    server = DeploymentConfig(storage={"data_dir": str(tmp_path / "server")})
    handle = PostgresBackend(dsn=dsn, schema=schema, deployment=server)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def test_a_seeded_city_migrates_and_its_digests_agree(
    duckdb_city: Any, target: Any
) -> None:
    """The whole point, in one motion. ``migrate_project`` raises on any
    digest disagreement, so success here IS the value-level parity claim —
    including the sample_point layer, whose geometry must arrive stamped with
    the network's metric SRID or the schema's CHECK refuses it."""
    from ghsci_server.migrate import _project_ids

    deployment, project_id, counts = duckdb_city

    assert _project_ids(deployment) == [project_id]
    copied = migrate_project(deployment, target, project_id, report=lambda _: None)

    assert copied["feature"] >= (
        counts["grid_cells"] + counts["sample_points"] + 1  # + region
    )
    assert copied["observation"] > 0
    assert copied["grid_input"] == 1
    assert copied["feature_relationship"] > 0
    assert "projects" not in copied  # the anchor is ensure()d, not copied
    with target._connections.connection() as conn:  # noqa: SLF001
        (anchors,) = conn.execute(
            "SELECT count(*) FROM projects WHERE id = %s", (str(project_id),)
        ).fetchone()
    assert anchors == 1
    # The migrated rows serve through the Postgres ports, not merely exist:
    # the same reads the API's routes perform.
    project = target.open_project_backend(project_id)
    grid = project.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(grid) == counts["grid_cells"]
    # sample_point survived the SRID stamping with its metric CRS intact.
    with target._connections.connection() as conn:
        (srid,) = conn.execute(
            "SELECT DISTINCT ST_SRID(geometry) FROM feature "
            "WHERE project_id = %s AND type_slug = 'sample_point'",
            (str(project_id),),
        ).fetchone()
    assert srid not in (0, None)


def test_an_older_project_moves_without_grid_rows(tmp_path: Path, target: Any) -> None:
    """A file the previous release wrote last (migration 0019) holds the grid's values
    as rows. None arrives, and without loader manifests the project asks for a run."""
    deployment = _deployment(tmp_path)
    backend = DuckdbBackend(deployment)
    project_id = ProjectId(uuid4())
    project = backend.open_project_backend(project_id)
    project.indicator_catalog.sync(indicator_registry.to_manifest())
    squares = write_grid(project, {"a": (0, 0), "b": (0, 1)})
    _seed_plane_project(deployment, project_id)
    backend.close()
    connection = duckdb.connect(str(_resolve_project_path(deployment, project_id)))
    try:
        _back_to_0019(connection)
        _grid_values_as_rows(connection, list(squares.values()))
    finally:
        connection.close()

    # A refused move changes nothing: opening the file to copy it would upgrade it.
    file = _resolve_project_path(deployment, project_id)
    before = file.read_bytes()
    with target._connections.unit_of_work(), target._connections.connection() as conn:
        ensure_anchor(conn, _plane_projects(deployment)[project_id])
    with pytest.raises(MigrationError, match="already exists"):
        migrate_project(deployment, target, project_id, report=lambda _: None)
    assert file.read_bytes() == before
    with target._connections.connection() as conn:
        conn.execute("DELETE FROM projects")

    copied = migrate_project(deployment, target, project_id, report=lambda _: None)

    assert copied["feature"] == 2
    for table in (
        "observation",
        "indicator_result",
        "indicator_result_set",
        "indicator_result_publication",
        "loader_output_manifest",
        "grid_input",
        "grid",
    ):
        assert copied[table] == 0, table


def _back_to_0019(connection: Any) -> None:
    """Undo migrations 0020 and 0021."""
    connection.execute("""
        INSTALL spatial; LOAD spatial;
        DROP TABLE curated.grid;
        DROP TABLE curated.grid_input;
        DROP VIEW serving.indicator_result_set_v;
        ALTER TABLE curated.indicator_result_set DROP COLUMN grid_layer_digest;
        ALTER TABLE curated.indicator_result_set DROP COLUMN grid_digest;
        ALTER TABLE curated.indicator_result_generation DROP COLUMN grid_digest;
        DELETE FROM _migration WHERE id IN
            ('0020_grid_layers.sql', '0021_generation_grid.sql');
    """)


def _grid_values_as_rows(connection: Any, squares: list[Any]) -> None:
    """The population of each square, as an observation and as a published result."""
    snapshot, result_set, generation = uuid4(), uuid4(), uuid4()
    connection.execute(
        "INSERT INTO curated.observation (id, feature_id, source_id, "
        "ingestion_run_id, attribute_key, value_type, value_numeric, valid_from, "
        "is_current) SELECT uuid(), id, source_id, ingestion_run_id, "
        "'population_total', 'numeric', 1.0, valid_from, TRUE FROM curated.feature"
    )
    connection.execute(
        "INSERT INTO curated.indicator_result_set (id, indicator_slug, "
        "task_run_id, config_snapshot_id, parameters_hash, input_fingerprint, "
        "code_version, status) VALUES (?, 'grid_population', ?, ?, 'h', 'f', 'v', "
        "'succeeded')",
        [result_set, uuid4(), snapshot],
    )
    for square in squares:
        connection.execute(
            "INSERT INTO curated.indicator_result (id, result_set_id, feature_id, "
            "value_type, value_numeric) VALUES (uuid(), ?, ?, 'numeric', 1.0)",
            [result_set, square],
        )
    connection.execute(
        "INSERT INTO curated.indicator_result_generation (id, config_snapshot_id, "
        "published_at) VALUES (?, ?, now())",
        [generation, snapshot],
    )
    connection.execute(
        "INSERT INTO curated.indicator_result_generation_member "
        "(generation_id, indicator_slug, result_set_id) "
        "VALUES (?, 'grid_population', ?)",
        [generation, result_set],
    )
    connection.execute(
        "INSERT INTO curated.indicator_result_publication "
        "(generation_id, published_at) VALUES (?, now())",
        [generation],
    )
    connection.execute(
        "INSERT INTO catalog.loader_output_manifest (ingestion_run_id, "
        "integration_role) SELECT id, 'raster_grid' FROM catalog.ingestion_run LIMIT 1"
    )


@pytest.fixture
def small_city(tmp_path: Path) -> Any:
    """Two squares with their people, and a published result on them."""
    deployment = _deployment(tmp_path / "desktop")
    backend = DuckdbBackend(deployment)
    project_id = ProjectId(uuid4())
    project = backend.open_project_backend(project_id)
    project.indicator_catalog.sync(indicator_registry.to_manifest())
    a, b = write_grid(project, {"a": (0, 0), "b": (0, 1)}).values()
    write_layer(project, PEOPLE, {a: 10.0, b: None})
    result = complete_on_grid(
        project,
        open_set(project, network_mode="walking").id,
        {a: 0.1 + 0.2, b: 4.0},
        {b: "suspect"},
    )
    publish(project, result)
    _seed_plane_project(deployment, project_id)
    layers = project.grid_layers
    stored = {
        "people": layers.values(PEOPLE, include_nulls=True),
        "result": layers.result_values(result),
        "flags": stored_flags(project, result),
    }
    grid = backend.project_lifecycle.grid_dir(project_id)
    digests = {PEOPLE: layers.digest(PEOPLE), "result": result.grid_layer_digest}
    backend.close()
    return deployment, project_id, result.id, stored, grid, digests


def test_the_move_brings_the_grid_files(small_city: Any, target: Any) -> None:
    """Into a server with another data folder: every value reads there, and the map
    draws."""
    deployment, project_id, result_id, stored, grid, digests = small_city
    (grid / f"{'0' * 64}.tif").write_bytes(b"named by no row")

    migrate_project(deployment, target, project_id, report=lambda _: None)

    project = target.open_project_backend(project_id)
    result = project.indicator_result.get_result_set(result_id)
    layers = project.grid_layers
    assert layers.values(PEOPLE, include_nulls=True) == stored["people"]
    assert layers.result_values(result) == stored["result"]
    assert stored_flags(project, result) == stored["flags"]
    moved = target.project_lifecycle.grid_dir(project_id)
    assert moved != grid
    assert {p.stem for p in moved.iterdir()} == set(digests.values())
    key = attribute_raster_key(project, PEOPLE, "peak")
    assert raster_files(moved.parent, key) is not None

    # The restore drill asks the store for these same files.
    deploy = Path(__file__).resolve().parents[2] / "deploy"
    drill = runpy.run_path(str(deploy / "restore_drill.py"))
    with psycopg.connect(os.environ[POSTGRES_DSN_ENV]) as conn:
        named = conn.execute(
            drill["grid_digests_sql"](target._connections._names["global"])
        ).fetchall()
    assert {(str(project), digest) for project, digest in named} == {
        (str(project_id), digest) for digest in digests.values()
    }


def _add_greenness(deployment: DeploymentConfig, project_id: ProjectId) -> Path:
    """A satellite layer, as its loader leaves it; its file in the loaders' store."""
    backend = DuckdbBackend(deployment)
    project = backend.open_project_backend(project_id)
    stored = Path(deployment.storage.data_dir) / "cache" / "ndvi.tif"
    stored.parent.mkdir(parents=True)
    stored.write_bytes(b"pixels")
    facts = {"layer_key": "ab" * 32, "path": str(stored), "bands": ["ndvi"]}
    scene = project.feature_type.upsert_feature_type(
        type_slug="ndvi_year", name="Greenness", geometry_family="polygon"
    )
    batch = grid_batch(project, {"scene": (0, 0)}, lattice=None)
    features = dataclasses.replace(
        batch.features,
        attributes_json=[facts],
        type_slug="ndvi_year",
        feature_type_id=scene.id,
    )
    project.apply_curated_write_batch(dataclasses.replace(batch, features=features))
    backend.close()
    return stored


@pytest.mark.parametrize("image", ["linked", "stored", "gone"])
def test_the_move_brings_the_satellite_images(
    small_city: Any, target: Any, image: str
) -> None:
    """From the map's own link, or from the loaders' store; one that is nowhere is
    named, and the project has moved."""
    deployment, project_id, *_ = small_city
    stored = _add_greenness(deployment, project_id)
    link = ProjectLifecycle(deployment).artifacts_dir(project_id) / "rasters"
    name = f"{composite_raster_key('ab' * 32, 1)}.tif"
    if image == "linked":
        link.mkdir(parents=True, exist_ok=True)
        (link / name).write_bytes(b"pixels")
    if image != "stored":
        stored.unlink()
    said: list[str] = []

    migrate_project(deployment, target, project_id, report=said.append)

    moved = target.project_lifecycle.artifacts_dir(project_id) / "rasters" / name
    assert moved.is_file() == (image != "gone")
    assert ("ndvi_year" in "".join(said)) == (image == "gone")


def test_the_move_brings_the_saved_snapshots(small_city: Any, target: Any) -> None:
    deployment, project_id, *_ = small_city
    here, there = (
        snapshots_dir(files.artifacts_dir(project_id))
        for files in (ProjectLifecycle(deployment), target.project_lifecycle)
    )
    (here / "sha256").mkdir(parents=True)
    (here / "sha256" / "ab").write_bytes(b"kept")
    (here / "s1.json").write_text("{}")

    migrate_project(deployment, target, project_id, report=lambda _: None)

    assert (there / "sha256" / "ab").read_bytes() == b"kept"
    assert (there / "s1.json").read_text() == "{}"


def test_a_map_that_cannot_be_made_does_not_undo_the_move(
    small_city: Any, target: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ghsci_server.migrate as migrate

    def full(*_: Any) -> None:
        raise OSError("is the disk full?")

    monkeypatch.setattr(migrate, "publish_rasters", full)
    deployment, project_id, result_id, stored, *_ = small_city
    said: list[str] = []

    migrate_project(deployment, target, project_id, report=said.append)

    assert "disk full" in "".join(said)
    project = target.open_project_backend(project_id)
    result = project.indicator_result.get_result_set(result_id)
    assert project.grid_layers.result_values(result) == stored["result"]


@pytest.mark.parametrize("damage", ["damaged", "missing"])
@pytest.mark.parametrize("layer", [PEOPLE, "result"])
def test_a_move_refuses_a_layer_it_cannot_read(
    small_city: Any, target: Any, layer: str, damage: str
) -> None:
    """By name, and it leaves no project and no file behind."""
    deployment, project_id, _, _, grid, digests = small_city
    file = grid / f"{digests[layer]}.tif"
    content = file.read_bytes()
    if damage == "damaged":
        file.write_bytes(content[:-100])
    else:
        file.unlink()

    # A result is named with its travel mode: only a run of that mode makes it again.
    name = PEOPLE if layer == PEOPLE else r"population_per_sqkm \(walking\)"
    with pytest.raises(
        MigrationError, match=f"{name}.*{file.name}.* {damage}.*or clear its results"
    ):
        migrate_project(deployment, target, project_id, report=lambda _: None)

    with target._connections.connection() as conn:
        (projects,) = conn.execute("SELECT count(*) FROM projects").fetchone()
    assert projects == 0
    assert not target.project_lifecycle.grid_dir(project_id).exists()
    file.write_bytes(content)
    migrate_project(deployment, target, project_id, report=lambda _: None)


def test_a_move_inside_one_folder_copies_nothing(small_city: Any, target: Any) -> None:
    deployment, project_id, _, _, grid, _ = small_city
    before = {p: p.stat().st_mtime_ns for p in grid.iterdir()}
    target.project_lifecycle = ProjectLifecycle(deployment)

    migrate_project(deployment, target, project_id, report=lambda _: None)

    assert {p: p.stat().st_mtime_ns for p in grid.iterdir()} == before
    layers = target.open_project_backend(project_id).grid_layers
    assert layers.digest(PEOPLE) is not None


def test_migration_refuses_an_existing_target_project(
    duckdb_city: Any, target: Any
) -> None:
    """Re-running after success must not overwrite; the fix for a partial
    failure is the API's own deletion, then a re-run."""
    deployment, project_id, _ = duckdb_city
    migrate_project(deployment, target, project_id, report=lambda _: None)

    with pytest.raises(MigrationError, match="already exists"):
        migrate_project(deployment, target, project_id, report=lambda _: None)


def test_the_source_survives_migration_untouched(
    duckdb_city: Any, target: Any, tmp_path: Path
) -> None:
    """Read-only is the contract, so prove it with bytes: the project file
    must be identical before and after."""
    deployment, project_id, _ = duckdb_city
    source_file = _resolve_project_path(deployment, project_id)
    before = source_file.read_bytes()

    migrate_project(deployment, target, project_id, report=lambda _: None)

    assert source_file.read_bytes() == before


def test_the_source_control_plane_is_read_not_migrated(
    duckdb_city: Any, target: Any
) -> None:
    """The source's plane is a source too: a pending plane migration (here the
    destructive 0015) must not be applied by the port."""
    import sqlite3

    from ghsci.storage.sqlite.backend import default_control_db_path

    deployment, project_id, _ = duckdb_city
    plane_path = default_control_db_path(deployment)
    con = sqlite3.connect(plane_path)
    con.execute(
        "CREATE TABLE control_plane_import "
        "(name TEXT NOT NULL PRIMARY KEY, completed_at TEXT NOT NULL) STRICT"
    )
    con.execute("DELETE FROM _migration WHERE id LIKE '0015%'")
    con.commit()
    con.close()

    migrate_project(deployment, target, project_id, report=lambda _: None)

    con = sqlite3.connect(plane_path)
    try:
        assert con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'control_plane_import'"
        ).fetchone()
        assert not con.execute(
            "SELECT 1 FROM _migration WHERE id LIKE '0015%'"
        ).fetchone()
    finally:
        con.close()


def test_an_unknown_project_fails_before_touching_the_target(
    duckdb_city: Any, target: Any
) -> None:
    deployment, _, _ = duckdb_city
    missing = ProjectId(uuid4())

    with pytest.raises(MigrationError, match="not in the control plane"):
        migrate_project(deployment, target, missing, report=lambda _: None)
    with target._connections.connection() as conn:
        (projects,) = conn.execute("SELECT count(*) FROM projects").fetchone()
    assert projects == 0


def _city_with_network_crs(duckdb_city: Any, target_crs: str | None) -> ProjectId:
    """A copy of the city whose network says it is in ``target_crs``: a copy, because
    the fixture's source is shared and the other tests rely on it being untouched."""
    import shutil

    deployment, project_id, _ = duckdb_city
    original = _resolve_project_path(deployment, project_id)
    doctored_id = ProjectId(uuid4())
    doctored = _resolve_project_path(deployment, doctored_id)
    doctored.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(original, doctored)
    con = duckdb.connect(str(doctored))
    try:
        # The feature table carries an RTREE index; modifying the table needs
        # the extension that owns it, same as every real writer loads it.
        con.execute("INSTALL spatial; LOAD spatial;")
        (attrs_raw,) = con.execute(
            "SELECT attributes_json FROM curated.feature "
            "WHERE is_current = TRUE AND type_slug = 'network' LIMIT 1"
        ).fetchone()
        attrs = json.loads(attrs_raw) if isinstance(attrs_raw, str) else attrs_raw
        attrs["target_crs"] = target_crs
        con.execute(
            "UPDATE curated.feature SET attributes_json = ? "
            "WHERE is_current = TRUE AND type_slug = 'network'",
            [json.dumps(attrs)],
        )
    finally:
        con.close()
    return doctored_id


def test_layer_srids_resolve_the_network_metric_crs(duckdb_city: Any) -> None:
    """The synthetic network is EPSG:4326, so the migration above never
    exercises the branch that matters for a real city: sample_point stored in
    the network's METRIC CRS. Pin that resolution directly."""
    from ghsci_server.migrate import _Source

    source = _Source(duckdb_city[0], _city_with_network_crs(duckdb_city, "EPSG:32633"))
    try:
        srids = source.layer_srids()
    finally:
        source.close()

    assert srids["sample_point"] == 32633
    assert srids["__default__"] == 4326


@pytest.mark.parametrize("crs", ["", None])
def test_a_network_without_a_crs_is_read_as_the_adapters_read_it(
    duckdb_city: Any, crs: str | None
) -> None:
    from ghsci_server.migrate import _Source

    source = _Source(duckdb_city[0], _city_with_network_crs(duckdb_city, crs))
    try:
        assert source.layer_srids()["sample_point"] == 4326
    finally:
        source.close()


@pytest.mark.parametrize("crs", ["ESRI:102008", "EPSG:32628+5773"])
def test_a_network_crs_without_an_epsg_code_stops_the_migration(
    duckdb_city: Any, crs: str
) -> None:
    """PostGIS files geometry under an EPSG number: any other code would file the
    sample points as degrees."""
    from ghsci_server.migrate import _Source

    project_id = _city_with_network_crs(duckdb_city, crs)
    source = _Source(duckdb_city[0], project_id)
    try:
        with pytest.raises(MigrationError) as err:
            source.layer_srids()
    finally:
        source.close()
    assert str(project_id) in str(err.value)
    assert repr(crs) in str(err.value)


def test_a_retired_indicator_slug_does_not_break_the_generation_copy(
    tmp_path: Path, target: Any
) -> None:
    """A result set whose slug left the registry must not take the copy down.

    The set copy already skips those rows — nothing could serve them, because
    ``indicator_definition`` is re-synced from code on the target rather than
    copied. Its generation MEMBER carries the same slug as a foreign key onto
    that table, so a member left unfiltered references a definition that was
    never inserted and Postgres rejects the whole batch.

    Production reaches this state normally: DuckDB keeps the retired
    definition row (the catalog sync upserts, it does not delete), so the
    source is perfectly valid and only the target disagrees. It was found on
    hpc4ai, mid-cutover, with the API already stopped.
    """

    import ghsci.indicators.builtins  # noqa: F401 - registers the catalog

    deployment = _deployment(tmp_path)
    backend = DuckdbBackend(deployment)
    project_id = ProjectId(uuid4())
    project = backend.open_project_backend(project_id)
    project.indicator_catalog.sync(indicator_registry.to_manifest())
    _seed_plane_project(deployment, project_id)
    backend.close_all_project_backends()

    retired = "a_slug_this_build_no_longer_defines"
    snapshot, result_set, generation = uuid4(), uuid4(), uuid4()
    connection = duckdb.connect(str(_resolve_project_path(deployment, project_id)))
    try:
        connection.execute(
            # Cloned from a real definition rather than spelled out: the row
            # only has to be valid, and every CHECK on this table is one more
            # thing a hand-written fixture would have to track.
            "INSERT INTO curated.indicator_definition "
            "SELECT * REPLACE (? AS slug) FROM curated.indicator_definition "
            "LIMIT 1",
            [retired],
        )
        connection.execute(
            "INSERT INTO curated.indicator_result_set (id, indicator_slug, "
            "task_run_id, config_snapshot_id, parameters_hash, input_fingerprint, "
            "code_version, status) VALUES (?, ?, ?, ?, 'h', 'f', 'v', 'succeeded')",
            [result_set, retired, uuid4(), snapshot],
        )
        connection.execute(
            "INSERT INTO curated.indicator_result_generation (id, "
            "config_snapshot_id, published_at) VALUES (?, ?, now())",
            [generation, snapshot],
        )
        connection.execute(
            "INSERT INTO curated.indicator_result_generation_member "
            "(generation_id, indicator_slug, result_set_id) VALUES (?, ?, ?)",
            [generation, retired, result_set],
        )
    finally:
        connection.close()

    # The migrator opens the source read-only, which DuckDB refuses while this
    # process still holds a read-write handle on the same file.
    backend.close()

    migrate_project(deployment, target, project_id, report=lambda *_: None)

    members = target.open_project_backend(project_id)
    with target._connections.connection() as conn:  # noqa: SLF001 - same edition
        surviving = conn.execute(
            "SELECT count(*) FROM indicator_result_generation_member "
            "WHERE indicator_slug = %s",
            (retired,),
        ).fetchone()[0]
    assert surviving == 0, "a member for a retired slug reached the target"
    assert members is not None


def test_a_failed_copy_leaves_no_anchor_and_a_rerun_succeeds(
    duckdb_city: Any, target: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The anchor is written inside the copy transaction: a copy that fails
    leaves nothing behind, so the re-run is not refused as "already exists"."""
    import ghsci_server.migrate as migrate

    deployment, project_id, _ = duckdb_city
    real = migrate._copy_table
    calls = {"n": 0}

    def failing(*args: Any, **kwargs: Any) -> int:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("boom")
        return real(*args, **kwargs)

    monkeypatch.setattr(migrate, "_copy_table", failing)
    with pytest.raises(RuntimeError, match="boom"):
        migrate_project(deployment, target, project_id, report=lambda _: None)
    with target._connections.connection() as conn:  # noqa: SLF001
        (anchors,) = conn.execute("SELECT count(*) FROM projects").fetchone()
    assert anchors == 0

    monkeypatch.setattr(migrate, "_copy_table", real)
    migrate_project(deployment, target, project_id, report=lambda _: None)


def test_a_project_file_absent_from_the_plane_is_refused_before_any_write(
    tmp_path: Path, target: Any
) -> None:
    deployment = _deployment(tmp_path)
    backend = DuckdbBackend(deployment)
    orphan = ProjectId(uuid4())
    backend.open_project_backend(orphan)
    backend.close()
    file = _resolve_project_path(deployment, orphan)
    connection = duckdb.connect(str(file))
    _back_to_0019(connection)
    connection.close()
    before = file.read_bytes()

    with pytest.raises(MigrationError, match="not in the control plane"):
        migrate_project(deployment, target, orphan, report=lambda _: None)
    assert file.read_bytes() == before
    with target._connections.connection() as conn:  # noqa: SLF001
        (anchors,) = conn.execute("SELECT count(*) FROM projects").fetchone()
    assert anchors == 0
