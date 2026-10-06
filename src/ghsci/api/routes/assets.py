"""``GET /api/v1/projects/{project_id}/assets`` — the project's file-asset
inventory (the "Data" page).

Lists ``catalog.file_asset`` rows (newest-first), each joined with its
``catalog.data_source`` citation block so the UI can show provenance
(provider, title, license, attribution) next to the file facts (name, size,
sha256, zone, retrieved-at). Raw-zone rows are written by the loader runner
at ingest time (``LoaderRunner._record_file_assets``); ``?zone=raw`` is the
raw-data inventory. Metadata only — raw bytes are not rendered or served.

Three nested blocks carry the rest of what the catalog records: ``source``
(the ``catalog.data_source`` row plus a computed freshness verdict),
``spatial`` (the STAC-shaped footprint per ``05_DATA_PIPELINE.md``
"Per-asset metadata (STAC alignment)"), and ``ingest`` (the
``catalog.ingestion_run`` that produced the file). They are nested rather
than flattened because three different grains are involved and only the
source block is subject to the allocation-manifest precedence rule below.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import PurePath
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from ghsci.api.dependencies import ReadableProjectBackendDep, get_db_gate
from ghsci.api.etag import etagged_json
from ghsci.loaders.builtins._population_dataset_registry import get_population_dataset
from ghsci.storage.interfaces.file_asset import FileAssetRow, FileAssetZone
from ghsci.storage.interfaces.ingestion_run import IngestionRunRow, IngestionStatus
from ghsci.storage.interfaces.source_catalog import (
    DataSourceRow,
    IntegrationRole,
    StorageType,
    UpdateFrequency,
)

router = APIRouter(prefix="/api/v1/projects", tags=["assets"])

_log = logging.getLogger(__name__)

# Project-scoped and invalidated by any apply, so revalidate every time but
# still let a 304 skip the body. Matches the region/layers routes.
_ASSETS_CACHE_CONTROL = "private, max-age=0, must-revalidate"

AssetFreshness = Literal["current", "due", "upstream_changed", "unknown"]

# DCAT ``accrualPeriodicity`` cadence -> the age past which a source is due for
# a refresh. ``irregular`` has no cadence to be late against, so it maps to None;
# ``static`` is never late and returns earlier, before this lookup.
_PERIOD_DAYS: dict[UpdateFrequency, int | None] = {
    "continuous": 1,
    "daily": 1,
    "weekly": 7,
    "monthly": 31,
    "annual": 366,
    "irregular": None,
}


class AssetSource(BaseModel):
    """The ``catalog.data_source`` row behind this asset, plus freshness.

    Column names are kept verbatim (``coverage_temporal_from`` rather than
    STAC's ``start_datetime``): this block IS the catalog row, and STAC names
    on a column mirror would invent a third vocabulary. The STAC template is
    scoped to ``metadata_json`` — see ``AssetSpatial``.
    """

    model_config = ConfigDict(extra="forbid")

    slot: str
    integration_role: IntegrationRole
    storage_type: StorageType
    loader: str
    preset_id: str | None = None
    short_name: str | None = None
    citations: list[str] = []
    methodology_url: str | None = None
    source_url: str | None = None
    coverage_spatial: str | None = None
    coverage_temporal_from: date | None = None
    coverage_temporal_to: date | None = None
    upstream_version: str | None = None
    last_known_upstream_version: str | None = None
    expected_update_frequency: UpdateFrequency | None = None
    freshness: AssetFreshness


class AssetSpatial(BaseModel):
    """Footprint of the file, STAC-shaped per ``05_DATA_PIPELINE.md``.

    ``bbox`` is EPSG:4326 (the STAC contract, and the only thing a web map can
    draw). ``crs`` is the file's own CRS — STAC's ``proj:epsg`` analogue, kept
    as a string because not every CRS has an EPSG code.
    """

    model_config = ConfigDict(extra="forbid")

    bbox: tuple[float, float, float, float] | None = None
    crs: str | None = None
    gsd: float | None = None
    resolution: str | None = None


class AssetIngest(BaseModel):
    """The ``catalog.ingestion_run`` that produced this file.

    Seven small facts only — ``parameters_json`` / ``details_json`` carry the
    full allocation manifest (candidate rows, audit trail) and would inflate
    every row of a list response.
    """

    # populate_by_name so the alias serves attribute reads without taking the
    # field name away from keyword construction.
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    run_id: UUID = Field(validation_alias="id")
    status: IngestionStatus
    started_at: datetime
    completed_at: datetime | None = None
    error: str | None = None
    code_version: str
    source_content_sha256: str | None = None


class AssetVintage(BaseModel):
    """Which vintage of a fetched product the run actually read.

    The project asks for a year; the product has the vintages it has (GHSL's 5-year
    epochs, WorldPop's per-variant year range), so the two can differ, and the
    source's ``coverage_temporal_*`` only says what the product spans. The year asked
    for is not recorded here (a run is reused when the same product recurs, so it would
    go stale): the page compares ``year`` with the project's own target year.

    ``projection`` is ``None`` when the publisher does not say."""

    model_config = ConfigDict(extra="forbid")

    year: int
    projection: bool | None = None
    release: str | None = None
    variant: str | None = None
    warnings: list[str] = []


class AssetItem(BaseModel):
    """One file asset + its source's citation block."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    zone: FileAssetZone
    file_name: str
    storage_uri: str
    format: str
    sha256: str | None = None
    size_bytes: int | None = None
    retrieved_at: datetime
    provider: str | None = None
    title: str | None = None
    license: str | None = None
    attribution: str | None = None
    source_slot: str | None = None
    ingestion_run_id: UUID | None = None
    metadata: dict[str, Any] = {}

    # Optional because the route tolerates dangling source / run references,
    # and because ``spatial`` is absent entirely for formats whose footprint
    # no loader records.
    source: AssetSource | None = None
    spatial: AssetSpatial | None = None
    ingest: AssetIngest | None = None
    vintage: AssetVintage | None = None


class AssetListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AssetItem]


def _freshness(
    source: DataSourceRow,
    retrieved_at: datetime,
    *,
    now: datetime,
) -> AssetFreshness:
    """Is this source's copy still good?

    ``expected_update_frequency`` + ``last_known_upstream_version`` are what
    ``05_DATA_PIPELINE.md`` "Source registration checklist" nominates to drive
    this. A known-changed upstream outranks age: a weekly source fetched
    yesterday is still stale if the publisher has already moved on.

    Age is measured from the *asset's* ``retrieved_at`` (``file_asset``'s
    ``created_at``, always written) rather than ``data_source.retrieved_at``,
    which nothing currently fills.
    """
    if (
        source.upstream_version
        and source.last_known_upstream_version
        and source.upstream_version != source.last_known_upstream_version
    ):
        return "upstream_changed"
    frequency = source.expected_update_frequency
    if frequency is None:
        return "unknown"
    if frequency == "static":
        return "current"
    period = _PERIOD_DAYS[frequency]
    if period is None:  # irregular: no cadence to be late against
        return "unknown"
    # DuckDB may hand back a naive timestamp; every value we store is UTC.
    age = now - retrieved_at.replace(tzinfo=retrieved_at.tzinfo or UTC)
    return "due" if age.days > period else "current"


_BBOX = TypeAdapter(tuple[float, float, float, float])


def _bbox(candidate: Any) -> tuple[float, float, float, float] | None:
    """A 4-number bbox, or None. Loader metadata is free-form, so validate."""
    try:
        return _BBOX.validate_python(candidate)
    except ValidationError:
        return None


def _spatial(row: FileAssetRow) -> AssetSpatial | None:
    """Footprint from the typed columns, falling back to ``metadata_json``.

    Raw-zone rows carry their footprint in ``metadata_json`` (that is where
    ``05:285-300`` puts the STAC template); the typed ``crs`` / ``resolution``
    / ``bounds_json`` columns are written by the serving-zone PMTiles builder.
    Reading both means one code path serves every zone. ``aoi_bbox`` is the
    OSM auto-fetch loader's own spelling.
    """
    meta = row.metadata_json
    bbox = (
        _bbox(meta.get("bbox"))
        or _bbox(row.bounds_json.get("bbox"))
        or _bbox(meta.get("aoi_bbox"))
    )
    crs = row.crs or meta.get("crs")
    resolution = row.resolution or meta.get("resolution")
    gsd = meta.get("gsd")
    if bbox is None and not crs and not resolution and gsd is None:
        return None  # an all-null block is worse than an absent one
    return AssetSpatial(
        bbox=bbox,
        crs=str(crs) if crs else None,
        gsd=float(gsd) if isinstance(gsd, (int, float)) else None,
        resolution=str(resolution) if resolution else None,
    )


def _source_block(
    source: DataSourceRow, retrieved_at: datetime, *, now: datetime
) -> AssetSource:
    return AssetSource(
        slot=source.slot_name,
        integration_role=source.integration_role,
        storage_type=source.storage_type,
        loader=source.loader,
        preset_id=source.preset_id,
        short_name=source.short_name,
        citations=list(source.citations_json),
        methodology_url=(
            str(source.methodology_url) if source.methodology_url else None
        ),
        source_url=str(source.source_url) if source.source_url else None,
        coverage_spatial=source.coverage_spatial,
        coverage_temporal_from=source.coverage_temporal_from,
        coverage_temporal_to=source.coverage_temporal_to,
        upstream_version=source.upstream_version,
        last_known_upstream_version=source.last_known_upstream_version,
        expected_update_frequency=source.expected_update_frequency,
        freshness=_freshness(source, retrieved_at, now=now),
    )


def _ingest_block(run: IngestionRunRow) -> AssetIngest:
    return AssetIngest.model_validate(run, from_attributes=True)


def _aware(moment: datetime) -> datetime:
    """DuckDB hands back naive timestamps, Postgres aware ones; both mean UTC."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _recency(run: IngestionRunRow | None) -> datetime:
    """When this run last settled; a run nobody can find sorts first."""
    if run is None:
        return datetime.min.replace(tzinfo=UTC)
    return _aware(run.completed_at or run.started_at)


def _current_rows(
    rows: list[FileAssetRow], runs: dict[Any, IngestionRunRow]
) -> list[FileAssetRow]:
    """Show the CURRENT sources, not the full ingest history.

    Each apply / "Refresh sources" run records a fresh asset row per source whenever
    its content-addressed path changes (e.g. a new WorldPop raster or GTFS feed
    version). Keep the assets of the run that most recently SUCCEEDED for each
    source: a run is one logical input and is reused when it recurs, so after
    A -> B -> A the data are A's even though B's assets are the newest rows. Rows
    with no source/run identity fall back to de-duping by storage_uri.
    """
    latest_run_for_source: dict[Any, Any] = {}
    for row in rows:
        if row.source_id is None or row.ingestion_run_id is None:
            continue
        run = runs.get(row.ingestion_run_id)
        if run is not None and run.status != "succeeded":
            continue
        best = latest_run_for_source.get(row.source_id)
        if best is None or _recency(run) > _recency(runs.get(best)):
            latest_run_for_source[row.source_id] = row.ingestion_run_id

    seen_uris: set[str] = set()
    current: list[FileAssetRow] = []
    for row in rows:
        if row.source_id is not None and row.ingestion_run_id is not None:
            if row.ingestion_run_id != latest_run_for_source.get(row.source_id):
                continue  # another ingestion of this source — superseded
        else:
            if row.storage_uri in seen_uris:
                continue
            seen_uris.add(row.storage_uri)
        current.append(row)
    return current


def _certification(details: dict[str, Any]) -> dict[str, Any]:
    """The citation block of the dataset the run was certified as.

    The canonical allocation manifest carries it (next to its audit, and the grid
    refused a raster that did not match). Every other grid method reads any raster, so
    it records which dataset it was told it read in ``population_source`` and whether
    that was PROVEN (the fetch built the raster from it, or it was checked against the
    dataset's CRS and pixel size): a census raster uploaded under the GHS-POP preset is
    not cited as GHS-POP."""
    manifest = details.get("allocation_manifest")
    certification = (
        manifest.get("certification") if isinstance(manifest, dict) else None
    )
    if isinstance(certification, dict):
        return certification
    source = details.get("population_source")
    if not isinstance(source, dict) or source.get("certified") is not True:
        return {}
    dataset_id = source.get("dataset_id")
    if isinstance(dataset_id, str):
        try:
            return asdict(get_population_dataset(dataset_id))
        except (KeyError, ValueError):  # unknown id, or a malformed custom one
            return {}
    return {}


def _vintage(details: dict[str, Any]) -> AssetVintage | None:
    source = details.get("population_source")
    fetch = source.get("fetch") if isinstance(source, dict) else None
    if not isinstance(fetch, dict) or not isinstance(fetch.get("year"), int):
        return None
    warnings = source.get("warnings") if isinstance(source, dict) else None
    projection = fetch.get("projection")
    return AssetVintage(
        year=fetch["year"],
        projection=projection if isinstance(projection, bool) else None,
        release=fetch.get("release"),
        variant=fetch.get("variant"),
        warnings=[w for w in warnings if isinstance(w, str)]
        if isinstance(warnings, list)
        else [],
    )


@router.get(
    "/{project_id}/assets",
    status_code=status.HTTP_200_OK,
    response_model=AssetListResponse,
)
async def list_assets(
    project_id: UUID,
    project_backend: ReadableProjectBackendDep,
    request: Request,
    zone: Annotated[FileAssetZone | None, Query()] = None,
) -> Response:
    """The project's file-asset inventory, newest-first; ``zone`` filters to
    one medallion zone. 409 ``pipeline_running`` while a run holds the
    project DB."""

    def _build() -> list[AssetItem]:
        now = datetime.now(UTC)
        listed = project_backend.file_asset.list_assets(zone=zone)

        # Two batch reads for the whole page instead of two per row. Which run is
        # current is decided by the runs themselves, so they are read first.
        sources: dict[Any, DataSourceRow] = {
            src.id: src for src in project_backend.source_catalog.list()
        }
        run_ids = [r.ingestion_run_id for r in listed if r.ingestion_run_id is not None]
        runs: dict[Any, IngestionRunRow] = {
            run.id: run for run in project_backend.ingestion_run.list_by_ids(run_ids)
        }
        rows = _current_rows(listed, runs)

        items: list[AssetItem] = []
        for row in rows:
            source = sources.get(row.source_id) if row.source_id is not None else None
            run = runs.get(row.ingestion_run_id) if row.ingestion_run_id else None

            # Population product provenance is versioned per ingestion run, so
            # the dataset the run read outranks the (deliberately generic)
            # slot-level citation on catalog.data_source.
            details = run.details_json if run else {}
            certification = _certification(details)

            file_name = (
                str(row.metadata_json.get("original_name"))
                if row.metadata_json.get("original_name")
                else PurePath(row.storage_uri).name
            )
            items.append(
                AssetItem(
                    id=row.id,
                    zone=row.zone,
                    file_name=file_name,
                    storage_uri=row.storage_uri,
                    format=row.format,
                    sha256=row.sha256,
                    size_bytes=row.size_bytes,
                    retrieved_at=row.created_at,
                    provider=certification.get("provider")
                    or (source.provider if source is not None else None),
                    title=certification.get("title")
                    or (source.title if source is not None else None),
                    license=certification.get("license")
                    or (source.license if source is not None else None),
                    attribution=certification.get("attribution")
                    or (source.attribution if source is not None else None),
                    source_slot=source.slot_name if source is not None else None,
                    ingestion_run_id=row.ingestion_run_id,
                    metadata=dict(row.metadata_json),
                    source=(
                        _source_block(source, row.created_at, now=now)
                        if source is not None
                        else None
                    ),
                    spatial=_spatial(row),
                    ingest=_ingest_block(run) if run is not None else None,
                    vintage=_vintage(details),
                )
            )
        return items

    items = await get_db_gate(request).run(_build, label="assets:list")
    payload = AssetListResponse(items=items).model_dump(mode="json")
    return etagged_json(payload, request, cache_control=_ASSETS_CACHE_CONTROL)


__all__ = ["router"]
