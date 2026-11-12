"""Canonical bundled example projects — the single source of truth.

The template catalog (``ghsci.templates``) and the tests both derive the example
from these typed factories, so a bundled example is **current-schema by
construction**:
``ProjectConfig``'s ``extra="forbid"`` makes it impossible for an example to
carry a field the schema has since removed. (That is the class of drift the old
frontend-only ``lasPalmasExampleDraft()`` TypeScript copy suffered — it
duplicated the Pydantic schema in TS and went stale, leaving an ``open_space``
key in persisted drafts after the field was removed.)

The first example keeps the published boundary, population and transit inputs. OSM
is resolved as a current, checksum-pinned provider PBF so it covers the acquisition
buffer plus OSMnx's graph-construction guard area. The second is legacy GHSCI 4.16's
own reference run, every input bundled and pinned by SHA-256, the map included.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from ghsci.bundled_data import (
    LAS_PALMAS_2025_GTFS_ZIP,
    LAS_PALMAS_2025_OSM_PBF,
    LAS_PALMAS_2025_POP_TIF,
    LAS_PALMAS_2025_REGION_GEOJSON,
    LAS_PALMAS_2025_URBAN_CENTRE_GPKG,
    LAS_PALMAS_GTFS_ZIP,
    LAS_PALMAS_POP_TIF,
    LAS_PALMAS_RAW_BOUNDARY_GEOJSON,
    LAS_PALMAS_REGION_GEOJSON,
    LAS_PALMAS_REPORT_COVER_JPG,
    LAS_PALMAS_REPORT_INTRODUCTION_JPG,
    LAS_PALMAS_URBAN_CENTRE_GPKG,
    bundled_data_locator,
    pinned_bundled_data_locator,
)
from ghsci.settings.accessibility import SamplePointsConfig
from ghsci.settings.aggregation import LegacyGridAggregation
from ghsci.settings.metadata import (
    GHS_POP_E2025_R2023A_DATASET_METADATA,
    GHS_POP_R2022A_DATASET_METADATA,
    GTFS_GUAGUAS_2023_DATASET_METADATA,
    GTFS_GUAGUAS_2025_DATASET_METADATA,
    OSM_DATASET_METADATA,
    OSM_LAS_PALMAS_20260728_DATASET_METADATA,
)
from ghsci.settings.project_config import (
    CountryReference,
    CRSReference,
    ProjectConfig,
)
from ghsci.settings.region import RegionFromFile
from ghsci.settings.reporting import (
    BoundaryLayer,
    ReportImage,
    ReportingConfig,
    ReportLanguage,
)
from ghsci.settings.sources import ProjectSources, SourceSelection
from ghsci.settings.street_network import StreetNetworkConfig
from ghsci.settings.threshold import Threshold

if TYPE_CHECKING:
    from ghsci.storage.interfaces.project_config import ProjectRecord

#: The template's own codename.
LAS_PALMAS_CODENAME = "las-palmas"
#: The reference run's codename. Not ``las-palmas_…``: an account's copies of the
#: first example are recognised by that prefix (``_clone_for_owner``).
LAS_PALMAS_2025_CODENAME = "las-palmas-2025-reference"
LAS_PALMAS_2025_NAME = "Las Palmas 2025 — reference run (legacy 4.16 inputs)"
#: The SHA-256 of the first example's population tile (``LAS_PALMAS_POP_TIF``). No
#: certified dataset is GHS-POP R2022A, so the example declares it by digest for the
#: canonical grid, and staging refuses a tile with other bytes.
_LAS_PALMAS_POP_SHA256 = (
    "23bbd77833b35129b17f733383cc0e3d197322f545cdccf9f0ea2d0164c088e1"
)


def las_palmas_template(*, codename: str = LAS_PALMAS_CODENAME) -> ProjectConfig:
    """The bundled, apply-ready Las Palmas web example — a frozen snapshot.

    Pins (all deliberate; the inputs are the published legacy Las Palmas
    study's, the method and grid are the project defaults):

    - **Region** = the exact legacy ``urban_study_region`` polygon (municipal
      boundary ∩ GHS urban centre, 62.99 km²), bundled as package data — not a
      bbox. ``buffer_m=1600`` is the GHSCI default (legacy ``study_buffer``).
      It is an *edge-effect* buffer only: origins are clipped back to the
      unbuffered region (``SamplePointLoader.analysis_region_record_ref``),
      and the in-region network is provably buffer-invariant (re-derived at
      1600 m and 5000 m — identical node set, edge set, and total length to
      2 dp). A wider buffer costs ingest time and buys edge fairness.
    - **OSM** = an automatically resolved Geofabrik PBF covering the complete
      acquisition extent. Its checksum and replication timestamp are retained
      in lineage; refreshing data intentionally advances the map snapshot, so
      this example's figures move with the map and the description says so
      (the pinned one is ``las_palmas_2025_reference_template``).
    - **Street network** = the canonical PBF-to-OSMnx graph path.
    - **metric_crs = EPSG:5635** (the legacy analysis CRS) so the buffer
      matches the published geometry. A *new*
      project leaves ``metric_crs`` unset (backend auto-picks the local UTM
      zone); this pin is Las-Palmas-specific.
    - **Method and grid** = the project defaults: the GHSCI method
      (``legacy_v0``) on the canonical 100 m grid, so its custom areas add up to
      the region (ADR 0021). This example's map moves with OpenStreetMap, so it
      reproduces no fixed figures; legacy GHSCI 4.16's parity run is
      ``las_palmas_2025_reference_template``.
    - **Population** = the GHS-POP R2022A E2020 tile the published study used
      (bundled, Mode A ``source_path``; SHA256-identical to the study's own
      copy). That study ran legacy up to v4.14, which warped the raster with
      ``Resampling.nearest`` onto a 104.63 m lattice GDAL picked itself and so
      lost ~8.7 % of the population. This example allocates the tile onto the
      canonical grid instead, so its figures differ from that older publication.
    - **Sample points** carry the published study's filters: the grid clip,
      the open-space exclusion and the one-person population gate. Without them
      the origin set runs ~27 % over the published 33.6k and every within-city
      z-score (walkability) shifts. The coincident dedup is the methodology's
      (``dedup_junctions``, off under the default ``legacy_v0``), and
      ``dedup_coincident`` below is not read. New projects keep the looser
      backend defaults; these switches keep the example's origins close to the
      published study's.

    - **Report** = legacy's example report text (its ``reporting:`` block, with
      "region configuration file" read as the project's report settings) in
      English, Spanish and Catalan, marked as an example, with legacy's two
      example photographs and their credits; the study-region map draws the
      municipal boundary and the GHS urban centre the region was cut from, with
      the citations of the published study.

    ``accessibility`` / ``poi`` keep backend defaults.
    """
    return ProjectConfig(
        name="Las Palmas de Gran Canaria",
        codename=codename,
        description=(
            "Example project — Las Palmas de Gran Canaria, Spain. Its street map is "
            "the latest OpenStreetMap extract, fetched when its data are first "
            "prepared, so its numbers move when the map is refreshed. For figures "
            f"that are the same on every instance, use “{LAS_PALMAS_2025_NAME}”."
        ),
        target_year=2026,
        country=CountryReference(code="ES"),
        region=RegionFromFile(
            # ``package://`` locator, NOT an absolute path: the install path
            # embeds the release directory and would churn the example's
            # fingerprint on every deploy (false "out of date").
            path=bundled_data_locator(LAS_PALMAS_REGION_GEOJSON),
            buffer_m=1600.0,
        ),
        metric_crs=CRSReference(id="EPSG:5635"),
        street_network=StreetNetworkConfig(),
        sample_points=SamplePointsConfig(
            clip_to_grid_cells=True,
            dedup_coincident=True,
            exclude_open_space=True,
            # Explicit since the default became OFF: accessibility no longer
            # stops at the edge of habitation by default, but this example
            # reproduces published v0 numbers and the published origin set is
            # population-gated at one person.
            origin_pop_threshold=Threshold(enabled=True, value=1.0, on_missing="drop"),
        ),
        sources=ProjectSources(
            # Population: Mode A on the bundled GHS-POP R2022A tile — the
            # published study's own product (see docstring for the
            # resampling-loss note). Preset-less; explicit R2022A metadata.
            population=SourceSelection(
                loader="raster_grid_loader",
                preset=None,
                params={
                    "source_path": bundled_data_locator(LAS_PALMAS_POP_TIF),
                    # Las Palmas is an island: the tile's NoData is ocean. GHS-POP is
                    # a modelled population *count* surface whose NoData marks area
                    # outside the modelled land grid — no residents, not unknown
                    # residents — so it is sound to count it as zero. Preset-less
                    # sources must say this themselves; the loader's default is
                    # ``"error"`` precisely so nobody inherits the assumption by
                    # accident. Cited: JRC GHSL Data Package 2023.
                    "nodata_policy": "zero",
                    # Same rule, same reason: the canonical grid shares the
                    # raster's people out onto its cells, which is only defined
                    # for extensive counts, so this is stated explicitly.
                    # GHS-POP is a count surface (the GHS-POP preset states the
                    # same value for this product); preset-less sources have to
                    # say it themselves.
                    "value_semantics": "count",
                    # The canonical grid cites the dataset it allocates.
                    "dataset_id": f"custom:{_LAS_PALMAS_POP_SHA256}",
                },
                metadata=GHS_POP_R2022A_DATASET_METADATA,
            ),
            # OSM is mandatory. Auto-fetch resolves a provider PBF covering the
            # buffered acquisition region plus OSMnx's 500 m guard; the raw
            # checksum is retained as immutable run provenance.
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                params={"osm_extract_source": "Geofabrik"},
                metadata=OSM_DATASET_METADATA,
            ),
            # GTFS: the published study's own Guaguas feed (bundled, retrieved
            # 2023-02-22), reduced over the SAME temporal window as the legacy
            # run — ``date_range`` = the legacy config's 20230405-20230605
            # (end-exclusive), averaged over its weekday service dates, measured
            # across legacy's 07:00-19:00 ``analysis_period``.
            #
            # The band is stated EXPLICITLY rather than hidden behind a named
            # vocabulary member. 07:00-19:00 is one project's number, not a
            # published standard (the TCQSM buckets are), so it belongs in this
            # project's config, not in the shared ``gtfs_vocab`` taxonomy — and a
            # reader sees the hours here instead of having to go look a name up.
            # ``service_days`` is omitted: an explicit band defaults to Mon-Fri,
            # which is exactly legacy's ``dow``.
            #
            # One axis still differs from legacy and is NOT temporal, so it is left
            # to the methodology: the single-date headway formula (gtfs-kit's mean
            # gap between departures vs legacy's ``round(window_minutes /
            # departures)``, ``gtfs_headway_model``). The across-direction reduction
            # is legacy's already: it takes the lowest direction too, which is why
            # ``legacy_no_direction_split`` is NOT set.
            gtfs=[
                SourceSelection(
                    loader="gtfs_loader",
                    preset=None,
                    params={
                        "source_path": bundled_data_locator(LAS_PALMAS_GTFS_ZIP),
                        # A midweek Wednesday inside the window — the date the
                        # preflight liveness checks run against. (The direction-split
                        # probe is NOT single-date: it spans every analysis date.)
                        "representative_date": "20230419",
                        # LISTS, not tuples: ``SourceSelection.params`` is a JSON
                        # blob (it round-trips through the immutable config
                        # snapshot), and a tuple comes back as a list. Pydantic
                        # coerces both into their declared tuple types at
                        # loader-param validation.
                        "date_range": ["20230405", "20230605"],
                        "time_window": {"start": "07:00:00", "end": "19:00:00"},
                    },
                    metadata=GTFS_GUAGUAS_2023_DATASET_METADATA,
                )
            ],
        ),
        reporting=_las_palmas_reporting(),
    )


def las_palmas_2025_reference_template(
    *, codename: str = LAS_PALMAS_2025_CODENAME
) -> ProjectConfig:
    """Legacy GHSCI 4.16's own Las Palmas reference run, every input pinned.

    Legacy's worked example (global-indicators 08f9614e,
    ``process/data/examples/ES_Las_Palmas_2025/configuration/ES_Las_Palmas_2025.yml``)
    is the run the parity evidence in ``METHODOLOGY_DECISIONS.md`` was measured
    against. This example carries its inputs, bundled and pinned by SHA-256
    (``pinned_bundled_data_locator``), so every instance reads the same bytes. Only
    green space, which legacy's run has not, reads Sentinel-2 images. Each source's ``metadata.notes`` names the legacy file
    and its digest; the licences are legacy's.

    - **Year** 2025 (``year``), **CRS** EPSG:5635 (``crs.srid``), and legacy's
      1600 m study buffer.
    - **Region** = the municipality ∩ the GHS-UCDB R2024A urban centre
      (``urban_intersection: true``), 37.21 km². Legacy builds it at run time and
      ships no copy, so it is derived from legacy's two files
      (``scripts/build_las_palmas_2025_region.py``).
    - **Map** = legacy's OpenStreetMap.fr extract of 2026-07-28, clipped by legacy
      to the municipality + 2,500 m without whole streets. For this region every
      street the network reads is whole; for the other example's 62.99 km² region
      it is not, and the network loader refuses it. Legacy built its street network
      from Overpass as of 2026-07-28T00:00Z and everything else from this extract
      (replicated 20:21Z that day); ghsci builds both from the extract.
    - **Population** = legacy's clip of GHS-POP E2025 R2023A tile R6_C17, read as
      the other example reads its tile (a count surface, NoData as no residents).
    - **Timetable** = legacy's Guaguas feed over its window 20250405-20250605
      (end-exclusive), weekdays, 07:00-19:00 (legacy's ``analysis_period``).
    - **Method** = ``legacy_v4_16`` on legacy's 100 m grid, stated here rather
      than taken from the project defaults (the GHSCI method on the canonical
      grid since ADR 0021): this run exists to reproduce legacy's figures. And the
      other example's sample-point filters (legacy's ``pop_min_threshold: 1``
      among them).
    - **Report** = the other example's, with the R2024A urban centre on the map.
    """
    pin = pinned_bundled_data_locator
    return ProjectConfig(
        name=LAS_PALMAS_2025_NAME,
        codename=codename,
        description=(
            "Reference run: legacy GHSCI 4.16's own Las Palmas worked example "
            "(global-indicators 08f9614e, ES_Las_Palmas_2025). Every input is "
            "bundled and pinned by SHA-256, so it reads the same data on every "
            "instance; only green space downloads satellite images. Map: the OpenStreetMap.fr extract of 2026-07-28 "
            "(ODbL 1.0). Population: GHS-POP E2025 R2023A (CC BY 4.0). Timetable: "
            "the Guaguas 2025 feed, weekdays 5 April to 4 June 2025, 07:00-19:00; "
            "the feed carries no licence statement (legacy describes it as published "
            "for public reuse, with credit to Guaguas). Region: the municipality "
            "intersected with the GHS-UCDB R2024A urban centre, derived by GHSCI from "
            "legacy's two files because legacy builds it at run time and ships no "
            "copy. For current data, use the “Las Palmas de Gran Canaria” example, "
            "which fetches the latest map."
        ),
        target_year=2025,
        country=CountryReference(code="ES"),
        region=RegionFromFile(
            path=pin(LAS_PALMAS_2025_REGION_GEOJSON),
            buffer_m=1600.0,
            # Shown by the region settings in place of the locator, digest and all.
            original_filename=LAS_PALMAS_2025_REGION_GEOJSON,
        ),
        metric_crs=CRSReference(id="EPSG:5635"),
        methodology="legacy_v4_16",
        aggregation=LegacyGridAggregation(method="legacy_grid"),
        street_network=StreetNetworkConfig(),
        sample_points=SamplePointsConfig(
            clip_to_grid_cells=True,
            dedup_coincident=True,
            exclude_open_space=True,
            origin_pop_threshold=Threshold(enabled=True, value=1.0, on_missing="drop"),
        ),
        sources=ProjectSources(
            population=SourceSelection(
                loader="raster_grid_loader",
                preset=None,
                params={
                    "source_path": pin(LAS_PALMAS_2025_POP_TIF),
                    # As for the other example's GHS-POP tile (see there).
                    "nodata_policy": "zero",
                    "value_semantics": "count",
                },
                metadata=GHS_POP_E2025_R2023A_DATASET_METADATA,
            ),
            # Mode A on legacy's extract: no provider is asked for a map.
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                params={"source_path": pin(LAS_PALMAS_2025_OSM_PBF)},
                metadata=OSM_LAS_PALMAS_20260728_DATASET_METADATA,
            ),
            gtfs=[
                SourceSelection(
                    loader="gtfs_loader",
                    preset=None,
                    params={
                        "source_path": pin(LAS_PALMAS_2025_GTFS_ZIP),
                        # A Wednesday inside the window, after Holy Week.
                        "representative_date": "20250423",
                        "date_range": ["20250405", "20250605"],
                        "time_window": {"start": "07:00:00", "end": "19:00:00"},
                    },
                    metadata=GTFS_GUAGUAS_2025_DATASET_METADATA,
                )
            ],
        ),
        reporting=_las_palmas_reporting(
            locate=pin,
            urban_centre=BoundaryLayer(
                path=pin(LAS_PALMAS_2025_URBAN_CENTRE_GPKG),
                source="GHS Urban Centre Database R2024A (EU JRC, 2024)",
                citation=(
                    "Pesaresi, M., Schiavina, M., Politis, P., Freire, S., "
                    "Krasnodębska, K., Uhl, J. H., … Kemper, T. (2024). Advances on "
                    "the Global Human Settlement Layer by joint assessment of Earth "
                    "Observation and population survey data. International Journal "
                    "of Digital Earth, 17(1)."
                ),
            ),
        ),
    )


def _las_palmas_reporting(
    *,
    locate: Callable[[str], str] = bundled_data_locator,
    urban_centre: BoundaryLayer | None = None,
) -> ReportingConfig:
    """Built per call, so no caller shares (and can mutate) one instance.

    ``locate`` makes each asset's locator (the reference run pins them);
    ``urban_centre`` replaces the GHS urban centre 2015 layer on the map."""
    return ReportingConfig(
        languages={
            "en": ReportLanguage(
                name="Las Palmas de Gran Canaria",
                country="Spain",
                summary_spatial=(
                    "After reviewing spatial indicator results for your city, provide a "
                    "contextualised summary by modifying the spatial summary text for each "
                    "configured language in the project's report settings."
                ),
                city_context=(
                    "Edit the project's report settings to provide background context for "
                    "your study region. Please briefly summarise the location, history and "
                    "topography, as relevant."
                ),
            ),
            "es": ReportLanguage(name="Las Palmas de Gran Canaria", country="España"),
            "ca": ReportLanguage(name="Las Palmas de Gran Canaria", country="Espanya"),
        },
        example=True,
        cover_image=ReportImage(
            path=locate(LAS_PALMAS_REPORT_COVER_JPG),
            credit=(
                "Feature inspiring healthy, sustainable urban design from your city, "
                "crediting the source, e.g.: Carl Higgs, Bing Image Creator, 2023"
            ),
            description=(
                "Example image of a vibrant, walkable, urban neighbourhood with diverse "
                "people using active modes of transport and a tram (replace with a "
                "photograph, customised in region configuration)"
            ),
        ),
        introduction_image=ReportImage(
            path=locate(LAS_PALMAS_REPORT_INTRODUCTION_JPG),
            credit=(
                "Feature inspiring healthy, sustainable urban design from your city, "
                "crediting the source, e.g.: Eugen Resendiz, Bing Image Creator, 2023"
            ),
            description=(
                "Example image of a vibrant, walkable, urban area (replace with a "
                "photograph or your own image, customised in region configuration)"
            ),
        ),
        boundary_layers={
            "administrative": BoundaryLayer(
                path=locate(LAS_PALMAS_RAW_BOUNDARY_GEOJSON),
                source="Instituto Geográfico Nacional (2019)",
                citation=(
                    "Instituto Geográfico Nacional (2019). Base de datos de divisiones "
                    "administrativas de España. "
                    "https://datos.gob.es/en/catalogo/e00125901-spaignllm ."
                ),
            ),
            "urban": urban_centre
            or BoundaryLayer(
                path=locate(LAS_PALMAS_URBAN_CENTRE_GPKG),
                source="Global Human Settlements urban centres: 2015 (EU JRC, 2019)",
                citation=(
                    "Florczyk, A. et al. (2019): GHS Urban Centre Database 2015, "
                    "multitemporal and multidimensional attributes, R2019A. European "
                    "Commission, Joint Research Centre (JRC). "
                    "https://data.jrc.ec.europa.eu/dataset/53473144-b88c-44bc-b4a3-4583ed1f547e"
                ),
            ),
        },
    )


#: The built-in example fixtures, as zero-arg factories returning a frozen
#: ``ProjectConfig``. Extension point: append a factory and it is seeded,
#: drift-reconciled and delete-protected (``ghsci.api.builtin_examples``), and
#: left unowned by ``--adopt-unowned`` (``ghsci.auth.bootstrap``), with no other
#: change. It lives here, below the API layer, because those auth commands must
#: know the fixture too.
BUILTIN_EXAMPLES: list[Callable[[], ProjectConfig]] = [
    las_palmas_template,
    las_palmas_2025_reference_template,
]

#: Codenames of the built-in fixtures. Computed once at import; each factory is
#: a cheap in-memory build.
BUILTIN_EXAMPLE_CODENAMES: frozenset[str] = frozenset(
    factory().codename for factory in BUILTIN_EXAMPLES
)


def is_builtin_fixture(project: ProjectRecord) -> bool:
    """Whether ``project`` is a server-seeded fixture row: UNOWNED, with a
    built-in codename. The one identity the reconcile, the delete guard, the
    cutover adoption and the activation check share. An owned row with the same
    codename — an account's clone, a template instance, or the fixture handed to
    a user by an ownership transfer — is that user's project."""
    return project.owner_id is None and project.codename in BUILTIN_EXAMPLE_CODENAMES
