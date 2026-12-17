"""Access views: a threshold, a scoring and a statistic chosen when the reader asks.

The measurement is stored (``grid_distance_<key>_m``, the walking distance from each
cell's representative street point); a view reads it at the reader's threshold and
aggregates it to the city or to a custom-area file on request, never stored as an
indicator. It calls the functions the published figures are made by: ``score_array``
scores each cell as ``pct_access_500m_<key>_score`` does, and the city and area means
are ``grouped_population_weighted_mean`` over the resolver's members, people, shares
and null rule (``InputResolver.population_weighting``) and the custom-area shares
(``area_cell_shares``). So a view at the published parameters, read from the published
result set's ``parameters_json``, is the stored figure, under any override.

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
from itertools import accumulate
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators._weights import validated_multiplier, validated_population_weight
from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins._spatial_ops import network_crs
from ghsci.indicators.builtins.access_scores import score_array
from ghsci.indicators.builtins.custom_areas import area_cell_shares, area_slug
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

VIEWS_UNAVAILABLE_REASON = (
    "This project's method scores each map square from more than its one "
    "representative point, so the walking distance cannot be re-read at another "
    "threshold."
)

_AREA_SHARE = "custom_area_cell_share"
"""What the area share is called in a refused weight's message, as the area kernel
calls it."""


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


def views_available(methodology: MethodologyPolicy) -> tuple[bool, str | None]:
    """Whether views can be read under ``methodology``, and why not. The same rule
    as the card's mixed-support note (``metrics.mixed_support``)."""
    if mixed_support(methodology):
        return False, VIEWS_UNAVAILABLE_REASON
    return True, None


def aggregate_view(
    view: AccessView,
    distances: Mapping[FeatureId, float | None],
    members: Mapping[FeatureId, Sequence[FeatureId]],
    weights: Mapping[FeatureId, float | None],
    multipliers: Mapping[FeatureId, float | None] | None,
    *,
    multiplier_key: str,
    keep_null_weights: bool,
    horizon: float,
) -> dict[FeatureId, float | None]:
    """Each group's ``view`` of its cells' ``distances``: the population-weighted
    share within the threshold (0-100, as the published score), or the
    population-weighted median distance (``None`` beyond ``horizon``). A cell
    ``distances`` does not name takes no part; one it names ``None`` is out of reach."""
    if view.threshold_m > horizon:
        raise ValueError(
            f"threshold_m {view.threshold_m} is beyond the search horizon {horizon:g} m"
        )
    if view.statistic == "median_distance":
        return _weighted_medians(
            members,
            distances,
            weights,
            multipliers,
            multiplier_key=multiplier_key,
            horizon=horizon,
        )
    import numpy as np

    d = np.array(list(distances.values()), dtype=np.float64)  # None -> NaN -> 0
    scores = 100.0 * score_array(d, view.score_params())
    return dict(
        grouped_population_weighted_mean(
            members,
            dict(zip(distances, scores.tolist(), strict=True)),
            weights,
            multipliers,
            multiplier_attribute_key=multiplier_key,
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
    if slug not in sets:
        raise NotFoundError(f"no published result for {slug!r}")
    return sets[slug]


def _source_key(key: str) -> str:
    """The destination whose grid score and search ``key``'s parameters are:
    ``pt_any`` is the better of two sources, OpenStreetMap's always present."""
    return "pt_osm_any" if key == "pt_any" else key


def _policy(result_set: IndicatorResultSetRow) -> MethodologyPolicy:
    """The methodology ``result_set`` was computed under (``effective_params_json``
    names any but the default), refused when views do not apply to it."""
    policy = resolve_methodology(
        result_set.parameters_json.get("methodology", DEFAULT_METHODOLOGY)
    )
    available, reason = views_available(policy)
    if not available:
        raise PreconditionFailedError(reason or VIEWS_UNAVAILABLE_REASON)
    return policy


def _distances(
    backend: Any, sets: Mapping[str, IndicatorResultSetRow], key: str
) -> tuple[dict[FeatureId, float | None], float]:
    """Each cell's walking distance (``None`` out of reach) and the search horizon."""
    distance_set = _published(sets, grid_distance_slug(key))
    horizon = _published(sets, grid_distance_slug(_source_key(key))).parameters_json[
        "accessibility_distance_m"
    ]
    return result_set_values(backend, distance_set, include_nulls=True), float(horizon)


def published_view(
    project_backend: Any, key: str, *, network_mode: str | None
) -> AccessView:
    """The view the published ``pop_pct_access_500m_<key>_score`` is: its grid score's
    stored parameters, whatever the project overrode."""
    params = _published(
        _current(project_backend, network_mode), grid_access_slug(_source_key(key))
    ).parameters_json
    soft = params["scoring"] == "soft_threshold"
    return AccessView(
        threshold_m=params["threshold_m"],
        scoring=params["scoring"],
        slope=params["slope"] if soft else None,
        statistic="share_within",
    )


def region_view(
    project_backend: Any, key: str, view: AccessView, *, network_mode: str | None
) -> dict[FeatureId, float | None]:
    """``view`` of ``key`` per region, weighted as ``pop_pct_access_500m_<key>_score``."""
    sets = _current(project_backend, network_mode)
    slug = access_share_slug(key)
    policy = _policy(_published(sets, slug))
    distances, horizon = _distances(project_backend, sets, key)
    spec = indicator_registry.get_spec(slug)
    alias = next(
        alias
        for alias, given in spec.inputs.items()
        if isinstance(given, IndicatorResultInput)
        and given.aggregation == "weighted_mean"
    )
    weighting = InputResolver(project_backend, indicator_registry).population_weighting(
        spec, alias, child_type_slug="grid_cell", scenario_id=None, policy=policy
    )
    return aggregate_view(
        view,
        distances,
        weighting.members,
        weighting.weights,
        weighting.multipliers,
        multiplier_key=weighting.multiplier_key or "",
        keep_null_weights=weighting.keep_null_weights,
        horizon=horizon,
    )


def area_view(
    project_backend: Any,
    key: str,
    area_file_id: str,
    view: AccessView,
    *,
    network_mode: str | None,
) -> dict[FeatureId, float | None]:
    """``view`` of ``key`` per custom area of the file ``area_file_id`` (the areas'
    source id), each area by its own cell shares, weighted as
    ``area_pop_pct_access_500m_<key>_score``."""
    sets = _current(project_backend, network_mode)
    policy = _policy(_published(sets, area_slug(access_share_slug(key))))
    features = project_backend.feature
    areas = [
        area
        for area in features.list_current_features(feature_type_slug="custom_area")
        if str(area.source_id) == area_file_id
    ]
    if not areas:
        raise NotFoundError(f"no custom-area file {area_file_id!r}")
    distances, horizon = _distances(project_backend, sets, key)
    whole = policy.population_border_cells == "whole"
    shares = area_cell_shares(
        areas,
        features.list_current_spatial_features(feature_type_slug="grid_cell"),
        network_crs(
            {
                "network": features.list_current_spatial_features(
                    feature_type_slug="network"
                )
            }
        )
        if whole
        else None,
        basis="planar" if whole else "people",
        exact_bounds=policy.cell_bounds == "lattice",
    )
    people = grid_values(project_backend, "population_total", include_nulls=True)
    views: dict[FeatureId, float | None] = {}
    for area_id, area_shares in shares.items():
        views.update(
            aggregate_view(
                view,
                distances,
                {area_id: list(area_shares)},
                people,
                area_shares,
                multiplier_key=_AREA_SHARE,
                keep_null_weights=policy.regional_mean_missing_cells == "count_weight",
                horizon=horizon,
            )
        )
    return views


__all__ = [
    "VIEWS_UNAVAILABLE_REASON",
    "AccessView",
    "aggregate_view",
    "area_view",
    "published_view",
    "region_view",
    "views_available",
]
