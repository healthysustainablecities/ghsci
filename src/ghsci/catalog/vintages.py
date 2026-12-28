"""Which data a run read, and three dates of each input.

An input has a time it *describes*, a *release* it was published as, and a day it was
*retrieved*, and they are easily taken for one another: GHS-POP R2023A, retrieved in
2026, describes 2025, and projects it. Comparing two dates of a city needs all three.

Read from the record of the run (``workflow.provenance``) and from nothing else, so a
snapshot says the same years later, when the project's pins have moved on.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.loaders.pins import dataset_name
from ghsci.settings.gtfs_links import feed_source

#: The roles whose data comes from outside the project, in the order they are listed.
#: The others are worked out from these.
_ROLES = (
    "region",
    "custom_areas",
    "osm",
    "raster_grid",
    "gtfs",
    "ndvi_year",
    "heat_season",
    "landsat_hot_season",
    "s2_hot_season",
    "urban_heat",
)
#: Shapes the project's owner gave: their file is their source.
SHAPE_ROLES = frozenset({"region", "custom_areas"})


class InputVintage(BaseModel):
    """One input of a run, and its dates."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    role: str
    title: str
    attribution: str | None = None
    """The credit its publisher asks for."""
    licence: str | None = None
    """An SPDX identifier, the licence's address or the source's own words. None when
    the source states none."""
    describes: str | None = None
    """The time the data is about, in ISO 8601: a year, a day, or the first and
    the last of several (``2026-05-01/2026-08-31``). None when the source does not say."""
    projection: bool = False
    """The publisher projected that year; nobody measured it."""
    release: str | None = None
    """The publisher's name for this edition of the data."""
    retrieved_at: datetime | None = None
    """When this copy was fetched, or was first read when it was uploaded."""
    url: str | None = None
    """Where it was fetched from. Not given for a timetable, whose link may be
    private."""
    sha256: str | None = None
    """The SHA-256 of the file as fetched. None for what is read scene by scene."""
    scene_ids: list[str] = []


def _interval(first: str, end: str) -> str:
    """The days from ``first`` up to ``end``, which is not one of them."""
    return f"{first}/{date.fromisoformat(end) - timedelta(days=1)}"


def _texts(value: Any) -> set[str]:
    """The ids in a list of them, or in several lists by sensor."""
    lists = value.values() if isinstance(value, dict) else [value or []]
    return {str(item) for items in lists for item in items}


def _credit(dataset: dict[str, Any]) -> dict[str, Any]:
    """The credit and the licence in a dataset's metadata."""
    from ghsci.catalog.attribution import licence_of

    licence, stated, _ = licence_of(dataset.get("license"))
    return {
        "attribution": dataset.get("attribution"),
        "licence": licence if stated else None,
    }


def _heat_credit(name: str, method: Any) -> dict[str, Any]:
    """The credit of one dataset of urban heat, whose own names them all."""
    from ghsci.catalog.imagery_datasets import HEAT_DATASETS, HEAT_METHOD_DATASETS

    title = dataset_name("urban_heat", name)
    for key in HEAT_METHOD_DATASETS.get(method, ()):
        if (dataset := HEAT_DATASETS[key]).title == title:
            return _credit(
                {"attribution": dataset.attribution, "license": dataset.licence}
            )
    return {}


def timetables(settings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each timetable's metadata by its source part, as the GTFS loader names the
    parts."""
    named: dict[str, dict[str, Any]] = {}
    uploads = 0
    for feed in settings.get("gtfs") or []:
        fetch = feed["params"].get("fetch")
        if fetch:
            part = feed_source(fetch).part
        else:
            part, uploads = f"upload:{uploads}", uploads + 1
        named[part] = feed.get("metadata") or {}
    return named


def population_metadata(
    settings: dict[str, Any], details: dict[str, Any]
) -> dict[str, Any]:
    """What the settings say of the population raster a run read. Empty for an upload
    under a product's preset that was not proven to be that product: the preset's words
    are the product's, not the file's."""
    from ghsci.loaders.builtins._population_dataset_registry import (
        population_certification,
    )

    source = settings.get("population") or {}
    fetched = (details.get("population_source") or {}).get("fetch")
    if source.get("preset") and not fetched and not population_certification(details):
        return {}
    return source.get("metadata") or {}


def _specific(
    entry: dict[str, Any], part: str, source: dict[str, Any], settings: dict[str, Any]
) -> dict[str, Any] | None:
    """What only this kind of source says, or None when it turned out not to exist."""
    from ghsci.catalog.attribution import prepared_replication_timestamp
    from ghsci.loaders.builtins._population_dataset_registry import (
        population_certification,
    )

    role, details, metadata = entry["role"], entry["details"], source["metadata"]
    if role == "osm":
        stamp = prepared_replication_timestamp(entry["standardized_asset"])
        return {
            "describes": stamp[:10] if stamp else None,
            "release": metadata.get("extract_id"),
        }
    if role == "raster_grid":
        fetch = (details.get("population_source") or {}).get("fetch") or {}
        configured = population_metadata(settings, details)
        certified = population_certification(details)
        declared = certified.get("certification_kind") == "operator_declared"
        return {
            # A raster declared by whoever uploaded it goes by the name they gave it.
            "title": (declared and configured.get("title"))
            or certified.get("title")
            or configured.get("title")
            or "Uploaded population raster",
            **_credit(configured if declared or not certified else certified),
            "describes": str(fetch["year"]) if fetch.get("year") else None,
            "projection": bool(fetch.get("projection")),
            "release": fetch.get("release"),
        }
    if role == "gtfs":
        days = entry["parameters"].get("date_range")
        feed = timetables(settings).get(part, {})
        return {
            "title": feed.get("title") or dataset_name(role, part),
            **_credit(feed),
            # The days whose service was counted, as GTFS writes them.
            "describes": "/".join(str(date.fromisoformat(day)) for day in days)
            if days
            else None,
            "release": None if part.startswith("upload:") else part,
            "url": None,
        }
    if role == "urban_heat":
        if metadata.get("missing_files") or metadata.get("published") is False:
            return None
        name, _, country = part.partition("/")
        years = sorted({i.rsplit("_", 1)[-1] for i in metadata.get("ids") or []})
        year = metadata.get("year") or (
            "/".join(dict.fromkeys((years[0], years[-1])))
            if name == "age_structure" and years
            else None
        )
        updates = (metadata.get("versions") or {}).values()
        said: dict[str, Any] = {
            **_heat_credit(name, details.get("method")),
            "title": dataset_name(role, part) + (f" ({country})" if country else ""),
            "describes": str(year) if year else None,
            "release": metadata.get("release")
            or metadata.get("version")
            or (max(updates)[:10] if updates else None),
        }
        if day := metadata.get("downloaded_on"):
            said["retrieved_at"] = datetime.fromisoformat(str(day)).replace(tzinfo=UTC)
        return said
    if role == "heat_season":
        # The hot months of ``year`` are ranked on the five years before it.
        year = metadata["year"]
        return {"describes": f"{year - 5}/{year - 1}"}
    season = metadata.get("season")
    return {
        "describes": _interval(season["start"], season["end"])
        if season
        else str(details["year"])
        if details.get("year")
        else None,
        "scene_ids": sorted(_texts(metadata.get("scene_ids"))),
    }


def _of(
    entry: dict[str, Any], settings: dict[str, Any]
) -> Iterator[tuple[str, InputVintage]]:
    """Each source part of ``entry``, and its dates."""
    role, title = entry["role"], entry["dataset"]["title"]
    if role in SHAPE_ROLES:
        yield (
            "",
            InputVintage(
                role=role,
                title=title,
                retrieved_at=entry["completed_at"],
                sha256=next((file["sha256"] for file in entry["files"]), None),
            ),
        )
        return
    if entry["sources"] is None:  # kept from a run that left no record
        kept: dict[str, Any] = {"title": title, **_credit(entry["dataset"])}
        if role == "raster_grid":  # its catalogue row stands for whatever raster
            kept |= _specific(entry, "", {"metadata": {}}, settings) or {}
        yield "", InputVintage.model_validate({"role": role} | kept)
        return
    for part, source in sorted(entry["sources"].items()):
        uri = str(source.get("source_uri") or "")
        said = _specific(entry, part, source, settings)
        if said is not None:
            yield (
                part,
                InputVintage.model_validate(
                    {
                        "role": role,
                        "title": title,
                        **_credit(entry["dataset"]),
                        "retrieved_at": source.get("resolved_at"),
                        # Not a path of the server's.
                        "url": uri if uri.startswith("https://") else None,
                        "sha256": source.get("content_sha256"),
                    }
                    | said
                ),
            )


def vintages_by_entry(
    record: dict[str, Any], settings: dict[str, Any]
) -> Iterator[tuple[dict[str, Any], str, InputVintage]]:
    """:func:`input_vintages`, each with its entry in the ``record`` and the name of
    its source part there."""
    entries = [entry for entry in record["inputs"] if entry["role"] in _ROLES]
    entries.sort(key=lambda entry: _ROLES.index(entry["role"]))
    for entry in entries:
        for part, vintage in _of(entry, settings):
            yield entry, part, vintage


def input_vintages(
    record: dict[str, Any], settings: dict[str, Any]
) -> list[InputVintage]:
    """The inputs in the ``record`` of a data preparation. ``settings`` are the
    project's sources as resolved for it (``resolve_project_sources_json``), which
    name an uploaded population raster and the timetables."""
    return [vintage for _, _, vintage in vintages_by_entry(record, settings)]


__all__ = [
    "SHAPE_ROLES",
    "InputVintage",
    "input_vintages",
    "timetables",
    "vintages_by_entry",
]
