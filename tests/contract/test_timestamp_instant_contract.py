"""A timestamp written must read back as the same instant (ADR 0007 invariant 1).

The bug this pins was silent and machine-dependent. DuckDB converts an aware
datetime to the SESSION time zone on write and returns it naive, so on a host at
UTC+2 a value written as `datetime.now(UTC)` came back two hours later — with no
tzinfo left to show it had moved. The same project database therefore held
different values depending on where it was written.

It surfaced while choosing `TIMESTAMPTZ` for the Postgres schema, not from a
failing test, because nothing asserted the round-trip. This is that assertion, and
it is in the contract tier deliberately: it is a property of the PORT, so every
backend must satisfy it rather than each adapter deciding for itself.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.ids import DataSourceId, IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import open_backend

pytestmark = pytest.mark.contract

# A fixed instant, far from midnight in both hemispheres' offsets, so a shift of a
# few hours cannot coincidentally land on the same wall-clock time.
_INSTANT = datetime(2026, 8, 25, 7, 0, 0, tzinfo=UTC)
_POINT = "01010000000000000000000000000000000000000000"


@pytest.mark.contract
def test_a_written_timestamp_reads_back_as_the_same_instant(
    backend_kind: str, tmp_path: Any
) -> None:
    with open_backend(backend_kind, tmp_path) as backend:
        project = backend.open_project_backend(ProjectId(uuid4()))
        feature_type = project.feature_type.upsert_feature_type(
            type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
        )
        assert feature_type is not None

        source = project.source_catalog.register_or_get_source(
            slot_name="population",
            provider="custom",
            storage_type="vector",
            integration_role="population",
            loader="custom",
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": "T",
                "attribution": "T",
                "license": "CC0-1.0",
                "citations": ["T"],
            },
        )
        project.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=feature_type.id,
                    type_slug="grid_cell",
                    source_id=DataSourceId(source.id),
                    ingestion_run_id=IngestionRunId(uuid4()),
                    geometry_wkb_hex=_POINT,
                    source_record_ref="cell-1",
                    valid_from=_INSTANT,
                )
            ]
        )
        (row,) = project.feature.list_current_features(
            feature_type_slug="grid_cell", limit=1
        )
        stored = row.valid_from

        # Compared as an INSTANT, not as wall-clock digits: a naive value is read
        # as UTC because that is what the session now guarantees. A backend that
        # shifted by its host offset fails here by whole hours.
        as_utc = stored if stored.tzinfo is not None else stored.replace(tzinfo=UTC)
        assert abs(as_utc - _INSTANT) < timedelta(seconds=1), (
            f"{backend_kind} shifted the instant by {as_utc - _INSTANT}; "
            "the session time zone is not UTC"
        )


@pytest.mark.contract
def test_the_shift_would_be_visible_on_this_host(backend_kind: str) -> None:
    """Guards the guard: on a host already at UTC the assertion above cannot fail,
    so a regression would pass unnoticed there. This states the host's offset so a
    green run on a UTC machine is not mistaken for proof."""
    offset = datetime.now().astimezone().utcoffset() or timedelta(0)
    if offset == timedelta(0) and not os.environ.get("TZ"):
        pytest.skip(
            "this host is at UTC, so a timezone shift is unobservable here — "
            "run with TZ=Europe/Rome to exercise it"
        )
    assert offset != timedelta(0)
