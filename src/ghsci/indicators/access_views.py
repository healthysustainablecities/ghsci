"""Access views: a threshold, a scoring and a statistic chosen when the reader asks.

The measurement is stored per sample point (``sp_distance_<key>_m``, in the published
generation snapshot's per-point file, where the run writes its sample-grain values);
a view scores it at the reader's threshold, averages it per square and aggregates it
to the city or to a custom-area file on request, never stored as an indicator. It
calls the functions the published figures are made by: ``score_array`` scores each
point as ``sp_access_<key>_score`` does, a square is the mean of its points' scores
times 100 as ``pct_access_500m_<key>_score`` takes it (``cell_means``, each point in
the square its stored containment edge names: the file's ``grid_id``), ``pt_any``
takes each point's better source before averaging as its kernel does, the city mean is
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
from dataclasses import dataclass, replace
from functools import partial
from itertools import accumulate
from pathlib import Path
from typing import Any, Literal, NamedTuple, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci.indicators._analysed_cells import analysed_cell_ids
from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators._result_writer import snap_to_bounds
from ghsci.indicators._weights import validated_multiplier, validated_population_weight
from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean
from ghsci.indicators.builtins._params import AccessScoreParams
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
from ghsci.indicators.builtins.grid_accessibility import cell_means
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.methodology import (
    DEFAULT_METHODOLOGY,
    MethodologyPolicy,
    resolve_methodology,
)
from ghsci.indicators.registry import indicator_registry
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


DAILY_NEEDS = "daily_needs"
DAILY_NEEDS_KEYS = ("fresh_food_market", "convenience")
"""The virtual key ``daily_needs``: per sample point the longest of the walks to
these two and to the nearest transport stop (``_PT_SOURCES``). It has no result sets
of its own; its methodology and scoring are the first's (``fresh_food_market``)."""


def daily_needs_distances(food: Any, convenience: Any, stops: Sequence[Any]) -> Any:
    """Per point the longest of the walks to food, convenience and the nearer of
    ``stops`` (one array per transport source present); NaN where any is."""
    import numpy as np

    stop = np.asarray(stops[0], dtype=np.float64)
    for other in stops[1:]:
        stop = np.fmin(stop, other)
    # np.max, not fmax: a point missing any one distance has no result.
    return np.max([food, convenience, stop], axis=0)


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
    """The squares the sample points fall in, by their stored containment edges."""

    cells: Sequence[FeatureId]
    covering: Any
    """Per point, its square's index in ``cells``, ``-1`` for a point in none."""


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
    for ``share_within`` the grid score's own ``cell_means`` of its points' scores;
    for ``median_distance`` its points' median nearest distance (``None`` where none
    is reached). ``point_distances`` are each source's distances, aligned with
    ``point_cells.covering`` (NaN: none in reach).

    Each point takes the better of ``sources`` before the mean, as
    ``sp_access_pt_any_score`` does. Under ``absent_category_score="nan"`` a source
    no point reaches is left out, as its all-null score column is; with none left,
    one source's squares have no value (``None``), and ``pt_any``'s no entry.

    ``published``: each source at its own stored parameters, the published method
    (differs from ``view`` only for ``pt_any`` whose GTFS score has its own). Else all
    at the view's. Never the client's to set: the caller decides it
    (``published_view``)."""
    import numpy as np

    covering, cells = point_cells.covering, point_cells.cells
    inside = covering >= 0
    if view.statistic == "median_distance":
        nearest = _nearest(point_distances, len(covering))
        return {
            cells[p]: m if math.isfinite(m) else None
            for p, m in _medians(nearest[inside], covering[inside], len(cells)).items()
        }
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
    if best is None and len(sources) > 1:
        return {}
    means, _ = cell_means(
        np.zeros(len(covering)) if best is None else best,
        covering,
        len(cells),
        absent=best is None,
    )
    return {cells[p]: value for p, value in means.items()}


def _nearest(point_distances: Sequence[Any], n: int) -> Any:
    """Each point's nearest distance over the sources; ``inf`` where none is in
    reach (NaN). The one place that says what counts as a result."""
    import numpy as np

    nearest = np.full(n, np.inf)
    for d in point_distances:
        nearest = np.fmin(nearest, np.where(np.isfinite(d), d, np.inf))
    return nearest


def _medians(values: Any, group: Any, n: int) -> dict[int, float]:
    """The median of ``values`` in each of the ``n`` groups that has one, by group;
    ``group`` is each value's (``inf`` counts as the farthest)."""
    import numpy as np

    ordered = values[np.lexsort((values, group))]
    counts = np.bincount(group, minlength=n)
    held = np.flatnonzero(counts)
    size = counts[held]
    first = np.cumsum(size) - size
    middle = (ordered[first + (size - 1) // 2] + ordered[first + size // 2]) / 2
    return dict(zip(held.tolist(), middle.tolist(), strict=True))


def raster_cell_values(
    kind: Literal["distance", "no_result"],
    point_distances: Sequence[Any],
    point_cells: PointCells,
) -> dict[FeatureId, float | None]:
    """The squares' values for the Overview's rasters, over the squares holding a
    sample point. ``distance``: the median of the points' nearest distances that
    reached one (a square with none has no value). ``no_result``: ``1.0`` where no
    point reached one. NaN is the only "no result": the search horizon leaves a
    point's distance NaN, as ``cell_values`` reads it."""
    import numpy as np

    covering, cells = point_cells.covering, point_cells.cells
    nearest = _nearest(point_distances, len(covering))
    inside = covering >= 0
    found = inside & np.isfinite(nearest)
    if kind == "no_result":
        lacking = np.setdiff1d(covering[inside], covering[found])
        return {cells[p]: 1.0 for p in lacking.tolist()}
    medians = _medians(nearest[found], covering[found], len(cells))
    return {cells[p]: m for p, m in medians.items()}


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
    if key not in ("pt_any", DAILY_NEEDS):
        return [key]
    transport = [
        source
        for source in _PT_SOURCES
        if source == _PT_SOURCES[0] or distance_slug(source) in sets
    ]
    return transport if key == "pt_any" else [*DAILY_NEEDS_KEYS, *transport]


def scored_key(key: str) -> str:
    """The key whose published scoring and methodology ``key`` borrows."""
    return DAILY_NEEDS_KEYS[0] if key == DAILY_NEEDS else key


def read_points(
    per_point: Path, result_sets: Mapping[str, IndicatorResultSetRow]
) -> tuple[PointCells, list[Any]]:
    """The sample points' squares (the file's ``grid_id``: their stored containment
    edges) and, per slug of ``result_sets``, their values (NaN where none), from the
    published per-point file. 409 unless the file holds each slug for that very
    result set: an analysis run rewrites the file in place."""
    import numpy as np
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    held = pq.read_schema(per_point).metadata or {}
    for slug, result_set in result_sets.items():
        if held.get(slug.encode()) != str(result_set.id).encode():
            raise PreconditionFailedError(
                f"the published per-point results do not hold the current {slug!r}: "
                "run the analysis",
                context={"indicator_slug": slug},
            )
    table = pq.read_table(per_point, columns=["grid_id", *result_sets])
    squares = pc.dictionary_encode(table["grid_id"]).combine_chunks()
    covering = pc.fill_null(squares.indices, -1).to_numpy().astype(np.int64)
    cells = [FeatureId(UUID(c)) for c in squares.dictionary.to_pylist()]
    values = [
        pc.fill_null(table[slug].cast("float64"), math.nan).to_numpy()
        for slug in result_sets
    ]
    return PointCells(cells, covering), values


def _measure(
    sets: Mapping[str, IndicatorResultSetRow],
    key: str,
    per_point: Path,
    input_cache: RunScopedInputCache | None,
) -> tuple[list[Source], list[Any], PointCells, float]:
    """``key``'s sources, their per-point distances, the points' squares and its
    search horizon (``_combined_horizon``). A source's parameters are the
    ones its published figure scored with: the grid score's, or for ``pt_any``
    each source's sample-point score's."""
    sources = []
    distance_sets = {}
    horizons: list[float] = []
    for source_key in _source_keys(key, sets):
        slug = distance_slug(source_key)
        if key == DAILY_NEEDS and source_key != DAILY_NEEDS_KEYS[0]:
            distance_sets[slug] = _published(sets, slug)
            horizons.append(horizon_of(distance_sets[slug]))
            continue
        scored = (
            score_slug(source_key)
            if key == "pt_any"
            else grid_access_slug(scored_key(key))
        )
        params = _published(sets, scored).parameters_json
        distance_sets[slug] = _published(sets, slug)
        sources.append(
            Source(
                params=AccessScoreParams(
                    scoring=params["scoring"],
                    threshold_m=params["threshold_m"],
                    slope=params["slope"],
                ),
                horizon=horizon_of(distance_sets[slug]),
            )
        )
        horizons.append(sources[-1].horizon)
    load = partial(read_points, per_point, distance_sets)
    memo = (
        "access_view_points",
        str(per_point),
        tuple((slug, str(rs.id)) for slug, rs in distance_sets.items()),
    )
    point_cells, distances = (
        load() if input_cache is None else input_cache.get_or_load(memo, load)
    )
    if key == DAILY_NEEDS:  # one combined source, scored as the food walk is
        food, convenience, *stops = distances
        distances = [daily_needs_distances(food, convenience, stops)]
        # A longest-of is known only as far as its shortest search reaches.
        sources = [replace(sources[0], horizon=min(horizons))]
    return sources, distances, point_cells, _combined_horizon(key, horizons)


def _combined_horizon(key: str, horizons: Sequence[float]) -> float:
    """The farther of ``pt_any``'s sources' (a better-of), but the shortest of
    ``daily_needs``' (a longest-of: beyond it one walk is unknown)."""
    return min(horizons) if key == DAILY_NEEDS else max(horizons)


def horizon_of(distance_set: IndicatorResultSetRow) -> float:
    """How far (metres) the search behind a distance result set went."""
    return float(distance_set.parameters_json["accessibility_distance_m"])


def search_horizon(
    project_backend: Any, key: str, *, network_mode: str | None
) -> float:
    """``key``'s search horizon (``_combined_horizon``): the largest threshold
    a view can ask for, and the walking leg's cap under ``legacy_v4_16``."""
    sets = _current(project_backend, network_mode)
    return _combined_horizon(
        key,
        [
            horizon_of(_published(sets, distance_slug(source)))
            for source in _source_keys(key, sets)
        ],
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
    raster: Literal["distance", "no_result"] | None = None,
) -> tuple[dict[FeatureId, float | None], float]:
    """``cell_values`` of ``key`` under ``view`` over the squares the methodology
    analyses (the worker's ``grid_cell_min_inside`` rule, by its own helper), and
    its search horizon."""
    sources, distances, point_cells, horizon = _measure(
        sets, key, per_point, input_cache
    )
    values = (
        raster_cell_values(raster, distances, point_cells)
        if raster
        else cell_values(
            view,
            sources,
            distances,
            point_cells,
            published=published,
            absent_category_score=policy.absent_category_score,
        )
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


def distance_set_ids(
    project_backend: Any, key: str, *, network_mode: str | None
) -> list[str]:
    """The ids of the published distance result sets ``key``'s views are read from:
    what a view's figures stand on, as a cache key."""
    sets = _current(project_backend, network_mode)
    ids = [
        str(_published(sets, distance_slug(source)).id)
        for source in _source_keys(key, sets)
    ]
    return sorted(ids) if key == DAILY_NEEDS else ids


def square_values(
    project_backend: Any,
    key: str,
    view: AccessView,
    *,
    network_mode: str | None,
    per_point: Path,
    published: bool = False,
    input_cache: RunScopedInputCache | None = None,
    raster: Literal["distance", "no_result"] | None = None,
) -> dict[FeatureId, float | None]:
    """``view`` of ``key`` per square the methodology analyses (``cell_values``),
    as ``region_view`` reads them before aggregating; ``raster`` instead the
    Overview's distance or no-result squares (``raster_cell_values``)."""
    sets = _current(project_backend, network_mode)
    policy = methodology_of(_published(sets, access_share_slug(scored_key(key))))
    values, _ = _cell_values(
        project_backend,
        sets,
        key,
        view,
        policy,
        per_point,
        published,
        input_cache,
        raster,
    )
    return values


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


class WalkRule(BaseModel):
    """What a published access share counts as access."""

    model_config = ConfigDict(frozen=True)

    distances_m: list[int]
    """The walking distances scored at, shortest first: more than one where the
    metric's sources were given different ones."""
    gradual: bool
    """The share averages a gradual score (one half at that distance), not a count
    of residents."""


def published_walk_rules(
    sets: Mapping[str, IndicatorResultSetRow],
) -> dict[str, WalkRule]:
    """Per published ``pop_pct_access_500m_<key>_score`` of ``sets``, the walk it was
    scored with (its sources' stored parameters), whatever the project overrode. A
    share whose scores are not published has none."""
    prefix, suffix = access_share_slug("|").split("|")
    rules = {}
    for slug in sets:
        if not (slug.startswith(prefix) and slug.endswith(suffix)):
            continue
        key = slug.removeprefix(prefix).removesuffix(suffix)
        scored = (
            [score_slug(source) for source in _source_keys(key, sets)]
            if key == "pt_any"
            else [grid_access_slug(key)]
        )
        if any(source not in sets for source in scored):
            continue
        params = [sets[source].parameters_json for source in scored]
        if any("threshold_m" not in given for given in params):
            continue
        rules[slug] = WalkRule(
            distances_m=sorted({given["threshold_m"] for given in params}),
            gradual=any(given.get("scoring") == "soft_threshold" for given in params),
        )
    return rules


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
    slug = access_share_slug(scored_key(key))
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
    slug = area_slug(access_share_slug(scored_key(key)))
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
    "DAILY_NEEDS_KEYS",
    "AccessView",
    "BeyondHorizonError",
    "PointCells",
    "Source",
    "WalkRule",
    "aggregate_view",
    "area_view",
    "cell_values",
    "daily_needs_distances",
    "distance_set_ids",
    "horizon_of",
    "methodology_of",
    "published_view",
    "published_walk_rules",
    "read_points",
    "region_view",
    "scored_key",
    "search_horizon",
    "square_values",
]
