"""Tier 1 — a source download is planned as its own step.

A loader that fetches its source from an online service gets a
``<provider>.<role>.download`` task that depends only on the loader's own
upstreams, and the loader's task depends on it. Which loaders download is
decided from their params, so a project reading its own files shows none.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.gtfs import GtfsLoader
from ghsci.loaders.builtins.osm import OsmLoader
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration.dag import build_apply_dag
from ghsci.orchestration.orchestrator import Orchestrator
from ghsci.storage.ids import RunId

pytestmark = pytest.mark.unit

RUN = RunId(uuid4())


def test_a_download_step_sits_between_its_upstreams_and_its_loader() -> None:
    plan = build_apply_dag(
        run_id=RUN,
        loader_classes=[RegionLoader, OsmLoader],
        indicator_slugs=[],
        downloads_source=lambda cls: cls is OsmLoader,
    )

    by_ref = {task.node_ref: task for task in plan.tasks}
    download = by_ref["OpenStreetMap.osm.download"]
    region_tid = plan.loader_task_ids[plan.loader_classes.index(RegionLoader)]
    osm_tid = plan.loader_task_ids[plan.loader_classes.index(OsmLoader)]
    assert plan.download_task_ids == {"osm": download.id}
    assert download.depends_on_task_ids == [region_tid]
    assert download.required
    osm_task = next(task for task in plan.tasks if task.id == osm_tid)
    assert download.id in osm_task.depends_on_task_ids


def test_nothing_downloads_unless_asked() -> None:
    plan = build_apply_dag(
        run_id=RUN, loader_classes=[RegionLoader, OsmLoader], indicator_slugs=[]
    )

    assert plan.download_task_ids == {}
    assert not any(task.node_ref.endswith(".download") for task in plan.tasks)


def _orchestrator(
    params_by_role: dict[str, dict[str, Any]], **kwargs: Any
) -> Orchestrator:
    return Orchestrator(
        global_backend=object(),  # type: ignore[arg-type]
        project_backend=object(),  # type: ignore[arg-type]
        project_id=uuid4(),  # type: ignore[arg-type]
        config_snapshot_id=uuid4(),  # type: ignore[arg-type]
        scratch_dir=Path("/nonexistent-scratch"),
        cache_dir=Path("/nonexistent-cache"),
        code_version="test",
        loader_classes=[],
        indicator_slugs=[],
        sources={},
        params_by_role=params_by_role,
        **kwargs,
    )


@pytest.mark.parametrize(
    ("cls", "params", "expected"),
    [
        (OsmLoader, {}, True),
        (OsmLoader, {"source_path": "/data/city.osm.pbf"}, False),
        (RasterGridLoader, {"fetch": {"dataset": "ghsl"}}, True),
        (
            RasterGridLoader,
            {"fetch": {"dataset": "ghsl"}, "source_path": "/data/pop.tif"},
            False,
        ),
        (RasterGridLoader, {}, False),
        (GtfsLoader, {"fetch_feeds": [{"id": "f-1"}]}, True),
        (GtfsLoader, {"feed_paths": ["/data/feed.zip"]}, False),
        (RegionLoader, {}, False),
    ],
)
def test_only_an_online_source_downloads(
    cls: type, params: dict[str, Any], expected: bool
) -> None:
    role = cls.__loader_spec__.integration_role  # type: ignore[attr-defined]

    assert _orchestrator({role: params})._downloads_source(cls) is expected  # noqa: SLF001


@pytest.mark.parametrize(
    ("cls", "params"),
    [
        (OsmLoader, {"source_path": "/data/city.osm.pbf"}),
        (
            RasterGridLoader,
            {"fetch": {"dataset": "ghsl"}, "source_path": "/data/pop.tif"},
        ),
        (RasterGridLoader, {}),
        (GtfsLoader, {"feed_paths": ["/data/feed.zip"]}),
    ],
)
def test_the_download_step_asks_the_loader_that_downloads(
    cls: Any, params: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One rule: where the plan has no step, the loader's own hook does nothing."""
    call = {
        "cache_dir": Path("/nonexistent-cache"),
        "cache_catalog_path": None,
        "cache_enabled": True,
        "pinned": {},
    }
    assert not cls.downloads(params, cached=True)
    cls.prefetch_source(params, {}, **call)

    monkeypatch.setattr(cls, "downloads", lambda _params, *, cached: False)
    fetching = {"fetch": {"dataset": "ghsl"}, "fetch_feeds": [{"id": "f-1"}]}
    cls.prefetch_source(fetching, {}, **call)


def test_openstreetmap_without_a_durable_cache_downloads_in_its_loader() -> None:
    orch = _orchestrator({"osm": {}}, cache_enabled=False)

    assert orch._downloads_source(OsmLoader) is False  # noqa: SLF001


@pytest.mark.parametrize(
    "kwargs",
    [{"force_refresh": True}, {"source_update_mode": "check_for_updates"}],
)
def test_a_refresh_downloads_inside_the_loader(kwargs: dict[str, Any]) -> None:
    """A forced re-download or an update check is the loader's own decision."""
    orch = _orchestrator({"osm": {}}, **kwargs)

    assert orch._downloads_source(OsmLoader) is False  # noqa: SLF001
