"""Tier 2 — ``resolve_source_selection`` merges preset defaults with overrides."""

from __future__ import annotations

import pytest

from ghsci.catalog import (
    UnknownLoaderError,
    UnknownPresetError,
    preset_registry,
    resolve_source_selection,
)
from ghsci.catalog.presets import DatasetPreset, PresetRegistry
from ghsci.settings import DatasetMetadata, SourceSelection

# The merge-mechanics tests use a purpose-built preset + loader set so they
# don't depend on a bundled preset's specific params (which are provenance-only
# and may be empty — the loader's real params come from the selection at apply).
# The bundled ``ghs_pop_2023a`` is exercised separately at the bottom.
_TEST_METADATA = DatasetMetadata(
    title="Test raster", attribution="x", license="CC0", citations=["x"]
)
_TEST_LOADERS = {"raster_grid_loader"}


def _presets_with_defaults() -> PresetRegistry:
    reg = PresetRegistry()
    reg.register(
        DatasetPreset(
            id="test_preset",
            loader="raster_grid_loader",
            default_params={"band": 1, "round_value": True},
            metadata=_TEST_METADATA,
        )
    )
    return reg


@pytest.mark.unit
def test_preset_provides_defaults_when_user_overrides_nothing() -> None:
    sel = SourceSelection(loader="raster_grid_loader", preset="test_preset")
    resolved = resolve_source_selection(
        sel, presets=_presets_with_defaults(), loaders=_TEST_LOADERS
    )
    assert resolved.params == {"band": 1, "round_value": True}
    assert resolved.metadata.title == "Test raster"


@pytest.mark.unit
def test_user_params_override_preset_defaults() -> None:
    sel = SourceSelection(
        loader="raster_grid_loader",
        preset="test_preset",
        params={"band": 2, "source_path": "x.tif"},
    )
    resolved = resolve_source_selection(
        sel, presets=_presets_with_defaults(), loaders=_TEST_LOADERS
    )
    # user wins on the conflict; preset default flows through for others;
    # user's new key joins the merged dict.
    assert resolved.params == {"band": 2, "round_value": True, "source_path": "x.tif"}


@pytest.mark.unit
def test_user_metadata_fields_override_preset_metadata_field_by_field() -> None:
    sel = SourceSelection(
        loader="raster_grid_loader",
        preset="test_preset",
        metadata=DatasetMetadata(notes="Local-context override for 2024 reporting."),
    )
    resolved = resolve_source_selection(
        sel, presets=_presets_with_defaults(), loaders=_TEST_LOADERS
    )
    # untouched preset fields still flow through
    assert resolved.metadata.license == "CC0"
    # explicit user field wins
    assert resolved.metadata.notes == "Local-context override for 2024 reporting."


@pytest.mark.unit
def test_unknown_preset_raises() -> None:
    sel = SourceSelection(loader="raster_grid_loader", preset="not_a_real_preset")
    with pytest.raises(UnknownPresetError):
        resolve_source_selection(sel)


@pytest.mark.unit
def test_unknown_loader_raises() -> None:
    sel = SourceSelection(
        loader="no_such_loader",
        preset=None,
        metadata=DatasetMetadata(
            title="x",
            attribution="x",
            license="x",
            citations=["x"],
        ),
    )
    with pytest.raises(UnknownLoaderError):
        resolve_source_selection(sel)


@pytest.mark.unit
def test_preset_loader_mismatch_rejected() -> None:
    # ghs_pop_2023a targets raster_grid_loader; pointing it at osm_loader is
    # a configuration bug we want surfaced loudly.
    sel = SourceSelection(loader="osm_loader", preset="ghs_pop_2023a")
    with pytest.raises(ValueError, match="targets loader"):
        resolve_source_selection(sel)


@pytest.mark.unit
def test_bundled_preset_default_params_use_declared_loader_fields() -> None:
    """Every bundled preset's ``default_params`` must contain only keys the
    target loader's params model declares. Every loader params model is
    ``extra="forbid"``, so an invented key fails EVERY apply that selects the
    preset — exactly the ``osm_geofabrik_planet_latest`` drift that shipped
    ``{"source": ..., "extract": ...}`` (neither exists on OsmLoaderParams).
    This test makes that class of preset/loader drift a CI failure."""
    from ghsci.loaders.builtins.gtfs import GtfsLoaderParams
    from ghsci.loaders.builtins.osm import OsmLoaderParams
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams

    params_model_by_loader: dict[str, type] = {
        "raster_grid_loader": RasterGridLoaderParams,
        "osm_loader": OsmLoaderParams,
        "gtfs_loader": GtfsLoaderParams,
    }
    # SourceSelection-level keys the resolver consumes/translates BEFORE the
    # loader's params model sees them (e.g. each GTFS entry's ``source_path``
    # becomes an element of GtfsLoaderParams.feed_paths).
    resolver_level_keys: dict[str, set[str]] = {
        "gtfs_loader": {"source_path"},
    }
    presets = preset_registry.list()
    assert presets, "expected bundled presets in the registry"
    for preset in presets:
        model = params_model_by_loader.get(preset.loader)
        assert model is not None, (
            f"preset {preset.id!r}: loader {preset.loader!r} has no params-model "
            "mapping in this test — add it so default_params drift stays covered"
        )
        allowed = set(model.model_fields) | resolver_level_keys.get(
            preset.loader, set()
        )
        unknown = set(preset.default_params) - allowed
        assert not unknown, (
            f"preset {preset.id!r} default_params carry keys not declared on "
            f"{model.__name__} (extra='forbid' — they would fail every apply "
            f"selecting this preset): {sorted(unknown)}"
        )


@pytest.mark.unit
def test_osm_geofabrik_preset_default_params_validate_against_osm_loader() -> None:
    """The Geofabrik OSM preset pins the auto-fetch provider via the REAL
    ``OsmLoaderParams`` field (regression for the broken
    ``{"source": "geofabrik", "extract": "planet"}`` params)."""
    from ghsci.loaders.builtins.osm import OsmLoaderParams

    preset = preset_registry.get("osm_geofabrik_planet_latest")
    params = OsmLoaderParams.model_validate(preset.default_params)
    assert params.osm_extract_source == "Geofabrik"


@pytest.mark.unit
def test_preset_registry_filterable_by_loader() -> None:
    pop = preset_registry.list(loader="raster_grid_loader")
    # ``list`` sorts by id; all bundled population presets target raster_grid.
    assert [p.id for p in pop] == [
        "ghs_pop_2023a",
        "ghsl_ghs_pop_r2023a",
        "worldpop_r2025a",
    ]
