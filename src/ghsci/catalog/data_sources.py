"""The sources behind a project's results, one row each, for the Data page.

Which data were read, and their dates, come from the record of the published run
(``catalog.vintages``); how each is cited, credited and licensed comes from the
registries the map and the report read too (``catalog.imagery_datasets``,
``catalog.attribution``, the population dataset registry). What is not known is left
out: a field is ``None`` or empty, never a guess.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from ghsci.catalog.attribution import (
    ODBL_NOTICE,
    OSM_ATTRIBUTION,
    OSM_COPYRIGHT_URL,
    doi_in,
    licence_of,
)
from ghsci.catalog.imagery_datasets import (
    HEAT_DATASETS,
    HEAT_METHOD_DATASETS,
    LAYER_DATASETS,
    Dataset,
    layer_dataset,
)
from ghsci.catalog.vintages import (
    SHAPE_ROLES,
    InputVintage,
    population_metadata,
    timetables,
    vintages_by_entry,
)
from ghsci.indicators._metric_labels import Topic
from ghsci.loaders.builtins._population_dataset_registry import population_certification

#: The two studies the walkability score and the 25-city comparison are from.
WALKABILITY_CITATION = (
    "Boeing G, Higgs C, Liu S, Giles-Corti B, Sallis JF, Cerin E, et al. Using open "
    "data and open-source software to develop spatial indicators of urban design and "
    "transport features for achieving healthy and sustainable cities. The Lancet "
    "Global Health. 2022;10(6):e907-e18. https://doi.org/10.1016/S2214-109X(22)00072-9."
)
_WALKABILITY_DOI = "10.1016/S2214-109X(22)00072-9"
THRESHOLDS_CITATION = (
    "Cerin E, Sallis JF, Salvo D, Hinckson E, Conway TL, Owen N, et al. Determining "
    "thresholds for spatial urban design and transport features that support walking "
    "to create healthy and sustainable cities: findings from the IPEN Adult study. "
    "The Lancet Global Health. 2022;10(6):e895-e906. "
    "https://doi.org/10.1016/S2214-109X(22)00068-7"
)

#: The topics whose published figures are computed from each input, in the order the
#: page lists them. A test holds this to what the indicators declare they read.
ROLE_TOPICS: dict[str, frozenset[Topic]] = {
    "raster_grid": frozenset(
        {
            Topic.CITY_PROFILE,
            Topic.ACCESS,
            Topic.WALKABILITY,
            Topic.DENSITY,
            Topic.URBAN_HEAT,
        }
    ),
    "osm": frozenset(
        {Topic.CITY_PROFILE, Topic.ACCESS, Topic.WALKABILITY, Topic.DENSITY}
    ),
    "gtfs": frozenset({Topic.ACCESS, Topic.WALKABILITY}),
    "ndvi_year": frozenset({Topic.ACCESS, Topic.GREEN_SPACE}),
    "s2_hot_season": frozenset({Topic.URBAN_HEAT}),
    "landsat_hot_season": frozenset({Topic.URBAN_HEAT}),
    "heat_season": frozenset({Topic.URBAN_HEAT}),
    "urban_heat": frozenset({Topic.URBAN_HEAT}),
    "reference": frozenset({Topic.WALKABILITY}),
}
#: The topics that exist only where their input was read.
_TOPIC_NEEDS = {Topic.GREEN_SPACE: "ndvi_year", Topic.URBAN_HEAT: "urban_heat"}
#: The layers of the warm months, not of a whole year.
_SEASON_ROLES = frozenset({"landsat_hot_season", "s2_hot_season"})

#: How a licence is written for people, and where it is published, by the text our
#: registries and the projects' settings state it with. An address is given only for
#: a page that was read and says so.
_LICENCES: dict[str, tuple[str, str | None]] = {
    "ODbL-1.0": ("ODbL 1.0", None),
    "CC-BY-4.0": ("CC BY 4.0", None),
    "CC0-1.0": ("CC0 1.0", None),
    "Copernicus Sentinel data terms": (
        "Copernicus Sentinel terms",
        "https://sentinels.copernicus.eu/documents/247904/690755/"
        "Sentinel_Data_Legal_Notice",
    ),
    "Public domain (USGS)": (
        "Public domain",
        "https://www.usgs.gov/information-policies-and-instructions/"
        "copyrights-and-credits",
    ),
    "No restrictions (NASA Earth science data policy)": ("No restrictions", None),
}
_POPULATION_NAMES = {
    "ghs_pop_2023a": "GHS-POP population, 100 m",
    "ghsl_ghs_pop_r2023a": "GHS-POP population, 100 m",
    "worldpop_r2025a": "WorldPop population, 100 m",
    "worldpop_unadj_2000_2020": "WorldPop population, 100 m",
}
_FORMATS = {
    "geotiff": "GeoTIFF",
    "osm.pbf": "OSM PBF",
    "gtfs.zip": "GTFS",
}


class SourceLicence(BaseModel):
    """One licence of a source."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    name: str
    url: str | None = None
    """Where it is published."""


class SourcePeriod(BaseModel):
    """A time a source is about."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    describes: str
    """In ISO 8601: a year, a day, or the first and the last of several
    (``2026-05-01/2026-08-31``)."""
    projection: bool = False
    """The publisher projected that year; nobody measured it."""
    hot_season: bool = False
    """The warm months only."""


class SourceFile(BaseModel):
    """A file of a source, as the run read it."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    name: str | None = None
    format: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None


class DataSource(BaseModel):
    """One source behind the project's results. What is not known is null or empty."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    name: str
    topics: list[str]
    """What it is used for: the keys of the metrics' topics, the city profile first."""
    licences: list[SourceLicence] = []
    citations: list[str] = []
    credit: str | None = None
    """The line its licence asks a map or a figure to carry."""
    page_url: str | None = None
    """The dataset's own page, or the paper a reference is from."""
    paper: bool = False
    """The page is a paper, not a dataset."""
    publisher: str | None = None
    read_through: str | None = None
    """The service it was read through, when not its publisher's own."""
    periods: list[SourcePeriod] = []
    release: str | None = None
    resolution_m: int | None = None
    retrieved_at: datetime | None = None
    scenes: int | None = None
    """How many satellite images were read."""
    files: list[SourceFile] = []
    crs: str | None = None


def _licences(text: str | None) -> list[SourceLicence]:
    """The licences in ``text``, which separates several with a semicolon."""
    found = []
    for part in (text or "").split(";"):
        licence, stated, url = licence_of(part)
        if not stated or licence.lower().startswith("not stated"):
            continue
        name, known = _LICENCES.get(licence, (licence, None))
        if name.startswith(("https://", "http://")):  # stated by its address alone
            name = urlsplit(name).netloc
        one = SourceLicence(name=name, url=url or known)
        if one not in found:
            found.append(one)
    return found


def _is_file(text: str) -> bool:
    return text.lower().endswith((".zip", ".tif", ".tiff"))


def _works(citations: Collection[str]) -> list[str]:
    """The citations that cite a work. The settings require one of every upload, so
    many hold a file's name, its address, the source's own name or, from earlier
    editors, a timetable's place (``Milan · Lombardy · IT``) instead."""
    return [
        c
        for c in dict.fromkeys(citations)
        if " " in c.strip() and " · " not in c and not _is_file(c)
    ]


def _files(entry: dict[str, Any], vintage: InputVintage) -> list[SourceFile]:
    """The files of ``vintage``. One step reads every timetable, so its files are
    told apart by their content."""
    listed = [
        SourceFile(
            # An upload is read from a copy, whose own name says nothing.
            name=None if file["name"].startswith("staged_") else file["name"],
            format=_FORMATS.get(file["format"], file["format"]),
            size_bytes=file["size_bytes"],
            sha256=file["sha256"],
        )
        for file in entry["files"]
        if entry["role"] != "gtfs" or file["sha256"] == vintage.sha256
    ]
    if listed or vintage.sha256 is None:
        return listed
    raw = entry.get("raw_asset") or {}
    prepared = ((entry.get("standardized_asset") or {}).get("metadata_json") or {}).get(
        "prepared_osm"
    ) or {}
    kind = (raw.get("metadata_json") or {}).get("format")
    return [
        SourceFile(
            name=raw.get("original_name"),
            format=_FORMATS.get(str(kind), kind),
            size_bytes=prepared.get("input_bytes"),
            sha256=vintage.sha256,
        )
    ]


def _dataset(entry: dict[str, Any], vintage: InputVintage) -> Dataset | None:
    """The registered dataset ``vintage`` is of, by the method its step used."""
    role = entry["role"]
    method = entry["details"].get("method") or entry["parameters"].get("method")
    if role in LAYER_DATASETS:
        return layer_dataset(role, method)
    if role == "heat_season":
        return HEAT_DATASETS["modis_ee" if method == "legacy_ee" else "modis"]
    if role == "urban_heat":
        for key in HEAT_METHOD_DATASETS.get(str(method), ()):
            # one vintage per country, named after it
            if vintage.title.startswith(HEAT_DATASETS[key].title):
                return HEAT_DATASETS[key]
    return None


def _of_dataset(dataset: Dataset, vintage: InputVintage) -> dict[str, Any]:
    publisher, _, through = dataset.provider.partition(", through ")
    return {
        "name": dataset.name,
        "licences": _licences(dataset.licence),
        "citations": list(dataset.citations),
        "credit": dataset.credit,
        "page_url": dataset.url,
        "publisher": publisher,
        "read_through": through or None,
        "release": vintage.release or dataset.release,
        "resolution_m": dataset.resolution_m,
    }


def _of_osm(entry: dict[str, Any]) -> dict[str, Any]:
    pin: dict[str, Any] = next(iter((entry["sources"] or {}).values()), {})
    return {
        "name": "OpenStreetMap",
        "licences": _licences("ODbL-1.0"),
        "citations": [f"{OSM_ATTRIBUTION}. {OSM_COPYRIGHT_URL}"],
        "credit": ODBL_NOTICE,
        "page_url": OSM_COPYRIGHT_URL,
        "publisher": OSM_ATTRIBUTION.removeprefix("© "),
        "read_through": (pin.get("metadata") or {}).get("extract_source"),
    }


def _of_population(
    entry: dict[str, Any], vintage: InputVintage, configured: dict[str, Any]
) -> dict[str, Any]:
    details = entry["details"]
    certified = population_certification(details)
    manifest = details.get("allocation_manifest") or {}
    said = {
        "licences": _licences(vintage.licence),
        "release": vintage.release,
        "crs": (manifest.get("source_profile") or {}).get("crs")
        or certified.get("expected_crs"),
    }
    if certified and certified.get("certification_kind") != "operator_declared":
        doi = doi_in(certified.get("citation"))
        return said | {
            "name": _POPULATION_NAMES.get(certified["dataset_id"], vintage.title),
            "citations": [certified["citation"]] if certified.get("citation") else [],
            "credit": certified.get("attribution"),
            "page_url": f"https://doi.org/{doi}" if doi else None,
            "publisher": certified.get("provider"),
            "release": vintage.release or certified.get("release"),
            "resolution_m": 100,  # every registered product's
        }
    return said | _configured(vintage, configured)


def _configured(vintage: InputVintage, metadata: dict[str, Any]) -> dict[str, Any]:
    """A source the project's settings describe: an uploaded raster, a timetable."""
    credit = vintage.attribution
    citations = [str(c) for c in metadata.get("citations") or []]
    # Not a pasted link's address, which may be private, nor a file to download.
    pages = [
        str(metadata.get("source_url") or ""),
        *(c for c in citations if c.startswith("https://mobilitydatabase.org/")),
    ]
    release = vintage.release
    return {
        "name": vintage.title,
        "licences": _licences(vintage.licence),
        "citations": _works(citations),
        # The settings require a credit, so an upload's is often its own name.
        "credit": credit
        if credit and vintage.title not in (credit, credit.removesuffix(".zip"))
        else None,
        "page_url": next(
            (p for p in pages if p.startswith("http") and not _is_file(p)), None
        ),
        # A catalogue's number for a feed (``mdb-855``) is not a version of it; the
        # number of one dataset of it (``mdb-2666-202610220138``) is.
        "release": release
        if release and re.fullmatch(r"mdb-\d+-\d{8,}", release)
        else None,
    }


def _merged(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One row of a dataset several steps read (Sentinel-2's year and its hot season),
    or one step read in parts (the ages, a file per country)."""
    first = dict(rows[0])
    # a year before the season within it, each once
    first["periods"] = list(
        {str(p): p for row in rows for p in row["periods"]}.values()
    )
    first["files"] = [file for row in rows for file in row["files"]]
    first["scene_ids"] = set().union(*(row["scene_ids"] for row in rows))
    first["topics"] = frozenset().union(*(row["topics"] for row in rows))
    first["retrieved_at"] = max(
        (row["retrieved_at"] for row in rows if row["retrieved_at"]), default=None
    )
    return first


def data_sources(
    record: dict[str, Any], settings: dict[str, Any], computed: Collection[str]
) -> list[DataSource]:
    """The sources in the ``record`` of a data preparation, whose resolved
    ``settings`` name the uploads. ``computed`` are the keys of the topics the project
    computes figures of; a source none of them uses is not listed."""
    feeds = timetables(settings)
    present = {entry["role"] for entry in record["inputs"]}
    topics = {
        topic
        for topic in Topic
        if topic.value in computed
        and (topic not in _TOPIC_NEEDS or _TOPIC_NEEDS[topic] in present)
    }
    rows: dict[object, list[dict[str, Any]]] = {}
    order = list(ROLE_TOPICS)
    read = [
        found
        for found in vintages_by_entry(record, settings)
        if found[0]["role"] not in SHAPE_ROLES
    ]
    for entry, part, vintage in sorted(read, key=lambda r: order.index(r[0]["role"])):
        role = entry["role"]
        dataset = _dataset(entry, vintage)
        if role == "osm":
            said = _of_osm(entry)
        elif role == "raster_grid":
            said = _of_population(
                entry, vintage, population_metadata(settings, entry["details"])
            )
        elif dataset is not None:
            said = _of_dataset(dataset, vintage)
        else:
            said = _configured(vintage, feeds.get(part, {}))
        describes = vintage.describes or (dataset.describes if dataset else None)
        # Only a registered dataset can be the same one twice: two uploads may share
        # a name.
        rows.setdefault(dataset.url if dataset else object(), []).append(
            {
                "topics": ROLE_TOPICS[role] & topics,
                "periods": [
                    SourcePeriod(
                        describes=describes,
                        projection=vintage.projection,
                        hot_season=role in _SEASON_ROLES,
                    )
                ]
                if describes
                else [],
                "retrieved_at": vintage.retrieved_at,
                "scene_ids": vintage.scene_ids,
                "files": _files(entry, vintage),
            }
            | said
        )
    listed = [_merged(group) for group in rows.values()]
    if Topic.WALKABILITY in topics:
        listed.append(
            {
                "name": "25-city walkability reference",
                "topics": ROLE_TOPICS["reference"] & topics,
                "licences": _licences("CC-BY-4.0"),
                "citations": [WALKABILITY_CITATION, THRESHOLDS_CITATION],
                "page_url": f"https://doi.org/{_WALKABILITY_DOI}",
                "paper": True,
                "publisher": "Boeing et al.; Cerin et al.",
            }
        )
    return [
        DataSource.model_validate(
            row
            | {
                "topics": [
                    t.value
                    for t in dict.fromkeys((Topic.CITY_PROFILE, *Topic))
                    if t in row["topics"]
                ],
                "scenes": len(scenes) or None,
            }
        )
        for row in listed
        if row["topics"]
        for scenes in [row.pop("scene_ids", ())]
    ]


__all__ = [
    "ROLE_TOPICS",
    "THRESHOLDS_CITATION",
    "WALKABILITY_CITATION",
    "DataSource",
    "SourceFile",
    "SourceLicence",
    "SourcePeriod",
    "data_sources",
]
