"""``ProjectConfig`` — Layer B (project/user-dependent intent).

The user-facing typed model. M1's first slice covers identity, region,
sources, and documentation — enough to round-trip a project, save
intent, and create a snapshot. Indicator selection, report selection,
scenarios, custom destinations, and parameter overrides land in follow-up
M1 PRs alongside the catalog API, scenario CRUD, and the indicator selection
UI.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import AnyUrl, BaseModel, ConfigDict, EmailStr, Field, field_validator

from ghsci.settings.accessibility import (
    AccessScoresConfig,
    OpenSpaceConfig,
    PoiConfig,
    SamplePointsConfig,
)
from ghsci.settings.aggregation import AggregationConfig, CanonicalGridAggregation
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.green_space import GreenSpaceConfig
from ghsci.settings.indicators import IndicatorSettings
from ghsci.settings.population import PopulationConfig
from ghsci.settings.region import RegionDefinition
from ghsci.settings.reporting import ReportingConfig
from ghsci.settings.sources import ProjectSources
from ghsci.settings.street_network import StreetNetworkConfig
from ghsci.settings.urban_heat import UrbanHeatConfig

_CODENAME_RE = re.compile(r"^[a-z][a-z0-9_-]*[a-z0-9]$|^[a-z]$")


class CRSReference(BaseModel):
    """Reference into the app catalog's CRS lookup."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    id: str = Field(description="Authority code, e.g. 'EPSG:5635'.")

    @field_validator("id")
    @classmethod
    def _looks_like_authority_code(cls, value: str) -> str:
        if ":" not in value or not value.split(":", 1)[1]:
            raise ValueError("CRS id must be 'AUTHORITY:CODE', e.g. 'EPSG:5635'")
        return value


def source_crs_for(
    explicit: str | None, default_source_crs: CRSReference | None
) -> str:
    """The CRS to read a CRS-less file in: ``explicit``, else the project-level
    ``default_source_crs``, else EPSG:4326. An input interpretation hint only; it stays
    separate from ``metric_crs``, the operation CRS for workflows that need projected
    coordinates. The run and the previews read a file through this one rule."""
    if explicit:
        return explicit
    return default_source_crs.id if default_source_crs is not None else "EPSG:4326"


def crs_id(ref: CRSReference | None) -> str | None:
    """The CRS id of ``ref``; None when no CRS is set."""
    return ref.id if ref is not None else None


class CountryReference(BaseModel):
    """ISO 3166-1 alpha-2 reference into the app catalog's country lookup."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    code: str = Field(min_length=2, max_length=2)

    @field_validator("code")
    @classmethod
    def _uppercase(cls, value: str) -> str:
        if not value.isalpha() or not value.isupper():
            raise ValueError("country code must be uppercase ISO 3166-1 alpha-2")
        return value


class ProjectDocumentation(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    authors: list[str] = []
    contact_name: str | None = None
    contact_email: EmailStr | None = None
    contact_position: str | None = None
    project_url: AnyUrl | None = None


class ProjectConfig(BaseModel):
    """User intent for one project — Layer B per 04_CONFIGURATION_MANAGEMENT.

    Validation posture (deliberate): ``extra="forbid"`` everywhere, but NOT
    Pydantic ``strict=True`` — strict mode rejects list→tuple coercion, which
    breaks every YAML-imported config (YAML parses ``bbox`` as a list) and
    python-dict construction in tests. Type discipline comes from
    ``extra="forbid"`` + field validators instead.
    """

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    name: str = Field(min_length=1)
    codename: str
    description: str | None = None

    region: RegionDefinition
    # The acquisition buffer is a region property — see ``region.buffer_m``
    # (``ghsci.settings.region._RegionBase``), default 1600 m (legacy study_buffer).
    metric_crs: CRSReference | None = None
    """The projected CRS the project measures in: legacy GHSCI's 100 m population
    grid is built in it (``aggregation.method="legacy_grid"``), and the region buffer and
    the street network are projected into it. Unset (default): the local UTM
    zone, picked from the study area. Legacy GHSCI names one per study region
    (EPSG:5635 for Las Palmas); set it to that code to reproduce a legacy study.
    The region's area stays geodesic whatever it is; a cell's is too, except under
    ``legacy_v4_16``, which measures it in this CRS as legacy GHSCI does."""
    default_source_crs: CRSReference | None = None
    """Fallback CRS for source files that carry no embedded CRS metadata.
    This is not a project CRS and never overrides file metadata or explicit
    source-level CRS settings."""
    target_year: int = Field(ge=1900, le=2100)
    country: CountryReference | None = None

    sources: ProjectSources

    street_network: StreetNetworkConfig = StreetNetworkConfig()
    """How the routable street network is built from OSM (travel-mode profile,
    pedestrian sample support, and topology tuning). Replaces the former
    ``sources.network_overrides``. Omitted = ``ghsci_pedestrian`` defaults
    (the published GHSCI pedestrian network)."""

    methodology: Literal["legacy_v0", "v1", "legacy_v4_16"] = "legacy_v0"
    """Science-methodology version for every derived layer and indicator.
    ``legacy_v0`` (default) is the GHSCI method, ghsci's pre-review pipeline:
    every grid value counts toward a boundary by the share of the cell inside
    it, so custom areas that tile the region add up to it (ADR 0021). It was the
    default until 2026-10 and is again from 2026-11.
    ``legacy_v4_16`` (opt-in, for parity) reproduces legacy GHSCI
    (global-indicators 4.16) rule by rule, starting from ``legacy_v0``; so far
    the region's population counts border cells whole, its density is a whole
    number, its acquisition buffer has 8 segments per quarter circle, its
    street network is built
    the way legacy built it (a directed OSMnx read folded into one edge per
    street, with short dead ends dropped), its intersections are the nodes
    with at least two streets left after that, and its walking sample points
    are placed as legacy places them (one where several streets meet, none on
    trunk roads, distances to the end nodes as legacy stores them, and, when
    sample points are kept out of open space, out of every area of open space
    legacy builds, public or not), and destinations can attach to a street that
    starts and ends at one node, and distances to the nearest destination are
    measured as legacy measures them, destinations and areas of open space
    are made from OSM the way legacy's import presents it, a transit stop's
    headway is counted as legacy counts it, an access score is NaN for a
    category no sample point reaches, and a grid cell's access is the mean of
    its sample points' scores, all as in legacy. Its custom areas do not add
    up to the region.
    ``v1`` switches on the
    reviewed corrections (symmetric charged connectors with a snap cap, offset
    unit scaling, small-component retention, edge-intersection AOI truncation,
    junction dedup, GTFS service-coverage gating, all-origins grid support; the
    entrance-first open-space model is built and tested but off in every version).
    Changing it mints NEW indicator result
    sets — every version but ``legacy_v0`` is stamped into ``parameters_json``
    — so the versions' results coexist and old ones are superseded, never
    mutated.
    Resolved to per-behavior switches in ``ghsci.indicators.methodology``."""

    sample_points: SamplePointsConfig = SamplePointsConfig()
    """Pedestrian walkability sampling (``interval_m``, ``clip_to_grid_cells``).
    Replaces ``sources.sample_points_overrides``."""

    indicators: IndicatorSettings = IndicatorSettings()
    """Per-indicator method/parameter configuration (``overrides`` + ``disabled``)
    — a separate surface from the loader sections above because these knobs are
    per *indicator*. Accessibility routing radius, density buffer,
    sample-point snap, per-slug threshold tweaks, etc. live here as per-slug
    overrides; modern defaults apply when omitted. The access-score *method*
    has a project-level knob (``access_scores``) seeded under these overrides.
    See ``ghsci.settings.indicators.IndicatorSettings``."""

    access_scores: AccessScoresConfig = AccessScoresConfig()
    """Project-level access-score method (``scoring`` + optional ``slope``),
    seeded into every access-score indicator (sample-point and grid families)
    under per-slug ``indicators.overrides``. Omitted = catalog defaults
    (binary, the published GHSCI method)."""

    poi: PoiConfig = PoiConfig()
    """Per-project POI (destination) taxonomy overlays. Replaces
    ``sources.poi_overrides``."""

    open_space: OpenSpaceConfig = OpenSpaceConfig()
    """Operator-facing open-space filter (minimum public area). The open-space
    *definition* stays fixed-legacy and non-configurable; this exposes only the
    area threshold."""

    green_space: GreenSpaceConfig = GreenSpaceConfig()
    """Green space from Sentinel-2 imagery (annual NDVI of open spaces, grid cells
    and the region), measured for every project."""

    custom_areas: CustomAreasConfig | None = Field(
        default=None,
        # Left out of every dump while unset, so the config hash of every project
        # without a file stays byte-identical.
        exclude_if=lambda value: value is None,
    )
    """The user's own polygons (school districts, suburbs), whose indicators are
    computed per polygon. Unset: no such grain. See ``ghsci.settings.custom_areas``."""

    urban_heat: UrbanHeatConfig = UrbanHeatConfig()
    """Urban heat from Landsat and Sentinel-2 imagery (the inputs of the heat
    vulnerability index). Off by default: no imagery is fetched unless enabled."""

    aggregation: AggregationConfig = CanonicalGridAggregation(method="canonical")
    """The project's aggregation support — the analysis lattice every
    grid-grain result reports on (choropleth cells, the ``grid_cell`` grain of
    the indicator pyramid). A project-level choice independent of any data
    source; population and every other gridded source are allocated onto it.
    Defaults to the canonical 100 m grid (``canonical``, Settings › Aggregation
    › Custom; ADR 0021). Legacy GHSCI's 100 m population grid (``legacy_grid``,
    Standard) reproduces legacy's population figures. Threaded to
    ``RasterGridLoader`` by the same typed channel as ``sample_points`` /
    ``open_space``. See ``ghsci.settings.aggregation``."""

    population: PopulationConfig = PopulationConfig()
    """Operator-facing population value knobs (``round_value`` + the map
    display ``threshold``). The dataset *source* (upload / auto-fetch) is on
    ``sources.population``; the analysis lattice is the ``aggregation``
    section."""

    documentation: ProjectDocumentation = ProjectDocumentation()

    reporting: ReportingConfig = ReportingConfig()
    """The project's reports (legacy GHSCI's spatial report by default, in
    English) and the text only the project can supply: narrative, photographs,
    DOI. Changing it re-renders the reports, never the analysis."""

    @field_validator("codename")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not _CODENAME_RE.fullmatch(value):
            raise ValueError(
                "codename must be lowercase, start with a letter, and "
                "contain only [a-z0-9_-]"
            )
        return value
