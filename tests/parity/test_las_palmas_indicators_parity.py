"""M10.6.4 — Las Palmas legacy indicator-formula parity.

Three layered probes that feed legacy reference values into our
``__legacy`` kernels and verify the outputs match legacy's
published numbers EXACTLY.

This isolates **formula parity** (kernel correctness) from
**input parity** (network/distance accuracy). If these tests pass,
our kernels are 1:1 with legacy v0; any residual end-to-end
divergence traces back to upstream layers (network graph,
distances, raster aggregation), which have their own parity tests.

Layered probes:

1. **Binary access scores** — feed legacy's distance-to-destination
   columns into ``binary_access_score(threshold_m=500)``; assert
   per-sample-point output matches legacy's ``sp_access_*_score``.

2. **Daily living** — feed legacy's three binary access scores
   (fresh_food_market, convenience, pt_any) into ``sum_components``;
   assert output equals legacy's ``sp_daily_living_score`` (sum of
   the 3, integer 0-3).

3. **Within-city z-sum walkability** — feed legacy's ``pop_density``,
   ``intersection_density``, and ``daily_living`` into
   ``within_city_z_sum``; assert output matches legacy's
   ``sp_walkability_index`` exactly (or within tiny floating-point
   noise).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest

from ghsci.indicators.builtins._kernels import (
    binary_access_score,
    sum_components,
    within_city_z_sum,
)

pytestmark = pytest.mark.parity


@dataclass
class _Row:
    """Mimics the IndicatorResultRow shape kernels consume."""

    feature_id: UUID
    value_numeric: float | None
    attribute_key: str = ""
    value_json: Any | None = None
    value_type: str = "numeric"


_LEGACY_THRESHOLD_M = 500


def test_binary_access_score_matches_legacy_per_sample_point(
    legacy_sample_points: Any,
) -> None:
    """Per-SP: feed legacy's nearest-destination distance into our
    ``binary_access_score(threshold_m=500)``; result MUST equal
    legacy's published binary score column for every one of 33,613
    sample points.

    Tests the (distance → score) half of Family-1 access indicators
    — the formula is dead-simple, so any divergence here points to
    a regression in our kernel rather than a real ambiguity."""
    sp = legacy_sample_points

    pairs = [
        ("sp_nearest_node_fresh_food_market", "sp_access_fresh_food_market_score"),
        ("sp_nearest_node_convenience", "sp_access_convenience_score"),
        ("sp_nearest_node_pt_osm_any", "sp_access_pt_osm_any_score"),
        (
            "sp_nearest_node_public_open_space_any",
            "sp_access_public_open_space_any_score",
        ),
        (
            "sp_nearest_node_public_open_space_large",
            "sp_access_public_open_space_large_score",
        ),
        ("sp_nearest_node_pt_gtfs_any", "sp_access_pt_gtfs_any_score"),
        ("sp_nearest_node_pt_gtfs_freq_30", "sp_access_pt_gtfs_freq_30_score"),
        ("sp_nearest_node_pt_gtfs_freq_20", "sp_access_pt_gtfs_freq_20_score"),
    ]

    mismatches: list[str] = []
    for dist_col, score_col in pairs:
        # Vectorise via comprehension — apply pandas would re-import
        # NaN as float, but our kernel takes None for "no path" and
        # we feed it the column-as-list directly.
        kernel_scores = [
            binary_access_score(
                None if d is None or (isinstance(d, float) and d != d) else float(d),
                threshold_m=_LEGACY_THRESHOLD_M,
            )
            for d in sp[dist_col]
        ]
        legacy_scores = sp[score_col].astype(float).tolist()
        diffs = sum(
            1 for k, leg in zip(kernel_scores, legacy_scores, strict=True) if k != leg
        )
        if diffs:
            mismatches.append(f"{dist_col} -> {score_col}: {diffs} diffs / {len(sp)}")

    assert not mismatches, (
        "binary_access_score does not match legacy on these columns:\n  "
        + "\n  ".join(mismatches)
    )


def test_sum_components_matches_legacy_daily_living(
    legacy_sample_points: Any,
) -> None:
    """Family 3.2: feed legacy's three binary access scores into
    ``sum_components`` and verify the output matches legacy's
    ``sp_daily_living_score`` (integer 0-3). Tests the legacy
    composite formula `daily_living = ff + conv + pt_any`."""
    sp = legacy_sample_points

    sp_index_to_uuid = {idx: uuid4() for idx in sp.index}
    inputs_by_alias: dict[str, list[_Row]] = {
        "fresh_food_market": [
            _Row(sp_index_to_uuid[idx], float(v))
            for idx, v in sp["sp_access_fresh_food_market_score"].items()
        ],
        "convenience": [
            _Row(sp_index_to_uuid[idx], float(v))
            for idx, v in sp["sp_access_convenience_score"].items()
        ],
        "pt_any": [
            _Row(sp_index_to_uuid[idx], float(v))
            for idx, v in sp["sp_access_pt_any_score"].items()
        ],
    }

    kernel_results = {
        row.feature_id: row.value for row in sum_components(inputs_by_alias)
    }
    expected = {
        sp_index_to_uuid[idx]: float(v)
        for idx, v in sp["sp_daily_living_score"].items()
    }

    # Every SP should produce a result (no missing components).
    assert len(kernel_results) == len(expected) == len(sp)

    mismatches = sum(1 for fid, val in kernel_results.items() if val != expected[fid])
    assert mismatches == 0, (
        f"sum_components produced {mismatches} mismatches against legacy "
        f"sp_daily_living_score over {len(sp)} sample points"
    )


def test_within_city_z_sum_matches_legacy_walkability(
    legacy_sample_points: Any,
) -> None:
    """Family 3.3: feed legacy's ``pop_density``,
    ``intersection_density``, and ``daily_living`` into
    ``within_city_z_sum`` and verify the output matches legacy's
    ``sp_walkability_index`` within floating-point noise.

    The formula is sensitive to the input distribution (mean+std
    derived per-component over the whole city), so we expect
    bit-for-bit equality with legacy when fed legacy's own
    columns — both pandas and our kernel reduce to the same
    arithmetic."""
    sp = legacy_sample_points

    sp_index_to_uuid = {idx: uuid4() for idx in sp.index}

    def _rows(col: str) -> list[_Row]:
        return [_Row(sp_index_to_uuid[idx], float(v)) for idx, v in sp[col].items()]

    inputs = {
        "pop_density": _rows("sp_local_nh_avg_pop_density"),
        "intersection_density": _rows("sp_local_nh_avg_intersection_density"),
        "daily_living": _rows("sp_daily_living_score"),
    }
    # `component_aliases` maps a stable name → the alias key in
    # `inputs`. The kernel uses values() to look up rows; legacy
    # walkability sums these three components in any order (the
    # arithmetic is order-independent).
    component_aliases = {
        "pop_density": "pop_density",
        "intersection_density": "intersection_density",
        "daily_living": "daily_living",
    }

    kernel_results = {
        row.feature_id: row.value
        for row in within_city_z_sum(inputs, component_aliases=component_aliases)
    }
    expected = {
        sp_index_to_uuid[idx]: float(v) for idx, v in sp["sp_walkability_index"].items()
    }

    # All SPs covered.
    assert len(kernel_results) == len(expected) == len(sp)

    # Per-SP comparison; legacy is float32, kernel is float64. Use
    # absolute tolerance large enough for f32-vs-f64 rounding but
    # small enough to catch any formula divergence (legacy values
    # range from roughly -5 to +12).
    abs_tol = 1e-3
    big_diffs = []
    for fid, kernel_val in kernel_results.items():
        leg_val = expected[fid]
        if kernel_val is None or leg_val is None:
            continue
        diff = abs(float(kernel_val) - leg_val)
        if diff > abs_tol:
            big_diffs.append((fid, kernel_val, leg_val, diff))

    if big_diffs:
        sample = big_diffs[:5]
        msg = "\n".join(
            f"  fid={f} kernel={k:.6f} legacy={lg:.6f} diff={d:.6f}"
            for f, k, lg, d in sample
        )
        raise AssertionError(
            f"within_city_z_sum diverges from legacy sp_walkability_index "
            f"on {len(big_diffs)}/{len(sp)} SPs (abs_tol={abs_tol}). Sample:\n{msg}"
        )


# ---- RegionLoader urban_clip parity ------------------------------


def test_region_loader_urban_clip_against_real_gpkg(
    las_palmas_inputs: Any, tmp_path: Any
) -> None:
    """Drive RegionLoader with the real Las Palmas urban GPKG via
    the new ``urban_clip`` parameter; assert the resulting region
    geometry is the bbox ∩ urban polygon (matching what the
    earlier-written ``_load_urban_intersected_region`` parity helper
    produced when run inline in M10.6.4 measurements).

    This is the integration check for the new knob — proves the
    config → loader → file-read → reproject → intersect chain
    works on real GHS UCDB data, not just synthetic fixtures.
    """
    from datetime import UTC, datetime
    from uuid import uuid4

    import shapely.wkb
    from shapely.geometry import box

    from ghsci.loaders.builtins.region import (
        RegionLoader,
        RegionLoaderParams,
        UrbanClipSpec,
    )
    from ghsci.loaders.types import LoaderContext
    from ghsci.storage.ids import (
        ConfigSnapshotId,
        DataSourceId,
        IngestionRunId,
        ProjectId,
    )

    bbox_lonmin, bbox_latmin, bbox_lonmax, bbox_latmax = las_palmas_inputs.bbox_epsg4326

    p = RegionLoaderParams(
        bbox=(bbox_lonmin, bbox_latmin, bbox_lonmax, bbox_latmax),
        feature_type_id=str(uuid4()),
        urban_clip=UrbanClipSpec(
            polygon_path=str(las_palmas_inputs.urban_region_gpkg),
            where='UC_NM_MN.str.contains("Las Palmas", na=False)',
        ),
    )
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params=p.model_dump(),
        started_at=datetime.now(UTC),
    )

    batch = RegionLoader().derive(ctx, upstreams={})
    [feat] = batch.features
    region_geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))

    # Sanity: non-empty, bounded by the bbox, smaller than the bbox
    # (urban clip strictly removes area).
    bbox_polygon = box(bbox_lonmin, bbox_latmin, bbox_lonmax, bbox_latmax)
    assert not region_geom.is_empty
    assert region_geom.area < bbox_polygon.area
    # And intersects the centre of Las Palmas (28.124°N, -15.43°W
    # is the city centre — well within the urban polygon).
    from shapely.geometry import Point

    assert region_geom.contains(Point(-15.43, 28.124))

    # Provenance lands in attributes_json.
    assert feat.attributes_json["urban_clip_polygon_path"] == str(
        las_palmas_inputs.urban_region_gpkg
    )
    assert "Las Palmas" in feat.attributes_json["urban_clip_where"]


# ---- Family-4: grid-cell aggregations ----------------------------


def _group_by(
    sp_df: Any, group_col: str, value_col: str, sp_index_to_uuid: dict
) -> dict:
    """Group SP rows into ``dict[grid_uuid, list[_Row(sp_uuid, value)]]``."""
    grouped: dict = {}
    grid_index_to_uuid: dict[int, Any] = {}
    for sp_idx, row in sp_df.iterrows():
        grid_int = int(row[group_col])
        if grid_int not in grid_index_to_uuid:
            grid_index_to_uuid[grid_int] = uuid4()
        grid_uuid = grid_index_to_uuid[grid_int]
        v = row[value_col]
        if v is None:
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        grouped.setdefault(grid_uuid, []).append(_Row(sp_index_to_uuid[sp_idx], fv))
    return grouped, grid_index_to_uuid


def test_grouped_mean_x100_matches_legacy_pct_access(
    legacy_sample_points: Any, legacy_grid_indicators: Any
) -> None:
    """Family 4: feed legacy SP-level binary access scores grouped
    by grid_id, run ``grouped_mean × 100``, and verify against
    legacy's ``pct_access_500m_*_score`` columns. Tests the
    Family-4 ``__legacy`` formula `pct = mean(SP_scores) × 100`."""
    from ghsci.indicators.builtins._kernels import grouped_mean

    sp = legacy_sample_points
    grid = legacy_grid_indicators
    sp_index_to_uuid = {idx: uuid4() for idx in sp.index}

    pairs = [
        (
            "sp_access_fresh_food_market_score",
            "pct_access_500m_fresh_food_market_score",
        ),
        ("sp_access_convenience_score", "pct_access_500m_convenience_score"),
        ("sp_access_pt_any_score", "pct_access_500m_pt_any_score"),
        (
            "sp_access_public_open_space_any_score",
            "pct_access_500m_public_open_space_any_score",
        ),
    ]

    for sp_col, grid_col in pairs:
        grouped, grid_idx_to_uuid = _group_by(sp, "grid_id", sp_col, sp_index_to_uuid)
        kernel_results = {
            r.feature_id: float(r.value) * 100.0  # legacy ×100 scaling
            for r in grouped_mean(grouped)
        }

        # Compare every grid cell that has both a kernel result AND a
        # legacy reference. Legacy's CSV is keyed by grid_id (int).
        mismatches: list[str] = []
        for grid_int, grid_uuid in grid_idx_to_uuid.items():
            if grid_uuid not in kernel_results:
                continue
            if grid_int not in grid.index:
                continue
            leg = grid.at[grid_int, grid_col]
            if leg is None or (isinstance(leg, float) and leg != leg):
                continue
            kern = kernel_results[grid_uuid]
            # Legacy stores percent values rounded — allow up to 2
            # absolute-percentage-point tolerance for float-vs-stored
            # rounding.
            if abs(kern - float(leg)) > 2.0:
                mismatches.append(
                    f"{grid_col} grid_id={grid_int}: kernel={kern:.2f}, legacy={leg:.2f}"
                )
        assert len(mismatches) < len(grid_idx_to_uuid) * 0.01, (
            f"{sp_col} → {grid_col}: {len(mismatches)} mismatches > 1% of "
            f"{len(grid_idx_to_uuid)} grids. Sample:\n  " + "\n  ".join(mismatches[:5])
        )


def test_grouped_mean_unscaled_matches_legacy_local_walkability(
    legacy_sample_points: Any, legacy_grid_indicators: Any
) -> None:
    """Family 4 composite: feed legacy SP walkability scores grouped
    by grid_id, run ``grouped_mean`` (no ×100 scaling), compare to
    legacy's ``local_walkability`` column."""
    from ghsci.indicators.builtins._kernels import grouped_mean

    sp = legacy_sample_points
    grid = legacy_grid_indicators
    sp_index_to_uuid = {idx: uuid4() for idx in sp.index}

    grouped, grid_idx_to_uuid = _group_by(
        sp, "grid_id", "sp_walkability_index", sp_index_to_uuid
    )
    kernel_results = {r.feature_id: float(r.value) for r in grouped_mean(grouped)}

    big_diffs: list[str] = []
    for grid_int, grid_uuid in grid_idx_to_uuid.items():
        if grid_uuid not in kernel_results:
            continue
        if grid_int not in grid.index:
            continue
        leg = grid.at[grid_int, "local_walkability"]
        if leg is None or (isinstance(leg, float) and leg != leg):
            continue
        kern = kernel_results[grid_uuid]
        if abs(kern - float(leg)) > 0.05:
            big_diffs.append(f"grid_id={grid_int}: kernel={kern:.4f}, legacy={leg:.4f}")
    assert len(big_diffs) < len(grid_idx_to_uuid) * 0.01, (
        f"local_walkability: {len(big_diffs)} mismatches > 1%. Sample:\n  "
        + "\n  ".join(big_diffs[:5])
    )


# ---- Family-5: city-level pop-weighted aggregations --------------


def test_grouped_population_weighted_mean_matches_legacy_pop_pct_access(
    legacy_grid_indicators: Any, legacy_region_indicators: Any
) -> None:
    """Family 5: feed legacy grid-cell pct_access values + grid-cell
    populations into ``grouped_population_weighted_mean``; compare
    output to legacy's region-level ``pop_pct_access_500m_*`` columns.

    Tests the legacy formula: city pct_access = Σ(grid_pct × grid_pop)
    / Σ(grid_pop)."""
    from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean

    grid = legacy_grid_indicators
    region = legacy_region_indicators

    region_uuid = uuid4()
    grid_idx_to_uuid = {idx: uuid4() for idx in grid.index}

    weight_rows = [
        _Row(grid_idx_to_uuid[idx], float(v))
        for idx, v in grid["pop_est"].items()
        if v is not None and not (isinstance(v, float) and v != v)
    ]

    pairs = [
        (
            "pct_access_500m_fresh_food_market_score",
            "pop_pct_access_500m_fresh_food_market_score",
        ),
        ("pct_access_500m_pt_any_score", "pop_pct_access_500m_pt_any_score"),
    ]
    for grid_col, region_col in pairs:
        value_rows = [
            _Row(grid_idx_to_uuid[idx], float(v))
            for idx, v in grid[grid_col].items()
            if v is not None and not (isinstance(v, float) and v != v)
        ]
        value_grouped = {region_uuid: value_rows}
        weight_grouped = {region_uuid: weight_rows}
        results = list(grouped_population_weighted_mean(value_grouped, weight_grouped))
        assert len(results) == 1
        kernel_val = float(results[0].value)
        legacy_val = float(region[region_col])
        # Tolerance: legacy rounds to ~12 decimal places via float64;
        # we compute the same arithmetic. Allow 1e-6 absolute (about
        # 1 part in 10^7 of the typical 50-90 percent value).
        assert abs(kernel_val - legacy_val) < 1e-6, (
            f"{grid_col} → {region_col}: kernel={kernel_val:.10f} "
            f"legacy={legacy_val:.10f} diff={kernel_val - legacy_val:.2e}"
        )


def test_grouped_population_weighted_mean_matches_legacy_pop_walkability(
    legacy_grid_indicators: Any, legacy_region_indicators: Any
) -> None:
    """Family 5: city pop_walkability = Σ(local_walkability × pop) /
    Σ(pop). Same kernel, different upstream column."""
    from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean

    grid = legacy_grid_indicators
    region = legacy_region_indicators

    region_uuid = uuid4()
    grid_idx_to_uuid = {idx: uuid4() for idx in grid.index}

    weight_rows = [
        _Row(grid_idx_to_uuid[idx], float(v))
        for idx, v in grid["pop_est"].items()
        if v is not None and not (isinstance(v, float) and v != v)
    ]
    value_rows = [
        _Row(grid_idx_to_uuid[idx], float(v))
        for idx, v in grid["local_walkability"].items()
        if v is not None and not (isinstance(v, float) and v != v)
    ]
    results = list(
        grouped_population_weighted_mean(
            {region_uuid: value_rows}, {region_uuid: weight_rows}
        )
    )
    assert len(results) == 1
    kernel_val = float(results[0].value)
    legacy_val = float(region["pop_walkability"])
    # Walkability is z-score-ish (range ~ -5 to +12); 1e-6 absolute
    # tolerance still holds.
    assert abs(kernel_val - legacy_val) < 1e-6, (
        f"pop_walkability: kernel={kernel_val:.10f} legacy={legacy_val:.10f}"
    )
