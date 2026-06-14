"""Tier 2 — resolver source canonicalization (preset merge + provenance).

Locks the review fixes for source handling in ``resolve_apply_args``:

- the population source-catalog citation comes from the RESOLVED
  (preset-merged) metadata, not a hardcoded GHS-POP fallback — a
  WorldPop preset must record WorldPop provenance;
- the OSM params fallback (caller pre-validated but didn't carry
  canonical OSM params) merges preset ``default_params`` instead of
  reading the raw selection;
- GTFS entries are canonicalized (preset merge + source_path check)
  even when the caller pre-validated without carrying canonical GTFS
  params.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.orchestration import resolve_apply_args
from ghsci.settings import DatasetMetadata, SourceSelection
from ghsci.storage.ids import ProjectId
from ghsci.storage.memory import MemoryBackend
from ghsci.testing import (
    make_osm_source,
    make_population_source,
    make_project_config,
)


@pytest.fixture
def project_backend() -> Any:
    return MemoryBackend().open_project_backend(ProjectId(uuid4()))


def _source_row(project_backend: Any, slot_name: str) -> Any:
    rows = [
        r for r in project_backend.source_catalog.list() if r.slot_name == slot_name
    ]
    assert rows, f"no source-catalog row for slot {slot_name!r}"
    return rows[0]


@pytest.mark.unit
def test_population_citation_uses_resolved_preset_metadata(
    project_backend: Any, tmp_path: Path
) -> None:
    """A WorldPop-preset population source must register WorldPop provenance.
    The raw selection carries no metadata (it lives on the preset), and the
    old code fell back to a hardcoded "GHS-POP"/"© JRC" citation — wrong
    provenance for WorldPop."""
    cfg = make_project_config(
        population=make_population_source(
            preset="worldpop_r2025a",
            params={"source_path": "pop.tif", "validate_as_cog": False},
        ),
    )
    resolve_apply_args(cfg, project_backend, population_cache_dir=tmp_path / "cache")
    row = _source_row(project_backend, "population")
    assert row.title == "WorldPop Global Population (R2025A, 100 m)"
    assert row.attribution == "© WorldPop, University of Southampton"
    assert any("worldpop" in c.lower() for c in row.citations_json)


@pytest.mark.unit
def test_osm_fallback_params_and_citation_use_resolved_preset(
    project_backend: Any,
) -> None:
    """Pre-validated callers that don't carry canonical OSM params hit the
    ``_wire_osm_chain`` fallback — it must use the resolve_source_selection
    merge (preset ``default_params`` + provenance), not the raw (empty)
    selection params."""
    cfg = make_project_config(
        osm=SourceSelection(loader="osm_loader", preset="osm_geofabrik_planet_latest"),
    )
    args = resolve_apply_args(
        cfg,
        project_backend,
        canonical_pop_params={"source_path": "pop.tif", "validate_as_cog": False},
        canonical_osm_params=None,  # worker-style caller without OSM canonical
    )
    assert args.params_by_role["osm"]["osm_extract_source"] == "Geofabrik"
    row = _source_row(project_backend, "osm")
    assert row.title == "OpenStreetMap planet extract (Geofabrik)"
    assert row.attribution == "© OpenStreetMap contributors"


@pytest.mark.unit
def test_gtfs_params_rederived_when_caller_omits_canonical(
    project_backend: Any, tmp_path: Path
) -> None:
    """A pre-validated caller that doesn't carry canonical GTFS params still
    gets canonicalized GTFS entries (merged params + source_path check) —
    the chain wiring never reads raw entry params."""
    feed = tmp_path / "feed.zip"
    feed.write_bytes(b"fake-gtfs-zip")
    cfg = make_project_config(
        osm=make_osm_source(),
        gtfs=[
            SourceSelection(
                loader="gtfs_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="Test GTFS feed",
                    attribution="Test agency",
                    license="CC-BY-4.0",
                    citations=["Test agency 2024"],
                ),
                params={
                    "source_path": str(feed),
                    "representative_date": "20240515",
                },
            )
        ],
    )
    args = resolve_apply_args(
        cfg,
        project_backend,
        canonical_pop_params={"source_path": "pop.tif", "validate_as_cog": False},
        canonical_osm_params={"osm_extract_source": "Geofabrik"},
        # canonical_gtfs_params deliberately omitted.
    )
    gtfs_params = args.params_by_role["gtfs"]
    assert gtfs_params["feed_paths"] == [str(feed)]
    assert gtfs_params["representative_date"] == "20240515"
    assert "GtfsLoader" in [c.__name__ for c in args.loader_classes]
    row = _source_row(project_backend, "gtfs")
    assert row.title == "Test GTFS feed"
    assert row.attribution == "Test agency"


@pytest.mark.unit
def test_buffered_region_does_not_leak_buffer_m_into_subspec(
    project_backend: Any,
) -> None:
    """``region.buffer_m`` (default 1600) is a region-level acquisition concern
    forwarded as a TOP-LEVEL ``RegionLoaderParams`` field — it must NOT leak into
    the region sub-spec (file/place/wkt/geojson), whose models are
    ``extra="forbid"``. Regression for the resolver dumping the whole region
    model (incl. ``buffer_m``) into the sub-spec, which failed
    ``RegionLoaderParams`` validation at runner time for every buffered
    non-bounds region."""
    from ghsci.loaders.builtins.region import RegionLoaderParams
    from ghsci.settings.region import RegionFromGeoJSON

    geojson = {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [0.0, 0.5], [0.5, 0.5], [0.5, 0.0], [0.0, 0.0]]],
    }
    cfg = make_project_config(
        region=RegionFromGeoJSON(geojson=geojson),
        osm=make_osm_source(),
        buffer_m=1600,
    )
    args = resolve_apply_args(
        cfg,
        project_backend,
        canonical_pop_params={"source_path": "pop.tif", "validate_as_cog": False},
        canonical_osm_params={"osm_extract_source": "Geofabrik"},
    )
    region_params = args.params_by_role["region"]
    # Buffer forwarded at the top level, stripped from the sub-spec.
    assert region_params["buffer_m"] == 1600
    assert "buffer_m" not in region_params["geojson"]
    # The actual repro: the produced params validate against the loader model
    # (this raised "Extra inputs are not permitted" before the fix).
    RegionLoaderParams.model_validate(region_params)
