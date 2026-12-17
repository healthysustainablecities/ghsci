"""Bulk writes stream in bounded windows, whatever the batch size.

PostgreSQL refuses any single protocol message over 1 GB ("Cannot enlarge string
buffer containing 1073741808 bytes"): a batch bound as one statement's arrays
fails once a city is large enough (Rome's heat step: 2.75 M observations). Every
bulk write therefore goes through ``_bulk.insert_rows`` — COPY where the session
may use it, a windowed ``INSERT ... SELECT FROM unnest`` where row-level security
forbids COPY — and the reads around it are windowed the same way.

The window is shrunk to 3 so a handful of rows crosses several windows.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

import psycopg  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from ghsci.storage.interfaces.feature import FeatureWrite  # noqa: E402
from ghsci.storage.interfaces.observation import ObservationWrite  # noqa: E402
from ghsci_server.storage_postgres import _bulk  # noqa: E402
from tests._support.backends import (  # noqa: E402
    POSTGRES_DSN_ENV,
    ingestion_run,
    open_backend,
    open_project,
)

_POLY = (
    "0103000000010000000500000000000000000000000000000000000000000000000000F03F"
    "0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000"
    "F03F00000000000000000000000000000000"
)
_COLUMNS = (
    ("id", "uuid"),
    ("value", "double precision"),
    ("label", "text"),
    ("payload", "jsonb"),
    ("at", "timestamptz"),
)


@pytest.fixture(autouse=True)
def _small_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_bulk, "WRITE_WINDOW", 3)


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[Any]]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    with psycopg.connect(dsn) as c:
        c.execute(
            "CREATE TEMP TABLE bulk_target (id uuid PRIMARY KEY, "
            "value double precision, label text, payload jsonb, at timestamptz)"
        )
        yield c
        c.rollback()


def _rows(n: int) -> list[tuple[Any, ...]]:
    at = datetime(2026, 12, 14, tzinfo=UTC)
    return [
        (
            str(uuid4()),
            None if i == 2 else i + 0.5,
            None if i == 4 else f"r{i}\ttab,comma\\slash",
            Jsonb({"i": i, "season": ["2025-06-01", "2025-08-31"]}),
            at,
        )
        for i in range(n)
    ]


def _read(conn: psycopg.Connection[Any]) -> set[tuple[Any, ...]]:
    return {
        (str(r[0]), r[1], r[2], r[3]["i"], r[4])
        for r in conn.execute("SELECT id, value, label, payload, at FROM bulk_target")
    }


def _expected(rows: list[tuple[Any, ...]]) -> set[tuple[Any, ...]]:
    return {(r[0], r[1], r[2], r[3].obj["i"], r[4]) for r in rows}


def test_copy_writes_every_row_across_windows(conn: Any) -> None:
    rows = _rows(8)
    _bulk.insert_rows(conn, "bulk_target", _COLUMNS, iter(rows))
    assert _read(conn) == _expected(rows)


def test_row_level_security_takes_the_insert_path_with_the_same_rows(
    conn: Any,
) -> None:
    # COPY FROM is refused while row security is active for the session; FORCE
    # makes it active for the owner too, with a policy that admits every row.
    conn.execute("ALTER TABLE bulk_target ENABLE ROW LEVEL SECURITY")
    conn.execute("ALTER TABLE bulk_target FORCE ROW LEVEL SECURITY")
    conn.execute("CREATE POLICY everything ON bulk_target USING (true)")
    rows = _rows(8)
    _bulk.insert_rows(conn, "bulk_target", _COLUMNS, iter(rows))
    assert _read(conn) == _expected(rows)


def test_an_empty_batch_writes_nothing(conn: Any) -> None:
    _bulk.insert_rows(conn, "bulk_target", _COLUMNS, iter(()))
    assert _read(conn) == set()


@pytest.fixture(params=["copy", "insert"])
def project(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    if request.param == "insert":
        # the path the restricted runtime role takes (row security active)
        monkeypatch.setattr(_bulk, "copy_allowed", lambda conn, table: False)
    with open_backend("postgres", tmp_path) as b:
        handle = open_project(b).backend
        # From here on, no statement binding ROWS (three or more parallel arrays)
        # may carry more than one window of them: the property that keeps every
        # message under PostgreSQL's 1 GB limit. A plain id list (one or two
        # arrays, ~37 bytes an id) would need 27 M+ features to reach it, beyond
        # a single-city project, so lookups by id are left whole.
        execute = psycopg.Cursor.execute

        def windowed(self: Any, query: Any, params: Any = None, **kw: Any) -> Any:
            arrays = [
                v
                for v in (params if isinstance(params, list | tuple) else ())
                if isinstance(v, list)
            ]
            if len(arrays) >= 3:
                longest = max(len(a) for a in arrays)
                assert longest <= _bulk.WRITE_WINDOW, (longest, query)
            return execute(self, query, params, **kw)

        monkeypatch.setattr(psycopg.Cursor, "execute", windowed)
        yield handle


def _seed(backend: Any) -> tuple[Any, Any, Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "© JRC",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    return ftype.id, source.id, ingestion_run(backend)


def _observations(
    features: list[Any], src: Any, run: Any, *, offset: float
) -> list[ObservationWrite]:
    return [
        ObservationWrite(
            feature_id=f.id,
            source_id=src,
            ingestion_run_id=run,
            attribute_key=key,
            value_type="numeric",
            value_numeric=i + offset,
            unit="degC",
            lineage_json={"hot_season": ["2025-06-01", "2025-08-31"]},
            valid_from=datetime.now(UTC),
        )
        for i, f in enumerate(features)
        for key in ("lst_c", "ndvi_hot")
    ]


def test_features_and_observations_span_write_windows(project: Any) -> None:
    ftype, src, run = _seed(project)
    features = project.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype,
                type_slug="grid_cell",
                source_id=src,
                ingestion_run_id=run,
                geometry_wkb_hex=_POLY,
                source_record_ref=f"cell_{i}",
                valid_from=datetime.now(UTC),
            )
            for i in range(7)
        ]
    )
    assert len(features) == 7

    first = project.observation.write_current_observations(
        _observations(features, src, run, offset=0.0)
    )
    assert len(set(first)) == 14
    # identical rewrite keeps every row (the identity check spans windows)
    again = project.observation.write_current_observations(
        _observations(features, src, run, offset=0.0)
    )
    assert again == first
    # changed rewrite retires every prior row (the retire spans windows)
    changed = project.observation.write_current_observations(
        _observations(features, src, run, offset=100.0)
    )
    assert not set(changed) & set(first)
    current = project.observation.list_current_observations(
        feature_type_slug="grid_cell"
    )
    assert {str(r.id) for r in current} == set(changed)
    assert sorted(r.value_numeric for r in current if r.attribute_key == "lst_c") == [
        100.0 + i for i in range(7)
    ]
    assert all(r.lineage_json["hot_season"] for r in current)
