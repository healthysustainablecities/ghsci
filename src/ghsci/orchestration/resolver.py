"""Resolve a project's snapshot into orchestrator arguments.

Per ``12_ORCHESTRATION.md`` "DAG construction (at apply time)": the
apply path picks a set of indicators from the snapshot's intent,
walks back to the loaders that produce their inputs, and prepares
``sources`` + ``params_by_role`` for each loader.

Slice-2 scope (matching the M5 acceptance ledger — population
vertical slice only):

- The indicator selection is **filtered by feasibility against the
  loader chain in this apply** (per the architecture's planner
  contract: read-only metadata work, no canonical I/O). An
  indicator is schedulable iff every declared input
  (``FeatureInput`` / ``ObservationInput`` / ``IndicatorResultInput``)
  can be satisfied by:

    1. A loader in this apply (via its ``LoaderSpec.produces_*``
       declarations), OR
    2. Existing project state (features / observations / current
       succeeded indicator result_sets from prior applies), OR
    3. Another indicator that is itself schedulable (transitive,
       with cycle detection).

  Composite indicators (Family 3 / Family 4 / Family 5) are
  satisfiable only when their full upstream chain bottoms out in
  loader-produced or already-present data. This closes the M10.4
  regression where 25 newly-registered indicators were auto-
  scheduled by every apply, failing because their leaf inputs
  (sample_point distances, AccessibilityLoader densities) weren't
  produced by the population apply's loader chain. Per-indicator
  override via ``ApplyRequest.indicator_selection`` lands when the
  API surface needs to subset further.
- The loader chain is the topological closure of the indicator's
  inputs — for ``population_per_sqkm`` this is ``[RegionLoader,
  RasterGridLoader]``, resolved by ``build_apply_dag``. (Pre-M10.6.4
  it was ``[RegionLoader, GridLoader, GhsPopLoader]`` — the synthetic-
  grid + zonal-stats pattern. Replaced by the raster-native pattern
  where each raster pixel IS a grid_cell, no separate tessellation
  needed.)
- Feature types (``region``, ``grid_cell``) are upserted on demand
  by the resolver. Real catalog-driven types land when the
  feature-type registry expands.
- Data sources are auto-registered via
  ``SourceCatalogRepository.register_or_get_source`` keyed on the
  loader's ``integration_role``; ``SourceSelection.params`` from
  the project config carries loader-specific knobs (``source_path``,
  ``cell_size_deg``).
- ``params_by_role`` is built from ``ProjectConfig.region``
  (``bounds`` / ``file`` / ``place``) + ``SourceSelection.params``.

Anything outside this v1 envelope (scenario-overlay materialization
knobs) raises ``UnresolvableConfigError`` so the API surface returns a
400 with a clear "not yet supported" detail rather than silently
erroring mid-apply.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import canonical_digest
from ghsci.catalog.resolution import resolve_source_selection
from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import (
    REGION_BUFFERED_SOURCE_RECORD_REF,
    REGION_SOURCE_RECORD_REF,
    RegionLoader,
)
from ghsci.settings.metadata import DatasetMetadata
from ghsci.settings.project_config import ProjectConfig
from ghsci.settings.region import RegionFromBounds
from ghsci.storage.errors import (
    UnresolvableConfigError as UnresolvableConfigError,  # explicit re-export
)
from ghsci.storage.ids import DataSourceId
from ghsci.uploads import ensure_single_file_vector_upload, stage_source_file

# ``UnresolvableConfigError`` now lives in ``ghsci.storage.errors`` (imported
# above) so the shared ``ghsci.uploads`` staging helpers can raise it without
# importing the resolver. It is re-exported here for back-compat — existing
# ``from ghsci.orchestration.resolver import UnresolvableConfigError`` callers
# keep working.


# Citation fallback for derived chain links that have no external
# upstream attribution (region, network, sample_points, poi,
# open_space, accessibility — all produced from the project's own
# inputs). Distinct from OSM/GTFS citations, which carry the
# upstream dataset's real attribution.
_CITATION_FALLBACK = {
    "title": "auto-registered",
    "attribution": "auto-registered",
    "license": "CC0-1.0",
    "citations": ["auto-registered"],
}


def _citation(
    meta: DatasetMetadata | None,
    *,
    fallback: dict[str, Any] = _CITATION_FALLBACK,
) -> dict[str, Any]:
    """Source-catalog ``citation`` dict from dataset metadata.

    The single assembly point for the ``{"title", "attribution",
    "license", "citations"}`` shape ``register_or_get_source`` expects —
    OSM, GTFS, and population all route through here so the keys can
    never drift between call sites. ``meta`` should be the RESOLVED
    metadata (``resolve_source_selection(...).metadata``) so preset-backed
    sources carry the preset's provenance, not a hardcoded fallback.
    """
    if meta is None:
        return dict(fallback)
    return {
        "title": meta.title,
        "attribution": meta.attribution,
        "license": meta.license,
        "citations": list(meta.citations),
    }


class ResolvedApplyArgs(BaseModel):
    """Output of ``resolve_apply_args``.

    Apply runs are **ingest-only**: they carry the loader chain and no
    indicator slugs. Indicator computation is a separate
    ``indicator_only`` run resolved via ``resolve_indicator_run_args``.
    """

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    loader_classes: list[type]
    sources: dict[str, DataSourceId]
    params_by_role: dict[str, dict[str, Any]]
    network_mode: str
    """Travel-mode run dimension for this apply (= ``street_network.profile``).
    Stamped on every indicator result_set so walk/bike/car results coexist."""


class IndicatorRunArgs(BaseModel):
    """Output of ``resolve_indicator_run_args`` (an ``indicator_only`` run)."""

    model_config = ConfigDict(extra="forbid")

    indicator_slugs: list[str]
    """Schedulable slugs in topological order (composites after deps)."""
    network_mode: str
    """Travel-mode run dimension (= ``street_network.profile``)."""
    params_by_slug: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """Per-indicator project parameters (the indicator analogue of
    ``params_by_role``): slug → params dict, threaded into the worker's
    ``parameters_json``. Populated from ``project_config.indicators.overrides``
    (validated + merged over each indicator's parameter-model defaults). Empty
    for indicators that take only spec defaults."""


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
    content_sha256: str | None = None
    staged_paths: list[str] = Field(default_factory=list)


# RegionFromFile carries provenance/UI fields (the human filename + size) that
# must NOT reach RegionLoader's FileSpec (``extra="forbid"``). Strip them from
# every region-file model_dump that feeds the loader — they live only in the
# config snapshot for lineage and in the web editor for re-display.
_REGION_FILE_PROVENANCE_FIELDS = frozenset({"original_filename", "size_bytes"})


def _region_file_spec(project_config: ProjectConfig) -> dict[str, Any]:
    """``RegionFromFile`` → RegionLoader FileSpec-shaped dict.

    Strips provenance/UI fields and fills ``source_crs`` from the
    project-level ``default_source_crs`` (EPSG:4326 when unset). The
    single derivation point used by both ``validate_static_apply_config``
    and the ``resolve_apply_args`` fallback path, so the two can never
    drift.
    """
    from ghsci.settings.region import RegionFromFile

    region = project_config.region
    assert isinstance(region, RegionFromFile)
    spec = region.model_dump(
        mode="json",
        # ``buffer_m`` is a region-level acquisition concern forwarded as a
        # top-level RegionLoaderParams field (see ``resolve_apply_args``); it is
        # NOT a FileSpec field (``extra="forbid"``), so strip it here alongside
        # the provenance/UI fields.
        exclude={"kind", "buffer_m", *_REGION_FILE_PROVENANCE_FIELDS},
        exclude_none=True,
    )
    if "source_crs" not in spec:
        # Source CRS is an input interpretation hint for CRS-less files only.
        # It must stay separate from metric_crs, which is an operation CRS
        # for workflows that need projected coordinates.
        default_source_crs = project_config.default_source_crs
        spec["source_crs"] = (
            default_source_crs.id if default_source_crs is not None else "EPSG:4326"
        )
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
        path = entry_params.get("source_path")
        if not path:
            raise UnresolvableConfigError(
                "GTFS source entries must declare 'source_path' "
                "(path to the GTFS .zip) in params",
            )
        if uploads_dir is not None:
            staged_gtfs, gtfs_sha = stage_source_file(
                path,
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                field_label=f"sources.gtfs[{idx}].params.source_path",
                max_size_bytes=uploads_max_size_bytes,
            )
            entry_params["source_path"] = staged_gtfs
            staged.append(staged_gtfs)
            hash_parts.append((f"gtfs_{idx}", gtfs_sha))
        params_list.append(entry_params)
    return params_list, staged, hash_parts


def _combine_content_hashes(parts: list[tuple[str, str | None]]) -> str | None:
    present = [(name, digest) for name, digest in parts if digest is not None]
    if not present:
        return None
    if len(present) == 1 and present[0][0] == "population":
        # Preserve the existing one-file identity shape for the common path.
        return present[0][1]

    return canonical_digest(present)


def _resolve_schedulable_indicator_slugs(
    *,
    loader_classes: list[type],
    project_backend: Any,
    params_by_role: dict[str, dict[str, Any]] | None = None,
    network_mode: str | None = None,
) -> list[str]:
    """Filter the registered indicator catalog to those whose
    declared inputs are satisfiable in this apply.

    Per ``10_INDICATOR_EXECUTION.md`` "Planner contract": this is
    pure read-only metadata work — the function inspects each
    indicator's ``inputs`` and decides whether they can be
    satisfied by (a) a loader in this apply that declares the
    matching ``produces_*``, (b) data already present in the
    project from prior applies, or (c) another schedulable
    indicator (transitive, cycle-safe).

    Returns slugs in topological order so the orchestrator can
    schedule composites strictly after their dependencies.

    Indicators whose inputs cannot be satisfied are omitted (not
    failed): per the architecture's planner contract, scheduling
    an unrunnable indicator is a planner error to be avoided, not
    a worker error to be reported. The caller can still request
    those indicators explicitly (future
    ``ApplyRequest.indicator_selection``); when explicitly
    requested, the planner instead emits a ``block`` decision so
    the API can return a clear 4xx.
    """
    from ghsci.indicators.idl import (
        AssetInput,
        FeatureInput,
        IndicatorResultInput,
        ObservationInput,
        ParameterInput,
    )

    # ---- 1. Gather producer/availability sets ---------------------

    produced_feature_types: set[str] = set()
    produced_observation_keys: set[str] = set()
    for cls in loader_classes:
        spec = getattr(cls, "__loader_spec__", None)
        if spec is None:
            continue
        produced_feature_types.update(spec.produces_feature_types)
        produced_observation_keys.update(spec.produces_observation_keys)
        # Per-instance ``attribute_key`` augments the static spec
        # for general-purpose loaders (e.g. RasterGridLoader, which
        # is configurable for any raster product). The static spec
        # can't enumerate every possible attribute key; the planner
        # must additionally consider what the resolved params will
        # cause the loader to emit. Without this, a pop-configured
        # RasterGridLoader instance writes ``population_total``
        # observations but the planner thinks no loader produces
        # them and silently schedules zero indicators (Codex M10.6.4
        # round-2 finding #1).
        if params_by_role is not None:
            instance_params = params_by_role.get(spec.integration_role, {})
            instance_attr_key = instance_params.get("attribute_key")
            if isinstance(instance_attr_key, str):
                produced_observation_keys.add(instance_attr_key)

    # Project state from prior applies. Reads are best-effort —
    # missing list/list_attribute_keys methods are treated as
    # "nothing prior" rather than blocking the resolver.
    available_feature_types: set[str] = set()
    try:
        for ft in project_backend.feature_type.list():
            available_feature_types.add(ft.type_slug)
    except (AttributeError, NotImplementedError):
        pass

    # Per-ObservationInput / per-IndicatorResultInput lookups
    # against prior project state are issued lazily inside the
    # feasibility loop below — one short query per declared input
    # via the protocol's existing read methods
    # (``list_current_observations`` / ``find_current_succeeded_result_set``).
    # Bulk pre-enumeration would require a new repository
    # capability and is unnecessary at the catalog sizes the v1
    # planner sees (≤ ~30 indicators × ≤ 4 inputs each).

    # ---- 2. Topo-sort indicator specs by IndicatorResultInput edges -

    specs_by_slug = {s.slug: s for s in indicator_registry.all_specs()}

    def _deps(slug: str) -> list[str]:
        spec = specs_by_slug[slug]
        return [
            inp.dependency_indicator_slug
            for inp in spec.inputs.values()
            if isinstance(inp, IndicatorResultInput)
        ]

    ordered: list[str] = []
    visited: dict[str, str] = {}  # slug -> "visiting" | "done"
    for slug in specs_by_slug:
        # Iterative DFS to avoid recursion limits on large catalogs
        # AND to detect cycles cleanly (cycles raise; sync-time
        # validation should already have rejected them, but defend
        # in depth).
        stack = [(slug, iter(_deps(slug)))]
        while stack:
            cur, it = stack[-1]
            if visited.get(cur) == "done":
                stack.pop()
                continue
            visited.setdefault(cur, "visiting")
            try:
                nxt = next(it)
                if nxt not in specs_by_slug:
                    continue  # dependency not registered; will fail below
                if visited.get(nxt) == "visiting":
                    raise UnresolvableConfigError(
                        f"indicator dependency cycle detected: {nxt!r} "
                        f"is reachable from itself via {cur!r}"
                    )
                if visited.get(nxt) != "done":
                    stack.append((nxt, iter(_deps(nxt))))
            except StopIteration:
                visited[cur] = "done"
                ordered.append(cur)
                stack.pop()

    # ---- 3. Feasibility pass (in topo order) ----------------------

    schedulable: set[str] = set()

    def _feature_input_ok(inp: FeatureInput) -> bool:
        # An optional input (``required=False``) never blocks scheduling — its
        # feature type may legitimately be absent (e.g. a no-GTFS project has no
        # ``pt_stop`` features); the kernel handles the empty set. Required
        # inputs must be produced in this run or already present from a prior one.
        if not inp.required:
            return True
        return (
            inp.feature_type_slug in produced_feature_types
            or inp.feature_type_slug in available_feature_types
        )

    def _observation_present_in_prior_state(
        attribute_key: str, feature_type_slug: str
    ) -> bool:
        """Probe whether at least one current observation exists
        in the project for this (attribute_key, feature_type_slug).

        Uses ``list_current_observations`` (the existing protocol
        method); short-circuits on the first row. Treats repository
        errors as "not present" — better to under-schedule than to
        crash the planner on a transient backend issue.
        """
        try:
            rows = project_backend.observation.list_current_observations(
                attribute_key=attribute_key,
                feature_type_slug=feature_type_slug,
                scenario_id=None,
                # Presence probe only — fetch one row, not the whole table.
                # The DuckDB adapter otherwise fetchall()s and materializes
                # every matching ObservationRow just for this bool().
                limit=1,
            )
        except (AttributeError, NotImplementedError):
            return False
        return bool(rows)

    def _observation_input_ok(inp: ObservationInput) -> bool:
        # An optional input never blocks scheduling — mirrors
        # ``_feature_input_ok``. The IDL ``required`` flag applies to every
        # input kind; the kernel handles the absent value (e.g. a soft-
        # threshold scorer reads a missing distance as "no access").
        if not inp.required:
            return True
        if inp.feature_type_slug is None:
            return False
        if inp.attribute_key in produced_observation_keys:
            # Loader-side declaration matches; assume it lands on
            # the right feature type (loader spec doesn't carry
            # per-attribute feature_type pinning today).
            return True
        return _observation_present_in_prior_state(
            inp.attribute_key, inp.feature_type_slug
        )

    def _upstream_result_present_in_prior_state(slug: str) -> bool:
        """Probe whether the upstream indicator has a current
        succeeded result_set in the project **for this apply's travel
        mode** — matches the worker's own resolution path for
        ``IndicatorResultInput`` (per ``10_INDICATOR_EXECUTION.md``
        "Worker contract" item 2), which looks results up by
        ``network_mode``. Passing the current ``network_mode`` keeps the
        planner's prior-state feasibility check consistent with what the
        worker will actually find at execution time (a walking baseline
        does not satisfy a cycling apply's upstream dependency).
        """
        try:
            rs = project_backend.indicator_result.find_current_succeeded_result_set(
                indicator_slug=slug,
                scenario_id=None,
                network_mode=network_mode,
            )
        except (AttributeError, NotImplementedError):
            return False
        return rs is not None

    def _result_input_ok(inp: IndicatorResultInput) -> bool:
        # An optional input never blocks scheduling — mirrors
        # ``_feature_input_ok`` / ``_observation_input_ok``.
        if not inp.required:
            return True
        # Either the upstream is scheduled to run in this apply
        # (clause c — transitive feasibility), OR a current
        # succeeded result_set already exists from a prior apply
        # (clause b — prior project state).
        if inp.dependency_indicator_slug in schedulable:
            return True
        return _upstream_result_present_in_prior_state(inp.dependency_indicator_slug)

    for slug in ordered:
        spec = specs_by_slug[slug]
        ok = True
        for inp in spec.inputs.values():
            if isinstance(inp, FeatureInput):
                ok = _feature_input_ok(inp)
            elif isinstance(inp, ObservationInput):
                ok = _observation_input_ok(inp)
            elif isinstance(inp, IndicatorResultInput):
                ok = _result_input_ok(inp)
            elif isinstance(inp, AssetInput | ParameterInput):
                # AssetInput / ParameterInput are not yet supported
                # by the v1 worker (see worker.py docstring); treat
                # as not-satisfiable so we don't schedule something
                # the worker can't run.
                ok = False
            if not ok:
                break
        if ok:
            schedulable.add(slug)

    # Return in topo order so composites schedule after deps.
    return [s for s in ordered if s in schedulable]


def validate_static_apply_config(
    project_config: ProjectConfig,
    *,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
    staging_dir: Any | None = None,
) -> StaticApplyConfigResult:
    """Backend-free apply-config validation. Run BEFORE
    ``save_intent`` / ``open_project_backend`` so a rejected config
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
            f"got kind={project_config.region.kind!r}."
        )

    # (The slice-1 "walking only" gate is lifted: the travel-mode dimension now
    # stamps ``street_network.profile`` on every indicator result_set
    # (``ResolvedApplyArgs.network_mode``), so cycling/driving results are
    # self-describing and coexist with walking — no longer mislabeled.)

    # Optional ``metric_crs`` must be a PROJECTED (metric) CRS: it is the network's
    # ``target_crs`` (graph projection + consolidation tolerances measured in
    # metres) and the region-buffer CRS. A geographic CRS (e.g. EPSG:4326)
    # would silently compute those in degrees. ``CRSReference`` only checks the
    # ``AUTHORITY:CODE`` shape, so enforce the projected requirement here.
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
            raise UnresolvableConfigError(
                f"metric_crs must be a projected (metric) CRS — the street network is "
                f"built and consolidated in metres and the region buffer is metric. "
                f"Got {project_config.metric_crs.id!r} (geographic). Use a local UTM "
                f"zone (e.g. EPSG:32628) or EPSG:3857."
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
            "exploration, then save the resolved OSM identity in project config."
        )
    # custom_data sources have no loader wired into the apply chain yet.
    # Reject loudly instead of validating + snapshotting them and then
    # silently ignoring them mid-apply (the user would believe their data
    # contributed to the results).
    if project_config.sources.custom_data:
        raise UnresolvableConfigError(
            "custom_data sources are not yet supported at apply — remove "
            "them from sources.custom_data or wait for a release that wires "
            "them into the loader chain."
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
    for _ui_only in ("original_filename", "size_bytes"):
        pop_params.pop(_ui_only, None)
    if "source_path" not in pop_params and "fetch" not in pop_params:
        raise UnresolvableConfigError(
            "No population raster has been provided. Upload a population "
            "GeoTIFF in the Population section, choose a dataset to auto-"
            "download (GHSL / WorldPop), or set "
            "sources.population.params.source_path to a server-side raster, "
            "before applying."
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

    region_params: dict[str, Any] | None = None
    if isinstance(project_config.region, RegionFromFile):
        region_params = _region_file_spec(project_config)

    pop_sha256: str | None = None
    osm_sha256: str | None = None
    region_sha256: str | None = None
    staged_paths: list[str] = []
    if uploads_dir is not None:
        if staging_dir is None:
            raise UnresolvableConfigError(
                "uploads_dir is set but staging_dir is not — cannot "
                "stage source_path safely."
            )
        # Only an uploaded raster has a local file to sandbox. A ``fetch``
        # source has no source_path here — the loader downloads it at run time.
        if "source_path" in pop_params:
            staged_pop, pop_sha256 = stage_source_file(
                pop_params["source_path"],
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                max_size_bytes=uploads_max_size_bytes,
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
            )
            region_params["path"] = staged_region
            staged_paths.append(staged_region)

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
            *gtfs_hash_parts,
        ]
    )

    return StaticApplyConfigResult(
        canonical_pop_params=pop_params,
        canonical_osm_params=osm_params,
        canonical_region_params=region_params,
        canonical_gtfs_params=gtfs_params,
        content_sha256=content_sha256,
        staged_paths=staged_paths,
    )


def _wire_osm_chain(
    *,
    project_config: ProjectConfig,
    project_backend: Any,
    loader_classes: list[type],
    sources_dict: dict[str, DataSourceId],
    params_by_role: dict[str, dict[str, Any]],
    osm_params_canonical: dict[str, Any] | None,
    gtfs_params_canonical: list[dict[str, Any]],
) -> None:
    """Wire the OSM-dependent loader chain into the resolver's
    accumulators. OSM is a mandatory source, so this always runs.

    Extracted from ``resolve_apply_args`` so the 300-LOC OSM-chain
    block has its own audit boundary; the resolver's primary
    responsibility (mapping ProjectConfig to ResolvedApplyArgs) stays
    legible. The function mutates ``loader_classes``, ``sources_dict``
    and ``params_by_role`` in place — that matches the surrounding
    accumulator pattern and avoids a return-value contortion for a
    function whose sole caller is the resolver.

    Side effects:

    - Upserts feature types: network, sample_point, poi, open_space,
      pt_stop. Idempotent.
    - Bootstraps the Layer A walkability benchmark observations.
    - Registers source-catalog rows for osm, network, sample_points,
      poi, open_space, and (when configured) gtfs.
    - Extends ``loader_classes`` with OsmLoader, NetworkLoader,
      SamplePointLoader, PoiLoader, OpenSpaceLoader and (when configured)
      GtfsLoader. The accessibility computation is no longer a loader — it
      runs as scalar ``direct`` indicators in the compute run.
    - Populates ``params_by_role`` for every wired loader.

    Raises ``UnresolvableConfigError`` on GTFS config errors
    (missing or divergent representative_date — missing source_path is
    rejected earlier, by ``_canonical_gtfs_source_params``).

    Always runs — OSM is a mandatory source (``ProjectSources.osm`` is
    required), so there is no population-only short-circuit.
    """
    # Acquisition loaders read the buffered region when a buffer is configured
    # (RegionLoader emits ``project_region_buffered``); otherwise the unbuffered
    # analysis region. RasterGridLoader (population grid / analysis) always
    # stays on the unbuffered ``project_region``.
    acquisition_region_record_ref = (
        REGION_BUFFERED_SOURCE_RECORD_REF
        if project_config.region.buffer_m > 0
        else REGION_SOURCE_RECORD_REF
    )

    from ghsci.indicators.builtins.walkability_benchmark import (
        bootstrap_walkability_benchmark,
    )
    from ghsci.loaders.builtins.network import NetworkLoader
    from ghsci.loaders.builtins.open_space import OpenSpaceLoader
    from ghsci.loaders.builtins.osm import OsmLoader
    from ghsci.loaders.builtins.poi import PoiLoader
    from ghsci.loaders.builtins.sample_point import SamplePointLoader

    # ---- Feature types (round-2 I2: only when chain runs) ---------
    network_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="network",
        name="Pedestrian Network",
        geometry_family="polygon",
    )
    sample_point_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Sample Point",
        geometry_family="point",
        # Required so the worker can perform direct containment
        # grouping for Family-2-gc / Family-4 (grid roll-ups)
        # indicators — without it, ``IndicatorResultInput(grouped_by=
        # 'grid_cell')`` on a sample_point-grain upstream raises
        # "transitive grouping is not supported".
        parent_type_slug="grid_cell",
    )
    poi_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="poi",
        name="Point of Interest",
        geometry_family="point",
    )
    open_space_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="open_space",
        name="Public Open Space",
        geometry_family="polygon",
    )
    pt_stop_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="pt_stop",
        name="Public Transit Stop",
        geometry_family="point",
    )

    # Layer A walkability benchmark: required input for
    # sp_walkability_index → pop_walkability chain.
    bootstrap_walkability_benchmark(project_backend)

    # ---- OSM + Network registrations (M10.7.1) --------------------
    # Resolved (preset defaults + user overrides merged) so a preset-backed
    # OSM source carries its preset's params AND provenance metadata.
    resolved_osm = resolve_source_selection(project_config.sources.osm)
    osm_src = project_backend.source_catalog.register_or_get_source(
        slot_name="osm",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader=project_config.sources.osm.loader,
        upstream_version="v1",
        preset_id=None,
        citation=_citation(resolved_osm.metadata),
    )
    # NetworkLoader is fully derived; we register the slot so its
    # upstream_loaders declaration resolves and lineage records the
    # source. Role "custom" because the catalog enum has no
    # first-class "network" entry — separate migration.
    network_src = project_backend.source_catalog.register_or_get_source(
        slot_name="network",
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="network",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION_FALLBACK,
    )
    loader_classes.extend([OsmLoader, NetworkLoader])
    sources_dict["osm"] = osm_src.id
    sources_dict["network"] = network_src.id

    # Forward operator-supplied OSM params. When uploads_dir is set,
    # ``validate_static_apply_config`` has already staged the PBF and
    # replaced the source_path via ``osm_params_canonical``. The fallback
    # (caller pre-validated without carrying OSM canonical params) uses the
    # RESOLVED params so preset defaults are still merged.
    params_by_role["osm"] = (
        dict(osm_params_canonical)
        if osm_params_canonical is not None
        else dict(resolved_osm.params)
    )
    # ``aoi_bbox`` is no longer wired here. OsmLoader.resolve_runtime_params
    # derives it from the resolved region geometry (the buffered acquisition
    # region when a buffer is configured) for EVERY region kind, so auto-fetch
    # and the standardize-time clip cover the buffered network without the
    # resolver special-casing plan-time-known bounds. Operator-supplied
    # aoi_bbox still wins (the hook is a no-op when params already carry one).

    # Typed street-network config → NetworkLoaderParams. This is a direct
    # mapping, not an "override" merge: the user configures travel-mode profile
    # + topology in ``ProjectConfig.street_network``; the resolver owns
    # identity (feature_type_id, region_record_ref) and the metric ``target_crs``
    # (derived from the project ``metric_crs`` — no baked-in EPSG:3857).
    sn = project_config.street_network
    params_by_role["network"] = {
        "feature_type_id": str(network_ftype.id),
        "region_record_ref": acquisition_region_record_ref,
        "target_crs": (
            project_config.metric_crs.id
            if project_config.metric_crs is not None
            else None
        ),
        "profile": sn.profile,
        "apply_osmnx_simplify": sn.simplify,
        "retain_all": sn.retain_all,
        "connection_threshold": sn.connection_threshold,
        "pbf_reader": sn.reader,
        "overpass_date": sn.overpass_date,
        "edge_filter_overrides": sn.edge_filter_overrides,
        "overpass_filter_override": sn.overpass_filter_override,
    }

    # ---- Accessibility chain (M10.7.2) ----------------------------
    # SamplePoint/Poi/OpenSpace produce the curated map-layer features the
    # accessibility *indicators* consume. The former AccessibilityLoader (the
    # multi-source Dijkstra) is gone — it is now a set of scalar ``direct``
    # indicators (``indicators/builtins/accessibility.py``), so ingest no longer
    # runs the heavyweight network analysis; the ``indicator_only`` compute run
    # does, via the planner + worker.
    accessibility_chain_loaders: list[type] = [
        SamplePointLoader,
        PoiLoader,
        OpenSpaceLoader,
    ]
    accessibility_chain_slots = (
        "sample_points",
        "poi",
        "open_space",
    )
    for slot in accessibility_chain_slots:
        src_row = project_backend.source_catalog.register_or_get_source(
            slot_name=slot,
            provider="derived",
            storage_type="vector",
            # No first-class enum entry for these derived chain links
            # downstream of OSM; "custom" is the documented bucket
            # until a future migration extends the IntegrationRole enum.
            integration_role="custom",
            loader=slot,
            upstream_version="v1",
            preset_id=None,
            citation=_CITATION_FALLBACK,
        )
        sources_dict[slot] = src_row.id
    loader_classes.extend(accessibility_chain_loaders)

    # Typed accessibility-pipeline sections map directly into params_by_role.
    # Each section's operator-facing fields flow via ``model_dump()`` (their
    # field names match the loader's *Params field names by design; a mismatch
    # fails loud at the loader's ``extra="forbid"``). Resolver-owned identity /
    # CRS / origin keys are spread LAST so they always win and can never be
    # shadowed by a config field. The typed sections structurally cannot supply
    # a resolver-owned key (``extra="forbid"`` has no field for it).
    params_by_role["sample_points"] = {
        **project_config.sample_points.model_dump(mode="json"),
        "feature_type_id": str(sample_point_ftype.id),
        "grid_crs": "EPSG:4326",  # RasterGridLoader stores cells in 4326
        "region_record_ref": acquisition_region_record_ref,
        # Origin model is Layer-B intent on street_network, not sample_points.
        "origin_model": project_config.street_network.origin_model,
    }
    params_by_role["poi"] = {
        **project_config.poi.model_dump(mode="json"),
        "feature_type_id": str(poi_ftype.id),
        "region_record_ref": acquisition_region_record_ref,
    }
    # Open space has a fixed legacy definition (no per-project taxonomy
    # config). It needs the projected metric CRS for the legacy geometry math
    # (800 m / 50 m / 0.4 ha thresholds); None lets the loader auto-pick the
    # region's local UTM — mirrors the NetworkLoader target_crs wiring.
    params_by_role["open_space"] = {
        "feature_type_id": str(open_space_ftype.id),
        "region_record_ref": acquisition_region_record_ref,
        "metric_crs": (
            project_config.metric_crs.id
            if project_config.metric_crs is not None
            else None
        ),
    }
    # The accessibility computation (distances + densities) is no longer a
    # loader — it runs as scalar ``direct`` indicators in the compute run, which
    # read ``project_config.indicators.overrides`` via the indicator-parameter
    # channel (``indicator_params_by_slug`` → ``params_by_slug``). The destination
    # features they consume (poi / open_space / pt_stop / grid_cell) are
    # canonical EPSG:4326 in curated storage, so no per-upstream CRS pin is
    # threaded here anymore.

    # ---- GTFS (M10.7.3) -------------------------------------------
    if not gtfs_params_canonical:
        return

    from ghsci.loaders.builtins.gtfs import GtfsLoader

    # ``gtfs_params_canonical`` is one merged-params dict per
    # ``sources.gtfs`` entry (preset defaults merged; ``source_path``
    # presence already enforced and staged through the uploads sandbox
    # by ``_canonical_gtfs_source_params``).
    feed_paths: list[str] = [
        str(entry_params["source_path"]) for entry_params in gtfs_params_canonical
    ]

    first = gtfs_params_canonical[0]
    rep_date = first.get("representative_date")
    if not rep_date:
        raise UnresolvableConfigError(
            "GTFS first source entry must declare "
            "'representative_date' (YYYYMMDD) in params",
        )
    # v1 applies one apply-window per region across every feed.
    # Require explicit agreement on entries 2..N (a missing key is
    # treated as disagreement so the operator's intent is unambiguous).
    for idx, entry_params in enumerate(gtfs_params_canonical[1:], start=2):
        entry_date = entry_params.get("representative_date")
        if entry_date != rep_date:
            raise UnresolvableConfigError(
                f"GTFS source entry #{idx} must declare "
                f"representative_date={rep_date!r} (matching entry "
                "#1). Omitting the key or using a different date is "
                "rejected — v1 enforces one apply window across all "
                "feeds.",
            )

    # Citation from the first entry's RESOLVED metadata (preset-backed
    # entries inherit the preset's provenance).
    gtfs_meta = (
        resolve_source_selection(project_config.sources.gtfs[0]).metadata
        if project_config.sources.gtfs
        else None
    )
    gtfs_src = project_backend.source_catalog.register_or_get_source(
        slot_name="gtfs",
        provider="derived",
        storage_type="gtfs",
        integration_role="gtfs",
        loader="gtfs",
        upstream_version="v1",
        preset_id=None,
        citation=_citation(gtfs_meta),
    )
    sources_dict["gtfs"] = gtfs_src.id

    gtfs_params: dict[str, Any] = {
        "feature_type_id": str(pt_stop_ftype.id),
        "feed_paths": feed_paths,
        "representative_date": rep_date,
        # GtfsLoader clips transit stops to the region polygon, so (like the
        # other acquisition loaders) it reads the buffered region when set.
        "region_record_ref": acquisition_region_record_ref,
    }
    # Apply-window knobs are taken from the FIRST entry's params —
    # they describe the apply window, not the individual feed (v1
    # uses one GtfsLoader invocation across every feed). Mirror the
    # representative_date posture: if entry #2..N carries a divergent
    # value for any of these keys, raise rather than silently use
    # entry #1's. Multi-operator cities (Hong Kong: MTR + KMB;
    # London: TfL + National Rail) would otherwise see only one
    # operator's threshold_class / route_types win without warning.
    _GTFS_APPLY_WINDOW_KNOBS = (
        "time_window",
        "threshold_class",
        "route_types",
        "agency_ids",
        "interpolate_stop_times",
        "legacy_no_direction_split",
    )
    for optional_key in _GTFS_APPLY_WINDOW_KNOBS:
        first_value = first.get(optional_key)
        if first_value is not None:
            gtfs_params[optional_key] = first_value
        # Cross-entry agreement check (round-4 review I2-extension).
        for idx, entry_params in enumerate(gtfs_params_canonical[1:], start=2):
            entry_value = entry_params.get(optional_key)
            if entry_value is None and first_value is None:
                continue  # both omit — uniform
            if entry_value != first_value:
                raise UnresolvableConfigError(
                    f"GTFS source entry #{idx} declares "
                    f"{optional_key}={entry_value!r} but entry #1 "
                    f"declared {first_value!r}. v1 applies one window "
                    "across every feed — repeat the value on each "
                    "entry, or remove it from all entries.",
                )
    params_by_role["gtfs"] = gtfs_params

    # GtfsLoader produces the curated ``pt_stop`` features the GTFS distance
    # indicators consume. It's an independent feature producer (like Poi /
    # OpenSpace) — it only needs the region for clipping — so it appends to the
    # chain; there is no in-chain consumer to order it ahead of anymore (the
    # former AccessibilityLoader is now an indicator).
    loader_classes.append(GtfsLoader)


def resolve_apply_args(
    project_config: ProjectConfig,
    project_backend: Any,
    *,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
    staging_dir: Any | None = None,
    canonical_pop_params: dict[str, Any] | None = None,
    canonical_osm_params: dict[str, Any] | None = None,
    canonical_region_params: dict[str, Any] | None = None,
    canonical_gtfs_params: list[dict[str, Any]] | None = None,
    population_cache_dir: Any | None = None,
) -> ResolvedApplyArgs:
    """Map a project config to orchestrator arguments.

    Side effects (idempotent — relies on each repository's
    register_or_get / upsert semantics):

    - Upserts ``feature_type`` rows for ``region`` and ``grid_cell``.
    - Registers ``data_source`` rows for the loader chain.

    Path-sandbox parameters (Codex M6 review #11): when
    ``uploads_dir`` is provided, every client-supplied file path
    in the project config (currently ``sources.population.params.
    source_path``) is validated to resolve under that directory.
    Symlink escapes, parent traversal (``..``), and files larger
    than ``uploads_max_size_bytes`` are rejected with
    ``UnresolvableConfigError``. When ``uploads_dir`` is ``None``
    (dev / tests) no restriction applies. Production deployments
    set both via ``DeploymentConfig.storage.uploads_dir`` /
    ``uploads_max_size_bytes``.
    """
    # Static validation is now factored out; callers can run it
    # BEFORE save_intent + open_project_backend to avoid orphan
    # project DBs on rejected requests. If the caller didn't run
    # the static validation (e.g., direct unit tests), fall through
    # to it here.
    osm_params_canonical: dict[str, Any] | None
    region_params_canonical: dict[str, Any] | None
    gtfs_params_canonical: list[dict[str, Any]] | None
    if canonical_pop_params is None:
        static_result = validate_static_apply_config(
            project_config,
            uploads_dir=uploads_dir,
            uploads_max_size_bytes=uploads_max_size_bytes,
            staging_dir=staging_dir,
        )
        pop_params = static_result.canonical_pop_params
        osm_params_canonical = static_result.canonical_osm_params
        region_params_canonical = static_result.canonical_region_params
        gtfs_params_canonical = static_result.canonical_gtfs_params
    else:
        pop_params = canonical_pop_params
        # When the API caller pre-validated, it owns OSM staging too
        # and passes canonical source params via the optional kwargs.
        osm_params_canonical = canonical_osm_params
        region_params_canonical = canonical_region_params
        gtfs_params_canonical = canonical_gtfs_params
    if not gtfs_params_canonical and project_config.sources.gtfs:
        # Caller pre-validated but didn't carry canonical GTFS params.
        # Re-derive them — including staging through the uploads sandbox —
        # so operator-supplied GTFS feed paths never bypass the TOCTOU/
        # symlink protections population and OSM already get. (Callers
        # SHOULD pass ``canonical_gtfs_params`` from the static result to
        # avoid a second staged copy.)
        gtfs_params_canonical, _, _ = _canonical_gtfs_source_params(
            project_config,
            uploads_dir=uploads_dir,
            uploads_max_size_bytes=uploads_max_size_bytes,
            staging_dir=staging_dir,
        )
    # ``validate_static_apply_config`` enforced ``isinstance(region,
    # RegionFromBounds | RegionFromFile | RegionFromPlace | RegionFromWKT |
    # RegionFromGeoJSON)`` above; the
    # assert narrows the type for mypy without re-running the validation.
    # Build the region-loader params dict at the bottom based on which kind
    # we got — the rest of the resolver doesn't care.
    from ghsci.settings.region import RegionFromFile as _RegionFromFile
    from ghsci.settings.region import RegionFromGeoJSON as _RegionFromGeoJSON
    from ghsci.settings.region import RegionFromPlace as _RegionFromPlace
    from ghsci.settings.region import RegionFromWKT as _RegionFromWKT

    assert isinstance(
        project_config.region,
        RegionFromBounds
        | _RegionFromFile
        | _RegionFromPlace
        | _RegionFromWKT
        | _RegionFromGeoJSON,
    )

    region_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    )
    grid_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        # Required so the worker can perform direct containment
        # grouping for Family-5 (city roll-ups: pop_*) indicators —
        # without it, ``IndicatorResultInput(grouped_by='region')``
        # on a grid_cell-grain upstream raises
        # "transitive grouping is not supported".
        parent_type_slug="region",
    )
    # OSM-chain feature types (network + accessibility chain) are
    # registered inside _wire_osm_chain — they're only meaningful
    # when the chain runs. Population-only projects keep a clean
    # catalog. Code-reviewer M10.7 cumulative finding I2.

    region_src = project_backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        # The data-source catalog CATEGORY for the project's region (AOI).
        integration_role="region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION_FALLBACK,
    )
    # Single raster source — RasterGridLoader emits both grid_cell
    # features (geometry = pixel polygon) and per-pixel observations.
    # No separate grid source needed: the raster IS the grid.
    # Catalog category remains "population"; the loader DAG routes it
    # via spec.integration_role="raster_grid".
    _pop_fetch = pop_params.get("fetch")
    _pop_provider = "GHS-POP"
    if isinstance(_pop_fetch, dict):
        _pop_provider = {"worldpop": "WorldPop", "ghsl": "GHS-POP"}.get(
            str(_pop_fetch.get("provider")), "GHS-POP"
        )
    # Citation from the RESOLVED metadata so a preset-backed source (e.g.
    # worldpop_r2025a, where the raw selection carries no metadata) records
    # the preset's real provenance instead of a hardcoded GHS-POP fallback.
    raster_grid_src = project_backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider=_pop_provider,
        storage_type="raster",
        integration_role="population",
        loader=project_config.sources.population.loader,
        upstream_version="v1",
        preset_id=None,
        citation=_citation(
            resolve_source_selection(project_config.sources.population).metadata
        ),
    )

    # Drop legacy GridLoader-only knobs from pop_params before
    # forwarding to RasterGridLoader (which uses cells = pixels and
    # has no `cell_size_deg` concept). Silently ignored to keep
    # existing project configs migrating without errors.
    pop_params.pop("cell_size_deg", None)

    # Build RasterGridLoaderParams-shaped dict from pop_params plus
    # the registered grid_cell feature type id (the loader needs it
    # to stamp emitted grid_cell features).
    #
    # POPULATION CONTRACT DEFAULTS (Codex M10.6.4 round-2 finding #2):
    # The population slot must produce observations under
    # ``population_total`` / ``people`` so downstream indicators
    # (population_per_sqkm, pop_pct_access_*, pop_walkability) can
    # consume them. RasterGridLoader's general-purpose defaults
    # (``raster_value`` / ``raster_unit``) would silently break this
    # contract for configs that omit ``attribute_key``. Apply
    # population defaults FIRST, then merge user pop_params so
    # operator overrides still win.
    #
    # ``min_value_threshold=1.0`` is the legacy GHS-POP parity setting (legacy
    # drops grid cells with < 1 person): without it, a population grid emits a
    # cell for EVERY pixel in the region's bounding box — including open ocean and
    # uninhabited land (population 0) — which floods the map with meaningless
    # zero-population cells (e.g. a coastal city's grid sprawling out to sea).
    # Operators can override (e.g. 0.0 to keep every cell) via pop_params.
    raster_grid_params = {
        "feature_type_id": str(grid_ftype.id),
        "attribute_key": "population_total",
        "unit": "people",
        "min_value_threshold": 1.0,
        **pop_params,  # source_path OR fetch + any operator overrides
    }

    # Mode B (auto-fetch): resolve the fetch spec's runtime inputs so
    # ``RasterGridLoader.resolve_runtime_params`` can download at loader time —
    # the year (from the project target_year), the cache dir, and the country
    # (WorldPop per-country selection). ``fetch`` is a plain dict here; the
    # loader coerces it to ``PopulationFetchSpec``.
    if isinstance(raster_grid_params.get("fetch"), dict):
        # Fail loud here, at resolve time, rather than skip the injection and let
        # the failure surface deep in ``RasterGridLoader.resolve_runtime_params``
        # as a confusing "fetch_cache_dir none provided". Both real callers (the
        # API apply route and the apply worker) derive this from
        # ``DeploymentConfig.cache.dir_for("population")``, which is never None —
        # a missing value is an internal wiring bug, not a user config error.
        if population_cache_dir is None:
            raise UnresolvableConfigError(
                "Population auto-fetch is configured "
                "(sources.population.params.fetch) but no cache directory was "
                "passed to resolve_apply_args. This is an internal wiring error: "
                "callers derive it from DeploymentConfig.cache.dir_for"
                "('population'). Pass population_cache_dir."
            )
        fetch_spec = dict(raster_grid_params["fetch"])
        if fetch_spec.get("year") is None:
            fetch_spec["year"] = project_config.target_year
        raster_grid_params["fetch"] = fetch_spec
        raster_grid_params["fetch_cache_dir"] = str(population_cache_dir)
        if project_config.country is not None:
            raster_grid_params["fetch_country_alpha2"] = project_config.country.code

    # Build RegionLoaderParams-shaped dict from the project config's region
    # definition (the project AOI). Each kind maps to a same-named source field
    # carrying its ghsci.roi spec; the settings DTO fields dump straight through.
    # (Legacy urban-centre intersection is done by pointing kind="file" at the
    # urban polygon with a `where` filter — no separate clip step.)
    region_params: dict[str, Any] = {
        "feature_type_id": str(region_ftype.id),
    }
    if isinstance(project_config.region, RegionFromBounds):
        region_params["kind"] = "bounds"
        region_params["bounds"] = {"bbox": list(project_config.region.bbox)}
    elif isinstance(project_config.region, _RegionFromFile):
        region_params["kind"] = "file"
        # ``_region_file_spec`` is the single derivation point (provenance
        # stripped + source_crs defaulted); the canonical dict from
        # ``validate_static_apply_config`` already went through it (plus
        # uploads staging), so use it verbatim when present.
        region_params["file"] = (
            dict(region_params_canonical)
            if region_params_canonical is not None
            else _region_file_spec(project_config)
        )
    elif isinstance(project_config.region, _RegionFromPlace):
        region_params["kind"] = "place"
        region_params["place"] = project_config.region.model_dump(
            mode="json", exclude={"kind", "buffer_m"}
        )
    elif isinstance(project_config.region, _RegionFromWKT):
        region_params["kind"] = "wkt"
        region_params["wkt"] = project_config.region.model_dump(
            mode="json", exclude={"kind", "buffer_m"}
        )
    else:
        assert isinstance(project_config.region, _RegionFromGeoJSON)
        region_params["kind"] = "geojson"
        region_params["geojson"] = project_config.region.model_dump(
            mode="json", exclude={"kind", "buffer_m"}
        )

    # Edge-effect-mitigation buffer (legacy ``study_buffer``): when configured,
    # RegionLoader emits a second ``project_region_buffered`` feature (the
    # analysis region buffered by this distance in ``metric_crs``) that the
    # acquisition loaders select via ``region_record_ref`` (set in
    # ``_wire_osm_chain``). The analysis region stays unbuffered.
    # Always pass the configured buffer (the loader default is the legacy 1600,
    # so omitting it would NOT mean "no buffer"). Only forward a buffer_crs when
    # actually buffering and a metric CRS is set.
    region_params["buffer_m"] = project_config.region.buffer_m
    if project_config.region.buffer_m > 0 and project_config.metric_crs is not None:
        region_params["buffer_crs"] = project_config.metric_crs.id

    loader_classes: list[type] = [RegionLoader, RasterGridLoader]
    sources_dict: dict[str, Any] = {
        "region": region_src.id,
        "raster_grid": raster_grid_src.id,
    }
    params_by_role = {
        "region": region_params,
        "raster_grid": raster_grid_params,
    }

    # Wire the OSM-dependent chain (OsmLoader, NetworkLoader, accessibility
    # chain, optional GtfsLoader). OSM is a MANDATORY source
    # (``ProjectSources.osm`` is required), so this always runs; only the
    # GTFS sub-block is conditional (on ``sources.gtfs``). Extracted into
    # _wire_osm_chain so resolve_apply_args stays focused on the population
    # spine; the OSM chain is ~310 LOC and has its own invariants (CRS,
    # citation, GTFS sub-block) that benefit from a single audit boundary.
    _wire_osm_chain(
        project_config=project_config,
        project_backend=project_backend,
        loader_classes=loader_classes,
        sources_dict=sources_dict,
        params_by_role=params_by_role,
        osm_params_canonical=osm_params_canonical,
        gtfs_params_canonical=gtfs_params_canonical or [],
    )

    return ResolvedApplyArgs(
        loader_classes=loader_classes,
        sources=sources_dict,
        params_by_role=params_by_role,
        network_mode=project_config.street_network.profile,
    )


def resolve_indicator_run_args(
    project_config: ProjectConfig,
    project_backend: Any,
) -> IndicatorRunArgs:
    """Resolve the schedulable indicator set for an ``indicator_only`` run.

    Pure read-only planning against **prior project state**: with no
    loaders in the run, ``_resolve_schedulable_indicator_slugs`` probes
    the project's existing feature types, observations, and succeeded
    result_sets (clauses b/c of the planner contract) — exactly the
    state a previous ingest apply produced. Callers must have verified
    that an ingest succeeded (otherwise the result is ``[]``).
    """
    from ghsci.indicators.config import filter_disabled, indicator_params_by_slug

    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[],
        project_backend=project_backend,
        params_by_role=None,
        network_mode=project_config.street_network.profile,
    )
    # Variant selection: drop slugs the project turned off (e.g. keep only the
    # ``__legacy`` binary access score, not the modern soft one).
    slugs = filter_disabled(slugs, project_config)
    # Per-indicator parameter overrides (the indicator analogue of the loaders'
    # ``params_by_role``): each ``indicators.overrides[slug]`` is validated
    # against that indicator's parameter schema and merged over the model
    # defaults. Slugs without an override run on spec defaults (absent → {}).
    params_by_slug = indicator_params_by_slug(project_config, slugs)
    return IndicatorRunArgs(
        indicator_slugs=slugs,
        network_mode=project_config.street_network.profile,
        params_by_slug=params_by_slug,
    )
