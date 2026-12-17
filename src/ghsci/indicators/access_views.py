"""Access views: a threshold, a scoring and a statistic chosen when the reader asks.

The measurement is stored (``grid_distance_<key>_m``, the walking distance from each
cell's representative street point); a view reads it at the reader's threshold and
aggregates it to the city or to a custom-area file on request, never stored as an
indicator. It calls the functions the published figures are made by: ``score_array``
scores each cell as ``pct_access_500m_<key>_score`` does (``element_wise_max`` takes
the better source of ``pt_any``, as its kernel does), the city mean is
``grouped_population_weighted_mean`` over the resolver's members, people, shares and
null rule (``InputResolver.population_weighting``), and the area means are the area
kernel's own (``area_weighting_rules``, ``area_weighted_means``). So the published view,
its parameters read from the published result sets' ``parameters_json``, is the stored
figure, under any override.

A cell no destination is in reach of has no distance and a published score of 0: the
share counts its people as without access. The median of a group whose middle person
is beyond the search horizon is ``None`` ("> horizon"): a reached distance can exceed
the horizon by the origin's leg, so that is decided by the horizon, not by the null.

Views need the published grid value to be the representative point's score
(``views_available``): under a methodology that scores the grid from sample points, or
from every origin, or caps the snap, the distance and the city share differ in support.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import accumulate
from typing import Any, Literal, NamedTuple, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators._result_writer import snap_to_bounds
from ghsci.indicators._weights import validated_multiplier, validated_population_weight
from ghsci.indicators.builtins._kernels import (
    element_wise_max,
    grouped_population_weighted_mean,
)
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins.access_scores import score_array
from ghsci.indicators.builtins.custom_areas import (
    area_slug,
    area_weighted_means,
    area_weighting_rules,
)
from ghsci.indicators.builtins.destinations import (
    access_share_slug,
    grid_access_slug,
    grid_distance_slug,
)
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.methodology import (
    DEFAULT_METHODOLOGY,
    MethodologyPolicy,
    resolve_methodology,
)
from ghsci.indicators.metrics import mixed_support
from ghsci.indicators.registry import indicator_registry
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.grid_layers import result_set_values
from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.indicator_result import IndicatorResultSetRow
from ghsci.storage.scenario_overlay import grid_values

VIEWS_UNAVAILABLE_KEY = "access.views_unavailable"
"""The reason's key in the API's catalogues (``src/ghsci/i18n/app``)."""
VIEWS_UNAVAILABLE_REASON = (
    "This project's method scores each map square from more than its one "
    "representative point, so the walking distance cannot be re-read at another "
    "threshold."
)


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
    """One destination's walking distance per cell, as published."""

    distances: Mapping[FeatureId, float | None]
    params: AccessScoreParams
    """Its grid score's stored scoring parameters."""
    horizon: float


def views_available(methodology: MethodologyPolicy) -> tuple[bool, str | None]:
    """Whether views can be read under ``methodology``, and why not. The same rule
    as the card's mixed-support note (``metrics.mixed_support``)."""
    if mixed_support(methodology):
        return False, VIEWS_UNAVAILABLE_REASON
    return True, None


def cell_values(
    view: AccessView,
    sources: Sequence[Source],
    nearest: Mapping[FeatureId, float | None],
    *,
    published: bool = False,
) -> dict[FeatureId, float | None]:
    """Each cell's value under ``view``: its score 0-100 for ``share_within``, the
    better of ``sources`` as ``grid_access_pt_any`` takes it; its ``nearest`` distance
    for ``median_distance``.

    ``published``: each source at its own stored parameters, the published method
    (differs from ``view`` only for ``pt_any`` whose GTFS score has its own). Else all
    at the view's, where the better score is the nearest one's. Never the client's to
    set: the caller decides it (``published_view``)."""
    if view.statistic == "median_distance":
        return dict(nearest)
    scored: dict[str, Any] = {}
    for position, source in enumerate(sources):
        if not source.distances:  # absent, as the kernel leaves it out
            continue
        params = source.params if published else view.score_params()
        d = list(source.distances.values())  # None -> NaN -> 0
        scores = 100.0 * score_array(_array(d), params)
        scored[str(position)] = dict(
            zip(source.distances, scores.tolist(), strict=True)
        )
    if len(scored) <= 1:
        return dict(next(iter(scored.values()), {}))
    best = element_wise_max(scored)
    return dict(zip(best.feature_ids, best.values, strict=True))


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


def _policy(result_set: IndicatorResultSetRow) -> MethodologyPolicy:
    """``methodology_of(result_set)``, refused when views do not apply to it."""
    policy = methodology_of(result_set)
    available, reason = views_available(policy)
    if not available:
        raise PreconditionFailedError(reason or VIEWS_UNAVAILABLE_REASON)
    return policy


def _source_keys(key: str, sets: Mapping[str, IndicatorResultSetRow]) -> list[str]:
    """The destinations ``key``'s score is the better of: itself, or for ``pt_any``
    its sources that were computed."""
    if key != "pt_any":
        return [key]
    return [
        source
        for source in _PT_SOURCES
        if source == _PT_SOURCES[0] or grid_distance_slug(source) in sets
    ]


def _measure(
    backend: Any, sets: Mapping[str, IndicatorResultSetRow], key: str
) -> tuple[list[Source], dict[FeatureId, float | None], float]:
    """``key``'s sources, its nearest distance per cell (``pt_any``'s is stored as
    the nearer of its sources') and its search horizon (the farther of its
    sources')."""
    sources = []
    for source_key in _source_keys(key, sets):
        distance_set = _published(sets, grid_distance_slug(source_key))
        params = _published(sets, grid_access_slug(source_key)).parameters_json
        sources.append(
            Source(
                distances=result_set_values(backend, distance_set, include_nulls=True),
                params=AccessScoreParams(
                    scoring=params["scoring"],
                    threshold_m=params["threshold_m"],
                    slope=params["slope"],
                ),
                horizon=_horizon(distance_set),
            )
        )
    nearest = (
        sources[0].distances
        if key != "pt_any"
        else result_set_values(
            backend, _published(sets, grid_distance_slug(key)), include_nulls=True
        )
    )
    return sources, dict(nearest), max(source.horizon for source in sources)


def _horizon(distance_set: IndicatorResultSetRow) -> float:
    return float(distance_set.parameters_json["accessibility_distance_m"])


def search_horizon(
    project_backend: Any, key: str, *, network_mode: str | None
) -> float:
    """``key``'s search horizon (the farther of its sources'): the largest threshold
    a view can ask for."""
    sets = _current(project_backend, network_mode)
    return max(
        _horizon(_published(sets, grid_distance_slug(source)))
        for source in _source_keys(key, sets)
    )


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
    published: bool = False,
    input_cache: RunScopedInputCache | None = None,
) -> dict[FeatureId, float | None]:
    """``view`` of ``key`` per region, weighted as ``pop_pct_access_500m_<key>_score``
    (``published``: see ``cell_values``). ``input_cache`` keeps the canonical reads
    (members, people, shares) for the next view while the data stays the same."""
    sets = _current(project_backend, network_mode)
    slug = access_share_slug(key)
    policy = _policy(_published(sets, slug))
    sources, nearest, horizon = _measure(project_backend, sets, key)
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
            cell_values(view, sources, nearest, published=published),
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
    published: bool = False,
    input_cache: RunScopedInputCache | None = None,
) -> dict[FeatureId, float | None]:
    """``view`` of ``key`` per custom area of the file ``area_file_id`` (the areas'
    source id), each area by its own cell shares, weighted as
    ``area_pop_pct_access_500m_<key>_score`` (``published``: see ``cell_values``;
    ``input_cache``: see ``region_view``, here the areas' cell shares)."""
    sets = _current(project_backend, network_mode)
    slug = area_slug(access_share_slug(key))
    rules = area_weighting_rules(_policy(_published(sets, slug)))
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
    sources, nearest, horizon = _measure(project_backend, sets, key)
    return _as_stored(
        view,
        slug,
        area_weighted_means(
            shares,
            cell_values(view, sources, nearest, published=published),
            grid_values(project_backend, "population_total", include_nulls=True),
            keep_null_weights=rules.keep_null_weights,
            aggregate=partial(aggregate_view, view=view, horizon=horizon),
        ),
    )


__all__ = [
    "VIEWS_UNAVAILABLE_KEY",
    "VIEWS_UNAVAILABLE_REASON",
    "AccessView",
    "BeyondHorizonError",
    "Source",
    "aggregate_view",
    "area_view",
    "cell_values",
    "methodology_of",
    "published_view",
    "region_view",
    "search_horizon",
    "views_available",
]
