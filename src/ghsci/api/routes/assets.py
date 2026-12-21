"""``GET /api/v1/projects/{project_id}/assets`` — the project's file-asset
inventory (the "Data" page), and what it read without a file of it being
recorded: satellite scenes, the climate, and the other data urban heat uses
(``reads``; see :func:`asset_reads`).

Lists ``catalog.file_asset`` rows (newest-first), each joined with its
``catalog.data_source`` citation block so the UI can show provenance
(provider, title, license, attribution) next to the file facts (name, size,
sha256, zone, retrieved-at), never where the server keeps the file. Raw-zone
rows are written by the loader runner at ingest time
(``LoaderRunner._record_file_assets``); ``?zone=raw`` is the raw-data inventory.
Metadata only — raw bytes are not rendered or served.

Three nested blocks carry the rest of what the catalog records: ``source``
(the ``catalog.data_source`` row plus a computed freshness verdict),
``spatial`` (the STAC-shaped footprint per ``05_DATA_PIPELINE.md``
"Per-asset metadata (STAC alignment)"), and ``ingest`` (the
``catalog.ingestion_run`` that produced the file). They are nested rather
than flattened because three different grains are involved and only the
source block is subject to the allocation-manifest precedence rule below.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import PurePath
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    TypeAdapter,
    ValidationError,
)

from ghsci._time import as_utc
from ghsci.api.dependencies import ReadableProjectBackendDep, get_db_gate
from ghsci.api.etag import PRIVATE_REVALIDATE, etagged_json
from ghsci.catalog.imagery_datasets import (
    HEAT_DATASETS,
    LAYER_DATASETS,
    Dataset,
    layer_dataset,
)
from ghsci.loaders.builtins._population_dataset_registry import (
    population_certification,
)
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.file_asset import FileAssetRow, FileAssetZone
from ghsci.storage.interfaces.ingestion_run import (
    IngestionRunRow,
    IngestionStatus,
    settled_at,
)
from ghsci.storage.interfaces.source_catalog import (
    DataSourceRow,
    IntegrationRole,
    StorageType,
    UpdateFrequency,
)

router = APIRouter(prefix="/api/v1/projects", tags=["assets"])

#: The urban heat step's source slot and role.
URBAN_HEAT = "urban_heat"
HEAT_SEASON = "heat_season"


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

    Its ``error`` is left out: it is the exception's own text, which can name a path
    on the server.

    Six small facts only — ``parameters_json`` / ``details_json`` carry the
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


class AssetRead(BaseModel):
    """A dataset one step read without a file of it being recorded.

    A satellite scene is read by window from its provider: no file is kept, so the
    file inventory says nothing of it, and the layer's one feature says what was
    read. The other data urban heat reads is fetched inside its step, which the
    file recorder does not see; its run says what it read.
    """

    model_config = ConfigDict(extra="forbid")

    layer: str
    """What it was read for: the role of the step (a layer's, or ``urban_heat``)."""
    dataset: str
    provider: str
    attribution: str
    license: str
    source_url: HttpUrl
    period_from: date | None = None
    period_to: date | None = None
    """The last day read (the layer stores the day after it)."""
    scenes_found: int | None = None
    """Images the catalogue gave for the region and the period: one per tile of a
    satellite pass. None for a dataset that is not read by scene."""
    release: str | None = None
    """The release of the dataset that was read, where the run records one."""
    ingest: AssetIngest | None = None


class AssetListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AssetItem]
    reads: list[AssetRead] = []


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
    age = now - as_utc(retrieved_at)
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


def _public_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """``metadata_json`` without the server's own path: ``fetched_from`` is the web
    address of a download, but the path of a file the operator supplied."""
    return {
        key: value
        for key, value in metadata.items()
        if key != "fetched_from" or str(value).startswith(("http://", "https://"))
    }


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


def _recency(run: IngestionRunRow | None) -> datetime:
    """When this run last settled; a run nobody can find sorts first."""
    if run is None:
        return datetime.min.replace(tzinfo=UTC)
    return settled_at(run)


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


def _read(
    dataset: Dataset, purpose: str, run: IngestionRunRow | None, **facts: Any
) -> AssetRead:
    return AssetRead(
        layer=purpose,
        dataset=dataset.title,
        provider=dataset.provider,
        attribution=dataset.attribution,
        license=dataset.licence,
        source_url=HttpUrl(dataset.url),
        ingest=(
            AssetIngest.model_validate(run, from_attributes=True)
            if run is not None
            else None
        ),
        **facts,
    )


#: What a legacy run's ``inputs`` say it read, by ``HEAT_DATASETS`` key
#: (``imagery.heat_inputs``): GRDI is legacy's own copies of SHDI and IMR on Earth
#: Engine, which are among the GUHVI assets with the coastlines.
_HEAT_INPUTS: dict[tuple[str, object], str] = {
    ("lcz", "zenodo"): "lcz",
    ("lcz", "earth_engine"): "lcz_ee",
    ("ages", "worldpop_r2025a"): "worldpop_age",
    ("ages", "worldpop_gp_100m"): "worldpop_ee",
    ("grdi", "legacy_open"): "grdi",
    ("grdi", "legacy_ee"): "guhvi",
    ("land_share", "osm_water_polygons"): "water",
    ("land_share", "guhvi_coastlines"): "guhvi",
}


def _heat_reads(project_backend: ProjectBackend) -> list[AssetRead]:
    """What the urban heat step read besides the satellite images and the season, by
    what its run that settled last says it read: a dataset it could not reach (no
    country WorldPop publishes, no copy of GRDI on the server) is not listed."""
    from ghsci.imagery import lcz

    source = next(
        (s for s in project_backend.source_catalog.list() if s.slot_name == URBAN_HEAT),
        None,
    )
    if source is None:
        return []
    runs = project_backend.ingestion_run.list_by_source(source.id, status="succeeded")
    if not runs:
        return []
    run = max(runs, key=_recency)
    said = run.details_json
    inputs = said.get("inputs") or {}
    people = said.get("worldpop") or {}
    releases = {
        "lcz": lcz.VERSION,
        "worldpop_age": f"{people.get('release')}, year {people.get('year')}",
        "grdi": (said.get("grdi") or {}).get("version"),
    }
    keys = [
        _HEAT_INPUTS.get((name, said.get("method") if value is True else value))
        for name, value in inputs.items()
    ]
    return [
        _read(HEAT_DATASETS[key], URBAN_HEAT, run, release=releases.get(key))
        for key in dict.fromkeys(keys)
        if key is not None
    ]


def _season_read(feature: Any, run: IngestionRunRow | None) -> AssetRead:
    """``heat_season``'s read: MODIS over the five calendar years before its year."""
    from ghsci.imagery.modis import YEARS_BEFORE

    facts = feature.attributes_json
    year = int(facts["year"])
    key = "modis_ee" if facts.get("method") == "legacy_ee" else "modis"
    return _read(
        HEAT_DATASETS[key],
        feature.type_slug,
        run,
        period_from=date(year - YEARS_BEFORE, 1, 1),
        period_to=date(year - 1, 12, 31),
    )


def asset_reads(project_backend: ProjectBackend) -> list[AssetRead]:
    """What the project read and kept no file of: the satellite scenes, one read
    per layer that has a current feature; MODIS, which the hot season was found in;
    and what urban heat read besides."""
    features = [
        feature
        for slug in (*LAYER_DATASETS, HEAT_SEASON)
        for feature in project_backend.feature.list_current_features(
            feature_type_slug=slug
        )
    ]
    runs = {
        run.id: run
        for run in project_backend.ingestion_run.list_by_ids(
            [feature.ingestion_run_id for feature in features]
        )
    }
    reads: list[AssetRead] = []
    for feature in features:
        facts = feature.attributes_json
        run = runs.get(feature.ingestion_run_id)
        if feature.type_slug == HEAT_SEASON:
            reads.append(_season_read(feature, run))
            continue
        start, end = facts.get("period") or (None, None)
        reads.append(
            _read(
                layer_dataset(feature.type_slug, facts.get("method")),
                feature.type_slug,
                run,
                period_from=start,
                period_to=date.fromisoformat(end) - timedelta(days=1) if end else None,
                scenes_found=facts.get("scenes_found", 0),
            )
        )
    return reads + _heat_reads(project_backend)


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
    """The project's file-asset inventory, newest-first, and what it read with no
    file recorded (``reads``). ``zone`` filters to one medallion zone. 409 ``pipeline_running`` while a run holds the
    project DB."""

    def _build() -> AssetListResponse:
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
            certification = population_certification(details)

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
                    format=row.format,
                    sha256=row.sha256,
                    size_bytes=row.size_bytes,
                    retrieved_at=row.created_at,
                    **{
                        k: certification.get(k) or getattr(source, k, None)
                        for k in ("provider", "title", "license", "attribution")
                    },
                    source_slot=source.slot_name if source is not None else None,
                    ingestion_run_id=row.ingestion_run_id,
                    metadata=_public_metadata(row.metadata_json),
                    source=(
                        _source_block(source, row.created_at, now=now)
                        if source is not None
                        else None
                    ),
                    spatial=_spatial(row),
                    ingest=(
                        AssetIngest.model_validate(run, from_attributes=True)
                        if run is not None
                        else None
                    ),
                    vintage=_vintage(details),
                )
            )
        # a scene is raw data, as a downloaded file is
        reads = asset_reads(project_backend) if zone in (None, "raw") else []
        return AssetListResponse(items=items, reads=reads)

    listed = await get_db_gate(request).run(_build, label="assets:list")
    payload = listed.model_dump(mode="json")
    return etagged_json(payload, request, cache_control=PRIVATE_REVALIDATE)


__all__ = ["router"]
