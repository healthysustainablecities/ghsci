"""What two snapshots of a city say about change, and on which terms (ADR 0034).

The published figures of two dates differ for reasons that are not the city's: the
method, the software, the release of the population data, the study area. So the older
snapshot is computed again on the newer one's terms, and three figures are given:

- published, as the older snapshot holds it;
- revised, the older data on the newer terms;
- new.

Published to revised is *revision*; revised to new is *comparable change*. Where the
older data cannot be put on the newer terms the series is *broken*, and no change is
given.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

#: (area name, or None for the whole city; indicator)
CityValues = dict[tuple[str | None, str], float | None]

Broken = Literal["population", "vegetation", "heat"]
PopulationBasis = Literal["same_release", "newer_release", "break"]

#: The settings that are not the method: what a project is called and shows, and the
#: city and data it is of.
_NOT_METHOD = frozenset(
    {
        "codename",
        "country",
        "custom_areas",
        "default_source_crs",
        "description",
        "documentation",
        "name",
        "region",
        "reporting",
        "sources",
        "target_year",
    }
)
#: Two study areas whose difference is less than this share of the older are one.
_SAME_AREA = 1e-6


class SharedTerms(BaseModel):
    """What the two snapshots were put on to be compared."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    population: PopulationBasis
    """``same_release``: both read one release. ``newer_release``: the older year was
    taken from the newer's release. ``break``: that release has no such year, or
    nobody can tell the release of an uploaded file."""
    population_years: tuple[str | None, str | None]
    """The years the population figures compared describe, where the source says."""
    population_projected: bool
    """One of those years is a projection: the publisher says so, or it was still to
    come."""
    shared_area_pct: float
    """How much of the older study area both cover: what is compared."""
    settings: list[str]
    """The settings that differ. Both sides follow the newer snapshot's."""
    broken: list[Broken]
    """The data that could not be put on the same terms."""
    newer_recomputed: bool
    """The newer snapshot was computed again too, as its software or its study area
    is not the one compared on."""


class ChangeFigure(BaseModel):
    """One figure of the city, or of one of its areas, at both dates."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    area: str | None
    """The area's name; None for the whole city."""
    slug: str
    older_published: float | None
    older: float | None
    """The older data on the shared terms."""
    newer: float | None
    newer_published: float | None
    revision: float | None
    """``older`` less ``older_published``: the method and the release, not the city."""
    change: float | None
    """``newer`` less ``older``: on the same terms."""
    within_revision: bool
    """The change is smaller than the revision."""
    broken: Broken | None
    """Why there is no comparable change."""


@dataclass(frozen=True)
class SharedPopulation:
    basis: PopulationBasis
    years: tuple[str | None, str | None]
    projected: bool
    fetch: dict[str, Any] | None = None
    """What to download for the older snapshot, for ``newer_release``."""


def _inputs(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    entries = manifest["provenance"]["data_preparation"]["inputs"]
    return {entry["role"]: entry for entry in entries}


def _population_file(manifest: dict[str, Any]) -> str | None:
    return next(
        (
            file["sha256"]
            for file in manifest["files"]
            if file["path"].startswith(f"inputs/raster_grid/{file['sha256'][:8]}")
        ),
        None,
    )


def shared_population(older: dict[str, Any], newer: dict[str, Any]) -> SharedPopulation:
    """How the population figures of two snapshots are put on one release."""
    from ghsci.loaders.builtins._population_fetch import (
        PopulationFetchSpec,
        resolve_fetch_product,
    )

    then, now = (
        _inputs(manifest)["raster_grid"]["details"].get("population_source") or {}
        for manifest in (older, newer)
    )
    was, is_ = then.get("fetch") or {}, now.get("fetch") or {}

    def shared(
        basis: PopulationBasis,
        fetch: dict[str, Any] | None = None,
        before: Mapping[str, Any] = was,
    ) -> SharedPopulation:
        sides = ((before, older), (is_, newer))
        years = [str(side["year"]) if side.get("year") else None for side, _ in sides]
        projected = any(
            # Nor has anybody counted a year that was still to come.
            side.get("projection")
            or int(side.get("year") or 0) > int(manifest["results_at"][:4])
            for side, manifest in sides
        )
        return SharedPopulation(basis, (years[0], years[1]), projected, fetch)

    release = now.get("dataset_id")
    file = _population_file(newer)
    if (release and then.get("dataset_id") == release) or (
        file and _population_file(older) == file
    ):
        return shared("same_release")
    asked = newer["settings"]["resolved_sources"]["population"]["params"].get("fetch")
    if not asked:
        return shared("break")
    year = int(was.get("year") or older["settings"]["config"]["target_year"])
    # Snapshots saved when WorldPop had two versions name theirs. The release is
    # compared below, so one made with the version that is gone is a break.
    fetch = {k: v for k, v in asked.items() if k != "variant"} | {"year": year}
    product = resolve_fetch_product(PopulationFetchSpec.model_validate(fetch))
    # The nearest year it has will not do, nor another release under the same name.
    if product["year"] != year or product["dataset_id"] != release:
        return shared("break")
    return shared("newer_release", fetch, product)


def shared_region(older: Any, newer: Any) -> tuple[Any, float]:
    """The part of the older study area the newer one covers too, and its share of
    the older in percent; ``None`` when they do not overlap. The data of a snapshot
    reaches no further than its own study area."""
    import shapely

    from ghsci.roi._geometry import ground_area_km2

    whole = ground_area_km2(older)
    if ground_area_km2(older.symmetric_difference(newer)) <= _SAME_AREA * whole:
        return older, 100.0
    parts = [
        part
        for part in shapely.get_parts(older.intersection(newer))
        if part.geom_type == "Polygon"
    ]
    if not parts:
        return None, 0.0
    both = shapely.union_all(parts)
    return both, min(100.0, 100.0 * ground_area_km2(both) / whole)


def _method(config: dict[str, Any]) -> dict[str, Any]:
    method = {k: v for k, v in config.items() if k not in _NOT_METHOD}
    for section in ("green_space", "urban_heat"):  # the year is the data's
        method[section] = {**(method.get(section) or {}), "year": None}
    method["indicators"] = (method.get("indicators") or {}).get("overrides")
    method["region.buffer_m"] = config["region"]["buffer_m"]
    return method


def _grid(config: dict[str, Any]) -> tuple[Any, Any]:
    """The settings that lay the grid the kept heat layers are on: of the metric CRS
    its id alone, since accepting its distortion moves no cell."""
    return config.get("aggregation"), (config.get("metric_crs") or {}).get("id")


def changed_settings(older: dict[str, Any], newer: dict[str, Any]) -> list[str]:
    """The settings of the method that differ between two configurations."""
    then, now = _method(older), _method(newer)
    return sorted(k for k in then.keys() | now.keys() if then.get(k) != now.get(k))


def shared_terms(
    older: dict[str, Any],
    newer: dict[str, Any],
    *,
    population: SharedPopulation,
    area_pct: float,
    same_region: bool,
    newer_recomputed: bool,
) -> SharedTerms:
    """The terms, from the manifests of the two snapshots."""
    then, now = older["settings"]["config"], newer["settings"]["config"]
    settings = changed_settings(then, now)
    broken: list[Broken] = []
    if population.basis == "break":
        broken.append("population")
    was, is_ = _inputs(older), _inputs(newer)

    def method(role: str) -> tuple[Any, Any]:
        return tuple(side[role]["details"].get("method") for side in (was, is_))

    if {"ndvi_year"} <= was.keys() & is_.keys() and len(set(method("ndvi_year"))) > 1:
        broken.append("vegetation")
    # The heat layers were finished on their own grid, with their own population.
    if "urban_heat" in was.keys() & is_.keys() and (
        not same_region
        or population.basis != "same_release"
        or then["urban_heat"]["method"] != now["urban_heat"]["method"]
        or _grid(then) != _grid(now)
    ):
        broken.append("heat")
    return SharedTerms(
        population=population.basis,
        population_years=population.years,
        population_projected=population.projected,
        shared_area_pct=area_pct,
        settings=settings,
        broken=broken,
        newer_recomputed=newer_recomputed,
    )


_LOADER: dict[Broken, str] = {
    "population": "raster_grid",
    "vegetation": "ndvi_year",
    "heat": "urban_heat",
}


def broken_indicators(config: Any, broken: list[Broken]) -> dict[str, Broken]:
    """Why each indicator that reads broken data is broken, by slug. ``config`` is
    the newer snapshot's ``ProjectConfig``."""
    from ghsci.assets.graph import loader_node, project_graph

    graph = project_graph(config)
    reasons: dict[str, Broken] = {}
    for reason in broken:
        for node in graph.descendants([loader_node(_LOADER[reason])]):
            kind, _, slug = node.partition(":")
            if kind == "indicator":
                reasons.setdefault(slug, reason)
    return reasons


def city_values(files: Mapping[str, Path]) -> CityValues:
    """The figures of the whole city and of its areas in the result files of a run,
    by name (``ghsci.spatial.snapshots``)."""
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    from ghsci.spatial.snapshots import RESULTS_NAME

    scope = pq.read_table(files["scope.parquet"]).to_pylist()
    places: dict[str, str | None] = {
        row["feature_id"]: None for row in scope if row["type_slug"] == "region"
    }
    if (path := files.get("custom_area.parquet")) is not None:
        areas = pq.read_table(path, columns=["id", "name"]).to_pylist()
        names = [area["name"] for area in areas]
        # Two of one name could be taken for one another.
        places |= {a["id"]: a["name"] for a in areas if names.count(a["name"]) == 1}
    columns = ["feature_id", "indicator_slug", "value_numeric"]
    rows = pq.read_table(
        files[RESULTS_NAME],
        columns=columns,
        filters=pc.field("feature_id").isin(list(places)),
    ).to_pylist()
    return {
        (places[row["feature_id"]], row["indicator_slug"]): row["value_numeric"]
        for row in rows
    }


def comparison_figures(
    *,
    published: tuple[CityValues, CityValues],
    shared: tuple[CityValues, CityValues],
    broken: Mapping[str, Broken],
) -> list[ChangeFigure]:
    """Every figure either date has: as published, and on the shared terms."""
    then, now = published
    older, newer = shared
    keys = {
        key
        for values in (then, now, older, newer)
        for key, value in values.items()
        if value is not None
    }
    rows = []
    for area, slug in sorted(keys, key=lambda key: (key[0] or "", key[1])):
        reason = broken.get(slug)
        was = then.get((area, slug))
        before = None if reason else older.get((area, slug))
        after = newer.get((area, slug))
        if reason and after is None:
            after = now.get((area, slug))
        revision = _less(before, was)
        change = _less(after, before)
        rows.append(
            ChangeFigure(
                area=area,
                slug=slug,
                older_published=was,
                older=before,
                newer=after,
                newer_published=now.get((area, slug)),
                revision=revision,
                change=change,
                within_revision=change is not None
                and revision is not None
                and 0 < abs(change) < abs(revision),
                broken=reason,
            )
        )
    return rows


def _less(value: float | None, other: float | None) -> float | None:
    return None if value is None or other is None else value - other


__all__ = [
    "ChangeFigure",
    "CityValues",
    "SharedPopulation",
    "SharedTerms",
    "broken_indicators",
    "changed_settings",
    "city_values",
    "comparison_figures",
    "shared_population",
    "shared_region",
    "shared_terms",
]
