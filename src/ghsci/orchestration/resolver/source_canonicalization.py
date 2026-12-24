"""Backend-free apply-config validation + source canonicalization.

The **pure** half of the resolver (no project-DB writes): validate a
``ProjectConfig`` for apply, stage operator-supplied source files through the
uploads sandbox, and compute the canonical per-source params + content hash.
Run BEFORE ``open_project_backend`` so a rejected config
never creates a stranded project DB on disk (Codex M6 review #13).

The side-effecting half (feature-type / source-catalog provisioning) lives in
``apply_provisioning``; the param-shaping half in ``apply_resolution``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import canonical_digest
from ghsci.bundled_data import resolve_source_locator
from ghsci.catalog.resolution import resolve_source_selection
from ghsci.loaders.builtins._population_dataset_registry import (
    get_population_dataset,
)
from ghsci.settings.project_config import ProjectConfig, source_crs_for
from ghsci.settings.region import RegionFromBounds
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.uploads import (
    ensure_single_file_vector_upload,
    source_error_context,
    stage_source_file,
)


def _resolved_locator(value: Any, *, field_label: str) -> Any:
    """``package://`` bundled-asset locator → absolute path; else unchanged.

    The single ingress translation from the stable form configs store to the
    real path loaders/staging consume. A malformed locator is a config error,
    reported as such."""
    try:
        return resolve_source_locator(value)
    except ValueError as exc:
        raise UnresolvableConfigError(
            f"{field_label}: {exc}", context=source_error_context(field_label)
        ) from exc


# RegionFromFile carries provenance/UI fields (the human filename + size) that
# must NOT reach RegionLoader's FileSpec (``extra="forbid"``). Strip them from
# every region-file model_dump that feeds the loader — they live only in the
# config snapshot for lineage and in the web editor for re-display.
_REGION_FILE_PROVENANCE_FIELDS = frozenset({"original_filename", "size_bytes"})


class StaticApplyConfigResult(BaseModel):
    """Backend-free apply validation/canonicalization result."""

    model_config = ConfigDict(extra="forbid")

    canonical_pop_params: dict[str, Any]
    # OSM is mandatory, so this is always produced (Mode B has no staged
    # source_path but still carries the canonical osm params dict).
    canonical_osm_params: dict[str, Any]
    canonical_region_params: dict[str, Any] | None = None
    # One merged params dict per ``sources.gtfs`` entry (preset defaults +
    # user overrides via ``resolve_source_selection``), with each entry's
    # ``source_path`` replaced by a staged sandbox copy when ``uploads_dir``
    # is set — the same TOCTOU/symlink protection OSM and population get.
    canonical_gtfs_params: list[dict[str, Any]] = Field(default_factory=list)
    # The custom-areas file and its name column; ``None`` without a file.
    canonical_custom_areas_params: dict[str, Any] | None = None
    content_sha256: str | None = None
    staged_paths: list[str] = Field(default_factory=list)


def _region_file_spec(project_config: ProjectConfig) -> dict[str, Any]:
    """``RegionFromFile`` → RegionLoader FileSpec-shaped dict.

    Strips provenance/UI fields and fills ``source_crs`` from the
    project-level ``default_source_crs`` (EPSG:4326 when unset). The
    single derivation point used by both ``validate_static_apply_config``
    and the ``apply_resolution`` region-param builder, so the two can never
    drift.
    """
    from ghsci.settings.region import RegionFromFile

    region = project_config.region
    assert isinstance(region, RegionFromFile)
    spec = region.model_dump(
        mode="json",
        # ``buffer_m`` is a region-level acquisition concern forwarded as a
        # top-level RegionLoaderParams field (see ``apply_resolution``); it is
        # NOT a FileSpec field (``extra="forbid"``), so strip it here alongside
        # the provenance/UI fields.
        exclude={"kind", "buffer_m", *_REGION_FILE_PROVENANCE_FIELDS},
        exclude_none=True,
    )
    # One rule for a region file, here and in the preview: absent or empty falls back
    # to the project default, then EPSG:4326.
    spec["source_crs"] = source_crs_for(
        spec.get("source_crs"), project_config.default_source_crs
    )
    spec["path"] = _resolved_locator(spec["path"], field_label="region.path")
    return spec


def _canonical_gtfs_source_params(
    project_config: ProjectConfig,
    *,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
    staging_dir: Any | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[tuple[str, str | None]]]:
    """Canonicalize every ``sources.gtfs`` entry for apply.

    Per entry: merge preset defaults + user overrides via
    ``resolve_source_selection``, require ``source_path``, and (when
    ``uploads_dir`` is set) stage the feed .zip through the uploads
    sandbox — the same ``stage_source_file`` path the OSM PBF and the
    population raster go through, closing the identical TOCTOU/
    symlink-escape window for operator-supplied GTFS paths.

    Returns ``(params_list, staged_paths, content_hash_parts)``.
    """
    params_list: list[dict[str, Any]] = []
    staged: list[str] = []
    hash_parts: list[tuple[str, str | None]] = []
    if uploads_dir is not None and staging_dir is None:
        raise UnresolvableConfigError(
            "uploads_dir is set but staging_dir is not — cannot "
            "stage source_path safely."
        )
    for idx, entry in enumerate(project_config.sources.gtfs, start=1):
        entry_params = dict(resolve_source_selection(entry).params)
        if "source_path" in entry_params:
            entry_params["source_path"] = _resolved_locator(
                entry_params["source_path"],
                field_label=f"sources.gtfs[{idx}].params.source_path",
            )
        path = entry_params.get("source_path")
        fetch = entry_params.get("fetch")
        if not path and not fetch:
            raise UnresolvableConfigError(
                "GTFS source entries must declare 'source_path' (an uploaded "
                ".zip) or 'fetch' (a service-selected feed) in params",
                context=source_error_context("sources.gtfs["),
            )
        # A fetch entry carries no local path — GtfsLoader.resolve_runtime_params
        # downloads it at apply. Only uploaded paths go through the sandbox.
        if path and uploads_dir is not None:
            from ghsci.bundled_data import example_asset_paths

            staged_gtfs, gtfs_sha = stage_source_file(
                path,
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                field_label=f"sources.gtfs[{idx}].params.source_path",
                max_size_bytes=uploads_max_size_bytes,
                extra_allowed_paths=example_asset_paths(),
            )
            entry_params["source_path"] = staged_gtfs
            staged.append(staged_gtfs)
            hash_parts.append((f"gtfs_{idx}", gtfs_sha))
        params_list.append(entry_params)
    return params_list, staged, hash_parts


def _region_utm_crs(region: Any) -> str | None:
    """The UTM zone an empty ``metric_crs`` would pick for ``region``, when the
    region's geometry is in the config itself (bounds, WKT, GeoJSON); ``None`` for a
    file or a place, which are read only at run time.

    Only a suggestion for a refusal message: a region that cannot be read here is
    refused, with its own error, by the region loader."""
    import shapely.geometry

    from ghsci.roi._geometry import (
        geometry_from_geojson,
        geometry_from_wkt,
        resolve_metric_crs,
    )
    from ghsci.settings.region import RegionFromGeoJSON, RegionFromWKT

    try:
        if isinstance(region, RegionFromBounds):
            geom = shapely.geometry.box(*region.bbox)
        elif isinstance(region, RegionFromWKT):
            geom = geometry_from_wkt(region.wkt, region.crs)
        elif isinstance(region, RegionFromGeoJSON):
            geom = geometry_from_geojson(region.geojson)
        else:
            return None
        return resolve_metric_crs(geom, None)
    except Exception:  # noqa: BLE001 — a suggestion must never become a second error
        return None


def _combine_content_hashes(parts: list[tuple[str, str | None]]) -> str | None:
    present = [(name, digest) for name, digest in parts if digest is not None]
    if not present:
        return None
    if len(present) == 1 and present[0][0] == "population":
        # Preserve the existing one-file identity shape for the common path.
        return present[0][1]

    return canonical_digest(present)


def validate_static_apply_config(
    project_config: ProjectConfig,
    *,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
    staging_dir: Any | None = None,
) -> StaticApplyConfigResult:
    """Backend-free apply-config validation. Run BEFORE
    ``open_project_backend`` so a rejected config
    doesn't create a stranded project DB on disk (Codex M6 review
    #13). Returns a named result with canonical source params, staged paths,
    and a content hash for upload-mode identity checks:

    - ``canonical_pop_params``: the population params dict with
      ``source_path`` replaced by a staged copy when ``uploads_dir``
      is set.
    - ``canonical_osm_params``: same shape for the (mandatory) OSM source
      slot, preset defaults merged via ``resolve_source_selection``. When
      params include ``source_path`` (Mode A — operator-supplied PBF) it is
      replaced by a staged copy in uploads mode, closing the same TOCTOU +
      symlink-escape window for the OSM PBF that the population sandbox
      closes for the raster (M10.7.1 review).
    - ``canonical_region_params``: region file params with ``source_crs``
      filled and ``path`` replaced by a staged copy in uploads mode.
    - ``canonical_gtfs_params``: one merged params dict per ``sources.gtfs``
      entry, each ``source_path`` staged in uploads mode (same sandbox as
      OSM/population).
    - ``content_sha256``: SHA-256 identity material for staged bytes when
      ``uploads_dir`` is set, ``None`` otherwise. Population, OSM,
      region-file, and GTFS hashes all contribute when present so the apply
      identity changes if any staged source's bytes change.

    Raises ``UnresolvableConfigError`` on any v1-unsupported config
    shape or sandbox violation."""
    from ghsci.settings.region import (
        RegionFromFile,
        RegionFromGeoJSON,
        RegionFromPlace,
        RegionFromWKT,
    )

    if not isinstance(
        project_config.region,
        RegionFromBounds
        | RegionFromFile
        | RegionFromPlace
        | RegionFromWKT
        | RegionFromGeoJSON,
    ):
        raise UnresolvableConfigError(
            "v1 apply supports region: kind in {bounds, file, place, wkt, geojson}; "
            f"got kind={project_config.region.kind!r}.",
            context=source_error_context("region."),
        )

    # (The slice-1 "walking only" gate is lifted: the travel-mode dimension now
    # stamps ``street_network.profile`` on every indicator result_set
    # (``ResolvedApplyArgs.network_mode``), so cycling/driving results are
    # self-describing and coexist with walking — no longer mislabeled.)

    # Optional ``metric_crs`` must be a PROJECTED (metric) CRS: it is the network's
    # ``target_crs`` (graph projection + consolidation tolerances measured in
    # metres) and the region-buffer CRS. A geographic CRS (e.g. EPSG:4326)
    # would silently compute those in degrees. ``CRSReference`` only checks the
    # ``AUTHORITY:CODE`` shape, so enforce the projected requirement here. Whether
    # it is in metres and measures the region true to scale (Web Mercator does not,
    # away from the equator) needs the region, so ``resolve_metric_crs`` checks
    # that wherever a loader projects into it.
    if project_config.metric_crs is not None:
        import pyproj

        try:
            _metric_crs = pyproj.CRS(project_config.metric_crs.id)
        except pyproj.exceptions.CRSError as exc:
            raise UnresolvableConfigError(
                f"metric_crs {project_config.metric_crs.id!r} is not a resolvable "
                f"CRS ({exc})."
            ) from exc
        if not _metric_crs.is_projected:
            utm = _region_utm_crs(project_config.region)
            raise UnresolvableConfigError(
                f"metric_crs must be a projected (metric) CRS — the street network is "
                f"built and consolidated in metres and the region buffer is metric. "
                f"Got {project_config.metric_crs.id!r} (geographic). "
                + (
                    f"Use the study area's UTM zone, {utm}, or leave metric_crs "
                    f"empty to pick it automatically."
                    if utm is not None
                    else "Use the study area's UTM zone, or leave metric_crs empty "
                    "to pick it automatically."
                ),
                context={
                    "error_code": "metric_crs_invalid",
                    **({"suggested_crs": utm} if utm is not None else {}),
                },
            )

    # Note: antimeridian-crossing bboxes (west > east) are rejected
    # at ProjectConfig construction time by RegionFromBounds's
    # Pydantic validator — no resolver-level guard needed. For
    # transpacific regions, operators use region.kind='file' with a
    # polygon that wraps the antimeridian via valid GeoJSON.
    if (
        isinstance(project_config.region, RegionFromPlace)
        and project_config.region.osm_type is None
    ):
        raise UnresolvableConfigError(
            "v1 apply requires region.kind='place' to pin osm_type and osm_id "
            "for reproducible boundary resolution. Use ROI/place lookup for "
            "exploration, then save the resolved OSM identity in project config.",
            context=source_error_context("region."),
        )
    # custom_data sources have no loader wired into the apply chain yet.
    # Reject loudly instead of validating + snapshotting them and then
    # silently ignoring them mid-apply (the user would believe their data
    # contributed to the results).
    if project_config.sources.custom_data:
        raise UnresolvableConfigError(
            "custom_data sources are not yet supported at apply — remove "
            "them from sources.custom_data or wait for a release that wires "
            "them into the loader chain.",
            context={"error_code": "custom_data_unsupported"},
        )

    # Resolve the population SourceSelection so a preset's ``default_params``
    # (e.g. a ``worldpop_r2025a`` preset carrying ``fetch``) is merged in — the
    # apply path otherwise reads the RAW config params and a preset-only source
    # would arrive empty. ``preset=None`` is a no-op (upload/custom sources
    # unchanged); the merge is shallow, so a ``fetch`` value must be complete.
    pop_params = dict(
        resolve_source_selection(project_config.sources.population).params
    )
    # UI-only provenance (the original upload filename / size) rides in
    # ``params`` so the Population upload field can re-show the file after a
    # reload; strip it before the raster loader (``RasterGridLoaderParams`` is
    # ``extra="forbid"``) and before it can perturb the apply idempotency key —
    # mirrors the region loader excluding its own provenance fields. The full
    # provenance still lives in the snapshot's ``config_json``.
    #
    # Lattice and value knobs now live in the typed ``aggregation`` /
    # ``population`` sections (threaded by the resolver), so strip any that an
    # older draft left in the source params — otherwise the stale value would
    # override the typed section in the resolver's last-wins spread. This
    # source selection carries SOURCE identity only (``fetch`` /
    # ``source_path``).
    for _stale in (
        "original_filename",
        "size_bytes",
        "threshold",
        "round_value",
        "grid_method",
        "grid_size_m",
        "grid_crs",
        "active_grid_name",
    ):
        pop_params.pop(_stale, None)
    if "source_path" in pop_params:
        pop_params["source_path"] = _resolved_locator(
            pop_params["source_path"],
            field_label="sources.population.params.source_path",
        )
    if "source_path" not in pop_params and "fetch" not in pop_params:
        raise UnresolvableConfigError(
            "No population raster has been provided. Upload a population "
            "GeoTIFF in the Population section, choose a dataset to auto-"
            "download (GHSL / WorldPop), or set "
            "sources.population.params.source_path to a server-side raster, "
            "before applying.",
            context=source_error_context("sources.population."),
        )
    # WorldPop country is resolved at loader runtime from the resolved region
    # feature when no explicit project.country override is present.
    # OSM is mandatory (ProjectSources.osm is required) — always present.
    # Resolved (not raw) so a preset-backed OSM source's ``default_params``
    # (e.g. ``osm_geofabrik_planet_latest`` pinning the extract provider)
    # reach the loader instead of being silently dropped.
    osm_params: dict[str, Any] = dict(
        resolve_source_selection(project_config.sources.osm).params
    )
    if "source_path" in osm_params:
        osm_params["source_path"] = _resolved_locator(
            osm_params["source_path"],
            field_label="sources.osm.params.source_path",
        )

    region_params: dict[str, Any] | None = None
    if isinstance(project_config.region, RegionFromFile):
        region_params = _region_file_spec(project_config)

    custom_areas = project_config.custom_areas
    custom_areas_params: dict[str, Any] | None = None
    if custom_areas is not None:
        areas_path = _resolved_locator(
            custom_areas.path, field_label="custom_areas.path"
        )
        ensure_single_file_vector_upload(areas_path, field_label="custom_areas.path")
        custom_areas_params = {
            "source_path": areas_path,
            "name_column": custom_areas.name_column,
            "layer": custom_areas.layer,
            "where": custom_areas.where,
            "source_crs": source_crs_for(
                custom_areas.source_crs, project_config.default_source_crs
            ),
        }

    pop_sha256: str | None = None
    osm_sha256: str | None = None
    region_sha256: str | None = None
    custom_areas_sha256: str | None = None
    staged_paths: list[str] = []
    if uploads_dir is not None:
        if staging_dir is None:
            raise UnresolvableConfigError(
                "uploads_dir is set but staging_dir is not — cannot "
                "stage source_path safely."
            )
        # ``example_asset_paths()`` = the app's own bundled example files
        # (exact paths, never a root) — the Las Palmas example's shipped
        # population tile, PBF, and region polygon live outside uploads_dir
        # by design.
        from ghsci.bundled_data import example_asset_paths

        # Only an uploaded raster has a local file to sandbox. A ``fetch``
        # source has no source_path here — the loader downloads it at run time.
        if "source_path" in pop_params:
            staged_pop, pop_sha256 = stage_source_file(
                pop_params["source_path"],
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                max_size_bytes=uploads_max_size_bytes,
                extra_allowed_paths=example_asset_paths(),
            )
            pop_params["source_path"] = staged_pop
            staged_paths.append(staged_pop)

        # Stage the OSM PBF too if Mode A is in use. Mode B (auto-
        # fetch via aoi_bbox) doesn't have a local file to sandbox.
        if "source_path" in osm_params:
            staged_osm, osm_sha256 = stage_source_file(
                osm_params["source_path"],
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                field_label="sources.osm.params.source_path",
                max_size_bytes=uploads_max_size_bytes,
                extra_allowed_paths=example_asset_paths(),
            )
            osm_params["source_path"] = staged_osm
            staged_paths.append(staged_osm)

        if region_params is not None:
            ensure_single_file_vector_upload(
                region_params["path"], field_label="region.path"
            )
            staged_region, region_sha256 = stage_source_file(
                region_params["path"],
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                field_label="region.path",
                max_size_bytes=uploads_max_size_bytes,
                extra_allowed_paths=example_asset_paths(),
            )
            region_params["path"] = staged_region
            staged_paths.append(staged_region)

        if custom_areas_params is not None:
            staged_areas, custom_areas_sha256 = stage_source_file(
                custom_areas_params["source_path"],
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                field_label="custom_areas.path",
                max_size_bytes=uploads_max_size_bytes,
                extra_allowed_paths=example_asset_paths(),
            )
            custom_areas_params["source_path"] = staged_areas
            staged_paths.append(staged_areas)

        # The POI rule files are read by the loader where they are (one of
        # the three is a directory, so they are not staged): they stay in
        # the sandbox like every other path of the settings.
        root = Path(uploads_dir).resolve(strict=False)
        for name in ("who_destinations_path", "layer2_overlay_path", "id_presets_dir"):
            value = getattr(project_config.poi, name)
            if value is not None and not Path(value).resolve().is_relative_to(root):
                raise UnresolvableConfigError(
                    f"poi.{name} resolves outside the configured uploads directory."
                )

    if project_config.aggregation.method == "canonical":
        dataset_id = pop_params.get("dataset_id")
        semantics = pop_params.get("value_semantics")
        if not isinstance(dataset_id, str):
            raise UnresolvableConfigError(
                "canonical population allocation requires sources.population.params."
                "dataset_id (built-in presets provide it automatically; for any "
                "other raster declare 'custom:<sha256>', or set "
                "aggregation.method='metric_regular' for a custom fishnet)",
                context=source_error_context("sources.population."),
            )
        try:
            certification = get_population_dataset(dataset_id)
        except KeyError as exc:
            raise UnresolvableConfigError(
                str(exc.args[0]), context=source_error_context("sources.population.")
            ) from None
        if semantics != "count" or certification.value_semantics != "count":
            raise UnresolvableConfigError(
                "canonical Phase 2 supports value_semantics='count' only",
                context=source_error_context("sources.population."),
            )
        if certification.certification_kind == "operator_declared":
            declared_digest = dataset_id.removeprefix("custom:")
            if pop_sha256 is not None and declared_digest != pop_sha256:
                raise UnresolvableConfigError(
                    "custom population dataset_id digest does not match the staged "
                    f"source bytes: declared {declared_digest}, computed {pop_sha256}",
                    context=source_error_context("sources.population."),
                )

    # GTFS feeds: merge preset defaults, require source_path, and stage each
    # feed .zip through the uploads sandbox (no-op staging when uploads_dir is
    # None). Same posture as the population raster + OSM PBF above.
    gtfs_params, gtfs_staged, gtfs_hash_parts = _canonical_gtfs_source_params(
        project_config,
        uploads_dir=uploads_dir,
        uploads_max_size_bytes=uploads_max_size_bytes,
        staging_dir=staging_dir,
    )
    staged_paths.extend(gtfs_staged)

    content_sha256 = _combine_content_hashes(
        [
            ("population", pop_sha256),
            ("osm", osm_sha256),
            ("region", region_sha256),
            ("custom_areas", custom_areas_sha256),
            *gtfs_hash_parts,
        ]
    )

    return StaticApplyConfigResult(
        canonical_pop_params=pop_params,
        canonical_osm_params=osm_params,
        canonical_region_params=region_params,
        canonical_gtfs_params=gtfs_params,
        canonical_custom_areas_params=custom_areas_params,
        content_sha256=content_sha256,
        staged_paths=staged_paths,
    )


__all__ = [
    "StaticApplyConfigResult",
    "validate_static_apply_config",
]
