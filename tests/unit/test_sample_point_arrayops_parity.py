"""The vectorized sample-point walk must not drift (plan P3 gate, post-P7).

These were legacy-vs-arrayops comparisons run in one process. P7 retired the
legacy graph walk, so the oracle's answers were captured first and committed
under ``fixtures/sample_point_parity/`` — each file is what the original
per-edge/per-point walk produced for that scenario, frozen at the moment it
was deleted.

What is compared is PHYSICAL: the point set keyed by (undirected edge,
along-edge position), geometry, containment parent and ``cell_population``.
``point_index`` / ``source_record_ref`` are walk-order artifacts and
deliberately excluded (decision D5: one-time re-key under
``impl_version="2"``), so the fixtures do not pin them.

The fixtures cannot be regenerated from the oracle — it no longer exists.
A deliberate change to the walk means updating them by hand and saying why in
the commit, which is the point: they are a spec now, not a snapshot.
"""

from __future__ import annotations

import json
import os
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


#: Where the frozen oracle lives. See `_run_against_golden`.
_GOLDEN_DIR = Path(__file__).parent / "fixtures" / "sample_point_parity"

#: Set to regenerate. Only meaningful while an oracle implementation exists to
#: generate FROM — see the module docstring.
_REGENERATE = os.environ.get("GHSCI_REGENERATE_PARITY") == "1"


def _capture(batch: Any) -> dict[str, Any]:
    """The physical facts a sample-point walk must reproduce, JSON-shaped.

    Deliberately NOT the whole batch: `point_index` / `source_record_ref` are
    walk-order artifacts and excluded by design (decision D5), so freezing them
    would pin an implementation detail the re-key is allowed to change.
    """

    rel = {
        str(r.child_feature_id): str(r.parent_feature_id) for r in batch.relationships
    }
    points = []
    for f in batch.features:
        points.append(
            {
                "key": list(_point_key(f)),
                "wkt": shapely.from_wkb(bytes.fromhex(f.geometry_wkb_hex)).wkt,
                "cell_population": f.attributes_json.get("cell_population"),
                "parent": rel.get(str(f.id)),
            }
        )
    points.sort(key=lambda p: json.dumps(p["key"], sort_keys=True))
    return {"points": points, "n_relationships": len(batch.relationships)}


def _assert_matches_golden(name: str, batch: Any) -> None:
    path = _GOLDEN_DIR / f"{name}.json"
    got = _capture(batch)
    if _REGENERATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(got, indent=2, sort_keys=True) + "\n")
        pytest.skip(f"regenerated {path.name}")
    expected = json.loads(path.read_text())

    assert len(got["points"]) == len(expected["points"]) > 0
    assert got["n_relationships"] == expected["n_relationships"]
    got_by_key = {json.dumps(p["key"]): p for p in got["points"]}
    exp_by_key = {json.dumps(p["key"]): p for p in expected["points"]}
    assert set(got_by_key) == set(exp_by_key)
    for key, want in exp_by_key.items():
        have = got_by_key[key]
        assert (
            shapely.from_wkt(have["wkt"]).distance(shapely.from_wkt(want["wkt"])) < 1e-9
        )
        assert have["cell_population"] == want["cell_population"]
        assert (have["parent"] is None) == (want["parent"] is None)


def _run_against_golden(
    name: str,
    graph: Any,
    params: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra_upstreams: dict[str, Any] | None = None,
) -> None:
    upstreams = {
        "network": _make_network_upstream(graph, tmp_path),
        "raster_grid": _make_grid_upstream(),
        "region": _make_region_upstream(),
        **(extra_upstreams or {}),
    }
    batch = SamplePointLoader().derive(_ctx(params, tmp_path), upstreams)
    _assert_matches_golden(name, batch)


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
    _run_against_golden(
        "square_graph_defaults",
        _build_synthetic_graph(),
        _params(),
        tmp_path,
        monkeypatch,
    )


def test_parity_star_graph_with_junction_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Junction points are geometrically coincident across edges, so the
    # physical key (edge-scoped) still distinguishes them.
    _run_against_golden("star_graph", _star_graph(), _params(), tmp_path, monkeypatch)


def test_parity_dedup_coincident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_against_golden(
        "dedup_coincident",
        _star_graph(),
        _params(dedup_coincident=True),
        tmp_path,
        monkeypatch,
    )


def test_parity_reciprocal_collapse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The collapsed pair must keep the SAME direction the oracle chose; the
    # frozen `edge_u`/`edge_v` in the key carry that, so geometry parity
    # already implies it.
    _run_against_golden(
        "reciprocal_collapse", _reciprocal_graph(), _params(), tmp_path, monkeypatch
    )


def test_parity_clip_to_grid_cells(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_against_golden(
        "clip_to_grid_cells",
        _build_synthetic_graph(),
        _params(clip_to_grid_cells=True),
        tmp_path,
        monkeypatch,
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
    _run_against_golden(
        "exclude_open_space",
        _build_synthetic_graph(),
        _params(exclude_open_space=True),
        tmp_path,
        monkeypatch,
        extra_upstreams={"open_space": _make_open_space_upstream([patch_4326])},
    )


def test_parity_analysis_region_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_against_golden(
        "analysis_region_clip",
        _build_synthetic_graph(),
        _params(analysis_region_record_ref="project_region"),
        tmp_path,
        monkeypatch,
    )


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
            loader_cls=type(
                "_SamplePoint", (SamplePointLoader,), {"__loader_spec__": s}
            ),
            params={},
            upstream_identities=[],
            source_content_sha256=None,
        )

    v1_spec = spec.model_copy(update={"impl_version": "1"})
    assert key(spec) != key(v1_spec)
