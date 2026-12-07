"""A project's source pins: one row per source part, any provider, the
resolved source kept, and OSM pins written before 0013 back-filled."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci._hashing import tagged_digest
from ghsci.loaders.types import ResolvedSource
from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin
from ghsci.storage.sqlite._serde import to_timestamp_text
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.connection import close_connection, open_connection
from ghsci.storage.sqlite.migrations import CONTROL_MIGRATIONS, MigrationRunner
from ghsci.storage.sqlite.transaction import atomic

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _project(plane: SqliteControlPlane) -> str:
    project_id = str(uuid4())
    with atomic(plane._con):  # noqa: SLF001 - a bare control-plane project row
        plane._con.execute(  # noqa: SLF001
            "INSERT INTO projects (id, codename, name, created_at) VALUES (?,?,?,?)",
            (project_id, project_id[:8], "P", to_timestamp_text(_NOW)),
        )
    return project_id


def _pin(project: str, role: str, part: str = "", **kw: object) -> ProjectSourcePin:
    fields: dict[str, object] = {
        "project_id": project,
        "loader_role": role,
        "provider": "stac",
        "source_key": "selector",
        "identity_sha256": "identity",
        "selected_at": _NOW,
        "source_part": part,
    }
    fields.update(kw)
    return ProjectSourcePin(**fields)  # type: ignore[arg-type]


def test_a_pin_needs_no_cache_source_row(tmp_path: Path) -> None:
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        project = _project(plane)
        pin = _pin(project, "greenness", resolved_json='{"x": 1}')
        plane.cache_catalog.pin_project_source(pin)
        assert plane.cache_catalog.get_project_source(project, "greenness") == pin
    finally:
        plane.close()


def test_parts_are_separate_pins(tmp_path: Path) -> None:
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        project = _project(plane)
        a = _pin(project, "gtfs", "feed-a", provider="gtfs")
        b = _pin(project, "gtfs", "feed-b", provider="gtfs", identity_sha256="b")
        plane.cache_catalog.pin_project_source(a)
        plane.cache_catalog.pin_project_source(b)
        assert plane.cache_catalog.list_project_sources(project, "gtfs") == [a, b]
        assert plane.cache_catalog.get_project_source(project, "gtfs", "feed-b") == b
        assert plane.cache_catalog.get_project_source(project, "gtfs") is None

        plane.cache_catalog.drop_project_source(project, "gtfs", "feed-a")
        assert plane.cache_catalog.list_project_sources(project, "gtfs") == [b]
    finally:
        plane.close()


def _pre_0013_database(tmp_path: Path) -> tuple[Path, str]:
    """A database at 0012 with one OSM cache_sources row and two OSM pins: one
    whose identity the row still names, one the row has moved on from."""
    before = tmp_path / "before_0013"
    before.mkdir()
    for sql in sorted(CONTROL_MIGRATIONS.glob("*.sql")):
        if sql.name < "0013":
            shutil.copy(sql, before / sql.name)
    path = tmp_path / "global.sqlite"
    now = to_timestamp_text(_NOW)
    project = str(uuid4())
    con = open_connection(path)
    MigrationRunner(con).apply_directory(before)
    metadata = {
        "extract_id": "monaco",
        "validator_kind": "md5",
        "extract_source": "Geofabrik",
        "aoi_bbox": [7.4, 43.7, 7.5, 43.8],
        "extract_bounds": [7.0, 43.0, 8.0, 44.0],
    }
    with atomic(con):
        con.execute(
            "INSERT INTO projects (id, codename, name, created_at) "
            "VALUES (?, 'lp', 'LP', ?)",
            (project, now),
        )
        con.execute(
            "INSERT INTO cache_sources (id, provider, source_key, source_uri, "
            "selector_fingerprint, upstream_validator, checked_at, metadata_json, "
            "created_at, updated_at) VALUES (?, 'osm_extract', 'selector', "
            "'https://x/monaco.osm.pbf', 'selector', ?, ?, ?, ?, ?)",
            (str(uuid4()), "0" * 32, now, json.dumps(metadata), now, now),
        )
        matching = tagged_digest("osm_extract", "monaco", "md5", "0" * 32)
        for role, identity in (("osm", matching), ("osm_old", "moved-on")):
            con.execute(
                "INSERT INTO cache_project_sources (project_id, loader_role, "
                "provider, source_key, identity_sha256, selected_at, "
                "content_sha256) VALUES (?, ?, 'osm_extract', 'selector', ?, ?, ?)",
                (project, role, identity, now, "c" * 64),
            )
    close_connection(con)
    return path, project


def test_osm_pin_backfills_when_identity_matches(tmp_path: Path) -> None:
    path, project = _pre_0013_database(tmp_path)
    plane = SqliteControlPlane(path)
    try:
        pin = plane.cache_catalog.get_project_source(project, "osm")
        assert pin is not None and pin.source_part == ""
        assert pin.resolved_json is not None
        resolved = ResolvedSource.model_validate_json(pin.resolved_json)
        assert resolved.identity_sha256 == pin.identity_sha256
        assert resolved.source_uri == "https://x/monaco.osm.pbf"
        assert (resolved.validator_kind, resolved.validator_value) == ("md5", "0" * 32)
        assert resolved.content_sha256 == "c" * 64
        assert resolved.metadata["extract_id"] == "monaco"
        assert resolved.metadata["replaced_in_place"] is True
        assert plane.integrity_check() == []
    finally:
        plane.close()


def test_osm_pin_the_row_moved_on_keeps_its_own_identity(tmp_path: Path) -> None:
    """The row names a newer extract: the pin keeps its own identity and bytes,
    with no validator, so the loader looks for the clip cut from those bytes
    and never downloads the newer extract as this one."""
    path, project = _pre_0013_database(tmp_path)
    plane = SqliteControlPlane(path)
    try:
        pin = plane.cache_catalog.get_project_source(project, "osm_old")
        assert pin is not None and pin.resolved_json is not None
        resolved = ResolvedSource.model_validate_json(pin.resolved_json)
        assert resolved.identity_sha256 == "moved-on"
        assert resolved.content_sha256 == "c" * 64
        assert (resolved.validator_kind, resolved.validator_value) == (None, None)
        assert resolved.metadata["extract_id"] == "monaco"
    finally:
        plane.close()


def test_osm_backfill_never_overwrites_a_pin_written_since(tmp_path: Path) -> None:
    """The back-fill writes only a pin still without its source, and still on
    the identity it read: a run that pinned anew in between keeps its pin."""
    from ghsci.storage.sqlite.repositories import cache_catalog

    path, project = _pre_0013_database(tmp_path)
    con = open_connection(path)
    MigrationRunner(con).apply_directory(CONTROL_MIGRATIONS)
    real = cache_catalog.fetch_all

    def read_then_a_run_pins(*args: object, **kw: object) -> object:
        rows = real(*args, **kw)  # type: ignore[arg-type]
        con.execute(
            "UPDATE cache_project_sources SET identity_sha256 = 'new', "
            "resolved_json = '{}' WHERE project_id = ?",
            (project,),
        )
        return rows

    try:
        cache_catalog.fetch_all = read_then_a_run_pins  # type: ignore[assignment]
        assert cache_catalog.backfill_osm_pins(con) == 0
    finally:
        cache_catalog.fetch_all = real
    rows = con.execute(
        "SELECT resolved_json FROM cache_project_sources WHERE project_id = ?",
        (project,),
    ).fetchall()
    close_connection(con)
    assert [row[0] for row in rows] == ["{}", "{}"]


def _snapshot(
    plane: SqliteControlPlane,
    project: str,
    version: int,
    fetch: list[dict[str, object]],
) -> None:
    config = {
        "sources": {"gtfs": [{"preset": "x", "params": {"fetch": f}} for f in fetch]}
    }
    with atomic(plane._con):  # noqa: SLF001 - a snapshot written before the seed
        plane._con.execute(  # noqa: SLF001
            "INSERT INTO project_config_snapshot (id, project_id, config_version, "
            "config_hash, config_json, resolved_sources_json, source, code_version, "
            "created_at) VALUES (?, ?, ?, ?, ?, '{}', 'api', 'test', ?)",
            (
                str(uuid4()),
                project,
                version,
                f"hash-{version}",
                json.dumps(config),
                to_timestamp_text(_NOW),
            ),
        )


def test_seed_pins_from_config_sha256(tmp_path: Path) -> None:
    """Each fetched timetable of a project's latest snapshot is pinned to the copy
    its settings named (its sha256) on the first open after the field went; a pin
    already there is never overwritten, and an earlier snapshot is not read."""
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    path = tmp_path / "global.sqlite"
    plane = SqliteControlPlane(path)
    project = _project(plane)
    feeds: list[dict[str, object]] = [
        {"provider": "mobilitydatabase", "feed_id": "a", "sha256": "a" * 64},
        {
            "provider": "url",
            "feed_id": "link-1",
            "url": "https://x/gtfs.zip",
            "sha256": "b" * 64,
        },
        {"provider": "mobilitydatabase", "feed_id": "unpinned"},
    ]
    _snapshot(plane, project, 1, [{**feeds[0], "sha256": "0" * 64}])
    _snapshot(plane, project, 2, feeds)
    plane.cache_catalog.pin_project_source(
        _pin(project, "gtfs", "link-1", provider="url", identity_sha256="kept")
    )
    plane.close()

    selectors = GtfsLoader.source_selector(
        {"feature_type_id": "ft", "fetch_feeds": feeds}
    )
    for _ in range(2):  # idempotent
        plane = SqliteControlPlane(path)
        try:
            pins = {
                p.source_part: p
                for p in plane.cache_catalog.list_project_sources(project, "gtfs")
            }
        finally:
            plane.close()
        assert set(pins) == {"a", "link-1"}
        assert pins["link-1"].identity_sha256 == "kept"
        seeded = pins["a"]
        assert seeded.provider == "mobilitydatabase"
        assert seeded.source_key == selectors["a"]
        assert seeded.identity_sha256 == seeded.content_sha256 == "a" * 64
        assert seeded.resolved_json is not None
        resolved = ResolvedSource.model_validate_json(seeded.resolved_json)
        assert resolved.source_key == selectors["a"]
        assert resolved.identity_sha256 == "a" * 64
        assert resolved.metadata == {"replaced_in_place": True}  # a latest copy
