"""A spatial report context for tests: legacy GHSCI's Las Palmas 2025 example.

The narrative, citations and city-level shares are the ones legacy's example
report prints (reference run, global-indicators 08f9614e), so a test can hold
a rendered phrase against legacy's text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ghsci.reports.context import (
    ReportCitations,
    ReportContext,
    ReportStats,
)
from ghsci.settings.reporting import ReportingConfig, ReportLanguage

#: Languages whose fonts a deployment installs (legacy left CJK fonts to the
#: deployer too); without them Typst refuses to write the PDF.
DEPLOYMENT_FONTS = frozenset({"ja", "zh", "zh-Hant"})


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
    )
    return ReportContext(**(fields | overrides))
