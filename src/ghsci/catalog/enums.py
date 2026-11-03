"""Static lookup vocabularies served from ``GET /api/v1/catalog/enums``.

Frontends pull this once on app start and cache aggressively — the
values change only on app release. Closed enums live in code so the
type system enforces them; the API endpoint exists so JS / non-Python
clients don't hardcode the lists.
"""

from __future__ import annotations

from typing import Any, Literal

import pycountry
from pydantic import BaseModel, ConfigDict, Field

# --- Closed enums (one source of truth across architecture + tests) ---

RELATIONSHIP_KINDS: tuple[str, ...] = (
    "spatial_containment",
    "network_proximity",
    "euclidean_proximity",
)

VALUE_TYPES: tuple[str, ...] = (
    "numeric",
    "integer",
    "boolean",
    "text",
    "categorical",
    "object",
    "array",
)

QUALITY_FLAGS: tuple[str, ...] = (
    "null",
    "ok",
    "low_coverage",
    "imputed",
    "interpolated",
    "suspect",
)

UPDATE_FREQUENCIES: tuple[str, ...] = (
    "continuous",
    "daily",
    "weekly",
    "monthly",
    "annual",
    "irregular",
    "static",
)


class LanguageEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str  # BCP 47
    name: str
    name_native: str
    script: str
    font_required: str | None = None
    direction: Literal["ltr", "rtl"] = "ltr"


class CountryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str = Field(min_length=2, max_length=2)  # ISO 3166-1 alpha-2
    name: str
    suggested_metric_crs: str | None = None
    gdp_class: Literal["high", "upper_middle", "lower_middle", "low"] | None = None


class CrsEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str  # AUTHORITY:CODE
    name: str
    units: Literal["metre", "degree", "foot"]
    use_case: str | None = None


# Tiny seed payloads — full M11 frontend buildout grows them. Countries
# intentionally use pycountry so user-facing selectors can offer the complete
# ISO 3166-1 alpha-2 catalog without hardcoding a partial list in the frontend.
LANGUAGES: tuple[LanguageEntry, ...] = (
    LanguageEntry(code="en", name="English", name_native="English", script="Latn"),
    LanguageEntry(code="es", name="Spanish", name_native="Español", script="Latn"),
    LanguageEntry(code="fr", name="French", name_native="Français", script="Latn"),
    LanguageEntry(
        code="ar",
        name="Arabic",
        name_native="العربية",
        script="Arab",
        direction="rtl",
    ),
)

CountryGdpClass = Literal["high", "upper_middle", "lower_middle", "low"]

_COUNTRY_METADATA: dict[str, tuple[str | None, CountryGdpClass | None]] = {
    "AU": ("EPSG:7855", "high"),
    "ES": ("EPSG:25830", "high"),
    "MA": ("EPSG:32629", "lower_middle"),
}


def _country_entry(country: Any) -> CountryEntry:
    suggested_metric_crs, gdp_class = _COUNTRY_METADATA.get(
        country.alpha_2, (None, None)
    )
    return CountryEntry(
        code=country.alpha_2,
        name=country.name,
        suggested_metric_crs=suggested_metric_crs,
        gdp_class=gdp_class,
    )


COUNTRIES: tuple[CountryEntry, ...] = tuple(
    sorted(
        (_country_entry(country) for country in pycountry.countries),
        key=lambda country: country.name,
    )
)

CRS_CATALOG: tuple[CrsEntry, ...] = (
    CrsEntry(
        id="EPSG:4326",
        name="WGS 84",
        units="degree",
        use_case="canonical storage CRS for all curated geometries",
    ),
    CrsEntry(
        id="EPSG:6933",
        name="NSIDC EASE-Grid 2.0 Global",
        units="metre",
        use_case="equal-area raster analysis (population grids, etc.)",
    ),
    CrsEntry(
        id="EPSG:8857",
        name="Equal Earth",
        units="metre",
        use_case="equal-area projection for global maps",
    ),
)


class TopicEntry(BaseModel):
    """One topic of the grouping vocabulary (``indicators._metric_labels.Topic``)."""

    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    """In the request's language."""


class EnumsPayload(BaseModel):
    """One-shot payload for ``GET /api/v1/catalog/enums``."""

    model_config = ConfigDict(extra="forbid")

    relationship_kinds: tuple[str, ...]
    value_types: tuple[str, ...]
    quality_flags: tuple[str, ...]
    update_frequencies: tuple[str, ...]
    languages: tuple[LanguageEntry, ...]
    countries: tuple[CountryEntry, ...]
    crs: tuple[CrsEntry, ...]
    topics: tuple[TopicEntry, ...]
    """The indicator topics in display order: every view that groups indicators
    takes its headings from here."""


def enums_payload() -> EnumsPayload:
    from ghsci.indicators._metric_labels import Topic

    return EnumsPayload(
        relationship_kinds=RELATIONSHIP_KINDS,
        value_types=VALUE_TYPES,
        quality_flags=QUALITY_FLAGS,
        update_frequencies=UPDATE_FREQUENCIES,
        languages=LANGUAGES,
        countries=COUNTRIES,
        crs=CRS_CATALOG,
        topics=tuple(TopicEntry(key=t.value, label=t.label) for t in Topic),
    )
