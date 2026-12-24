"""The project's data credits: one attribution and licence registry.

Every place a project's figures leave the application credits the data they
were computed from, and all of them read it here: the report's "About these
figures" page, the downloads (``api.routes.indicator_results``,
``api.routes.layers``), the generation snapshot's GeoParquet layer files
(:func:`credits_metadata`, which the run's publisher and the report phase hand
to ``spatial.snapshots``) and the results map's attribution control (through
``GET /api/v1/projects/{id}/attribution``).

The sources are the project's ``catalog.data_source`` rows, by role:

- **OpenStreetMap**: "© OpenStreetMap contributors", with the ODbL notice and
  the copyright page, as the OpenStreetMap Foundation asks. An OSM extract is
  OSM data whatever its title, so the wording does not depend on the row.
- **population**: the slot row is deliberately generic (the product changes
  per ingestion run), so the credit is the dataset the run was certified as
  (``population_certification``: GHS-POP and WorldPop with their DOIs); a
  custom raster certified as no product is credited as the settings state it.
- **GTFS**: one credit per feed, with its licence as the feed's settings or the
  Mobility Database state it, or ``licence not stated``; never a guess. The
  catalog holds a single GTFS row for all the feeds, frozen with the first feed
  the project registered, so the feeds are read from the settings the
  generation was computed with; without them none is credited.
- **satellite imagery** (green space, urban heat): as registered; urban heat by
  the method its run used (``imagery_datasets.heat_citation``).
- **reference benchmarks** (the 25-city walkability reference): as registered.

Region and the derived chain links (network, sample points, POIs, open space)
are the project's own inputs: nothing upstream to credit.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ghsci.settings.metadata import DatasetMetadata

if TYPE_CHECKING:
    from ghsci.settings import ProjectConfig
    from ghsci.storage.interfaces.ingestion_run import IngestionRunRow
    from ghsci.storage.interfaces.source_catalog import DataSourceRow

#: What a credit says when its source states no licence.
LICENCE_NOT_STATED = "licence not stated"

OSM_ATTRIBUTION = "© OpenStreetMap contributors"
OSM_COPYRIGHT_URL = "https://www.openstreetmap.org/copyright"
#: The notice the ODbL asks a produced work to carry (ODbL 1.0, section 4.3).
ODBL_NOTICE = (
    "Contains information from OpenStreetMap, which is made available here "
    "under the Open Database License (ODbL)."
)

#: SPDX identifiers a project's metadata uses, their other spellings, and where
#: each licence is published.
_LICENCES: dict[str, tuple[str, str]] = {
    "odbl": ("ODbL-1.0", "https://opendatacommons.org/licenses/odbl/1-0/"),
    "odbl 1.0": ("ODbL-1.0", "https://opendatacommons.org/licenses/odbl/1-0/"),
    "odbl-1.0": ("ODbL-1.0", "https://opendatacommons.org/licenses/odbl/1-0/"),
    "cc by 4.0": ("CC-BY-4.0", "https://creativecommons.org/licenses/by/4.0/"),
    "cc-by-4.0": ("CC-BY-4.0", "https://creativecommons.org/licenses/by/4.0/"),
    "cc0-1.0": ("CC0-1.0", "https://creativecommons.org/publicdomain/zero/1.0/"),
}
#: What a source's metadata says when it states no licence: the settings' and
#: the provisioning's "Unknown", and a population raster an operator declared.
_NOT_STATED = frozenset({"", "unknown", "operator-declared"})

_DOI = re.compile(r"doi:\s*(10\.\d{4,9}/[^\s,;]+)", re.IGNORECASE)
_URL = re.compile(r"https?://\S+")

CreditRole = Literal["osm", "population", "gtfs", "imagery", "reference_benchmark"]
#: The slots whose credit is the source row's own, by the role it is credited in.
_REGISTERED_SLOTS: dict[str, CreditRole] = {
    "greenness": "imagery",
    "urban_heat": "imagery",
}


class Credit(BaseModel):
    """One source the figures were computed from, credited as its licence asks."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    role: CreditRole
    """What the source is to the project: its street and destination data, its
    population grid, a timetable, or a reference benchmark."""
    name: str
    """The source as its publisher names it."""
    attribution: str
    """The credit line, as the source asks for it ("© OpenStreetMap contributors")."""
    licence: str
    """An SPDX identifier, the licence's address, the source's own words, or
    :data:`LICENCE_NOT_STATED`."""
    licence_stated: bool
    """False when the source states no licence (``licence`` is then
    :data:`LICENCE_NOT_STATED`)."""
    licence_url: str | None = None
    """Where the licence is published."""
    notice: str | None = None
    """A notice the licence asks every produced work to carry (the ODbL's)."""
    doi: str | None = None
    """The dataset's DOI, as its citation names it."""
    url: str | None = None
    """Where the source, or its terms, can be read."""


def doi_in(text: str | None) -> str | None:
    """The DOI a citation names (``doi:10.2905/...``), or None."""
    match = _DOI.search(text) if isinstance(text, str) else None
    return match.group(1).rstrip(".") if match else None


def osm_replication_timestamp(manifest: Any) -> str | None:
    """:func:`prepared_replication_timestamp` of an OSM run's loader manifest."""
    return prepared_replication_timestamp(
        getattr(manifest, "standardized_asset_json", None)
    )


def prepared_replication_timestamp(standardized: dict[str, Any] | None) -> str | None:
    """The OpenStreetMap replication time an OSM run's prepared extract records
    (its PBF header's ``osmosis_replication_timestamp``), or None: an extract
    whose header has none."""
    from ghsci.loaders.builtins.osm_assets import PREPARED_OSM_METADATA_KEY

    prepared = ((standardized or {}).get("metadata_json") or {}).get(
        PREPARED_OSM_METADATA_KEY
    )
    value = (
        prepared.get("source_replication_timestamp")
        if isinstance(prepared, dict)
        else None
    )
    return value if isinstance(value, str) else None


def licence_of(stated: str | None) -> tuple[str, bool, str | None]:
    """``(licence, stated, url)`` for a licence as a source's metadata states it."""
    text = (stated or "").strip()
    if text.lower() in _NOT_STATED:
        return LICENCE_NOT_STATED, False, None
    known = _LICENCES.get(text.lower())
    if known is not None:
        return known[0], True, known[1]
    return text, True, text if _URL.fullmatch(text) else None


def _first_url(texts: Iterable[str | None]) -> str | None:
    for text in texts:
        match = _URL.search(text) if isinstance(text, str) else None
        if match:
            return match.group(0)
    return None


def _from_metadata(role: CreditRole, meta: DatasetMetadata, name: str) -> Credit:
    licence, stated, licence_url = licence_of(meta.license)
    return Credit(
        role=role,
        name=meta.title or name,
        attribution=meta.attribution or meta.title or name,
        licence=licence,
        licence_stated=stated,
        licence_url=licence_url,
        doi=next(filter(None, map(doi_in, meta.citations)), None),
        url=_first_url(
            [str(meta.source_url) if meta.source_url else None, *meta.citations]
        ),
    )


def _osm() -> Credit:
    licence, _, licence_url = licence_of("ODbL-1.0")
    return Credit(
        role="osm",
        name="OpenStreetMap",
        attribution=OSM_ATTRIBUTION,
        licence=licence,
        licence_stated=True,
        licence_url=licence_url,
        notice=ODBL_NOTICE,
        url=OSM_COPYRIGHT_URL,
    )


def _population(
    details: Mapping[str, Any] | None, configured: DatasetMetadata | None
) -> Credit | None:
    from ghsci.loaders.builtins._population_dataset_registry import (
        population_certification,
    )

    certified = population_certification(dict(details or {}))
    declared = certified.get("certification_kind") == "operator_declared"
    if configured is not None and (declared or not certified):
        return _from_metadata("population", configured, "Population")
    if not certified:
        return None
    licence, stated, licence_url = licence_of(certified.get("license"))
    return Credit(
        role="population",
        name=str(certified.get("title") or certified.get("product")),
        attribution=str(certified.get("attribution") or certified.get("provider")),
        licence=licence,
        licence_stated=stated,
        licence_url=licence_url,
        doi=doi_in(certified.get("citation")),
    )


def _registered(row: DataSourceRow) -> Credit:
    licence, stated, licence_url = licence_of(row.license)
    return Credit(
        role=_REGISTERED_SLOTS.get(row.slot_name, "reference_benchmark"),
        name=row.title,
        attribution=row.attribution,
        licence=licence,
        licence_stated=stated,
        licence_url=licence_url,
        doi=next(filter(None, map(doi_in, row.citations_json)), None),
        url=str(row.source_url) if row.source_url else None,
    )


def project_credits(
    sources: Iterable[DataSourceRow],
    *,
    population: Mapping[str, Any] | None = None,
    configured_population: DatasetMetadata | None = None,
    gtfs: Sequence[DatasetMetadata] | None = None,
) -> list[Credit]:
    """The credits of a project's registered sources, OpenStreetMap first.

    ``population`` is the ``details_json`` of the population run the figures
    were computed from; ``configured_population`` a custom population source as
    the settings state it, which credits a raster certified as no product (a
    preset's metadata would name a product the raster was not proven to be);
    ``gtfs`` the settings' timetables in order, ``None`` when unknown. A credit
    is listed once however many rows or feeds carry it."""
    rows = list(sources)
    roles = {row.integration_role for row in rows}
    credits: list[Credit] = []
    if "osm" in roles:
        credits.append(_osm())
    if "population" in roles:
        credit = _population(population, configured_population)
        if credit is not None:
            credits.append(credit)
    if "gtfs" in roles and gtfs is not None:
        credits += [
            _from_metadata("gtfs", meta, f"Timetable {n}")
            for n, meta in enumerate(gtfs, start=1)
        ]
    credits += [_registered(row) for row in rows if row.slot_name in _REGISTERED_SLOTS]
    credits += [
        _registered(row)
        for row in rows
        if row.integration_role == "reference_benchmark"
    ]
    return list(dict.fromkeys(credits))


def generation_sources(
    project_backend: Any, data_generation: str | None
) -> list[DataSourceRow]:
    """The project's source rows as the figures of ``data_generation`` were made:
    urban heat's row follows the settings, so it is credited by the method its run
    used (a method this release does not know keeps the row as registered)."""
    from ghsci.catalog.imagery_datasets import HEAT_METHOD_DATASETS, heat_citation

    rows = list(project_backend.source_catalog.list())
    for i, row in enumerate(rows):
        if row.slot_name != "urban_heat":
            continue
        heat = run_of(project_backend, row, data_generation)
        method = (heat.details_json or {}).get("method") if heat is not None else None
        if method in HEAT_METHOD_DATASETS:
            cited = heat_citation(str(method))
            rows[i] = row.model_copy(
                update={
                    "attribution": cited["attribution"],
                    "license": cited["license"],
                }
            )
    return rows


def read_credits(
    project_backend: Any,
    *,
    data_generation: str | None,
    project: ProjectConfig | None = None,
) -> list[Credit]:
    """The credits of the figures of ``data_generation`` (a data-preparation
    phase run id), read from the project database; ``project`` is the settings
    the generation was computed with, without which no timetable is credited.
    The population run is :func:`run_of` the population slot."""
    from ghsci.catalog.resolution import resolve_source_selection

    rows = generation_sources(project_backend, data_generation)
    population = next((r for r in rows if r.integration_role == "population"), None)
    run = run_of(project_backend, population, data_generation) if population else None
    return project_credits(
        rows,
        population=run.details_json if run is not None else None,
        configured_population=(
            resolve_source_selection(project.sources.population).metadata
            if project is not None and project.sources.population.preset is None
            else None
        ),
        gtfs=(
            [resolve_source_selection(s).metadata for s in project.sources.gtfs]
            if project is not None
            else None
        ),
    )


def credits_metadata(credits: Iterable[Credit]) -> dict[str, str]:
    """The key-value metadata a file carries its credits in, where its format
    has a place for them (a GeoParquet layer file): ``attribution``, the credits
    as a JSON list."""
    listed = [c.model_dump(mode="json") for c in credits]
    return {"attribution": json.dumps(listed, ensure_ascii=False)}


def generation_runs(
    project_backend: Any, data_generation: str | None
) -> list[IngestionRunRow]:
    """The succeeded ingestion runs the data-preparation phase
    ``data_generation`` made or reused; none for a generation that is not a
    phase run id."""
    from ghsci.storage.ids import RunId

    try:
        phase = RunId(UUID(str(data_generation)))
    except ValueError:
        return []
    return [
        run
        for run in project_backend.ingestion_run.list_by_phase_run(phase)
        if run.status == "succeeded"
    ]


def run_of(
    project_backend: Any, source: DataSourceRow, data_generation: str | None
) -> IngestionRunRow | None:
    """The run of ``source`` the generation's figures were computed from: the one
    its phase made or reused, else the newest that succeeded (a run reused before
    reuses were recorded still names the phase that first made it)."""
    for run in generation_runs(project_backend, data_generation):
        if run.source_id == source.id:
            return run
    newest = project_backend.ingestion_run.list_by_source(source.id, status="succeeded")
    return newest[0] if newest else None


__all__ = [
    "LICENCE_NOT_STATED",
    "ODBL_NOTICE",
    "OSM_ATTRIBUTION",
    "OSM_COPYRIGHT_URL",
    "Credit",
    "CreditRole",
    "credits_metadata",
    "generation_sources",
    "doi_in",
    "generation_runs",
    "licence_of",
    "osm_replication_timestamp",
    "prepared_replication_timestamp",
    "project_credits",
    "read_credits",
    "run_of",
]
