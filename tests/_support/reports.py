"""A spatial report context for tests: legacy GHSCI's Las Palmas 2025 example.

The narrative, citations and city-level shares are the ones legacy's example
report prints (reference run, global-indicators 08f9614e), so a test can hold
a rendered phrase against legacy's text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import cache
from typing import Any

import shapely

from ghsci.reports import figures as F
from ghsci.reports.context import (
    AccessBar,
    ReportCitations,
    ReportContext,
    ReportMap,
    ReportStats,
    ReportStudyRegion,
)
from ghsci.reports.figures import report_files
from ghsci.reports.render import render_pdf
from ghsci.reports.view import build_view
from ghsci.settings.reporting import ReportingConfig, ReportLanguage

#: Languages whose fonts a deployment installs (legacy left CJK fonts to the
#: deployer too); without them Typst refuses to write the PDF.
DEPLOYMENT_FONTS = frozenset({"ja", "zh", "zh-Hant"})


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
    return {
        name: F.report_map(
            name, [(g, f(i, j)) for g, i, j in cells], boundary, criteria.get(name)
        )
        for name, f in values.items()
    }


@cache
def grid_study_region() -> ReportStudyRegion:
    """The made-up town's study region, inside its administrative boundary,
    with an urban centre across both."""
    region = shapely.Point(1_811_800, 979_000).buffer(1_800).simplify(50)
    urban = shapely.box(1_810_500, 978_000, 1_813_500, 980_500)
    administrative = region.buffer(600).simplify(50)
    return F.study_region_map(region, urban, administrative)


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
    )
    return ReportContext(**(fields | overrides))


def render(context: ReportContext, tag: str) -> bytes:
    """The report in ``tag``, with its figure files."""
    return render_pdf(build_view(context, tag), files=report_files(context))
