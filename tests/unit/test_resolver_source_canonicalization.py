"""Tier 2 — resolver source canonicalization (preset merge + provenance).

Locks the source-handling behaviour of ``resolve_apply_args``:

- the population source-catalog citation comes from the RESOLVED
  (preset-merged) metadata, not a hardcoded GHS-POP fallback — a WorldPop
  preset must record WorldPop provenance;
- the OSM params + citation use the ``resolve_source_selection`` merge (preset
  ``default_params`` + provenance), not the raw (empty) selection;
- GTFS entries are canonicalized (preset merge + source_path check) and wired;
- a pre-validated caller (the API route / apply worker) can pass the whole
  ``StaticApplyConfigResult`` via ``static_config=`` and resolution uses it
  verbatim — there is no partial-canonical path that could stage a feed twice.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.gtfs import GtfsLoaderParams, effective_service_days
from ghsci.orchestration import resolve_apply_args, validate_static_apply_config
from ghsci.settings import DatasetMetadata, SourceSelection
from ghsci.storage.ids import ProjectId
from ghsci.testing import (
    make_osm_source,
    make_population_source,
    make_project_config,
)
from tests._support.duckdb_backend import duckdb_backend


@pytest.fixture
def project_backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as _db:
        yield _db.open_project_backend(ProjectId(uuid4()))


def _source_row(project_backend: Any, slot_name: str) -> Any:
    rows = [
        r for r in project_backend.source_catalog.list() if r.slot_name == slot_name
    ]
    assert rows, f"no source-catalog row for slot {slot_name!r}"
    return rows[0]


def _uploaded_pop() -> Any:
    # A nonexistent path is fine: with uploads_dir=None nothing stages or opens
    # the file; resolution only needs ``source_path`` present.
    return make_population_source(
        params={"source_path": "pop.tif", "validate_as_cog": False}
    )


@pytest.mark.unit
def test_population_catalog_row_is_a_stable_logical_slot(
    project_backend: Any, tmp_path: Path
) -> None:
    """The mutable/current source group must not impersonate one product.

    Canonical product provenance is immutable on each ingestion-run allocation
    manifest. Keeping the catalog row generic allows the source-scoped orphan
    sweep to retire the previous active grid when a project switches products,
    without rewriting or freezing historical citations.
    """
    cfg = make_project_config(
        population=make_population_source(
            preset="worldpop_r2025a",
            params={"source_path": "pop.tif", "validate_as_cog": False},
        ),
    )
    resolve_apply_args(cfg, project_backend, population_cache_dir=tmp_path / "cache")
    row = _source_row(project_backend, "population")
    assert row.title == "Project population raster slot"
    assert row.attribution == "See ingestion-run allocation manifest"
    assert row.provider == "population-slot"


@pytest.mark.unit
def test_osm_params_and_citation_use_resolved_preset(
    project_backend: Any,
) -> None:
    """Provisioning + resolution use the ``resolve_source_selection`` merge for
    OSM (preset ``default_params`` + provenance), not the raw (empty)
    selection."""
    cfg = make_project_config(
        osm=SourceSelection(loader="osm_loader", preset="osm_geofabrik_planet_latest"),
        population=_uploaded_pop(),
    )
    args = resolve_apply_args(cfg, project_backend)
    assert args.params_by_role["osm"]["osm_extract_source"] == "Geofabrik"
    row = _source_row(project_backend, "osm")
    assert row.title == "OpenStreetMap planet extract (Geofabrik)"
    assert row.attribution == "© OpenStreetMap contributors"


@pytest.mark.unit
def test_osm_coverage_and_cadence_are_recorded_from_the_preset(
    project_backend: Any,
) -> None:
    """``05_DATA_PIPELINE.md`` "Source registration checklist": cadence and
    coverage are part of the source record, and ``expected_update_frequency``
    is what drives the Data page's freshness indicator. Before this was wired
    the columns were NULL and the indicator had no inputs at all."""
    cfg = make_project_config(
        osm=SourceSelection(loader="osm_loader", preset="osm_geofabrik_planet_latest"),
        population=_uploaded_pop(),
    )
    resolve_apply_args(cfg, project_backend)
    row = _source_row(project_backend, "osm")
    assert row.expected_update_frequency == "weekly"
    assert row.coverage_spatial == "Global"
    assert row.short_name == "OSM Planet"


@pytest.mark.unit
def test_population_slot_records_cadence_despite_its_placeholder_citation(
    project_backend: Any, tmp_path: Path
) -> None:
    """The population slot's citation is deliberately generic (product
    provenance is versioned per ingestion run), but coverage and cadence ARE
    slot-level facts and must still be recorded."""
    cfg = make_project_config(
        population=make_population_source(
            preset="worldpop_r2025a",
            params={"source_path": "pop.tif", "validate_as_cog": False},
        ),
    )
    resolve_apply_args(cfg, project_backend, population_cache_dir=tmp_path / "cache")
    row = _source_row(project_backend, "population")
    assert row.title == "Project population raster slot"  # unchanged
    assert row.coverage_spatial == "Global (per-country)"
    assert row.coverage_temporal_from is not None
    assert row.expected_update_frequency == "irregular"


@pytest.mark.unit
def test_gtfs_params_canonicalized_and_wired(
    project_backend: Any, tmp_path: Path
) -> None:
    """GTFS entries are canonicalized (merged params + source_path check) and
    the loader is wired; the chain never reads raw entry params."""
    feed = tmp_path / "feed.zip"
    feed.write_bytes(b"fake-gtfs-zip")
    cfg = make_project_config(
        osm=make_osm_source(),
        population=_uploaded_pop(),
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
    args = resolve_apply_args(cfg, project_backend)
    gtfs_params = args.params_by_role["gtfs"]
    assert gtfs_params["feed_paths"] == [str(feed)]
    assert gtfs_params["representative_date"] == "20240515"
    assert "GtfsLoader" in [c.__name__ for c in args.loader_classes]
    row = _source_row(project_backend, "gtfs")
    assert row.title == "Test GTFS feed"
    assert row.attribution == "Test agency"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("methodology", "expected"),
    [("legacy_v0", {}), ("v1", {}), ("legacy_v4_16", {"headway_model": "legacy"})],
)
def test_gtfs_headway_model_reaches_the_loader_only_under_a_methodology_that_asks(
    project_backend: Any, tmp_path: Path, methodology: str, expected: dict[str, str]
) -> None:
    """A key added to every project's GTFS params would change every project's ingestion
    key, so the model appears only where the methodology sets it."""
    feed = tmp_path / "feed.zip"
    feed.write_bytes(b"fake-gtfs-zip")
    cfg = make_project_config(
        osm=make_osm_source(),
        population=_uploaded_pop(),
        methodology=methodology,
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
                params={"source_path": str(feed), "representative_date": "20240515"},
            )
        ],
    )
    gtfs_params = resolve_apply_args(cfg, project_backend).params_by_role["gtfs"]
    assert {k: v for k, v in gtfs_params.items() if k == "headway_model"} == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("methodology", "chosen", "expected"),
    [
        ("v1", None, {"interpolate_stop_times": True}),
        ("v1", False, {"interpolate_stop_times": False}),
        ("legacy_v0", None, {}),
        ("legacy_v4_16", None, {}),
        ("legacy_v4_16", True, {"interpolate_stop_times": True}),
    ],
)
def test_blank_stop_times_are_interpolated_under_v1_unless_the_project_chooses(
    project_backend: Any,
    tmp_path: Path,
    methodology: str,
    chosen: bool | None,
    expected: dict[str, bool],
) -> None:
    """v1 fills the times GTFS allows to be blank between timepoints; a project's own
    choice wins, and the other methodologies send nothing (their keys stay)."""
    feed = tmp_path / "feed.zip"
    feed.write_bytes(b"fake-gtfs-zip")
    params: dict[str, Any] = {
        "source_path": str(feed),
        "representative_date": "20240515",
    }
    if chosen is not None:
        params["interpolate_stop_times"] = chosen
    cfg = make_project_config(
        osm=make_osm_source(),
        population=_uploaded_pop(),
        methodology=methodology,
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
                params=params,
            )
        ],
    )
    gtfs_params = resolve_apply_args(cfg, project_backend).params_by_role["gtfs"]
    assert {
        k: v for k, v in gtfs_params.items() if k == "interpolate_stop_times"
    } == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("methodology", "route_types", "expected"),
    [
        ("v1", [3], {"extended_route_types": "base_mode"}),
        ("v1", None, {}),
        ("legacy_v0", [3], {}),
        ("legacy_v4_16", [3], {}),
    ],
)
def test_extended_route_types_read_as_base_modes_only_under_v1_with_a_filter(
    project_backend: Any,
    tmp_path: Path,
    methodology: str,
    route_types: list[int] | None,
    expected: dict[str, str],
) -> None:
    """Only a route_types filter reads an extended type, so the param is sent with one
    and every other project's ingestion key stays as it was."""
    feed = tmp_path / "feed.zip"
    feed.write_bytes(b"fake-gtfs-zip")
    params: dict[str, Any] = {
        "source_path": str(feed),
        "representative_date": "20240515",
    }
    if route_types is not None:
        params["route_types"] = route_types
    cfg = make_project_config(
        osm=make_osm_source(),
        population=_uploaded_pop(),
        methodology=methodology,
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
                params=params,
            )
        ],
    )
    gtfs_params = resolve_apply_args(cfg, project_backend).params_by_role["gtfs"]
    assert {
        k: v for k, v in gtfs_params.items() if k == "extended_route_types"
    } == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("methodology", "window", "expected"),
    [
        # no window chosen: legacy's twelve hours, nothing at all elsewhere
        ("legacy_v4_16", None, {"start": "07:00:00", "end": "19:00:00"}),
        ("legacy_v0", None, None),
        ("v1", None, None),
        # a window the project chooses is used as chosen, the AM peak included
        ("legacy_v4_16", "weekday_am_peak", "weekday_am_peak"),
        ("legacy_v4_16", "saturday_daytime", "saturday_daytime"),
        (
            "legacy_v4_16",
            {"start": "06:30:00", "end": "20:00:00"},
            {"start": "06:30:00", "end": "20:00:00"},
        ),
        ("legacy_v0", "weekday_midday", "weekday_midday"),
    ],
)
def test_gtfs_window_defaults_to_the_methodologys_and_a_chosen_window_is_kept(
    project_backend: Any,
    tmp_path: Path,
    methodology: str,
    window: Any,
    expected: Any,
) -> None:
    """Legacy measures headways over 07:00-19:00 unless told otherwise; ghsci's own
    default is the weekday AM peak. The default is the methodology's, the choice the
    project's, and a project with no default sends no key (its stored parameters and
    ingestion key stay as they were)."""
    feed = tmp_path / "feed.zip"
    feed.write_bytes(b"fake-gtfs-zip")
    params: dict[str, Any] = {
        "source_path": str(feed),
        "representative_date": "20240515",
    }
    if window is not None:
        params["time_window"] = window
    cfg = make_project_config(
        osm=make_osm_source(),
        population=_uploaded_pop(),
        methodology=methodology,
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
                params=params,
            )
        ],
    )
    gtfs_params = resolve_apply_args(cfg, project_backend).params_by_role["gtfs"]
    if expected is None:
        assert "time_window" not in gtfs_params
    else:
        assert gtfs_params["time_window"] == expected
    if methodology == "legacy_v4_16" and window is None:
        # the loader accepts the band the resolver sends, and measures Monday to Friday
        loader_params = GtfsLoaderParams(
            **{
                k: v
                for k, v in gtfs_params.items()
                if k in GtfsLoaderParams.model_fields
            }
        )
        assert effective_service_days(loader_params) == (
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
        )


def _fetch_gtfs_source() -> SourceSelection:
    return SourceSelection(
        loader="gtfs_loader",
        preset=None,
        metadata=DatasetMetadata(
            title="TfL",
            attribution="© TfL",
            license="CC-BY-4.0",
            citations=["TfL Open Data"],
        ),
        params={
            "fetch": {
                "provider": "mobilitydatabase",
                "feed_id": "tfl",
                "download_url": "https://x/tfl/latest.zip",
            },
            "representative_date": "20240515",
        },
    )


def test_gtfs_fetch_entry_wires_fetch_feeds(
    project_backend: Any, tmp_path: Path
) -> None:
    """A service-fetch GTFS entry (no source_path) is accepted and wired as
    fetch_feeds + fetch_cache_dir; GtfsLoader.resolve_runtime_params downloads it."""
    cfg = make_project_config(
        osm=make_osm_source(), population=_uploaded_pop(), gtfs=[_fetch_gtfs_source()]
    )
    args = resolve_apply_args(cfg, project_backend, gtfs_cache_dir=tmp_path)
    gtfs_params = args.params_by_role["gtfs"]
    assert gtfs_params["feed_paths"] == []
    assert gtfs_params["fetch_feeds"] == [
        {
            "provider": "mobilitydatabase",
            "feed_id": "tfl",
            "download_url": "https://x/tfl/latest.zip",
        }
    ]
    assert gtfs_params["fetch_cache_dir"] == str(tmp_path)
    assert "GtfsLoader" in [c.__name__ for c in args.loader_classes]


def test_one_catalogue_feed_added_twice_is_fetched_once(
    project_backend: Any, tmp_path: Path
) -> None:
    """Review item 11: the same feed (provider, id, copy) listed twice is one fetch;
    another copy of it is another fetch."""
    other_copy = _fetch_gtfs_source().model_copy(
        update={
            "params": {
                **_fetch_gtfs_source().params,
                "fetch": {
                    "provider": "mobilitydatabase",
                    "feed_id": "tfl",
                    "dataset_id": "tfl-202401010000",
                },
            }
        }
    )
    cfg = make_project_config(
        osm=make_osm_source(),
        population=_uploaded_pop(),
        gtfs=[_fetch_gtfs_source(), _fetch_gtfs_source(), other_copy],
    )
    fetched = resolve_apply_args(
        cfg, project_backend, gtfs_cache_dir=tmp_path
    ).params_by_role["gtfs"]["fetch_feeds"]
    assert [(f["feed_id"], f.get("dataset_id")) for f in fetched] == [
        ("tfl", None),
        ("tfl", "tfl-202401010000"),
    ]


@pytest.mark.parametrize(
    ("provider", "expected"), [("mobilitydatabase", None), ("transitland", "k")]
)
def test_the_transitland_key_reaches_only_a_transitland_fetch(
    project_backend: Any, tmp_path: Path, provider: str, expected: str | None
) -> None:
    source = _fetch_gtfs_source()
    source = source.model_copy(
        update={
            "params": {
                **source.params,
                "fetch": {"provider": provider, "feed_id": "f-x"},
            }
        }
    )
    cfg = make_project_config(
        osm=make_osm_source(), population=_uploaded_pop(), gtfs=[source]
    )
    args = resolve_apply_args(
        cfg, project_backend, gtfs_cache_dir=tmp_path, transitland_api_key="k"
    )
    assert args.params_by_role["gtfs"].get("transitland_api_key") == expected


def test_gtfs_fetch_entry_without_cache_dir_is_a_wiring_error(
    project_backend: Any,
) -> None:
    """A fetch entry needs gtfs_cache_dir injected — its absence fails loud."""
    cfg = make_project_config(
        osm=make_osm_source(), population=_uploaded_pop(), gtfs=[_fetch_gtfs_source()]
    )
    with pytest.raises(Exception, match="cache directory"):
        resolve_apply_args(cfg, project_backend)


@pytest.mark.unit
def test_explicit_static_config_is_used(project_backend: Any) -> None:
    """A pre-validated caller (worker / API) passes the whole
    ``StaticApplyConfigResult`` via ``static_config=``; resolution uses it
    verbatim (no re-validation / re-staging)."""
    cfg = make_project_config(osm=make_osm_source(), population=_uploaded_pop())
    static = validate_static_apply_config(cfg)
    args = resolve_apply_args(cfg, project_backend, static_config=static)
    assert args.params_by_role["raster_grid"]["source_path"] == "pop.tif"
    assert "OsmLoader" in [c.__name__ for c in args.loader_classes]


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
        population=_uploaded_pop(),
        buffer_m=1600,
    )
    args = resolve_apply_args(cfg, project_backend)
    region_params = args.params_by_role["region"]
    # Buffer forwarded at the top level, stripped from the sub-spec.
    assert region_params["buffer_m"] == 1600
    assert "buffer_m" not in region_params["geojson"]
    # The actual repro: the produced params validate against the loader model
    # (this raised "Extra inputs are not permitted" before the fix).
    RegionLoaderParams.model_validate(region_params)


@pytest.mark.unit
def test_resample_m_reaches_the_loader_with_the_projects_metric_crs(
    project_backend: Any,
) -> None:
    """``aggregation.resample_m`` threads to the population loader, which resamples
    into the project's ``metric_crs`` (the CRS the buffer and the network use); unset,
    neither key reaches the loader, so existing projects keep their parameters."""
    from ghsci.settings.aggregation import NativeGridAggregation

    counts = make_population_source(
        params={
            "source_path": "pop.tif",
            "validate_as_cog": False,
            "value_semantics": "count",
        }
    )
    resampled = make_project_config(
        osm=make_osm_source(),
        population=counts,
        aggregation=NativeGridAggregation(method="raster_pixels", resample_m=100.0),
    )
    params = resolve_apply_args(resampled, project_backend).params_by_role[
        "raster_grid"
    ]
    assert params["resample_m"] == 100.0
    assert params["resample_crs"] == "EPSG:32633"

    native = resampled.model_copy(
        update={"aggregation": NativeGridAggregation(method="raster_pixels")}
    )
    params = resolve_apply_args(native, project_backend).params_by_role["raster_grid"]
    assert "resample_m" not in params
    assert "resample_crs" not in params


@pytest.mark.unit
@pytest.mark.parametrize(
    ("methodology", "expected"),
    [("legacy_v0", False), ("v1", False), ("legacy_v4_16", True)],
)
def test_the_grid_loader_stamps_the_planar_share_only_under_a_methodology_that_asks(
    project_backend: Any, methodology: str, expected: bool
) -> None:
    """A key added to every project's grid params would change every project's ingestion
    key, so the stamp is asked for only where the methodology drops cells by their share
    inside the region (``grid_cell_min_inside``)."""
    cfg = make_project_config(
        osm=make_osm_source(),
        population=make_population_source(
            params={
                "source_path": "pop.tif",
                "validate_as_cog": False,
                "value_semantics": "count",
            }
        ),
        methodology=methodology,
    )
    params = resolve_apply_args(cfg, project_backend).params_by_role["raster_grid"]
    assert params.get("analysis_planar_fraction", False) is expected
    assert ("analysis_planar_fraction" in params) is expected
    # ...and so is the cell's area in the grid's CRS (``cell_area``)
    assert params.get("planar_cell_area", False) is expected
    assert ("planar_cell_area" in params) is expected
    # ...and its exact box, for placing a node or an intersection in it (``cell_bounds``)
    assert params.get("exact_cell_bounds", False) is expected
    assert ("exact_cell_bounds" in params) is expected


@pytest.mark.unit
def test_legacy_grid_reaches_the_loader_as_legacys_resampled_whole_people_grid(
    project_backend: Any,
) -> None:
    """``legacy_grid`` (the default) is no loader method of its own: the loader gets
    exactly what reproduces legacy GHSCI's grid — raster pixels resampled to the cell
    size in the project's ``metric_crs``, stored as whole people — whatever the
    ``population.round_value`` knob says, since that knob is for plain pixels."""
    from ghsci.settings.aggregation import LegacyGridAggregation, NativeGridAggregation
    from ghsci.settings.population import PopulationConfig

    counts = make_population_source(
        params={
            "source_path": "pop.tif",
            "validate_as_cog": False,
            "value_semantics": "count",
        }
    )
    legacy = make_project_config(
        osm=make_osm_source(),
        population=counts,
        aggregation=LegacyGridAggregation(method="legacy_grid"),
    ).model_copy(update={"population": PopulationConfig(round_value=False)})
    params = resolve_apply_args(legacy, project_backend).params_by_role["raster_grid"]
    expected = {
        "grid_method": "raster_pixels",
        "resample_m": 100.0,
        "resample_crs": "EPSG:32633",
        "round_value": True,
    }
    assert {key: params[key] for key in expected} == expected
    assert "cell_size_m" not in params

    # The same loader parameters as spelling legacy's grid out by hand.
    by_hand = legacy.model_copy(
        update={
            "aggregation": NativeGridAggregation(
                method="raster_pixels", resample_m=100.0
            ),
            "population": PopulationConfig(round_value=True),
        }
    )
    assert (
        resolve_apply_args(by_hand, project_backend).params_by_role["raster_grid"]
        == params
    )


def _link_source(feed_id: str = "link-1") -> SourceSelection:
    return SourceSelection(
        loader="gtfs_loader",
        preset=None,
        metadata=DatasetMetadata(
            title="Bay", attribution="Bay", license="Unknown", citations=["Bay"]
        ),
        params={
            "fetch": {
                "provider": "url",
                "feed_id": feed_id,
                "url": "https://feeds.example/g.zip",
                "sha256": "a" * 64,
            },
            "representative_date": "20240515",
        },
    )


def test_a_link_key_and_the_link_deadline_reach_only_a_link_fetch(
    project_backend: Any, tmp_path: Path
) -> None:
    """Plan GTFS-5: the key travels beside its link (a credential, out of the reuse
    key and the stored run); a project without a link is resolved as before."""
    cfg = make_project_config(
        osm=make_osm_source(),
        population=_uploaded_pop(),
        gtfs=[_link_source(), _fetch_gtfs_source()],
    )
    gtfs = resolve_apply_args(
        cfg,
        project_backend,
        gtfs_cache_dir=tmp_path,
        gtfs_link_queries={"link-1": "api_key=s3cr3t", "tfl": "x=y", "gone": "z"},
        gtfs_link_deadline_s=42.0,
    ).params_by_role["gtfs"]
    assert gtfs["link_queries"] == {"link-1": "api_key=s3cr3t"}
    assert gtfs["fetch_link_deadline_s"] == 42.0
    assert "s3cr3t" not in str(gtfs["fetch_feeds"])
    without_link = make_project_config(
        osm=make_osm_source(), population=_uploaded_pop(), gtfs=[_fetch_gtfs_source()]
    )
    plain = resolve_apply_args(
        without_link,
        project_backend,
        gtfs_cache_dir=tmp_path,
        gtfs_link_queries={"tfl": "x=y"},
        gtfs_link_deadline_s=42.0,
    ).params_by_role["gtfs"]
    assert "link_queries" not in plain and "fetch_link_deadline_s" not in plain
