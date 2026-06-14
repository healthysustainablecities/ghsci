"""Canonical bundled example projects — the single source of truth.

The web "Open example" flow and tests both derive the example from these typed
factories, so a bundled example is **current-schema by construction**:
``ProjectConfig``'s ``extra="forbid"`` makes it impossible for an example to
carry a field the schema has since removed. (That is the class of drift the old
frontend-only ``lasPalmasExampleDraft()`` TypeScript copy suffered — it
duplicated the Pydantic schema in TS and went stale, leaving an ``open_space``
key in persisted drafts after the field was removed.)

This is deliberately NOT the legacy-parity config in
``scripts/run_las_palmas_apply.py`` — that is a different artifact (bundled
local inputs + legacy-tuned knobs for v0 parity validation). The example here is
the zero-setup web demo: a bbox region + auto-fetched population + modern
defaults.
"""

from __future__ import annotations

from ghsci.settings.metadata import DatasetMetadata
from ghsci.settings.project_config import CountryReference, ProjectConfig
from ghsci.settings.region import RegionFromBounds
from ghsci.settings.sources import ProjectSources, SourceSelection

LAS_PALMAS_EXAMPLE_CODENAME = "las-palmas-example"

_OSM_METADATA = DatasetMetadata(
    title="OpenStreetMap",
    attribution="© OpenStreetMap contributors",
    license="ODbL",
    citations=["OpenStreetMap"],
)


def las_palmas_example_config(
    *, codename: str = LAS_PALMAS_EXAMPLE_CODENAME
) -> ProjectConfig:
    """The bundled, apply-ready Las Palmas web example.

    Region is an explicit lon/lat bbox (no geocode round-trip) and population
    AUTO-FETCHES (GHSL GHS-POP, global coverage), so "Open example → Explore"
    builds with zero setup. ``metric_crs`` is intentionally unset so the backend
    auto-picks the region's local UTM zone (Las Palmas → EPSG:32628);
    hardcoding it would carry over to a changed region and project into the
    wrong zone. ``street_network`` / ``sample_points`` / ``accessibility`` /
    ``poi`` all use their backend defaults (walking, simplify,
    ``network_buffer_sum``, …) — identical to the values the old TS factory set
    explicitly.
    """
    return ProjectConfig(
        name="Las Palmas (example)",
        codename=codename,
        description="Example project — Las Palmas de Gran Canaria, Spain.",
        target_year=2026,
        country=CountryReference(code="ES"),
        region=RegionFromBounds(bbox=(-15.47, 28.06, -15.33, 28.18)),
        sources=ProjectSources(
            # Auto-fetch population: GHSL is global, so the example applies with
            # no upload and no country gate.
            population=SourceSelection(
                loader="raster_grid_loader",
                preset="ghsl_ghs_pop_r2023a",
                params={"fetch": {"provider": "ghsl"}},
            ),
            # OSM is mandatory; download mode (``aoi_bbox`` is derived from the
            # region at apply). ``osm_extract_source`` pins the provider for
            # reproducibility; a preset-less source carries explicit metadata.
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                params={"osm_extract_source": "Geofabrik"},
                metadata=_OSM_METADATA,
            ),
        ),
    )
