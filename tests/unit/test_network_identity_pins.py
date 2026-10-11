"""Tier 2 — identity pins for the street-network build.

Nothing in this file tests a feature. It pins what a change to the network
build, the intersection rule or the region buffer must NOT move for the default
(``legacy_v0``) and ``v1`` methodologies:

- the validated ``NetworkLoaderParams`` / ``RegionLoaderParams`` dumps, which are
  hashed into the ingestion key and persisted as ``parameters_json``;
- the network artifact's cache key and the manifest keys it is built from;
- the resolver's ``params_by_role`` for ``network`` / ``region`` / ``sample_points`` / ``poi`` / ``open_space``;
- which keys the sentinel's ``attributes_json`` and ``meta.json`` carry, per backend;
- the default region buffer's shape (16 segments per quarter circle);
- the artifact's column set and row order;
- the two intersection memo keys.

A new knob that changes any of these for an existing project re-keys that project's
network, so the change must be deliberate: it edits the pin in the same pull request
and says why. The ``legacy_v4_16`` rows are the exception by design: each alignment
step updates its own row, and no other row.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock
from uuid import uuid4

import numpy as np
import osmnx as ox
import pandas as pd
import pytest
import shapely
import shapely.geometry as sg

from ghsci.indicators.builtins._accessibility_config import DensityProducerParams
from ghsci.indicators.builtins.accessibility import (
    _density_per_sample,
    _intersection_points,
)
from ghsci.loaders.builtins.network import (
    NetworkLoader,
    NetworkLoaderParams,
    _network_artifact_key,
)
from ghsci.loaders.builtins.network_profiles import resolve_profile
from ghsci.loaders.builtins.region import BoundsSpec, RegionLoaderParams
from ghsci.orchestration import resolve_apply_args
from ghsci.roi._geometry import buffer_polygon
from ghsci.spatial.network_io import (
    network_tables_from_sentinel_attrs,
    write_network_parquet,
)
from ghsci.storage.ids import ProjectId
from ghsci.testing import (
    make_osm_source,
    make_population_source,
    make_project_config,
)
from tests._support.duckdb_backend import duckdb_backend
from tests.unit.test_network_loader import (
    _make_ctx,
    _make_osm_upstream,
    _make_region_upstream,
    _net_params,
    _synthetic_columnar_result,
    _synthetic_walking_network,
    patched_loader,  # noqa: F401  (fixture, used by name below)
)

FEATURE_TYPE_ID = "00000000-0000-0000-0000-0000000000a1"
TARGET_CRS = "EPSG:32633"


# ---------------------------------------------------------------------------
# Loader parameter dumps
# ---------------------------------------------------------------------------

_NETWORK_DEFAULT_DUMP: dict[str, Any] = {
    "apply_osmnx_simplify": True,
    "builder_backend": "columnar_v1",
    "component_min_nodes": None,
    "connection_threshold": None,
    "edge_intersection_truncation": False,
    "fallback_to_legacy_on_compatibility_error": False,
    "feature_type_id": FEATURE_TYPE_ID,
    "profile": "ghsci_pedestrian",
    "region_record_ref": "project_region",
    "retain_all": False,
    "target_crs": TARGET_CRS,
}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        pytest.param({}, _NETWORK_DEFAULT_DUMP, id="default"),
        pytest.param(
            {"component_min_nodes": 20, "edge_intersection_truncation": True},
            {
                **_NETWORK_DEFAULT_DUMP,
                "component_min_nodes": 20,
                "edge_intersection_truncation": True,
            },
            id="v1-shape",
        ),
        pytest.param(
            {"builder_backend": "legacy_osmnx_xml"},
            {**_NETWORK_DEFAULT_DUMP, "builder_backend": "legacy_osmnx_xml"},
            id="osmnx-backend",
        ),
    ],
)
def test_network_loader_params_dump_is_pinned(
    overrides: dict[str, Any], expected: dict[str, Any]
) -> None:
    """The dump is hashed into the ingestion key and stored as ``parameters_json``
    with no ``exclude_defaults``: a field added with a plain default changes it
    for every project and forces a re-ingest."""
    params = NetworkLoaderParams(
        feature_type_id=FEATURE_TYPE_ID, target_crs=TARGET_CRS, **overrides
    )
    assert params.model_dump(mode="json") == expected


@pytest.mark.unit
def test_region_loader_params_dump_is_pinned() -> None:
    params = RegionLoaderParams(
        kind="bounds",
        bounds=BoundsSpec(bbox=(12.0, 44.0, 13.0, 45.0)),
        feature_type_id=FEATURE_TYPE_ID,
    )
    assert params.model_dump(mode="json") == {
        "bounds": {"bbox": [12.0, 44.0, 13.0, 45.0], "crs": "EPSG:4326"},
        "buffer_crs": None,
        "buffer_m": 1600.0,
        "feature_type_id": FEATURE_TYPE_ID,
        "file": None,
        "geojson": None,
        "kind": "bounds",
        "place": None,
        "wkt": None,
    }


# ---------------------------------------------------------------------------
# Artifact cache identity
# ---------------------------------------------------------------------------

_ARTIFACT_MANIFEST_KEYS = [
    "builder_backend",
    "builder_versions",
    "duckdb_version",
    "fallback_to_legacy_on_compatibility_error",
    "guarded_geometry_sha256",
    "input_pbf_sha256",
    "network_extractor_version",
    "network_loader_version",
    "options",
    "osmnx_version",
    "profile",
    "pyrosm_version",
    "region_geometry_sha256",
    "table_runtime_versions",
    "target_crs",
]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("overrides", "key", "options"),
    [
        pytest.param(
            {},
            "1b3ccac306d13ae53a932ce6b1c437bf6ad0c09ec5b8ac399cb487cb6a992910",
            {
                "component_min_nodes": None,
                "connection_threshold": None,
                "edge_intersection_truncation": False,
                "retain_all": False,
                "simplify": True,
            },
            id="columnar-default",
        ),
        pytest.param(
            {"builder_backend": "legacy_osmnx_xml"},
            "6d99554a6b9a25970f4f00f50b379582461694fcbae8fadf7d4909998a1d6777",
            {
                "component_min_nodes": None,
                "connection_threshold": None,
                "edge_intersection_truncation": False,
                "retain_all": False,
                "simplify": True,
            },
            id="osmnx-backend",
        ),
        pytest.param(
            {"component_min_nodes": 20, "edge_intersection_truncation": True},
            "0fdc7d69193c538a10806132c5aa69b963ddfc423e87a93dbe0e2e45b17ce425",
            {
                "component_min_nodes": 20,
                "connection_threshold": None,
                "edge_intersection_truncation": True,
                "retain_all": False,
                "simplify": True,
            },
            id="v1-shape",
        ),
    ],
)
def test_network_artifact_key_is_pinned(
    overrides: dict[str, Any], key: str, options: dict[str, Any]
) -> None:
    """The cache key of a prepared network. Library versions are patched so the
    pin does not move with a dependency bump; the key still covers the filter
    profile, the loader and builder versions and every option."""
    region = sg.box(12.0, 44.0, 13.0, 45.0)
    guard = sg.box(11.9, 43.9, 13.1, 45.1)  # explicit corners: no trigonometry
    params = NetworkLoaderParams(
        feature_type_id=FEATURE_TYPE_ID, target_crs=TARGET_CRS, **overrides
    )
    with mock.patch(
        "ghsci.loaders.builtins.network._installed_version",
        lambda distribution: f"pin-{distribution}",
    ):
        actual_key, manifest = _network_artifact_key(
            input_pbf_sha256="a" * 64,
            region_polygon=region,
            guarded_polygon=guard,
            target_crs=TARGET_CRS,
            params=params,
            profile=resolve_profile("ghsci_pedestrian"),
            osmnx_version="2.1.1",
        )
    assert sorted(manifest) == _ARTIFACT_MANIFEST_KEYS
    assert manifest["options"] == options
    assert actual_key == key


# ---------------------------------------------------------------------------
# Sentinel and meta.json
# ---------------------------------------------------------------------------

_SENTINEL_KEYS_COMMON = [
    "apply_osmnx_simplify",
    "artifact_format",
    "artifact_sha256",
    "builder_backend",
    "connection_threshold",
    "edges_path",
    "extraction",
    "fallback_to_legacy_on_compatibility_error",
    "filter_version",
    "input_pbf_sha256",
    "n_edges",
    "n_nodes",
    "network_artifact_scope",
    "network_builder_backend_requested",
    "network_builder_backend_used",
    "network_builder_fallback_error_code",
    "network_builder_fallback_used",
    "network_builder_version",
    "network_cache_key",
    "network_contract",
    "nodes_path",
    "osmnx_version",
    "prepared_osm",
    "profile",
    "profile_bidirectional",
    "retain_all",
    "source_pbf_sha256",
    "stage_counts",
    "target_crs",
]
_META_KEYS_COMMON = [
    "artifact_sha256",
    "extraction",
    "filter_version",
    "input_pbf_sha256",
    "n_edges",
    "n_nodes",
    "network_builder_backend_requested",
    "network_builder_backend_used",
    "network_builder_fallback_error_code",
    "network_builder_fallback_used",
    "network_builder_version",
    "network_contract",
    "osmnx_version",
    "performance",
    "prepared_osm",
    "profile",
    "profile_bidirectional",
    "source_pbf_sha256",
    "stage_counts",
    "target_crs",
]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("backend", "identity_hash"),
    [
        ("columnar_v1", "semantic_network_sha256"),
        ("legacy_osmnx_xml", "semantic_graph_sha256"),
    ],
)
def test_sentinel_and_meta_key_sets_are_pinned(
    tmp_path: Path,
    patched_loader: NetworkLoader,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    identity_hash: str,
) -> None:
    """A key stamped unconditionally into ``attributes_json`` or ``meta.json``
    retires and re-inserts the sentinel of every existing project (and breaks the
    scenario references to it), so new keys must be conditional."""
    if backend == "columnar_v1":
        result = _synthetic_columnar_result()
        monkeypatch.setattr(
            NetworkLoader, "_build_columnar", lambda self, **kwargs: result
        )
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()), builder_backend=backend
        ).model_dump(),
    )
    [sentinel] = patched_loader.derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    ).features
    attrs = sentinel.attributes_json
    meta = json.loads((Path(attrs["nodes_path"]).parent / "meta.json").read_text())
    assert sorted(attrs) == sorted([*_SENTINEL_KEYS_COMMON, identity_hash])
    assert sorted(meta) == sorted([*_META_KEYS_COMMON, identity_hash])
    assert attrs["profile_bidirectional"] is True


# ---------------------------------------------------------------------------
# Resolver output
# ---------------------------------------------------------------------------

_NETWORK_PARAMS: dict[str, Any] = {
    "apply_osmnx_simplify": True,
    "builder_backend": "columnar_v1",
    "component_min_nodes": None,
    "connection_threshold": None,
    "edge_intersection_truncation": False,
    "fallback_to_legacy_on_compatibility_error": False,
    "profile": "ghsci_pedestrian",
    "region_record_ref": "project_region",
    "retain_all": False,
    "target_crs": "EPSG:32633",
}
_REGION_PARAMS: dict[str, Any] = {
    "bounds": {"bbox": [0.0, 0.0, 0.5, 0.5]},
    "buffer_m": 0.0,
    "kind": "bounds",
}
_SAMPLE_PARAMS: dict[str, Any] = {
    "analysis_region_record_ref": "project_region",
    "clip_to_grid_cells": False,
    "dedup_coincident": False,
    "exclude_open_space": False,
    "grid_crs": "EPSG:4326",
    "interval_m": 30.0,
    "origin_model": "street_sample_points",
    "origin_pop_threshold": {"enabled": False, "on_missing": "keep", "value": None},
    "region_record_ref": "project_region",
}
_POI_PARAMS: dict[str, Any] = {
    "conflation": "none",
    "id_presets_dir": None,
    "layer2_overlay_path": None,
    "region_record_ref": "project_region",
    "who_destinations_path": None,
}
_OPEN_SPACE_PARAMS: dict[str, Any] = {
    "metric_crs": "EPSG:32633",
    "region_record_ref": "project_region",
    "threshold": {"enabled": False, "on_missing": "keep", "value": None},
}
_RESOLVED_ROWS: dict[str, dict[str, dict[str, Any]]] = {
    "legacy_v0": {
        "network": _NETWORK_PARAMS,
        "region": _REGION_PARAMS,
        "sample_points": _SAMPLE_PARAMS,
        "poi": _POI_PARAMS,
        "open_space": _OPEN_SPACE_PARAMS,
    },
    "v1": {
        "network": {
            **_NETWORK_PARAMS,
            "component_min_nodes": 20,
            "edge_intersection_truncation": True,
        },
        "region": _REGION_PARAMS,
        "sample_points": {**_SAMPLE_PARAMS, "dedup_coincident": True},
        "poi": _POI_PARAMS,
        "open_space": _OPEN_SPACE_PARAMS,
    },
    # Updated by the step that aligns a rule; no other row may change. The folded
    # network asks for the OSMnx builder, and only then carries ``legacy_fold``.
    "legacy_v4_16": {
        "network": {
            **_NETWORK_PARAMS,
            "builder_backend": "legacy_osmnx_xml",
            "legacy_fold": {"dangle_prune_m": 15.0, "version": "legacy-fold-v1"},
        },
        # The region is measured in the metric CRS (``region_area``), buffer or not.
        "region": {**_REGION_PARAMS, "buffer_crs": "EPSG:32633", "planar_area": True},
        "sample_points": {
            **_SAMPLE_PARAMS,
            "dedup_coincident": True,
            "exclude_highways": ["trunk", "trunk_link"],
            "integer_offsets": True,
            "open_space_surface": "all_areas",
        },
        "poi": {**_POI_PARAMS, "metric_crs": "EPSG:32633", "osm_model": "legacy"},
        "open_space": {**_OPEN_SPACE_PARAMS, "osm_model": "legacy"},
    },
}


@pytest.fixture
def project_backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as db:
        yield db.open_project_backend(ProjectId(uuid4()))


@pytest.mark.unit
@pytest.mark.parametrize("methodology", ["legacy_v0", "v1", "legacy_v4_16"])
def test_resolver_loader_params_are_pinned(
    project_backend: Any, methodology: str
) -> None:
    """What the resolver hands the network, region and sample-point loaders. A
    key added unconditionally (even as ``None``) changes the ingestion key of
    every project, so a methodology-owned key appears only when it is set."""
    cfg = make_project_config(
        osm=make_osm_source(),
        population=make_population_source(
            params={"source_path": "pop.tif", "validate_as_cog": False}
        ),
        methodology=methodology,
    )
    by_role = resolve_apply_args(cfg, project_backend).params_by_role
    for role, expected in _RESOLVED_ROWS[methodology].items():
        actual = {k: v for k, v in by_role[role].items() if k != "feature_type_id"}
        assert actual == expected, (methodology, role)


@pytest.mark.unit
@pytest.mark.parametrize("methodology", ["legacy_v0", "v1", "legacy_v4_16"])
@pytest.mark.parametrize("setting", [True, False])
def test_the_project_dedup_setting_is_not_read(
    project_backend: Any, methodology: str, setting: bool
) -> None:
    """The methodology owns the coincident-point dedup (``dedup_junctions``); the
    project's ``sample_points.dedup_coincident`` never reaches the loader, so the
    editor's ``false`` (written by "Restore default settings") cannot switch the dedup
    off under a methodology that has it. Documented on the setting."""
    cfg = make_project_config(
        osm=make_osm_source(),
        population=make_population_source(
            params={"source_path": "pop.tif", "validate_as_cog": False}
        ),
        methodology=methodology,
        sample_points={"dedup_coincident": setting},
    )
    by_role = resolve_apply_args(cfg, project_backend).params_by_role
    assert (
        by_role["sample_points"]["dedup_coincident"]
        is (_RESOLVED_ROWS[methodology]["sample_points"]["dedup_coincident"])
    )


# ---------------------------------------------------------------------------
# Region buffer
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_default_region_buffer_has_sixteen_segments_per_quarter_circle() -> None:
    """``buffer_polygon`` buffers with shapely's default (16 segments per quarter
    circle). Legacy's PostGIS ``ST_Buffer`` uses 8, so a ``quad_segs`` option must
    leave this default alone. Coordinates are rounded to 1e-7 degrees (about a
    centimetre) so the pin survives last-bit PROJ and GEOS differences."""
    polygon = buffer_polygon(sg.box(12.0, 44.0, 12.01, 44.01), 1600.0, crs="EPSG:32633")
    coords = np.round(shapely.get_coordinates(polygon), 7)
    assert len(coords) == 69
    assert polygon.area == pytest.approx(0.001687302342, rel=1e-9)
    assert hashlib.sha256(coords.tobytes()).hexdigest().startswith("6b4ea0ab2af5980d")


# ---------------------------------------------------------------------------
# Artifact shape
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_network_artifact_columns_and_row_order_are_pinned(tmp_path: Path) -> None:
    """The default artifact: these columns, sorted by (u, v, key), and the reader
    returns exactly them. A tag column belongs to a methodology that asks for it."""
    import pyarrow.parquet as pq

    nodes, edges = _synthetic_walking_network()
    graph = ox.project_graph(ox.graph_from_gdfs(nodes, edges), to_crs="EPSG:3857")
    nodes_path, edges_path = tmp_path / "nodes.parquet", tmp_path / "edges.parquet"
    write_network_parquet(graph, nodes_path, edges_path)

    assert pq.read_schema(nodes_path).names == [
        "osmid",
        "x",
        "y",
        "street_count",
        "geometry",
    ]
    assert pq.read_schema(edges_path).names == ["u", "v", "key", "length", "geometry"]
    keys = pd.read_parquet(edges_path, columns=["u", "v", "key"])
    assert keys.values.tolist() == [
        [1, 2, 0],
        [2, 3, 0],
        [3, 4, 0],
        [4, 1, 0],
        [5, 6, 0],
    ]

    tables = network_tables_from_sentinel_attrs(
        {
            "nodes_path": str(nodes_path),
            "edges_path": str(edges_path),
            "target_crs": "EPSG:3857",
            "artifact_sha256": "pin",
        }
    )
    assert list(tables.nodes.columns) == ["osmid", "x", "y", "street_count"]
    assert list(tables.edges.columns) == ["u", "v", "key", "length", "geometry"]


@pytest.mark.unit
def test_the_reader_returns_the_highway_column_only_when_the_artifact_has_it(
    tmp_path: Path,
) -> None:
    """The legacy fold artifact stores the way kind (sample points keep trunk roads
    out by it); the reader hands it on, last, and leaves every other artifact's
    tables as pinned above."""
    nodes, edges = _synthetic_walking_network()
    graph = ox.project_graph(ox.graph_from_gdfs(nodes, edges), to_crs="EPSG:3857")
    nodes_path, edges_path = tmp_path / "nodes.parquet", tmp_path / "edges.parquet"
    write_network_parquet(graph, nodes_path, edges_path, highway=True)

    tables = network_tables_from_sentinel_attrs(
        {
            "nodes_path": str(nodes_path),
            "edges_path": str(edges_path),
            "target_crs": "EPSG:3857",
            "artifact_sha256": "pin-highway",
        }
    )
    assert list(tables.edges.columns) == [
        "u",
        "v",
        "key",
        "length",
        "geometry",
        "highway",
    ]


# ---------------------------------------------------------------------------
# Intersection memo keys
# ---------------------------------------------------------------------------


class _Recorder:
    """Stands in for the run-scoped artifact cache: records each lookup."""

    def __init__(self, *, compute: bool) -> None:
        self.calls: list[tuple[str, Any]] = []
        self._compute = compute

    def get_or_compute(self, namespace: str, key: Any, compute: Any) -> Any:
        self.calls.append((namespace, key))
        return compute() if self._compute else {}


def _tables(street_count: list[int]) -> Any:
    nodes = pd.DataFrame(
        {
            "osmid": [1, 2, 3],
            "x": [0.0, 10.0, 500.0],
            "y": [0.0, 0.0, 0.0],
            "street_count": street_count,
        }
    )
    return SimpleNamespace(nodes=nodes, target_crs="EPSG:3857", artifact_sha256="abc")


@pytest.mark.unit
def test_intersection_points_memo_key_is_pinned() -> None:
    """The key is ``(artifact identity, tolerance)``; a candidate rule joins it only
    when it is not the default. Nodes 1 and 2 are 10 m apart, so their 12 m
    buffers merge: two clusters from three nodes."""
    cache = _Recorder(compute=True)
    points = _intersection_points(
        rx_graph=None,
        kdtree=None,
        intersection_count_tolerance_m=12.0,
        graph=_tables([3, 3, 3]),
        shared_artifacts=cache,  # type: ignore[arg-type]
    )
    assert cache.calls == [("intersection_points", ("abc", 12.0))]
    assert points.shape == (2, 2)


@pytest.mark.unit
def test_intersection_points_without_tolerance_counts_degree_three_and_skips_the_memo() -> (
    None
):
    cache = _Recorder(compute=True)
    points = _intersection_points(
        rx_graph=None,
        kdtree=None,
        intersection_count_tolerance_m=None,
        graph=_tables([3, 2, 4]),
        shared_artifacts=cache,  # type: ignore[arg-type]
    )
    assert cache.calls == []
    assert points.tolist() == [[0.0, 0.0], [500.0, 0.0]]


@pytest.mark.unit
def test_density_per_sample_memo_key_is_pinned() -> None:
    ctx = SimpleNamespace(
        sentinel=SimpleNamespace(attributes_json={"artifact_sha256": "sha"})
    )
    grid_cells: list[Any] = []
    cell_pop: dict[Any, float] = {}
    cache = _Recorder(compute=False)
    _density_per_sample(
        ctx,  # type: ignore[arg-type]
        grid_cells=grid_cells,
        cell_pop=cell_pop,
        params=DensityProducerParams(),
        shared_artifacts=cache,  # type: ignore[arg-type]
    )
    assert cache.calls == [
        (
            "density_per_sample",
            (
                "sha",
                id(grid_cells),
                id(cell_pop),
                1000.0,
                "12.0",
                "two_node_interpolation",
            ),
        )
    ]
