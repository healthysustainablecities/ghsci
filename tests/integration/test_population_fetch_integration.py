"""Tier 4 (network-gated) — real WorldPop auto-fetch through the loader chain.

Downloads a real per-country raster from data.worldpop.org (~90 MB) and runs the
``[RegionLoader, RasterGridLoader]`` population prefix over it, asserting that
grid cells + their ``population_total`` values land. Gated on ``GHSCI_NET_TESTS``
so CI / offline runs skip the heavy download; the mocked behaviour is covered by
``tests/unit/test_population_fetch.py``.
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not os.environ.get("GHSCI_NET_TESTS"),
        reason="downloads ~90 MB from data.worldpop.org; set GHSCI_NET_TESTS=1 to run",
    ),
]


@pytest.mark.integration
@pytest.mark.parametrize("preset", ["worldpop_r2025a", "ghsl_ghs_pop_r2023a"])
def test_population_fetch_vectorizes_population(tmp_path: Path, preset: str) -> None:
    from ghsci.indicators import indicator_registry
    from ghsci.loaders import LoaderRunner, loader_registry
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.builtins.region import RegionLoader
    from ghsci.orchestration import resolve_apply_args
    from ghsci.settings import RegionFromBounds, SourceSelection
    from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
    from ghsci.testing import make_osm_source, make_project_config
    from tests._support.duckdb_backend import duckdb_backend

    pid = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as backend:
        pb = backend.open_project_backend(pid)
        pb.indicator_catalog.sync(indicator_registry.to_manifest())

        # Auto-fetch via preset, no uploaded raster (Mode B). Las Palmas AOI.
        pop = SourceSelection(loader="raster_grid_loader", preset=preset, params={})
        cfg = make_project_config(
            name="wp",
            codename="wp",
            region=RegionFromBounds(bbox=(-15.47, 28.06, -15.37, 28.18)),
            population=pop,
            osm=make_osm_source(),
            # The factory's metric CRS (UTM 33N) suits its own default bbox, not
            # Gran Canaria (UTM 28N): unset, as a new project leaves it, the
            # backend picks the local zone.
            metric_crs=None,
        )
        args = resolve_apply_args(cfg, pb, population_cache_dir=tmp_path / "popcache")

        runner = LoaderRunner(
            project_backend=pb,
            project_id=pid,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            phase_run_id=RunId(uuid4()),
            scratch_dir=tmp_path / "scratch",
            registry=loader_registry,
        )
        # Run only the self-contained population prefix (the OSM chain needs a PBF).
        runner.run(
            [RegionLoader, RasterGridLoader],
            sources=args.sources,
            params_by_role=args.params_by_role,
        )

        regions = pb.feature.list_current_features(feature_type_slug="region")
        cells = pb.feature.list_current_features(feature_type_slug="grid_cell")
        people = pb.grid_layers.values("population_total")
        assert len(regions) == 1
        assert len(cells) > 0, "WorldPop fetch produced no grid_cell features"
        assert set(people) <= {cell.id for cell in cells}
        assert any(v and v > 0 for v in people.values()), (
            "nobody lives in Las Palmas according to the fetched raster"
        )
