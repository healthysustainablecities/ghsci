"""Tier 4 — a view at the published parameters is the published figure, exactly.

The tiled synthetic city of ``test_custom_areas_add_up`` (a pentagon whose border cells
straddle it, people shared by source pixel), with shops of every POI category, an area
file whose areas overlap (the 8 tiles, a union of three and a disc) and timetabled
stops (a stand-in for a GTFS feed), run under:

- ``published``: the GHSCI method at its defaults;
- ``soft_400``: every grid score overridden to a 400 m soft threshold but GTFS's, at a
  450 m binary one, so the view reads its parameters from the result sets instead of
  assuming 500 m binary, and ``pt_any`` takes the better of two sources each scored
  at its own;
- ``whole``: the GHSCI method with border cells counted whole and cells without a
  value kept in the denominator, so the view drops the multiplier as the rollup does;
- ``legacy_v4_16``: legacy's own method (its 10 % rule, and no value for a category
  no point reaches).

A sample point no destination is in reach of has a null distance and a score of 0:
the share counts it as no access, exactly like the rollup. The views read the
per-point distances from the run's generation snapshot.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import shapely

from ghsci.indicators import methodology as methodology_module
from ghsci.indicators.access_views import (
    AccessView,
    area_view,
    published_view,
    region_view,
)
from ghsci.indicators.builtins.custom_areas import area_slug
from ghsci.indicators.builtins.destinations import (
    ROUTED,
    access_share_slug,
    distance_slug,
    grid_access_slug,
    grid_distance_slug,
)
from tests._support.backends import CONTRACT_BACKENDS, open_backend
from tests._support.stub_chain import isolate_loaders
from tests.integration.test_custom_areas_add_up import (
    REGION,
    TILES,
    per_point_file,
    run_city,
)

pytestmark = [pytest.mark.integration, pytest.mark.pipeline]

TOLERANCE = 1e-9

KEYS = [d.key for d in ROUTED if not d.required_observation] + ["pt_any"]
"""Every routed destination the synthetic city can compute (no greenness imagery),
and ``pt_any``."""

GTFS = "pt_gtfs_any"

_RNG = np.random.default_rng(20261217)
STOPS = [
    (float(x), float(y))
    for x, y in _RNG.uniform(REGION.bounds[:2], REGION.bounds[2:], size=(40, 2))
    if REGION.contains(shapely.Point(x, y))
][:12]

CATEGORIES = tuple(d.criterion for d in ROUTED if d.predicate_kind == "category")

AREAS = [
    *TILES,
    shapely.union_all([TILES[0], TILES[1], TILES[4]]),
    REGION.centroid.buffer(0.004).intersection(REGION),
]
"""The tiles, plus two areas over them: a file whose areas overlap."""

SHORT = "bar"
"""Searched to 600 m only, so some cells reach no bar: a null distance, scored 0."""
HORIZON = {
    slug: {"accessibility_distance_m": 600.0}
    for slug in (grid_access_slug(SHORT), distance_slug(SHORT))
}
"""One search for the score and the per-point distance the views read."""
SOFT_400 = {
    grid_access_slug(key): {
        "threshold_m": 400,
        "scoring": "soft_threshold",
        **HORIZON.get(grid_access_slug(key), {}),
    }
    for key in KEYS
    if key != "pt_any"
} | {
    grid_access_slug(GTFS): {"threshold_m": 450, "scoring": "binary"},
    distance_slug(SHORT): HORIZON[distance_slug(SHORT)],
}


@dataclasses.dataclass(frozen=True)
class Run:
    variant: str
    project: Any
    current: dict[str, Any]
    network_mode: str
    per_point: Path


@pytest.fixture(
    scope="module",
    params=[
        (backend, variant)
        for backend in CONTRACT_BACKENDS
        for variant in ("published", "soft_400", "whole", "legacy_v4_16")
    ],
    ids=lambda param: "-".join(param),
)
def run(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Run]:
    backend_kind, variant = request.param
    tmp = tmp_path_factory.mktemp(f"views-{backend_kind}-{variant}")
    slugs = [
        slug
        for key in KEYS
        for slug in (
            access_share_slug(key),
            area_slug(access_share_slug(key)),
            grid_distance_slug(key),
            *([distance_slug(key)] if key != "pt_any" else []),
        )
    ]
    with (
        pytest.MonkeyPatch.context() as patch,
        isolate_loaders(),
        open_backend(backend_kind, tmp / "backend") as backend,
    ):
        if variant == "whole":
            # Border cells whole under the GHSCI method otherwise: pinned so the
            # view keeps dropping the share exactly as the rollup does.
            policies = methodology_module._POLICIES
            patch.setitem(
                policies,
                "legacy_v0",
                dataclasses.replace(
                    policies["legacy_v0"],
                    population_border_cells="whole",
                    regional_mean_missing_cells="count_weight",
                ),
            )
        project, current, network_mode = run_city(
            backend,
            tmp,
            "legacy_v4_16" if variant == "legacy_v4_16" else "legacy_v0",
            slugs=slugs,
            areas=AREAS,
            categories=CATEGORIES,
            indicator_overrides=SOFT_400 if variant == "soft_400" else HORIZON,
            stops=STOPS,
            snapshots=True,
        )
        yield Run(variant, project, current, network_mode, per_point_file(tmp))


def _stored(run: Run, slug: str) -> dict[Any, float]:
    return dict(run.project.indicator_result.list_values_for_set(run.current[slug].id))


def _max_error(view: dict[Any, float | None], stored: dict[Any, float | None]) -> float:
    assert set(view) == set(stored)
    assert {f for f, v in view.items() if v is None} == {
        f for f, v in stored.items() if v is None
    }
    return max(
        (
            abs(v - s)
            for f, v in view.items()
            if v is not None and (s := stored[f]) is not None
        ),
        default=0.0,
    )


def test_the_city_reaches_the_cases_exactness_is_about(run: Run) -> None:
    """Destinations in reach of some cells and not of others, overlapping areas, and
    the variant's rules really in force."""
    distances = run.project.grid_layers.result_values(
        run.current[grid_distance_slug(SHORT)], include_nulls=True
    )
    assert None in distances.values()
    assert any(d is not None and d <= 400 for d in distances.values())
    areas = run.project.feature.list_current_features(feature_type_slug="custom_area")
    assert len(areas) == len(AREAS)
    assert all((a.attributes_json or {}).get("file_overlaps") for a in areas)
    stops = run.project.grid_layers.result_values(
        run.current[grid_distance_slug(GTFS)], include_nulls=True
    )
    osm = run.project.grid_layers.result_values(
        run.current[grid_distance_slug("pt_osm_any")], include_nulls=True
    )
    assert any(d is not None for d in stops.values())
    assert stops != osm
    policy = methodology_module.resolve_methodology("legacy_v0")
    assert (policy.population_border_cells == "whole") == (run.variant == "whole")


@pytest.mark.parametrize("key", KEYS)
def test_the_published_view_is_the_published_figure(run: Run, key: str) -> None:
    view = published_view(run.project, key, network_mode=run.network_mode)
    if run.variant != "soft_400":
        expected = AccessView(
            threshold_m=500, scoring="binary", statistic="share_within"
        )
    elif key == GTFS:
        expected = AccessView(
            threshold_m=450, scoring="binary", statistic="share_within"
        )
    else:  # pt_any's are OpenStreetMap's; its GTFS score keeps its own
        expected = AccessView(
            threshold_m=400,
            scoring="soft_threshold",
            slope=5.0,
            statistic="share_within",
        )
    assert view == expected

    region = region_view(
        run.project,
        key,
        view,
        network_mode=run.network_mode,
        per_point=run.per_point,
        published=True,
    )
    assert _max_error(region, _stored(run, access_share_slug(key))) <= TOLERANCE

    [file_id] = {
        str(a.source_id)
        for a in run.project.feature.list_current_features(
            feature_type_slug="custom_area"
        )
    }
    areas = area_view(
        run.project,
        key,
        file_id,
        view,
        network_mode=run.network_mode,
        per_point=run.per_point,
        published=True,
    )
    stored = _stored(run, area_slug(access_share_slug(key)))
    # Every area has a figure, but for a category no point reaches under
    # legacy_v4_16's nan rule: then none has, in the view as in the store.
    assert len(stored) == (0 if _unreached(run, key) else len(AREAS))
    assert _max_error(areas, stored) <= TOLERANCE


def _unreached(run: Run, key: str) -> bool:
    """Whether ``key``'s squares have no value: a category no point reaches, under
    a methodology that leaves it so."""
    values = run.project.grid_layers.result_values(
        run.current[grid_access_slug(key)], include_nulls=True
    ).values()
    return run.variant == "legacy_v4_16" and all(v is None for v in values)
