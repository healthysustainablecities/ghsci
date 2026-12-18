"""Population-independent accessibility on the canonical analysis grid.

A cell's access score is the mean of the access scores of the pedestrian sample
points in it, under every methodology; it is never filtered by population.
Population enters only in the regional rollups declared in
:mod:`ghsci.indicators.builtins._rollups`.

The grid score reuses the sample-point producers' graph, edge index,
destination preparation, and bounded multi-source shortest-path engine.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Self

import shapely
from pydantic import PositiveFloat, model_validator

from ghsci._abort import raise_if_aborted
from ghsci.indicators._metric_labels import MetricLabel, Topic
from ghsci.indicators.builtins._accessibility_config import (
    _CURATED_CRS,
    SAMPLE_POINT_KEYS,
)
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins.access_scores import score_array
from ghsci.indicators.builtins.accessibility import (
    _entry_model_all_fallback,
    _entry_model_lineage,
    _prepare_routing,
    _sample_distances,
    destination_flag_input,
    destination_rows,
    nearest_destination_field,
)
from ghsci.indicators.builtins.destinations import (
    ROUTED,
    Destination,
    grid_access_slug,
    score_slug,
)
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    IndicatorResultRow,
)
from ghsci.spatial.geo import reproject_many
from ghsci.storage.interfaces.feature import PointFeatures
from ghsci.storage.interfaces.observation import QualityFlag


class GridAccessibilityParams(AccessScoreParams):
    """Routing and scoring parameters for one fused grid computation.

    Known naming limitation: the published slugs hardcode ``500m``
    (``pct_access_500m_*``) while ``threshold_m`` is overridable — a project
    that overrides the threshold still publishes under the 500 m name. Slugs
    are stable identifiers pinned across stored results, baselines and the
    portal, so the name does not follow the parameter; the catalog
    description and the project's override record carry the truth.
    """

    accessibility_distance_m: PositiveFloat = 2000.0
    """Bounded shortest-path radius. Must cover the scoring threshold.

    Binary scores are exact at the threshold. A soft score's low-probability
    tail beyond this explicit computational horizon is classified as no
    access, so deployments should choose a horizon appropriate to the slope.
    """

    @model_validator(mode="after")
    def _search_covers_threshold(self) -> Self:
        if self.accessibility_distance_m < self.threshold_m:
            raise ValueError(
                "accessibility_distance_m must be greater than or equal to threshold_m"
            )
        return self


def _covering_cell_index(points: Any, cell_geoms: Any) -> Any:
    """For each point, the LOWEST index of a cell covering it, ``-1`` when
    none does — the same contract (and STRtree prefilter + ``covers`` verify)
    the sample-point loader's containment kernel uses."""
    import numpy as np

    out = np.full(len(points), -1, dtype=np.int64)
    if len(cell_geoms) == 0 or len(points) == 0:
        return out
    tree = shapely.STRtree(cell_geoms)
    # ``covered_by``, not ``within``: shapely applies the predicate as
    # ``input.predicate(tree_geometry)``, and ``within`` excludes a point lying
    # ON a cell boundary — the exact rejection that once dropped ~30 % of
    # points at 30 m spacing (see the loader's containment kernel). Returns
    # ``(input_indices, tree_indices)`` — points, then cells.
    point_idx, cell_idx = tree.query(points, predicate="covered_by")
    if point_idx.size == 0:
        return out
    # Lowest cell index wins for a point on a shared boundary, so a re-run
    # resolves it identically regardless of tree ordering.
    order = np.lexsort((cell_idx, point_idx))
    points_sorted = point_idx[order]
    cells_sorted = cell_idx[order]
    first = np.concatenate([[True], points_sorted[1:] != points_sorted[:-1]])
    out[points_sorted[first]] = cells_sorted[first]
    return out


def _sample_point_rows(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: GridAccessibilityParams,
    dest: Destination,
) -> Iterable[IndicatorResultRow]:
    """Legacy GHSCI's grid access (``_12_aggregation``): the mean of the access scores
    of the sample points in each cell, times 100, over the cells that hold at least one.

    The scores are the sample-point scores themselves: the same shared routing prep,
    the same destination field, the same two-node distance and the same
    :func:`score_array`, so a cell's value is the mean of the stored
    ``sp_access_<key>_score`` of its points, not a second measurement. A point belongs
    to the first cell that covers it, as the sample-point loader assigns it. The mean is
    taken first and scaled after (``mean * 100``: legacy's order, which differs from
    summing 100s in the last bit).

    Under ``absent_category_score = "nan"`` a category that no sample point reaches has
    no value in any cell (legacy's all-NaN score column and its NaN means); otherwise
    those cells score 0."""
    import numpy as np

    prep = _prepare_routing(inputs, ctx.shared_artifacts, policy=ctx.methodology)
    cells = [c for c in inputs["grid_cells"] if c.type_slug == "grid_cell"]
    sample_points = inputs.get("sample_points")
    if prep is None or not cells or not isinstance(sample_points, PointFeatures):
        return
    points = shapely.points(sample_points.x, sample_points.y)
    covering = _covering_cell_index(
        reproject_many(points, src_crs=prep.net_crs, dst_crs=_CURATED_CRS),
        shapely.from_wkb([bytes.fromhex(c.geometry_wkb_hex) for c in cells]),
    )
    if list(prep.samples.ids) != list(sample_points.ids):
        raise ValueError("the routing prep and the sample points disagree on the order")
    inside = covering >= 0
    if not bool(inside.any()):
        return

    field = nearest_destination_field(
        network_key=str(prep.sentinel.attributes_json.get("artifact_sha256", "")),
        rx_graph=prep.rx_graph,
        edge_index=prep.edge_index,
        network_crs=prep.net_crs,
        destination_rows=destination_rows(inputs, dest),
        destination=dest,
        max_distance_m=params.accessibility_distance_m,
        policy=ctx.methodology,
        shared_artifacts=ctx.shared_artifacts,
    )
    distance = (
        _sample_distances(field.distances, prep.samples, two_node=True)
        if field.found
        else np.full(len(points), np.inf)
    )
    in_cell = covering[inside]
    n_cells = len(cells)
    counts = np.bincount(in_cell, minlength=n_cells)
    absent = ctx.methodology.absent_category_score == "nan" and not bool(
        np.isfinite(distance[inside]).any()
    )
    if absent:
        for position in np.flatnonzero(counts).tolist():
            if position % 4096 == 0:
                raise_if_aborted()
            yield IndicatorResultRow(
                feature_id=cells[position].id,
                value=None,
                quality_flag="null",
                lineage_json={
                    "reason": (
                        "category_unreachable_everywhere"
                        if field.found
                        else "no_destination_in_aoi"
                    ),
                    "origin_support": "sample_point_scores",
                },
            )
        return

    sums = np.bincount(
        in_cell, weights=score_array(distance, params)[inside], minlength=n_cells
    )
    stats = field.stats
    quality: QualityFlag = "low_coverage" if _entry_model_all_fallback(stats) else "ok"
    lineage = {
        "destination": dest.key,
        "origin_support": "sample_point_scores",
        "aggregation": "mean_of_sample_point_scores_times_100",
        "max_distance_m": params.accessibility_distance_m,
        **_entry_model_lineage(stats),
    }
    for i, position in enumerate(np.flatnonzero(counts).tolist()):
        if i % 4096 == 0:
            raise_if_aborted()
        yield IndicatorResultRow(
            feature_id=cells[position].id,
            value=float(sums[position] / counts[position] * 100.0),
            quality_flag=quality,
            lineage_json={**lineage, "origins": int(counts[position])},
        )


def _accessibility_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: GridAccessibilityParams,
    dest: Destination,
) -> Iterable[IndicatorResultRow]:
    yield from _sample_point_rows(ctx, inputs, params, dest)


_GRID_UNIT_LABEL = "% of street points with access"
"""A square's value is the mean of its sample points' access scores: the share of
its street points with access (binary scoring), not a share of residents."""


def _destination_inputs(dest: Destination) -> dict[str, Any]:
    """The grid score's inputs. Same projections as the sample-point distance
    producer's: the two share one nearest-destination search (and one read of
    the destinations)."""
    return {
        "network": FeatureInput(feature_type_slug="network"),
        "grid_cells": FeatureInput(feature_type_slug="grid_cell", projection="spatial"),
        "destinations": FeatureInput(
            feature_type_slug=dest.type_slug,
            projection="spatial",
        ),
        **destination_flag_input(dest),
    }


def _build_accessibility(
    dest: Destination,
) -> tuple[dict[str, Any], KernelBody]:
    def body(
        ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> Iterable[IndicatorResultRow]:
        return _accessibility_kernel(ctx, inputs, params, dest)

    return (
        dict(
            slug=grid_access_slug(dest.key),
            publication=MetricLabel(
                label=dest.access.label,
                summary=dest.access.summary,
                unit_label="% with access",
                grid_unit_label=_GRID_UNIT_LABEL,
            )
            if dest.published
            else None,
            name=f"Grid-cell access to {dest.access.phrase}",
            description=(
                "Per-cell access score: 100 × the mean of the access scores "
                "of the sample points in the cell, over the cells that hold "
                "one (legacy GHSCI's grid aggregation); a cell without a "
                "sample point has no value. Binary scoring (the published "
                "GHSCI method, default) scores a point 1 within 500 m, else "
                "0; soft-threshold scoring (Higgs et al. 2019 sigmoid, "
                "scoring='soft_threshold') is continuous. The population "
                "share lives in the regional pop_pct_* twin. A category no "
                "sample point reaches scores 0 everywhere, or has no value "
                "where the methodology's absent_category_score is 'nan' "
                "(legacy_v4_16)."
            ),
            category=Topic.ACCESS,
            version="2",
            computation_kind="direct",
            result_grain="grid_cell",
            value_type="numeric",
            unit="score_0_100",
            valid_min=0.0,
            valid_max=100.0,
            aggregation_method="weighted_mean",
            metric_family=score_slug(dest.key),
            inputs={
                **_destination_inputs(dest),
                # A cell's score is the mean of its sample points' scores. Kept
                # optional so a project without them still schedules (and
                # yields no cell values) rather than failing the plan.
                "sample_points": FeatureInput(
                    feature_type_slug="sample_point",
                    required=False,
                    projection="points",
                    attribute_keys=SAMPLE_POINT_KEYS,
                ),
            },
            parameters=GridAccessibilityParams,
        ),
        body,
    )


_REGISTERED = (*register_from_table(ROUTED, _build_accessibility, module=__name__),)


@indicator(
    publication=MetricLabel(
        label="Access to any public transport",
        summary="Any public transport stop within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label=_GRID_UNIT_LABEL,
    ),
    slug=grid_access_slug("pt_any"),
    name="Grid-cell access to public transport (any source)",
    description=(
        "100 × the mean, over the sample points in the cell, of each point's "
        "public-transport access score (the better of its OSM and GTFS "
        "scores; projects without GTFS use OSM alone), over the cells that "
        "hold one. The mean of each point's maximum of the two, not the "
        "maximum of the two cell means."
    ),
    category=Topic.ACCESS,
    version="2",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="score_0_100",
    valid_min=0.0,
    valid_max=100.0,
    aggregation_method="weighted_mean",
    metric_family=score_slug("pt_any"),
    inputs={
        # The mean of each sample point's better of the two sources
        # (``sp_access_pt_any_score``), which is not the better of the two cell
        # means: a cell whose one point reaches only a stop of one source and whose
        # other reaches only the other's is 100, not 50.
        "sp_pt_any": IndicatorResultInput(
            dependency_indicator_slug=score_slug("pt_any"),
            grouped_by="grid_cell",
            aggregation="mean",
        ),
    },
)
def grid_access_pt_any(
    _ctx: IndicatorContext,
    inputs: dict[str, Any],
    _params: Any,
) -> IndicatorResultBatch:
    cell_means = inputs.get("sp_pt_any") or {}
    return IndicatorResultBatch(
        feature_ids=list(cell_means),
        values=[float(mean) * 100.0 for mean in cell_means.values()],
    )


__all__ = [
    "GridAccessibilityParams",
    "grid_access_pt_any",
]
