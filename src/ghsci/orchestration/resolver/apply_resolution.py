"""Pure param-shaping for an apply — the side-effect-free half of the resolver.

``resolve_apply_args`` maps a ``ProjectConfig`` + the provisioned ids
(``apply_provisioning.provision_apply``) + the canonical source params
(``source_canonicalization.validate_static_apply_config``) into a
``ResolvedApplyArgs`` (loader chain + ``params_by_role`` + travel mode). It
performs **no** project-DB writes — provisioning already did those — so the
``_shape_*`` helpers are unit-testable on plain inputs.

Apply runs are **ingest-only**: they carry the loader chain and no indicator
slugs. Indicator computation is a separate ``indicator_computation`` run resolved via
``ghsci.indicators.planner.resolve_indicator_run_args``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict

from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import (
    REGION_BUFFERED_SOURCE_RECORD_REF,
    REGION_SOURCE_RECORD_REF,
    RegionLoader,
)
from ghsci.orchestration.resolver.apply_provisioning import (
    Provisioned,
    provision_apply,
)
from ghsci.orchestration.resolver.source_canonicalization import (
    StaticApplyConfigResult,
    validate_static_apply_config,
)
from ghsci.roi._geometry import DEFAULT_BUFFER_QUAD_SEGS
from ghsci.settings.project_config import ProjectConfig, crs_id
from ghsci.settings.region import RegionFromBounds
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.storage.ids import DataSourceId, FeatureTypeId
from ghsci.storage.interfaces.backend import ProjectBackend

if TYPE_CHECKING:
    from ghsci.indicators.methodology import MethodologyPolicy
    from ghsci.orchestration.network_rollout import LegacyFoldEngine

_LOG = logging.getLogger(__name__)

# Apply-window GTFS knobs taken from the FIRST entry's params (v1 uses one
# GtfsLoader invocation across every feed); a divergent value on entries 2..N
# is rejected so a multi-operator city can't silently drop one operator's
# thresholds.
_GTFS_APPLY_WINDOW_KNOBS = (
    "time_window",
    "service_days",
    "route_types",
    "agency_ids",
    "interpolate_stop_times",
    "legacy_no_direction_split",
)

#: Knobs whose value is semantically a SET — order carries no meaning, so a reordering
#: must not be read as a divergence. Every one is consumed as a pure membership test:
#: ``service_days`` as ``weekday_column(d) in days``, ``route_types`` as
#: ``routes["route_type"].isin(...)``, ``agency_ids`` as gtfs-kit's
#: ``restrict_to_agencies`` (itself an ``.isin``). So ``[3, 0]`` and ``[0, 3]`` are the
#: SAME analysis and must not raise.
#:
_GTFS_SET_VALUED_KNOBS = frozenset({"service_days", "route_types", "agency_ids"})


def _comparable_knob(key: str, value: Any) -> Any:
    """Normalise an apply-window knob for the cross-feed agreement check.

    Comparing raw values makes IDENTICAL configs raise ``UnresolvableConfigError``:
    ``["monday","tuesday"]`` != ``["tuesday","monday"]`` though the analysis is the same,
    and a sequence arrives as a ``tuple`` from a Python-authored config but as a ``list``
    from a JSON snapshot round-trip. Neither difference means anything to the loader, so
    neither should block an apply.

    Scalars (and ``None``) pass through unchanged — they are already comparable."""
    if key in _GTFS_SET_VALUED_KNOBS and isinstance(value, list | tuple):
        return frozenset(value)
    if isinstance(value, list | tuple):
        return tuple(value)
    return value


class ResolvedApplyArgs(BaseModel):
    """Output of ``resolve_apply_args``.

    Apply runs are **ingest-only**: they carry the loader chain and no
    indicator slugs. Indicator computation is a separate ``indicator_computation``
    run resolved via ``resolve_indicator_run_args``.
    """

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    loader_classes: list[type]
    sources: dict[str, DataSourceId]
    params_by_role: dict[str, dict[str, Any]]
    network_mode: str
    """Travel-mode run dimension for this apply (= ``street_network.profile``).
    Stamped on every indicator result_set so walk/bike/car results coexist."""


def resolve_apply_args(
    project_config: ProjectConfig,
    project_backend: ProjectBackend,
    *,
    static_config: StaticApplyConfigResult | None = None,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
    staging_dir: Any | None = None,
    population_cache_dir: Any | None = None,
    gtfs_cache_dir: Any | None = None,
    cache_root: Any | None = None,
    cache_catalog_path: Any | None = None,
    cache_enabled: bool = True,
    transitland_api_key: str | None = None,
    gtfs_link_queries: Mapping[str, str] | None = None,
    gtfs_link_deadline_s: float | None = None,
    network_builder_backend: str | None = None,
    legacy_fold_engine: LegacyFoldEngine = "oracle",
) -> ResolvedApplyArgs:
    """Map a project config to orchestrator arguments.

    Three steps, each in its own module: canonicalize the config
    (``validate_static_apply_config`` — pure, staging), provision the project
    DB (``provision_apply`` — idempotent feature-type/source writes), then
    shape the loader ``params_by_role`` from the provisioned ids (pure, here).

    ``static_config`` is the whole ``StaticApplyConfigResult`` (all canonical
    source params at once). Callers that pre-validated (the API route, the
    apply worker) pass it; otherwise it is computed here. Passing the *whole*
    result — never a subset — is what removes the old per-source fallback that
    could stage a GTFS feed a second time.

    The ``uploads_dir`` / ``uploads_max_size_bytes`` / ``staging_dir`` kwargs
    are only consulted when ``static_config`` is ``None`` (the internal
    validation path); when a ``static_config`` is supplied its staged paths are
    used as-is.

    ``gtfs_link_queries`` are the kept keys of the project's pasted links, by
    ``feed_id`` (``GtfsLinkKeys.for_run``), and ``gtfs_link_deadline_s`` the
    deployment's deadline of a link's download; both reach the GTFS loader only
    when a feed is a link.
    """
    if static_config is None:
        static_config = validate_static_apply_config(
            project_config,
            uploads_dir=uploads_dir,
            uploads_max_size_bytes=uploads_max_size_bytes,
            staging_dir=staging_dir,
        )
    # Provision the project DB (feature-type + source upserts) as one Unit of
    # Work so a mid-sequence failure leaves no partial feature-type/source rows.
    with project_backend.unit_of_work():
        provisioned = provision_apply(project_config, project_backend)
    return _shape_apply_args(
        project_config,
        provisioned,
        static_config,
        population_cache_dir=population_cache_dir,
        gtfs_cache_dir=gtfs_cache_dir,
        cache_root=cache_root,
        cache_catalog_path=cache_catalog_path,
        cache_enabled=cache_enabled,
        transitland_api_key=transitland_api_key,
        gtfs_link_queries=gtfs_link_queries,
        gtfs_link_deadline_s=gtfs_link_deadline_s,
        gtfs_link_project_id=str(project_backend.project_id),
        network_builder_backend=network_builder_backend,
        legacy_fold_engine=legacy_fold_engine,
    )


# Stand-ins for the project-DB ids a run provisions: they name no setting, so the
# settings identities below are the same whatever ids a project's database holds.
_SETTINGS_ONLY_IDS = Provisioned(
    feature_type_ids={
        slug: FeatureTypeId(uuid5(NAMESPACE_URL, f"ghsci/settings/{slug}"))
        for slug in (
            "region",
            "grid_cell",
            "network",
            "sample_point",
            "poi",
            "open_space",
            "pt_stop",
            "custom_area",
            "ndvi_year",
            "heat_season",
            "landsat_hot_season",
            "s2_hot_season",
        )
    },
    sources={},
)


def loader_settings_identities(
    project_config: ProjectConfig,
) -> dict[str, dict[str, Any]]:
    """What each loader of the data preparation plan is asked to build, by
    integration role, from the settings alone: its params as
    ``resolve_apply_args`` shapes them, through ``params_for_key(...,
    source=True)``.

    Pure, unlike ``resolve_apply_args``: nothing is provisioned or staged and no
    backend is read, so the freshness oracle can ask on every poll. The project-DB
    ids and cache paths are stand-ins, which name no setting. A setting that feeds
    no loader (a citation, the map's population threshold) is in none of them.
    Raises ``UnresolvableConfigError`` for a config no run could resolve either."""
    from ghsci.loaders._ingestion import params_for_key

    args = _settings_only_args(project_config)
    return {
        role: params_for_key(cls, args.params_by_role[role], source=True)
        for cls in args.loader_classes
        for role in [cls.__loader_spec__.integration_role]  # type: ignore[attr-defined]
    }


def planned_loader_classes(project_config: ProjectConfig) -> list[type]:
    """The loaders of the project's data preparation plan, in plan order: what
    ``resolve_apply_args`` would run, without provisioning or staging. Raises
    ``UnresolvableConfigError`` for a config no run could resolve either."""
    return list(_settings_only_args(project_config).loader_classes)


def planned_indicator_slugs(project_config: ProjectConfig) -> list[str]:
    """The indicators a run of the data preparation plan leads to, in run order:
    what ``resolve_indicator_run_args`` schedules once the plan has run, by the
    planner's own rule, from the settings alone. The plan's loaders stand for
    what they will write, so this cannot see a loader that writes nothing (a feed
    with no stops, a region with no mapped open space). Raises
    ``UnresolvableConfigError`` for a config no run could resolve either."""
    import ghsci.indicators.builtins  # noqa: F401 - the catalog
    from ghsci.indicators.builtins.walkability_benchmark import BENCHMARK_TYPE_SLUG
    from ghsci.indicators.config import disabled_slugs
    from ghsci.indicators.planner import _resolve_schedulable_indicator_slugs

    # The planner's probes of the project database, answered for one only
    # ``provision_apply`` has written: the walkability benchmark is the one thing
    # an indicator reads that no loader writes.
    provisioned = SimpleNamespace(
        feature=SimpleNamespace(
            exists_current_feature_type=lambda slug: slug == BENCHMARK_TYPE_SLUG
        ),
        observation=SimpleNamespace(
            exists_current_observation=lambda *, attribute_key, feature_type_slug: (
                feature_type_slug == BENCHMARK_TYPE_SLUG
            )
        ),
        grid_layers=SimpleNamespace(digest=lambda key: None),
    )
    args = _settings_only_args(project_config)
    return _resolve_schedulable_indicator_slugs(
        loader_classes=args.loader_classes,
        project_backend=provisioned,
        params_by_role=args.params_by_role,
        disabled_slugs=disabled_slugs(project_config),
    )


def _settings_only_args(project_config: ProjectConfig) -> ResolvedApplyArgs:
    """``resolve_apply_args``' shaping over stand-in ids and cache paths: pure."""
    return _shape_apply_args(
        project_config,
        _SETTINGS_ONLY_IDS,
        validate_static_apply_config(project_config),
        population_cache_dir="<cache>",
        gtfs_cache_dir="<cache>",
        cache_root="<cache>",
        transitland_api_key=None,
        network_builder_backend=None,
    )


def _shape_apply_args(
    project_config: ProjectConfig,
    provisioned: Provisioned,
    static_config: StaticApplyConfigResult,
    *,
    population_cache_dir: Any | None,
    gtfs_cache_dir: Any | None,
    cache_root: Any | None = None,
    cache_catalog_path: Any | None = None,
    cache_enabled: bool = True,
    transitland_api_key: str | None,
    gtfs_link_queries: Mapping[str, str] | None = None,
    gtfs_link_deadline_s: float | None = None,
    gtfs_link_project_id: str | None = None,
    network_builder_backend: str | None,
    legacy_fold_engine: LegacyFoldEngine = "oracle",
) -> ResolvedApplyArgs:
    """Pure: ``(config, provisioned ids, canonical params) → ResolvedApplyArgs``."""
    from ghsci.indicators.methodology import resolve_methodology
    from ghsci.settings.region import RegionFromFile as _RegionFromFile
    from ghsci.settings.region import RegionFromGeoJSON as _RegionFromGeoJSON
    from ghsci.settings.region import RegionFromPlace as _RegionFromPlace
    from ghsci.settings.region import RegionFromWKT as _RegionFromWKT

    # ``validate_static_apply_config`` already enforced the region kind; the
    # assert narrows the type for mypy without re-running the validation.
    assert isinstance(
        project_config.region,
        RegionFromBounds
        | _RegionFromFile
        | _RegionFromPlace
        | _RegionFromWKT
        | _RegionFromGeoJSON,
    )

    ft = provisioned.feature_type_ids
    # The project's science version, resolved once for the whole chain: the region's
    # buffer corners here, the loader-side shape policies in ``_shape_osm_chain``.
    policy = resolve_methodology(getattr(project_config, "methodology", "legacy_v0"))

    # ---- RasterGrid (population) params ---------------------------
    pop_params = dict(static_config.canonical_pop_params)
    # Drop the legacy synthetic-grid ``cell_size_deg`` knob (RasterGridLoader
    # uses cells = pixels, has no cell_size_deg). Silently ignored so existing
    # configs migrate.
    pop_params.pop("cell_size_deg", None)
    # The lattice knobs (grid_method, grid_size_m / grid_crs / active_grid_name)
    # come from the typed project-level ``aggregation`` union — its field names
    # are the ``RasterGridLoaderParams`` wire names, so it threads by
    # ``model_dump()`` spread with one rename (``method`` → ``grid_method``).
    # ``round_value`` comes from the ``population`` section (a value knob, not a
    # lattice knob). Legacy GHSCI's grid is not a loader method of its own: it is
    # raster pixels resampled to ``cell_size_m`` and stored as whole people. The
    # SOURCE identity (``fetch`` / ``source_path``) comes
    # from ``pop_params`` (the SourceSelection; processing keys are stripped
    # there). Resolver-owned identity keys (``feature_type_id`` /
    # ``attribute_key`` / ``unit``) are spread LAST so they always win. The grid
    # is ALWAYS built complete — ``population.threshold`` is a
    # VISUALISATION-only map filter (applied client-side on ``population_total``),
    # NOT an ingest cell drop, so it is excluded from the loader params here (keeps
    # the grid complete → aggregations stay unbiased, intersection density intact).
    aggregation = project_config.aggregation
    lattice: dict[str, Any] = (
        {
            "grid_method": "raster_pixels",
            "resample_m": aggregation.cell_size_m,
            "round_value": True,
        }
        if aggregation.method == "legacy_grid"
        else {
            "grid_method": aggregation.method,
            **aggregation.model_dump(mode="json", exclude={"method"}),
            **project_config.population.model_dump(mode="json", exclude={"threshold"}),
        }
    )
    raster_grid_params: dict[str, Any] = {
        **lattice,
        "feature_type_id": str(ft["grid_cell"]),
        "attribute_key": "population_total",
        "unit": "people",
        # Source identity (fetch/source_path) + any explicit operator attribute_key/
        # unit override — spread LAST so an operator's identity override still wins;
        # processing keys were stripped upstream, so this can't clobber the typed
        # section.
        **pop_params,
    }

    # Legacy resamples the population into the project CRS, the one the buffer and
    # the network use; unset, the loader falls back to the same auto-picked UTM zone.
    if (
        raster_grid_params.get("resample_m") is not None
        and project_config.metric_crs is not None
    ):
        raster_grid_params["resample_crs"] = project_config.metric_crs.id

    # A methodology that drops the cells under some share inside the region needs that
    # share measured as legacy measures it, in the grid's own CRS. Left out otherwise, so
    # the stored parameters and ingestion key of every other project stay as they were.
    if policy.grid_cell_min_inside is not None:
        raster_grid_params["analysis_planar_fraction"] = True
    # And a cell's area as legacy measures it, in that CRS, for the densities.
    if policy.cell_area == "planar":
        raster_grid_params["planar_cell_area"] = True
    # And the cell's exact box, for placing a node or an intersection in it.
    if policy.cell_bounds == "lattice":
        raster_grid_params["exact_cell_bounds"] = True

    # Mode B (auto-fetch): resolve the fetch spec's runtime inputs so
    # ``RasterGridLoader.resolve_runtime_params`` can download at loader time.
    if isinstance(raster_grid_params.get("fetch"), dict):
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
        # The catalog binding rides params too: resolve_runtime_params runs
        # before LoaderContext exists, and `derive` re-validates ctx.params
        # under extra="forbid" — every injected key is a declared field.
        if cache_catalog_path is not None:
            raster_grid_params["fetch_cache_catalog_path"] = str(cache_catalog_path)
        raster_grid_params["fetch_cache_enabled"] = bool(cache_enabled)
        if project_config.country is not None:
            raster_grid_params["fetch_country_alpha2"] = project_config.country.code

    # ---- Region params --------------------------------------------
    region_params: dict[str, Any] = {"feature_type_id": str(ft["region"])}
    if isinstance(project_config.region, RegionFromBounds):
        region_params["kind"] = "bounds"
        region_params["bounds"] = {"bbox": list(project_config.region.bbox)}
    elif isinstance(project_config.region, _RegionFromFile):
        region_params["kind"] = "file"
        # The canonical dict from ``validate_static_apply_config`` already went
        # through ``_region_file_spec`` (+ uploads staging); use it verbatim.
        region_params["file"] = (
            dict(static_config.canonical_region_params)
            if static_config.canonical_region_params is not None
            else _region_file_spec_from_config(project_config)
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

    # Edge-effect-mitigation buffer (legacy ``study_buffer``): always pass the
    # configured buffer (the loader default is the legacy 1600, so omitting it
    # would NOT mean "no buffer"). Only forward a buffer_crs when actually
    # buffering (or measuring the region's area, below) and a metric CRS is set.
    region_params["buffer_m"] = project_config.region.buffer_m
    # The region's area is measured in the project's metric CRS under a methodology that
    # asks (legacy's ``ST_Area`` in the project CRS), with or without a buffer. Sent only
    # then, so every other project's region params stay as they were.
    planar_area = policy.region_area == "planar"
    if planar_area:
        region_params["planar_area"] = True
    if project_config.region.buffer_m > 0 or planar_area:
        if project_config.metric_crs is not None:
            region_params["buffer_crs"] = project_config.metric_crs.id
    if project_config.region.buffer_m > 0:
        # The corner shape follows the project's science version. Forwarded only when
        # it is not the loader's default, so every other project's region params stay
        # as they were.
        if policy.region_buffer_quad_segs != DEFAULT_BUFFER_QUAD_SEGS:
            region_params["buffer_quad_segs"] = policy.region_buffer_quad_segs

    acquisition_region_record_ref = (
        REGION_BUFFERED_SOURCE_RECORD_REF
        if project_config.region.buffer_m > 0
        else REGION_SOURCE_RECORD_REF
    )
    raster_grid_params["region_record_ref"] = acquisition_region_record_ref
    # The unbuffered region is what "inside the study area" means: it drives each
    # cell's analysis_region_overlap_fraction, its containment edge, and therefore
    # every regional aggregate. The buffered polygon above only says how far out to
    # reach for data.
    raster_grid_params["analysis_region_record_ref"] = REGION_SOURCE_RECORD_REF

    loader_classes: list[type] = [RegionLoader, RasterGridLoader]
    params_by_role: dict[str, dict[str, Any]] = {
        "region": region_params,
        "raster_grid": raster_grid_params,
    }

    _shape_osm_chain(
        project_config,
        provisioned,
        static_config,
        policy=policy,
        loader_classes=loader_classes,
        params_by_role=params_by_role,
        gtfs_cache_dir=gtfs_cache_dir,
        cache_root=cache_root,
        cache_catalog_path=cache_catalog_path,
        cache_enabled=cache_enabled,
        transitland_api_key=transitland_api_key,
        gtfs_link_queries=gtfs_link_queries,
        gtfs_link_deadline_s=gtfs_link_deadline_s,
        gtfs_link_project_id=gtfs_link_project_id,
        network_builder_backend=network_builder_backend,
        legacy_fold_engine=legacy_fold_engine,
    )

    return ResolvedApplyArgs(
        loader_classes=loader_classes,
        sources=dict(provisioned.sources),
        params_by_role=params_by_role,
        network_mode=project_config.street_network.profile,
    )


def _legacy_fold_params(
    project_config: ProjectConfig, policy: MethodologyPolicy
) -> dict[str, Any]:
    """The network loader's ``legacy_fold`` parameter for a methodology that builds
    the street network the way legacy GHSCI does.

    The fold takes the project's own street network settings: legacy's network is
    the fold with the defaults, and a project that changes the travel mode, the
    simplification or the component threshold computes a different network, as it
    asked."""
    from ghsci.loaders.builtins.network import LegacyFoldSpec

    fraction = policy.network_dangle_prune_fraction
    return LegacyFoldSpec(
        dangle_prune_m=(
            None
            if fraction is None
            else fraction * project_config.sample_points.interval_m
        )
    ).model_dump(mode="json")


def _region_file_spec_from_config(project_config: ProjectConfig) -> dict[str, Any]:
    # Thin indirection so the canonicalization helper stays the single
    # derivation point even on the (test-only) path where no canonical region
    # params were supplied.
    from ghsci.orchestration.resolver.source_canonicalization import (
        _region_file_spec,
    )

    return _region_file_spec(project_config)


def imagery_year(target_year: int, today: date | None = None) -> int:
    """The target year, or the last complete year if the target year has not
    ended: a composite of part of a year is a different composite."""
    current = (today or datetime.now(UTC).date()).year
    return target_year if target_year < current else current - 1


def _shape_osm_chain(
    project_config: ProjectConfig,
    provisioned: Provisioned,
    static_config: StaticApplyConfigResult,
    *,
    policy: MethodologyPolicy,
    loader_classes: list[type],
    params_by_role: dict[str, dict[str, Any]],
    gtfs_cache_dir: Any | None = None,
    cache_root: Any | None = None,
    cache_catalog_path: Any | None = None,
    cache_enabled: bool = True,
    transitland_api_key: str | None = None,
    gtfs_link_queries: Mapping[str, str] | None = None,
    gtfs_link_deadline_s: float | None = None,
    gtfs_link_project_id: str | None = None,
    network_builder_backend: str | None = None,
    legacy_fold_engine: LegacyFoldEngine = "oracle",
) -> None:
    """Extend ``loader_classes`` + ``params_by_role`` with the OSM-dependent
    chain (OsmLoader, NetworkLoader, accessibility chain, optional GtfsLoader).

    Pure param-shaping: the feature types + sources are already provisioned;
    this only reads ``provisioned.feature_type_ids`` and the canonical OSM/GTFS
    params. Raises ``UnresolvableConfigError`` on GTFS apply-window disagreement.
    OSM is mandatory, so this always runs; only the GTFS sub-block is
    conditional (on ``static_config.canonical_gtfs_params``).
    """
    from ghsci.loaders.builtins.network import LEGACY_FOLD_BACKEND, NetworkLoader
    from ghsci.loaders.builtins.open_space import OpenSpaceLoader
    from ghsci.loaders.builtins.osm import OsmLoader
    from ghsci.loaders.builtins.poi import PoiLoader
    from ghsci.loaders.builtins.sample_point import SamplePointLoader

    ft = provisioned.feature_type_ids
    acquisition_region_record_ref = (
        REGION_BUFFERED_SOURCE_RECORD_REF
        if project_config.region.buffer_m > 0
        else REGION_SOURCE_RECORD_REF
    )
    # Acquisition loaders read the buffered region when a buffer is configured;
    # otherwise the unbuffered analysis region. RasterGridLoader follows the same
    # acquisition extent, but writes analysis-region relationships separately so
    # Results can report only the main region.

    # ---- OSM + Network --------------------------------------------
    loader_classes.extend([OsmLoader, NetworkLoader])
    # ``canonical_osm_params`` always carries the resolved (preset-merged) OSM
    # params, staged when uploads_dir was set. ``aoi_bbox`` is no longer wired
    # here — OsmLoader.resolve_runtime_params derives it from the resolved
    # region geometry for every region kind.
    params_by_role["osm"] = dict(static_config.canonical_osm_params)

    # Typed street-network config → NetworkLoaderParams (direct mapping). The
    # resolver owns identity + the metric ``target_crs`` (from project
    # ``metric_crs`` — no baked-in EPSG:3857). The network always consumes the
    # fingerprinted raw PBF produced by OsmLoader.
    sn = project_config.street_network
    backend = network_builder_backend or sn.builder_backend
    fallback = sn.fallback_to_legacy_on_compatibility_error
    legacy_fold: dict[str, Any] | None = None
    if policy.network_construction == "legacy_directed_fold":
        legacy_fold = _legacy_fold_params(project_config, policy)
        # The fold is built on arrays (``columnar_v1``) unless OSMnx is asked for,
        # by the deployment's ``legacy_fold_engine`` (the fold-only way back) or by
        # the builder in force, the project's own or a box-wide one. The default
        # builder is columnar, which is not a request for the arrays: the engine
        # setting is what turns them on. Where the arrays refuse a network they
        # cannot promise OSMnx's exact result for, the loader builds it with OSMnx.
        if legacy_fold_engine == "auto" and backend != LEGACY_FOLD_BACKEND:
            backend, fallback = "columnar_v1", True
        else:
            # Say so when a deployment-wide force (not the project's setting) is what
            # the fold-only setting overrides. The callers pass the project's own
            # builder when nothing forces one, so a force equal to it cannot be told
            # apart here and loses silently too.
            if backend != LEGACY_FOLD_BACKEND and network_builder_backend not in (
                None,
                sn.builder_backend,
            ):
                _LOG.warning(
                    "methodology %s builds the street network with %s while the "
                    "deployment's legacy_fold_engine is %s; its forced %s builder "
                    "is not used for this project",
                    policy.version,
                    LEGACY_FOLD_BACKEND,
                    legacy_fold_engine,
                    network_builder_backend,
                )
            backend, fallback = LEGACY_FOLD_BACKEND, False
    # ``policy`` (the project's science version) decides the loader-side shape
    # policies (component retention, AOI truncation, junction dedup).
    # Resolver-owned keys, spread after the typed sections so they always win.
    params_by_role["network"] = {
        "feature_type_id": str(ft["network"]),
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
        "component_min_nodes": policy.component_min_nodes,
        "edge_intersection_truncation": policy.edge_intersection_truncation,
        # A deployment rollout override is resolved at execution time. It is
        # present in the ordinary loader params, so manifests/cache identity
        # remain truthful and a rollback cannot reuse candidate artifacts.
        "builder_backend": backend,
        "fallback_to_legacy_on_compatibility_error": fallback,
        # Only under a methodology that builds the network the legacy way, so every
        # other project's network params stay as they were.
        **({"legacy_fold": legacy_fold} if legacy_fold is not None else {}),
    }

    # ---- Accessibility chain (SamplePoint/Poi/OpenSpace) ----------
    # These produce the curated map-layer features the accessibility
    # *indicators* consume; the multi-source Dijkstra is no longer a loader.
    loader_classes.extend([SamplePointLoader, PoiLoader, OpenSpaceLoader])
    # Typed sections flow via model_dump(); resolver-owned identity/CRS/origin
    # keys are spread LAST so they always win (the typed sections are
    # ``extra="forbid"`` and structurally cannot supply a resolver-owned key).
    params_by_role["sample_points"] = {
        **project_config.sample_points.model_dump(mode="json"),
        "feature_type_id": str(ft["sample_point"]),
        "grid_crs": "EPSG:4326",  # RasterGridLoader stores cells in 4326
        "region_record_ref": acquisition_region_record_ref,
        # Clip ORIGINS to the unbuffered analysis region (legacy urban_sample_points):
        # the network/destinations/density cells span the buffered acquisition region,
        # but origins outside the analysis region would pollute reported indicators.
        "analysis_region_record_ref": REGION_SOURCE_RECORD_REF,
        # Pedestrian sample support is Layer-B intent on street_network; the
        # sample-point loader retains only the resolved execution parameter.
        "origin_model": (
            "street_sample_points"
            if project_config.street_network.pedestrian_sample_model == "network"
            else "grid"
        ),
        # v1 drops geometrically-coincident junction samples so high-degree
        # junctions stop being weighted k times in every rollup.
        "dedup_coincident": policy.dedup_junctions,
        # The origin rules of the legacy method, only under a methodology that has
        # them, so every other project's sample point params stay as they were.
        **(
            {"exclude_highways": list(policy.origin_excluded_highways)}
            if policy.origin_excluded_highways
            else {}
        ),
        **({"integer_offsets": True} if policy.origin_integer_offsets else {}),
        **(
            {"open_space_surface": policy.origin_open_space_surface}
            if policy.origin_open_space_surface != "public"
            else {}
        ),
    }
    params_by_role["poi"] = {
        **project_config.poi.model_dump(mode="json"),
        "feature_type_id": str(ft["poi"]),
        "region_record_ref": acquisition_region_record_ref,
        # Destinations made the way legacy's OSM import presents them, only under a
        # methodology that asks (it takes centroids in the project's metric CRS), so
        # every other project's POI params stay as they were.
        **(
            {
                "osm_model": policy.destination_osm_model,
                **(
                    {"metric_crs": project_config.metric_crs.id}
                    if project_config.metric_crs is not None
                    else {}
                ),
            }
            if policy.destination_osm_model != "ghsci"
            else {}
        ),
    }
    # Open space has a fixed legacy definition (no per-project taxonomy). It
    # needs the projected metric CRS for the legacy geometry math; None lets the
    # loader auto-pick the region's local UTM (mirrors NetworkLoader target_crs).
    params_by_role["open_space"] = {
        **project_config.open_space.model_dump(mode="json"),
        "feature_type_id": str(ft["open_space"]),
        "region_record_ref": acquisition_region_record_ref,
        # Areas of open space made from OSM the way legacy's import presents it, only
        # under a methodology that asks, so every other project's params stay as they were.
        **(
            {"osm_model": policy.destination_osm_model}
            if policy.destination_osm_model != "ghsci"
            else {}
        ),
        "metric_crs": (
            project_config.metric_crs.id
            if project_config.metric_crs is not None
            else None
        ),
    }

    # ---- Green space from imagery (ADR 0019) --------------------------
    # The year's NDVI is a layer loader of its own; green only measures it. Each
    # setting goes to the loader that uses it: the scenes' to the layer, the
    # threshold to the extraction.
    from ghsci.loaders.builtins.greenness import GreennessLoader
    from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
    from ghsci.settings.green_space import EARTH_ENGINE_METHODS

    green = project_config.green_space
    earth_engine = green.method in EARTH_ENGINE_METHODS
    loader_classes.extend([NdviYearLoader, GreennessLoader])
    params_by_role["greenness"] = {
        "ndvi_threshold": green.ndvi_threshold,
        "region_record_ref": REGION_SOURCE_RECORD_REF,
    }
    params_by_role["ndvi_year"] = {
        "feature_type_id": str(ft["ndvi_year"]),
        "method": green.method,
        "year": green.year or imagery_year(project_config.target_year),
        "max_scene_cloud_pct": green.max_scene_cloud_pct,
        # Earth Engine reads the region only, on the project's metric grid
        "acquisition_region_record_ref": (
            REGION_SOURCE_RECORD_REF if earth_engine else acquisition_region_record_ref
        ),
        **(
            {"metric_crs": project_config.metric_crs.id}
            if earth_engine and project_config.metric_crs is not None
            else {}
        ),
    }

    # ---- The user's own polygons (only when configured; ADR 0020) --
    areas_canonical = static_config.canonical_custom_areas_params
    if areas_canonical is not None:
        from ghsci.loaders.builtins.custom_areas import CustomAreasLoader

        loader_classes.append(CustomAreasLoader)
        params_by_role["custom_areas"] = {
            **areas_canonical,
            "feature_type_id": str(ft["custom_area"]),
            "region_record_ref": REGION_SOURCE_RECORD_REF,
            # Shares are stored under the GHSCI method only, read from the raster
            # the grid read in this apply (ADR 0021).
            "population_border_cells": policy.population_border_cells,
            # Overlap widths, and a planar area, in the project's metric CRS, as the
            # preview measures them.
            "metric_crs": crs_id(project_config.metric_crs),
            # Measured as the region is, so an area and its city share one rule.
            **({"planar_area": True} if policy.region_area == "planar" else {}),
        }

    # ---- Urban heat from imagery (every project; ADR 0019, 0025) ------
    # ``heat_season`` decides the season, its year and the metric CRS; the two
    # hot-season composites and the index read all three from it. Each gets the
    # method; only the season gets the year and the CRS, and only when the project
    # sets them (unset: the latest ended season up to the target year, and the
    # region's UTM zone).
    from ghsci.loaders.builtins.heat_season import HeatSeasonLoader
    from ghsci.loaders.builtins.hot_season import (
        LandsatHotSeasonLoader,
        S2HotSeasonLoader,
    )
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader

    heat = project_config.urban_heat
    loader_classes.extend(
        [HeatSeasonLoader, LandsatHotSeasonLoader, S2HotSeasonLoader, UrbanHeatLoader]
    )
    # where the downloads are kept (how they are read, not what they are: out of
    # the reuse key); without it they are read on every run
    store = (
        {
            "fetch_cache_enabled": bool(cache_enabled),
            **(
                {"fetch_cache_catalog_path": str(cache_catalog_path)}
                if cache_catalog_path is not None
                else {}
            ),
        }
        if cache_root is not None
        else {}
    )
    params_by_role["heat_season"] = {
        "feature_type_id": str(ft["heat_season"]),
        "method": heat.method,
        **(
            {"year": heat.year}
            if heat.year is not None
            else {"default_year": project_config.target_year}
        ),
        **(
            {"metric_crs": project_config.metric_crs.id}
            if project_config.metric_crs is not None
            else {}
        ),
        "region_record_ref": REGION_SOURCE_RECORD_REF,
        "acquisition_region_record_ref": acquisition_region_record_ref,
        **(
            {"fetch_cache_dir": str(Path(cache_root) / "modis")} | store
            if cache_root is not None
            else {}
        ),
    }
    for layer in ("landsat_hot_season", "s2_hot_season"):
        params_by_role[layer] = {
            "feature_type_id": str(ft[layer]),
            "method": heat.method,
            "region_record_ref": REGION_SOURCE_RECORD_REF,
            "acquisition_region_record_ref": acquisition_region_record_ref,
        }
    params_by_role["urban_heat"] = {
        "method": heat.method,
        "region_record_ref": REGION_SOURCE_RECORD_REF,
        "acquisition_region_record_ref": acquisition_region_record_ref,
        **({"fetch_cache_dir": str(cache_root)} if cache_root is not None else {}),
    }

    # ---- GTFS (only when configured) ------------------------------
    gtfs_canonical = static_config.canonical_gtfs_params
    if not gtfs_canonical:
        return

    from ghsci.loaders.builtins._gtfs_days import days_of_entries
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    # ``gtfs_canonical`` is one merged-params dict per ``sources.gtfs`` entry
    # (preset defaults merged; each entry carries an uploaded ``source_path``
    # (staged) OR a ``fetch`` spec — enforced by ``_canonical_gtfs_source_params``).
    # Uploads become feed_paths directly; fetch specs become fetch_feeds, which
    # GtfsLoader.resolve_runtime_params downloads + appends to feed_paths at apply.
    feed_paths: list[str] = [
        str(e["source_path"]) for e in gtfs_canonical if e.get("source_path")
    ]
    # One catalogue feed (or copy) added twice is fetched once.
    fetch_feeds: list[dict[str, Any]] = list(
        {
            tuple(
                e["fetch"].get(k) for k in ("provider", "feed_id", "dataset_id")
            ): dict(e["fetch"])
            for e in reversed(gtfs_canonical)
            if e.get("fetch")
        }.values()
    )[::-1]

    first = gtfs_canonical[0]
    gtfs_params: dict[str, Any] = {
        "feature_type_id": str(ft["pt_stop"]),
        "feed_paths": feed_paths,
        "fetch_feeds": fetch_feeds,
        **days_of_entries(gtfs_canonical, project_config.target_year),
        # GtfsLoader clips transit stops to the region polygon, so (like the
        # other acquisition loaders) it reads the buffered region when set.
        "region_record_ref": acquisition_region_record_ref,
    }
    # Service-fetch: inject the cross-project cache root so the loader's
    # resolve_runtime_params can download the selected feeds at apply (mirrors
    # the population fetch_cache_dir injection above).
    if fetch_feeds:
        if gtfs_cache_dir is None:
            raise UnresolvableConfigError(
                "GTFS service-fetch is configured (sources.gtfs[].params.fetch) "
                "but no cache directory was passed to resolve_apply_args. This is "
                "an internal wiring error: callers derive it from "
                "DeploymentConfig.cache.dir_for('gtfs'). Pass gtfs_cache_dir."
            )
        gtfs_params["fetch_cache_dir"] = str(gtfs_cache_dir)
        if cache_catalog_path is not None:
            gtfs_params["fetch_cache_catalog_path"] = str(cache_catalog_path)
        gtfs_params["fetch_cache_enabled"] = bool(cache_enabled)
        # Only a Transitland feed needs the key; every other project's params
        # never hold it.
        if transitland_api_key and any(
            f.get("provider") == "transitland" for f in fetch_feeds
        ):
            gtfs_params["transitland_api_key"] = transitland_api_key
        # A link's key and the deadline of a link's download, for links alone:
        # a project without one resolves to the params it always had.
        links = [
            str(f.get("feed_id")) for f in fetch_feeds if f.get("provider") == "url"
        ]
        if links and gtfs_link_deadline_s is not None:
            gtfs_params["fetch_link_deadline_s"] = gtfs_link_deadline_s
        # Whose copy of a link the run reads (another owner's never).
        if links and gtfs_link_project_id is not None:
            gtfs_params["link_project_id"] = gtfs_link_project_id
        link_queries = {
            feed_id: query
            for feed_id in links
            if (query := (gtfs_link_queries or {}).get(feed_id))
        }
        if link_queries:
            gtfs_params["link_queries"] = link_queries
    # Apply-window knobs from the FIRST entry; entries 2..N must agree.
    for optional_key in _GTFS_APPLY_WINDOW_KNOBS:
        first_value = first.get(optional_key)
        if first_value is not None:
            gtfs_params[optional_key] = first_value
        first_cmp = _comparable_knob(optional_key, first_value)
        for idx, entry_params in enumerate(gtfs_canonical[1:], start=2):
            entry_value = entry_params.get(optional_key)
            if entry_value is None and first_value is None:
                continue  # both omit — uniform
            # Compare NORMALISED values: raw comparison rejects configs that mean the
            # same thing (a reordered service_days, a tuple vs a JSON list).
            if _comparable_knob(optional_key, entry_value) != first_cmp:
                raise UnresolvableConfigError(
                    f"GTFS source entry #{idx} declares "
                    f"{optional_key}={entry_value!r} but entry #1 "
                    f"declared {first_value!r}. v1 applies one window "
                    "across every feed — repeat the value on each "
                    "entry, or remove it from all entries.",
                    context={"error_code": "gtfs_service_day_invalid"},
                )
    # A project that chooses no window is measured in its methodology's default one (legacy:
    # 07:00-19:00, not the AM peak); a window it sets is used as set. Methodologies without a
    # default send nothing, so the stored parameters of every other project stay as they were.
    if "time_window" not in gtfs_params and policy.gtfs_default_time_window:
        start, end = policy.gtfs_default_time_window
        gtfs_params["time_window"] = {"start": start, "end": end}
    # Blank stop times interpolated where the methodology asks and the project does not
    # choose; nothing is sent otherwise, so other projects' ingestion keys stay as they were.
    if (
        policy.gtfs_interpolate_stop_times
        and "interpolate_stop_times" not in gtfs_params
    ):
        gtfs_params["interpolate_stop_times"] = True
    # An extended route type read as its base mode where the methodology asks; only a
    # route_types filter reads it, so other projects' ingestion keys stay as they were.
    if (
        policy.gtfs_extended_route_types != "as_is"
        and gtfs_params.get("route_types") is not None
    ):
        gtfs_params["extended_route_types"] = policy.gtfs_extended_route_types
    # Headways counted the way legacy counts them, only under a methodology that asks, so
    # every other project's params (and so its ingestion key) stay as they were.
    if policy.gtfs_headway_model != "gtfs_kit":
        gtfs_params["headway_model"] = policy.gtfs_headway_model
    # Coverage measured on the service the headway reports where the methodology asks;
    # nothing is sent otherwise, so other projects' ingestion keys stay as they were.
    if policy.gtfs_coverage_model != "stop":
        gtfs_params["coverage_model"] = policy.gtfs_coverage_model
    params_by_role["gtfs"] = gtfs_params
    loader_classes.append(GtfsLoader)


__all__ = [
    "ResolvedApplyArgs",
    "loader_settings_identities",
    "planned_indicator_slugs",
    "planned_loader_classes",
    "resolve_apply_args",
]
