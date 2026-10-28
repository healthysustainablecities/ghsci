"""Tier 2 — region thumbnails: drawn from the analysis region, stored by the
data-preparation output that wrote it, filled at start for projects prepared
before thumbnails existed."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import shapely
from shapely.geometry import Point

from ghsci.api.region_thumbnails import (
    THUMBNAIL_HEIGHT,
    THUMBNAIL_WIDTH,
    draw_region_thumbnail,
    fill_missing_region_thumbnails,
)
from ghsci.loaders.builtins.region import (
    REGION_BUFFERED_SOURCE_RECORD_REF,
    REGION_SOURCE_RECORD_REF,
)
from ghsci.roi._geometry import geodesic_area_km2
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.repositories.region_thumbnail import RegionThumbnail
from tests._support.workflow_plane import publish_data_preparation

pytestmark = pytest.mark.unit

#: A metropolitan-sized boundary: ~40 km across, 8,000 vertices.
CITY = Point(-0.12, 51.5).buffer(0.2, quad_segs=2000)
HALO = CITY.buffer(0.05)


def _backend(*regions: tuple[str, Any]) -> Any:
    rows = [
        SimpleNamespace(
            source_record_ref=ref, geometry_wkb_hex=shapely.to_wkb(g, hex=True)
        )
        for ref, g in regions
    ]
    feature = SimpleNamespace(
        list_current_features=lambda *, feature_type_slug: list(rows)
    )
    return SimpleNamespace(feature=feature)


@pytest.fixture
def plane(tmp_path: Path) -> Any:
    instance = SqliteControlPlane(tmp_path / "control.sqlite")
    yield instance
    instance.close()


def _prepared(plane: Any, *, status: str = "succeeded") -> tuple[str, str]:
    project_id = str(uuid4())
    return project_id, publish_data_preparation(
        plane, project_id, workflow_status=status
    )


def test_the_thumbnail_is_the_analysis_region_not_its_buffered_twin() -> None:
    thumbnail = draw_region_thumbnail(
        _backend(
            (REGION_BUFFERED_SOURCE_RECORD_REF, HALO), (REGION_SOURCE_RECORD_REF, CITY)
        )
    )

    assert thumbnail is not None
    assert thumbnail.area_km2 == pytest.approx(geodesic_area_km2(CITY))


def test_a_metropolitan_outline_stays_small_and_inside_its_box() -> None:
    thumbnail = draw_region_thumbnail(_backend((REGION_SOURCE_RECORD_REF, CITY)))

    assert thumbnail is not None
    assert len(thumbnail.outline_path) < 8_000
    numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", thumbnail.outline_path)]
    xs, ys = numbers[0::2], numbers[1::2]
    assert 0 <= min(xs) and max(xs) <= THUMBNAIL_WIDTH
    assert 0 <= min(ys) and max(ys) <= THUMBNAIL_HEIGHT


def test_a_project_without_a_region_feature_has_no_thumbnail() -> None:
    assert draw_region_thumbnail(_backend()) is None


def test_a_card_reads_the_thumbnail_of_its_current_preparation(plane: Any) -> None:
    project_id, output_id = _prepared(plane)
    plane.region_thumbnail.put(output_id, RegionThumbnail(12.5, "M0 0L1 1Z"))
    plane.region_thumbnail.put(output_id, RegionThumbnail(99.0, "M9 9Z"))  # retried

    assert plane.region_thumbnail.by_project("") == {
        project_id: RegionThumbnail(12.5, "M0 0L1 1Z")
    }
    assert plane.region_thumbnail.missing("") == []


def test_deleting_the_project_takes_its_thumbnail_with_it(plane: Any) -> None:
    project_id, output_id = _prepared(plane)
    plane.region_thumbnail.put(output_id, RegionThumbnail(12.5, "M0 0L1 1Z"))

    plane.delete_project_records(project_id)

    count = plane._con.execute("SELECT count(*) FROM region_thumbnail").fetchone()[0]  # noqa: SLF001
    assert count == 0


def test_the_start_fills_missing_thumbnails_and_skips_running_projects(
    plane: Any,
) -> None:
    done, _ = _prepared(plane)
    broken, _ = _prepared(plane)
    running, _ = _prepared(plane, status="running")

    def open_backend(project_id: ProjectId) -> Any:
        if str(project_id) == broken:
            raise RuntimeError("database held elsewhere")
        assert str(project_id) != running, "a running project's database was opened"
        return _backend((REGION_SOURCE_RECORD_REF, CITY))

    assert fill_missing_region_thumbnails(plane, open_backend) == 1
    assert set(plane.region_thumbnail.by_project("")) == {done}
    assert {pid for pid, _ in plane.region_thumbnail.missing("")} == {broken, running}

    # The next start retries only what is still missing.
    assert fill_missing_region_thumbnails(plane, open_backend) == 0
    assert plane.region_thumbnail.by_project("")[done].area_km2 == pytest.approx(
        geodesic_area_km2(CITY)
    )
