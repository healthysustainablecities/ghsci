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
        assert plane.integrity_check() == []
    finally:
        plane.close()


def test_osm_pin_is_left_without_json_when_the_row_moved(tmp_path: Path) -> None:
    path, project = _pre_0013_database(tmp_path)
    plane = SqliteControlPlane(path)
    try:
        pin = plane.cache_catalog.get_project_source(project, "osm_old")
        assert pin is not None and pin.resolved_json is None
    finally:
        plane.close()
