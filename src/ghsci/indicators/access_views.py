"""Access views: a threshold, a scoring and a statistic chosen when the reader asks.

The measurement is stored per sample point (``sp_distance_<key>_m``, in the published
generation snapshot's per-point file, where the run writes its sample-grain values);
a view scores it at the reader's threshold, averages it per square and aggregates it
to the city or to a custom-area file on request, never stored as an indicator. It
calls the functions the published figures are made by: ``score_array`` scores each
point as ``sp_access_<key>_score`` does, a square is the mean of its points' scores
times 100 as ``pct_access_500m_<key>_score`` takes it (each point in the first square
covering it, ``_covering_cell_index``), ``pt_any`` takes each point's better source
before averaging as its kernel does, the city mean is
``grouped_population_weighted_mean`` over the resolver's members, people, shares and
null rule (``InputResolver.population_weighting``), and the area means are the area
kernel's own (``area_weighting_rules``, ``area_weighted_means``). So the published
view, its parameters read from the published result sets' ``parameters_json``, is the
stored figure, under any override and either methodology.

A point no destination is in reach of has no distance and a score of 0: the share
counts it as without access. A category no point reaches leaves every square without a
value where the methodology's ``absent_category_score`` is ``"nan"``. The median of a
group whose middle person is beyond the search horizon is ``None`` ("> horizon").
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import accumulate
from pathlib import Path
from typing import Any, Literal, NamedTuple, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci.indicators._analysed_cells import analysed_cell_ids
from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators._result_writer import snap_to_bounds
from ghsci.indicators._weights import validated_multiplier, validated_population_weight
from ghsci.indicators.builtins._accessibility_config import _CURATED_CRS
from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins._spatial_ops import network_crs
from ghsci.indicators.builtins.access_scores import score_array
from ghsci.indicators.builtins.custom_areas import (
    area_slug,
    area_weighted_means,
    area_weighting_rules,
)
from ghsci.indicators.builtins.destinations import (
    access_share_slug,
    distance_slug,
    grid_access_slug,
    score_slug,
)
from ghsci.indicators.builtins.grid_accessibility import _covering_cell_index
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.methodology import (
    DEFAULT_METHODOLOGY,
    MethodologyPolicy,
    resolve_methodology,
)
from ghsci.indicators.registry import indicator_registry
from ghsci.spatial.geo import reproject_many
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.indicator_result import IndicatorResultSetRow
from ghsci.storage.scenario_overlay import grid_values


class _Square(NamedTuple):
    """A square by its id alone: all the stored shares need of it."""

    id: FeatureId


class BeyondHorizonError(ValueError):
    """A view's threshold past the search horizon: no distance there is known."""


_PT_SOURCES = ("pt_osm_any", "pt_gtfs_any")
"""The two sources ``pt_any`` is the better of, in the kernel's alias order; the
first, OpenStreetMap's, is always present."""


class AccessView(BaseModel):
    """One reading of the walking distance: threshold, scoring and statistic."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    threshold_m: int = Field(ge=50)
    """At most the search horizon, checked against the project's."""
    scoring: Literal["binary", "soft_threshold"]
    slope: float | None = None
    """The sigmoid's steepness: required by ``soft_threshold``, unused by ``binary``."""
    statistic: Literal["share_within", "median_distance"]

    @model_validator(mode="after")
    def _soft_needs_a_slope(self) -> Self:
        if self.scoring == "soft_threshold" and self.slope is None:
            raise ValueError("a soft_threshold view needs a slope")
        return self

    def score_params(self) -> AccessScoreParams:
        """The scoring parameters ``score_array`` takes."""
        if self.slope is None:
            return AccessScoreParams(scoring=self.scoring, threshold_m=self.threshold_m)
        return AccessScoreParams(
            scoring=self.scoring, threshold_m=self.threshold_m, slope=self.slope
        )


@dataclass(frozen=True)
class Source:
    """One destination's scoring, as published."""

    params: AccessScoreParams
    """The stored scoring parameters its published figure was made with."""
    horizon: float


@dataclass(frozen=True)
class PointCells:
    """The sample points in the order the grid score reads them, and the square
    each falls in."""

    ids: Sequence[str]
    """Each point's feature id, as the per-point file keys it."""
    cells: Sequence[FeatureId]
    """The squares, in the order the grid score reads them."""
    covering: Any
    """Per point, the index in ``cells`` of the first square covering it
    (``_covering_cell_index``), ``-1`` outside every square."""


def cell_values(
    view: AccessView,
    sources: Sequence[Source],
    point_distances: Sequence[Any],
    point_cells: PointCells,
    *,
    published: bool = False,
    absent_category_score: Literal["zero", "nan"] = "zero",
) -> dict[FeatureId, float | None]:
    """Each square's value under ``view``, over the squares holding a sample point:
    for ``share_within`` the mean of its points' scores times 100, as
    ``pct_access_500m_<key>_score``; for ``median_distance`` its points' median
    nearest distance (``None`` where none is reached). ``point_distances`` are each
    source's distances, aligned with ``point_cells.ids`` (NaN: none in reach).

    Each point takes the better of ``sources`` before the mean, as
    ``sp_access_pt_any_score`` does. Under ``absent_category_score="nan"`` a source
    no point reaches is left out, as its all-null score column is; with none left,
    one source's squares have no value (``None``), and ``pt_any``'s no entry.

    ``published``: each source at its own stored parameters, the published method
    (differs from ``view`` only for ``pt_any`` whose GTFS score has its own). Else all
    at the view's. Never the client's to set: the caller decides it
    (``published_view``)."""
    import numpy as np

    covering = point_cells.covering
    inside = covering >= 0
    in_cell = covering[inside]
    counts = np.bincount(in_cell, minlength=len(point_cells.cells))
    held = np.flatnonzero(counts).tolist()
    if view.statistic == "median_distance":
        nearest = np.full(len(covering), np.inf)
        for d in point_distances:
            nearest = np.fmin(nearest, np.where(np.isfinite(d), d, np.inf))
        order = np.argsort(in_cell, kind="stable")
        groups = np.split(nearest[inside][order], np.cumsum(counts)[:-1])
        medians = {point_cells.cells[p]: float(np.median(groups[p])) for p in held}
        return {fid: m if math.isfinite(m) else None for fid, m in medians.items()}
    best = None
    for source, d in zip(sources, point_distances, strict=True):
        # The kernel's all-null column: a single destination's is judged over the
        # points in a square (``_sample_point_rows``), ``pt_any``'s sources over
        # every point (``sp_access_<source>_score``).
        support = d[inside] if len(sources) == 1 else d
        if absent_category_score == "nan" and not np.isfinite(support).any():
            continue
        scores = score_array(d, source.params if published else view.score_params())
        best = scores if best is None else np.where(scores > best, scores, best)
    if best is None:
        if len(sources) > 1:
            return {}
        return dict.fromkeys((point_cells.cells[p] for p in held), None)
    sums = np.bincount(in_cell, weights=best[inside], minlength=len(counts))
    return {point_cells.cells[p]: float(sums[p] / counts[p] * 100.0) for p in held}


def _array(values: Sequence[float | None]) -> Any:
    import numpy as np

    return np.array(values, dtype=np.float64)


def aggregate_view(
    members: Mapping[FeatureId, Sequence[FeatureId]],
    values: Mapping[FeatureId, float | None],
    weights: Mapping[FeatureId, float | None],
    multipliers: Mapping[FeatureId, float | None] | None,
    *,
    view: AccessView,
    horizon: float,
    multiplier_attribute_key: str,
    keep_null_weights: bool,
) -> dict[FeatureId, float | None]:
    """Each group's ``view`` of its cells' ``values`` (``cell_values``): the
    population-weighted mean share (``grouped_population_weighted_mean``, whose
    signature this shares past ``view`` and ``horizon``), or the population-weighted
    median distance (``None`` beyond ``horizon``)."""
    if view.threshold_m > horizon:
        raise BeyondHorizonError(
            f"threshold_m {view.threshold_m} is beyond the search horizon {horizon:g} m"
        )
    if view.statistic == "median_distance":
        return _weighted_medians(
            members,
            values,
            weights,
            multipliers,
            multiplier_key=multiplier_attribute_key,
            horizon=horizon,
        )
    return dict(
        grouped_population_weighted_mean(
            members,
            values,
            weights,
            multipliers,
            multiplier_attribute_key=multiplier_attribute_key,
            keep_null_weights=keep_null_weights,
        )
    )


def _weighted_medians(
    members: Mapping[FeatureId, Sequence[FeatureId]],
    distances: Mapping[FeatureId, float | None],
    weights: Mapping[FeatureId, float | None],
    multipliers: Mapping[FeatureId, float | None] | None,
    *,
    multiplier_key: str,
    horizon: float,
) -> dict[FeatureId, float | None]:
    """The smallest distance within which half of each group's weight lives, by the
    weight rules of ``grouped_population_weighted_mean``; an out-of-reach cell is at
    infinity. A group with no weight has no entry."""
    medians: dict[FeatureId, float | None] = {}
    for group_id, children in members.items():
        context = f"population-weighted median of group {group_id!r}"
        cells: list[tuple[float, float]] = []
        for child in children:
            if child not in distances:
                continue
            weight = validated_population_weight(
                weights.get(child), feature_id=child, context=context
            )
            if multipliers is not None:
                weight *= validated_multiplier(
                    multipliers.get(child),
                    feature_id=child,
                    attribute_key=multiplier_key,
                    context=context,
                )
            d = distances[child]
            cells.append((math.inf if d is None or not math.isfinite(d) else d, weight))
        total = math.fsum(w for _, w in cells)
        if total <= 0:
            continue
        cells.sort()
        median = next(
            d
            for (d, _), running in zip(
                cells, accumulate(w for _, w in cells), strict=True
            )
            if running >= total / 2
        )
        medians[group_id] = None if median > horizon else median
    return medians


def _as_stored(
    view: AccessView, slug: str, figures: Mapping[FeatureId, float | None]
) -> dict[FeatureId, float | None]:
    """``figures`` as the result writer stores ``slug``'s: a share overshooting its
    declared bound by float noise (all 100 → 100.00000000000001) snapped onto it
    (``snap_to_bounds``). A median is a distance, not that figure: left alone."""
    valued = {fid: v for fid, v in figures.items() if v is not None}
    if view.statistic != "share_within" or not valued:
        return dict(figures)
    spec = indicator_registry.get_spec(slug)
    snapped = snap_to_bounds(
        _array(list(valued.values())), spec.valid_min, spec.valid_max
    )
    # A group without a figure stays None, never NaN.
    return {**figures, **dict(zip(valued, snapped.tolist(), strict=True))}


def _current(
    backend: Any, network_mode: str | None
) -> dict[str, IndicatorResultSetRow]:
    sets: dict[str, IndicatorResultSetRow] = (
        backend.indicator_result.current_succeeded_sets_by_slug(
            network_mode=network_mode
        )
    )
    return sets


def _published(
    sets: Mapping[str, IndicatorResultSetRow], slug: str
) -> IndicatorResultSetRow:
    """``slug``'s published set; its absence is a precondition (the analysis has not
    computed it), never an unknown resource: callers validate the key first."""
    if slug not in sets:
        raise PreconditionFailedError(
            f"no published {slug!r}: run the analysis",
            context={"indicator_slug": slug},
        )
    return sets[slug]


def methodology_of(result_set: IndicatorResultSetRow) -> MethodologyPolicy:
    """The methodology ``result_set`` was computed under, from its
    ``parameters_json["methodology"]`` (absent for the default)."""
    return resolve_methodology(
        result_set.parameters_json.get("methodology", DEFAULT_METHODOLOGY)
    )


def _source_keys(key: str, sets: Mapping[str, IndicatorResultSetRow]) -> list[str]:
    """The destinations ``key``'s score is the better of: itself, or for ``pt_any``
    its sources that were computed."""
    if key != "pt_any":
        return [key]
    return [
        source
        for source in _PT_SOURCES
        if source == _PT_SOURCES[0] or distance_slug(source) in sets
    ]


def read_point_cells(project_backend: Any) -> PointCells:
    """The sample points and the square each falls in, as the grid score assigns
    them: reprojected from the network's CRS, where they are stored, and placed by
    ``_covering_cell_index`` among the squares in the order the grid score reads
    them."""
    import numpy as np
    import shapely

    features = project_backend.feature
    points = features.list_current_point_features(feature_type_slug="sample_point")
    cells = [
        cell
        for cell in features.list_current_spatial_features(
            feature_type_slug="grid_cell"
        )
        if cell.type_slug == "grid_cell"
    ]
    crs = network_crs(
        {"network": features.list_current_features(feature_type_slug="network")}
    )
    ids = [str(fid) for fid in points.ids]
    if crs is None or not ids or not cells:
        return PointCells(ids, [], np.full(len(ids), -1, dtype=np.int64))
    covering = _covering_cell_index(
        reproject_many(
            shapely.points(points.x, points.y), src_crs=crs, dst_crs=_CURATED_CRS
        ),
        shapely.from_wkb([bytes.fromhex(c.geometry_wkb_hex) for c in cells]),
    )
    return PointCells(ids, [cell.id for cell in cells], covering)


def read_point_distances(per_point: Path, slug: str, ids: Sequence[str]) -> Any:
    """``slug``'s per-point values in the published per-point file, aligned with
    ``ids`` (NaN where it has none)."""
    import numpy as np
    import pyarrow.parquet as pq

    if slug not in pq.read_schema(per_point).names:
        raise PreconditionFailedError(
            f"the published per-point results hold no {slug!r}: run the analysis",
            context={"indicator_slug": slug},
        )
    table = pq.read_table(per_point, columns=["feature_id", slug])
    values = dict(
        zip(table["feature_id"].to_pylist(), table[slug].to_pylist(), strict=True)
    )
    return np.array([values.get(i) for i in ids], dtype=np.float64)


def _measure(
    backend: Any,
    sets: Mapping[str, IndicatorResultSetRow],
    key: str,
    per_point: Path,
    input_cache: RunScopedInputCache | None,
) -> tuple[list[Source], list[Any], PointCells, float]:
    """``key``'s sources, their per-point distances, the points' squares and its
    search horizon (the farther of its sources'). A source's parameters are the
    ones its published figure scored with: the grid score's, or for ``pt_any``
    each source's sample-point score's."""

    def cached(memo: tuple[Any, ...], load: Any) -> Any:
        return load() if input_cache is None else input_cache.get_or_load(memo, load)

    point_cells: PointCells = cached(
        ("access_view_point_cells", str(per_point)),
        partial(read_point_cells, backend),
    )
    sources, distances = [], []
    for source_key in _source_keys(key, sets):
        slug = distance_slug(source_key)
        scored = grid_access_slug(key) if key != "pt_any" else score_slug(source_key)
        params = _published(sets, scored).parameters_json
        sources.append(
            Source(
                params=AccessScoreParams(
                    scoring=params["scoring"],
                    threshold_m=params["threshold_m"],
                    slope=params["slope"],
                ),
                horizon=_horizon(_published(sets, slug)),
            )
        )
        distances.append(
            cached(
                ("access_view_point_distances", str(per_point), slug),
                partial(read_point_distances, per_point, slug, point_cells.ids),
            )
        )
    return sources, distances, point_cells, max(s.horizon for s in sources)


def _horizon(distance_set: IndicatorResultSetRow) -> float:
    return float(distance_set.parameters_json["accessibility_distance_m"])


def search_horizon(
    project_backend: Any, key: str, *, network_mode: str | None
) -> float:
    """``key``'s search horizon (the farther of its sources'): the largest threshold
    a view can ask for, and the walking leg's cap under ``legacy_v4_16``."""
    sets = _current(project_backend, network_mode)
    return max(
        _horizon(_published(sets, distance_slug(source)))
        for source in _source_keys(key, sets)
    )


def _cell_values(
    backend: Any,
    sets: Mapping[str, IndicatorResultSetRow],
    key: str,
    view: AccessView,
    policy: MethodologyPolicy,
    per_point: Path,
    published: bool,
    input_cache: RunScopedInputCache | None,
) -> tuple[dict[FeatureId, float | None], float]:
    """``cell_values`` of ``key`` under ``view`` over the squares the methodology
    analyses (the worker's ``grid_cell_min_inside`` rule, by its own helper), and
    its search horizon."""
    sources, distances, point_cells, horizon = _measure(
        backend, sets, key, per_point, input_cache
    )
    values = cell_values(
        view,
        sources,
        distances,
        point_cells,
        published=published,
        absent_category_score=policy.absent_category_score,
    )
    min_inside = policy.grid_cell_min_inside
    if min_inside is not None:

        def load() -> frozenset[str]:
            return analysed_cell_ids(backend, min_inside=min_inside, scenario_id=None)

        analysed = (
            load()
            if input_cache is None
            else input_cache.get_or_load(
                ("access_view_analysed_cells", str(per_point), min_inside), load
            )
        )
        values = {fid: v for fid, v in values.items() if str(fid) in analysed}
    return values, horizon


def published_view(
    project_backend: Any, key: str, *, network_mode: str | None
) -> AccessView:
    """The view the published ``pop_pct_access_500m_<key>_score`` is: its grid score's
    stored parameters, whatever the project overrode (for ``pt_any``,
    OpenStreetMap's). Read it with ``published=True``, so each source keeps its own."""
    sets = _current(project_backend, network_mode)
    params = _published(
        sets, grid_access_slug(_source_keys(key, sets)[0])
    ).parameters_json
    soft = params["scoring"] == "soft_threshold"
    return AccessView(
        threshold_m=params["threshold_m"],
        scoring=params["scoring"],
        slope=params["slope"] if soft else None,
        statistic="share_within",
    )


def region_view(
    project_backend: Any,
    key: str,
    view: AccessView,
    *,
    network_mode: str | None,
    per_point: Path,
    published: bool = False,
    input_cache: RunScopedInputCache | None = None,
) -> dict[FeatureId, float | None]:
    """``view`` of ``key`` per region, weighted as ``pop_pct_access_500m_<key>_score``
    (``published``: see ``cell_values``), from the published per-point file
    ``per_point``. ``input_cache`` keeps the canonical reads (points and their
    squares, distances, members, people, shares) for the next view while the data
    stays the same."""
    sets = _current(project_backend, network_mode)
    slug = access_share_slug(key)
    policy = methodology_of(_published(sets, slug))
    values, horizon = _cell_values(
        project_backend, sets, key, view, policy, per_point, published, input_cache
    )
    spec = indicator_registry.get_spec(slug)
    alias = next(
        alias
        for alias, given in spec.inputs.items()
        if isinstance(given, IndicatorResultInput)
        and given.aggregation == "weighted_mean"
    )
    weighting = InputResolver(
        project_backend, indicator_registry, input_cache=input_cache
    ).population_weighting(
        spec, alias, child_type_slug="grid_cell", scenario_id=None, policy=policy
    )
    return _as_stored(
        view,
        slug,
        aggregate_view(
            weighting.members,
            values,
            weighting.weights,
            weighting.multipliers,
            view=view,
            horizon=horizon,
            multiplier_attribute_key=weighting.multiplier_key or "",
            keep_null_weights=weighting.keep_null_weights,
        ),
    )


def area_view(
    project_backend: Any,
    key: str,
    area_file_id: str,
    view: AccessView,
    *,
    network_mode: str | None,
    per_point: Path,
    published: bool = False,
    input_cache: RunScopedInputCache | None = None,
) -> dict[FeatureId, float | None]:
    """``view`` of ``key`` per custom area of the file ``area_file_id`` (the areas'
    source id), each area by its own cell shares, weighted as
    ``area_pop_pct_access_500m_<key>_score`` (``published``: see ``cell_values``;
    ``input_cache``: see ``region_view``, here the areas' cell shares)."""
    sets = _current(project_backend, network_mode)
    slug = area_slug(access_share_slug(key))
    policy = methodology_of(_published(sets, slug))
    rules = area_weighting_rules(policy)
    features = project_backend.feature

    def read_shares() -> dict[Any, dict[Any, float]]:
        areas = [
            area
            for area in features.list_current_features(feature_type_slug="custom_area")
            if str(area.source_id) == area_file_id
        ]
        if not areas:
            raise NotFoundError(f"no custom-area file {area_file_id!r}")
        if not rules.planar:  # the stored shares, kept for the current squares
            ids = features.list_current_feature_ids(feature_type_slug="grid_cell")
            return rules.cell_shares(areas, [_Square(i) for i in ids], ())
        return rules.cell_shares(
            areas,
            features.list_current_spatial_features(feature_type_slug="grid_cell"),
            features.list_current_spatial_features(feature_type_slug="network"),
        )

    memo_key = ("access_view_area_shares", area_file_id, rules)
    shares = (
        read_shares()
        if input_cache is None
        else input_cache.get_or_load(memo_key, read_shares)
    )
    values, horizon = _cell_values(
        project_backend, sets, key, view, policy, per_point, published, input_cache
    )
    return _as_stored(
        view,
        slug,
        area_weighted_means(
            shares,
            values,
            grid_values(project_backend, "population_total", include_nulls=True),
            keep_null_weights=rules.keep_null_weights,
            aggregate=partial(aggregate_view, view=view, horizon=horizon),
        ),
    )


__all__ = [
    "AccessView",
    "BeyondHorizonError",
    "PointCells",
    "Source",
    "aggregate_view",
    "area_view",
    "cell_values",
    "methodology_of",
    "published_view",
    "read_point_cells",
    "read_point_distances",
    "region_view",
    "search_horizon",
]
