"""A spatial report context for tests: legacy GHSCI's Las Palmas 2025 example.

The narrative, citations and city-level shares are the ones legacy's example
report prints (reference run, global-indicators 08f9614e), so a test can hold
a rendered phrase against legacy's text.
"""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np
import shapely

from ghsci.catalog.attribution import project_credits
from ghsci.indicators.methodology import methodology_identity, resolve_methodology
from ghsci.reports import figures as F
from ghsci.reports.basemap import freeze
from ghsci.reports.context import (
    AccessBar,
    ReportAbout,
    ReportBasemap,
    ReportCitations,
    ReportContext,
    ReportMap,
    ReportMethod,
    ReportStats,
    ReportStudyRegion,
    ReportTimetables,
)
from ghsci.reports.figures import report_files
from ghsci.reports.render import render_pdf
from ghsci.reports.view import build_view
from ghsci.settings.deployment import BasemapSource
from ghsci.settings.metadata import (
    GTFS_GUAGUAS_2023_DATASET_METADATA,
    DatasetMetadata,
)
from ghsci.settings.reporting import ReportingConfig, ReportLanguage
from ghsci.storage.ids import DataSourceId
from ghsci.storage.interfaces.source_catalog import DataSourceRow

#: Languages whose fonts a deployment installs (legacy left CJK fonts to the
#: deployer too; ``deploy/install-report-fonts.sh``); without them Typst refuses
#: to write the PDF.
DEPLOYMENT_FONTS = frozenset({"ja", "zh", "zh-Hant"})


def imagery_file(path: Path, extent: Sequence[float], crs: str = "EPSG:5635") -> Path:
    """A made-up satellite image of ``extent``: a three-band GeoTIFF, red rising
    west to east, green north to south, blue constant."""
    import rasterio
    from rasterio.transform import from_bounds

    height, width = 60, 80
    red = np.tile(np.linspace(0, 255, width, dtype=np.uint8), (height, 1))
    green = np.tile(np.linspace(0, 255, height, dtype=np.uint8)[:, None], (1, width))
    blue = np.full((height, width), 128, dtype=np.uint8)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=3,
        dtype="uint8",
        crs=crs,
        transform=from_bounds(*extent, width, height),
    ) as dataset:
        dataset.write(np.stack([red, green, blue]))
    return path


def frozen_imagery(extent: Sequence[float], *, greyscale: bool) -> ReportBasemap:
    """``imagery_file`` frozen as a basemap, as the report phase freezes the real one."""
    with tempfile.TemporaryDirectory() as tmp:
        widened = (extent[0] - 500, extent[1] - 500, extent[2] + 500, extent[3] + 500)
        path = imagery_file(Path(tmp) / "imagery.tif", widened)
        source = BasemapSource(
            url=str(path), attribution="Imagery: made up", licence="CC0-1.0"
        )
        return freeze(source, extent, "EPSG:5635", greyscale=greyscale)[0]


@cache
def grid_maps() -> dict[str, ReportMap]:
    """The five maps over a made-up 100 m grid: an oval town with gaps where
    nobody lives, values varying across it."""
    cells = []
    for i in range(36):
        for j in range(40):
            if ((i - 18) / 18) ** 2 + ((j - 20) / 20) ** 2 > 1 or (
                7 * i + 3 * j
            ) % 11 == 0:
                continue
            x, y = 1_810_000 + 100 * i, 977_000 + 100 * j
            cells.append((shapely.box(x, y, x + 100, y + 100), i, j))
    boundary = shapely.union_all([c for c, *_ in cells]).convex_hull
    values = {
        "walkability": lambda i, j: (i - 18) / 2.5,
        "population_density": lambda i, j: 800.0 * (i + j),
        "intersection_density": lambda i, j: 3.0 * (i + 2 * j),
        "public_transport": lambda i, j: 100.0 if (i + j) % 5 else 0.0,
        "public_open_space": lambda i, j: 100.0 * ((i // 6 + j // 6) % 2),
    }
    criteria = {"population_density": 5700.0, "intersection_density": 100.0}
    maps = {
        name: F.report_map(
            name, [(g, f(i, j)) for g, i, j in cells], boundary, criteria.get(name)
        )
        for name, f in values.items()
    }
    imagery = frozen_imagery(maps["walkability"].extent, greyscale=True)
    return {name: m.model_copy(update={"basemap": imagery}) for name, m in maps.items()}


def green_and_heat_maps() -> dict[str, ReportMap]:
    """The four maps of the green space and urban heat pages, over the same town,
    with one large public green space on the access map."""
    cells = []
    for i in range(36):
        for j in range(40):
            if ((i - 18) / 18) ** 2 + ((j - 20) / 20) ** 2 > 1:
                continue
            x, y = 1_810_000 + 100 * i, 977_000 + 100 * j
            cells.append((shapely.box(x, y, x + 100, y + 100), i, j))
    boundary = shapely.union_all([c for c, *_ in cells]).convex_hull
    park = shapely.box(1_811_500, 978_500, 1_812_000, 979_100)
    values = {
        "green_cover": lambda i, j: min(100.0, 3.0 * (i + j) / 2),
        "green_space_access": lambda i, j: 100.0 * (abs(i - 18) + abs(j - 20) < 12),
        "land_surface_temperature": lambda i, j: 30.0 + (i + j) / 8,
        "heat_vulnerability": lambda i, j: float(1 + (i + j) // 15),
    }
    maps = {
        name: F.report_map(
            name,
            [(g, f(i, j)) for g, i, j in cells],
            boundary,
            on_top=[park] if name == "green_space_access" else (),
        )
        for name, f in values.items()
    }
    imagery = frozen_imagery(maps["green_cover"].extent, greyscale=True)
    return {name: m.model_copy(update={"basemap": imagery}) for name, m in maps.items()}


@cache
def grid_study_region() -> ReportStudyRegion:
    """The made-up town's study region, inside its administrative boundary,
    with an urban centre across both."""
    region = shapely.Point(1_811_800, 979_000).buffer(1_800).simplify(50)
    urban = shapely.box(1_810_500, 978_000, 1_813_500, 980_500)
    administrative = region.buffer(600).simplify(50)
    drawn = F.study_region_map(region, urban, administrative)
    return drawn.model_copy(
        update={"basemap": frozen_imagery(drawn.extent, greyscale=False)}
    )


def las_palmas_about(**overrides: Any) -> ReportAbout:
    """The example's "About these figures": its sources as the registry credits
    them (OpenStreetMap, the GHS-POP tile, the Guaguas timetable and a feed
    whose licence is not stated), computed under ``legacy_v4_16``."""

    def row(role: str) -> DataSourceRow:
        return DataSourceRow(
            id=DataSourceId(UUID(int=len(role))),
            slot_name=role,
            provider="test",
            storage_type="vector",
            integration_role=role,  # type: ignore[arg-type]
            loader=role,
            title=role,
            attribution=role,
            license="Unknown",
            created_at=datetime(2026, 10, 1, tzinfo=UTC),
        )

    unstated = DatasetMetadata(
        title="Interurban buses",
        attribution="Interurban buses",
        license="Unknown",
        citations=["https://mobilitydatabase.org/feeds/gtfs/mdb-1234"],
    )
    method = methodology_identity(resolve_methodology("legacy_v4_16"))
    fields: dict[str, Any] = dict(
        methods=[
            ReportMethod(label=method["label"], policy_sha256=method["policy_sha256"])
        ],
        software=["215febb/0.1.0"],
        osm_replication=datetime(2026, 10, 1, 20, 21, 2, tzinfo=UTC),
        timetables=ReportTimetables(start="07:00", end="19:00", days=[0, 1, 2, 3, 4]),
        population="Global Human Settlement Population (GHS-POP) 2023A, 2025",
        grain_m=100.0,
        coverage_gate=None,
        credits=project_credits(
            [row("osm"), row("population"), row("gtfs")],
            population={
                "population_source": {"dataset_id": "ghs_pop_2023a", "certified": True}
            },
            gtfs=[GTFS_GUAGUAS_2023_DATASET_METADATA, unstated],
        ),
    )
    return ReportAbout(**(fields | overrides))


def las_palmas_context(**overrides: Any) -> ReportContext:
    fields: dict[str, Any] = dict(
        created_at=datetime(2026, 10, 5, 10, 8, 17, tzinfo=UTC),
        city_name="Las Palmas de Gran Canaria",
        country_code="ES",
        year=2025,
        reporting=ReportingConfig(
            example=True,
            languages={
                "en": ReportLanguage(
                    name="Las Palmas de Gran Canaria", country="Spain"
                ),
                "es": ReportLanguage(
                    name="Las Palmas de Gran Canaria", country="España"
                ),
                "ca": ReportLanguage(
                    name="Las Palmas de Gran Canaria", country="Espanya"
                ),
                "fa": ReportLanguage(),
            },
        ),
        population_name="Global Human Settlements population data 2025 (EU JRC, 2023)",
        citations=ReportCitations(
            population=(
                "Schiavina, Marcello; Freire, Sergio; Alessandra Carioli; MacManus, "
                "Kytt (2023): GHS-POP R2023A - GHS population grid multitemporal "
                "(1975-2030). European Commission, Joint Research Centre (JRC) "
                "[Dataset] doi: 10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE"
            ),
            boundaries=(
                "Instituto Geográfico Nacional (2019). Base de datos de divisiones "
                "administrativas de España. "
                "https://datos.gob.es/en/catalogo/e00125901-spaignllm ."
            ),
            osm=(
                "OpenStreetMap Contributors. OpenStreetMap.fr (2026). "
                "https://download.openstreetmap.fr/extracts/africa/spain/canarias/"
                "las_palmas-latest.osm.pbf"
            ),
        ),
        boundary_sources=[
            "Instituto Geográfico Nacional (2019)",
            "GHS Urban Centre Database R2024A",
        ],
        stats=ReportStats(
            walkability_above_median=99.2,
            population_density_meets=95.0,
            intersection_density_meets=99.7,
            public_transport=89.38,
            large_open_space=53.18,
            population_density_threshold=5700.0,
            intersection_density_threshold=100.0,
        ),
        maps=grid_maps(),
        study_region=grid_study_region(),
        access_profile=[
            AccessBar(destination=d, value=v, p25=a, p50=b, p75=c)
            for d, v, a, b, c in (
                ("food_market", 69.54, 19.66, 35.18, 50.65),
                ("convenience_store", 74.85, 28.66, 40.09, 48.15),
                ("any_public_open_space", 91.31, 59.22, 84.94, 90.07),
                ("large_public_open_space", 53.18, 24.60, 46.75, 62.81),
                ("public_transport_stop", 97.33, 63.15, 86.45, 91.40),
                ("public_transport_with_regular_service", 89.38, 38.71, 56.71, 76.16),
            )
        ],
        about=las_palmas_about(),
    )
    return ReportContext(**(fields | overrides))


def render(
    context: ReportContext, tag: str, font_paths: tuple[Path, ...] = ()
) -> bytes:
    """The report in ``tag``, with its figure files (and a deployment's fonts)."""
    view = build_view(context, tag, font_paths=font_paths)
    return render_pdf(view, files=report_files(context), font_paths=font_paths)
