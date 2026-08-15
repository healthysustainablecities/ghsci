"""Vectorized sample-point walk == legacy graph walk, physically (plan P3 gate).

The legacy per-edge/per-point walk is the retained oracle
(``_derive_street_legacy``, also the ``GHSCI_LEGACY_EMIT=1`` fallback); the
array-ops walk must emit the SAME physical point set — same (undirected edge,
along-edge position), same geometry, same containment cell, same
``cell_population``, same relationship count — under every filter flag.
``point_index``/``source_record_ref`` counters are walk-order artifacts and
deliberately NOT compared (decision D5: one-time re-key under
``impl_version="2"``).

Mixed-CRS (3857 network + 4326 grid) parity is exercised by the existing
``test_derive_handles_mixed_crs_metric_network_4326_grid`` running on the
array-ops path; this file adds the legacy-vs-arrayops comparisons.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely
import shapely.geometry as sg

from ghsci.loaders.builtins.sample_point import SamplePointLoader
from ghsci.loaders.types import LoaderContext
from tests.unit.test_sample_point_loader import (
    _build_synthetic_graph,
    _make_grid_upstream,
    _make_network_upstream,
    _make_open_space_upstream,
    _make_region_upstream,
    _reciprocal_graph,
    _star_graph,
)


def _params(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "feature_type_id": str(uuid4()),
        "grid_crs": "EPSG:3857",
        "region_record_ref": "project_region",
        "interval_m": 30.0,
    }
    base.update(over)
    return base


def _ctx(params: dict[str, Any], tmp: Path) -> LoaderContext:
    return LoaderContext(
        project_id=uuid4(),
        source_id=uuid4(),
        ingestion_run_id=uuid4(),
        config_snapshot_id=uuid4(),
        raw_dir=tmp / "raw",
        standardized_dir=tmp / "std",
        work_dir=tmp / "work",
        params=params,
        started_at=datetime.now(UTC),
    )


def _run_both(
    graph: Any,
    params: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra_upstreams: dict[str, Any] | None = None,
):
    upstreams = {
        "network": _make_network_upstream(graph, tmp_path),
        "raster_grid": _make_grid_upstream(),
        "region": _make_region_upstream(),
        **(extra_upstreams or {}),
    }
    ctx = _ctx(params, tmp_path)
    monkeypatch.setenv("GHSCI_LEGACY_EMIT", "1")
    legacy = SamplePointLoader().derive(ctx, upstreams)
    monkeypatch.delenv("GHSCI_LEGACY_EMIT")
    arrayops = SamplePointLoader().derive(ctx, upstreams)
    return legacy, arrayops


def _point_key(f: Any) -> tuple:
    """Physical identity: undirected edge + direction-normalized along-edge
    endpoint distances (walk-order counters excluded by design)."""
    a = f.attributes_json
    u, v = a["edge_u"], a["edge_v"]
    lo, hi = (u, v) if str(u) <= str(v) else (v, u)
    d1, d2 = round(a["n1_distance"], 6), round(a["n2_distance"], 6)
    if lo != u:
        d1, d2 = d2, d1
    return (lo, hi, d1, d2)


def _assert_physical_parity(legacy: Any, arrayops: Any) -> None:
    lf, af = legacy.features, arrayops.features
    assert len(lf) == len(af) > 0
    lmap = {_point_key(f): f for f in lf}
    amap = {_point_key(f): f for f in af}
    assert len(lmap) == len(lf), "legacy physical keys must be unique"
    assert set(lmap) == set(amap)
    l_rel = {
        str(r.child_feature_id): str(r.parent_feature_id) for r in legacy.relationships
    }
    a_rel = {
        str(r.child_feature_id): str(r.parent_feature_id)
        for r in arrayops.relationships
    }
    assert len(legacy.relationships) == len(arrayops.relationships)
    for key, f in lmap.items():
        g = amap[key]
        p1 = shapely.from_wkb(bytes.fromhex(f.geometry_wkb_hex))
        p2 = shapely.from_wkb(bytes.fromhex(g.geometry_wkb_hex))
        assert p1.distance(p2) < 1e-9
        assert f.attributes_json.get("cell_population") == g.attributes_json.get(
            "cell_population"
        )
        # Containment presence must match; the parent must be the same cell.
        lp = l_rel.get(str(f.id))
        ap = a_rel.get(str(g.id))
        assert (lp is None) == (ap is None)
        if lp is not None:
            assert lp == ap


def test_parity_square_graph_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_physical_parity(
        *_run_both(_build_synthetic_graph(), _params(), tmp_path, monkeypatch)
    )


def test_parity_star_graph_with_junction_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy, arrayops = _run_both(_star_graph(), _params(), tmp_path, monkeypatch)
    # Junction points are geometrically coincident across edges, so the
    # physical key (edge-scoped) still distinguishes them.
    _assert_physical_parity(legacy, arrayops)


def test_parity_dedup_coincident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_physical_parity(
        *_run_both(_star_graph(), _params(dedup_coincident=True), tmp_path, monkeypatch)
    )


def test_parity_reciprocal_collapse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy, arrayops = _run_both(_reciprocal_graph(), _params(), tmp_path, monkeypatch)
    _assert_physical_parity(legacy, arrayops)
    # Both paths must pick the SAME direction for the collapsed pair —
    # geometry parity above already implies it, but assert explicitly.
    l_dirs = {
        (f.attributes_json["edge_u"], f.attributes_json["edge_v"])
        for f in legacy.features
    }
    a_dirs = {
        (f.attributes_json["edge_u"], f.attributes_json["edge_v"])
        for f in arrayops.features
    }
    assert l_dirs == a_dirs


def test_parity_clip_to_grid_cells(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_physical_parity(
        *_run_both(
            _build_synthetic_graph(),
            _params(clip_to_grid_cells=True),
            tmp_path,
            monkeypatch,
        )
    )


def test_parity_exclude_open_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Open-space polygon in EPSG:4326 covering the metric square's first
    # corner once reprojected — reuse the existing upstream builder, which
    # takes 4326 polygons like OpenSpaceLoader emits.
    import pyproj
    import shapely.ops as sops

    to_4326 = pyproj.Transformer.from_crs(
        "EPSG:3857", "EPSG:4326", always_xy=True
    ).transform
    patch_4326 = sops.transform(to_4326, sg.box(-5.0, -5.0, 35.0, 35.0))
    _assert_physical_parity(
        *_run_both(
            _build_synthetic_graph(),
            _params(exclude_open_space=True),
            tmp_path,
            monkeypatch,
            extra_upstreams={"open_space": _make_open_space_upstream([patch_4326])},
        )
    )


def test_parity_analysis_region_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_physical_parity(
        *_run_both(
            _build_synthetic_graph(),
            _params(analysis_region_record_ref="project_region"),
            tmp_path,
            monkeypatch,
        )
    )


def test_dispatcher_env_flag_never_enters_arrayops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*a: Any, **k: Any):
        raise AssertionError("array-ops walk entered under GHSCI_LEGACY_EMIT=1")

    monkeypatch.setattr(SamplePointLoader, "_derive_street_arrayops_columnar", _boom)
    monkeypatch.setenv("GHSCI_LEGACY_EMIT", "1")
    upstreams = {
        "network": _make_network_upstream(_build_synthetic_graph(), tmp_path),
        "raster_grid": _make_grid_upstream(),
        "region": _make_region_upstream(),
    }
    params = _params()
    batch = SamplePointLoader().derive(_ctx(params, tmp_path), upstreams)
    assert len(batch.features) > 0


def test_impl_version_bumped_and_rekeys() -> None:
    """P3 changes walk-order identity → impl_version="2" must re-key this
    loader (and only a bumped loader) per plan decision D2/D5."""
    from ghsci.loaders._ingestion import ingestion_idempotency_key

    spec = SamplePointLoader.__loader_spec__  # type: ignore[attr-defined]
    assert spec.impl_version == "2"
    project, source = uuid4(), uuid4()

    def key(s: Any) -> str:
        return ingestion_idempotency_key(
            project_id=project,
            source_id=source,
            code_version="v1",
            spec=s,
            params={},
            upstream_ingestion_run_ids=[],
            source_content_sha256=None,
        )

    v1_spec = spec.model_copy(update={"impl_version": "1"})
    assert key(spec) != key(v1_spec)
